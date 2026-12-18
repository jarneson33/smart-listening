"""The text rules every gate shares: name matching, echo removal, stop phrases.

Pure functions over strings plus the decision-log writer -- no Home Assistant
objects -- so the conversation agent and the STT proxy judge speech with exactly
the same rules, and the rules can be tested without a running Home Assistant.
Moved out of conversation.py unchanged; the agent imports these back.
"""

from __future__ import annotations

import difflib
import os
import re
from typing import Any

from .const import (
    ECHO_FILLERS,
    ECHO_MIN_WORDS,
    LOG_MAX_BYTES,
    NAME_THRESHOLD,
    STOP_PHRASES,
)

# Filler words: what is left of "um, uh, jarvis" after the name comes off.
_FILLERS = {"okay", "ok", "hey", "hello", "um", "uh", "please", "oh"}


def parse_names(value: Any) -> tuple[str, ...]:
    """'Nova, Alexa' -> ('Nova', 'Alexa')."""
    if isinstance(value, (list, tuple)):
        items = value
    else:
        items = re.split(r"[,\n]", str(value or ""))
    return tuple(n.strip() for n in items if n and n.strip())


def _name_match(text: str, names: tuple[str, ...]) -> tuple[float, str | None, int, str]:
    """Best fuzzy match of an assistant name: score, name, word position, words after it."""
    words = re.findall(r"[a-z]+", text.lower())
    best, best_name, pos, rest = 0.0, None, -1, ""
    for name in names:
        target = re.sub(r"[^a-z]", "", name.lower())
        for i in range(len(words)):
            for k in (1, 2):
                if i + k <= len(words):
                    r = difflib.SequenceMatcher(None, "".join(words[i : i + k]), target).ratio()
                    if r > best:
                        best, best_name, pos = r, name, i
                        rest = " ".join(
                            w for j, w in enumerate(words) if not i <= j < i + k and w not in _FILLERS
                        )
    return round(best, 2), best_name, pos, rest


def _words(text: str) -> list[str]:
    return [w for w in (re.sub(r"[^a-z0-9']", "", t.lower()) for t in text.split())]


def _remove_echo(text: str, said: str) -> tuple[str, int]:
    """Take out of a transcript every run of ECHO_MIN_WORDS or more words copied from what
    the assistant just said (heard back from the speaker), wherever it is: "Did you want me
    to switch them off? Stop. Also, are we lighting candles?" after that reply gives "Stop.".
    Returns the rest (original wording) and how many words were taken out."""
    tokens = text.split()
    target = [w for w in _words(said) if w]
    if len(target) < ECHO_MIN_WORDS:
        return text, 0
    keep = list(range(len(tokens)))
    removed = 0
    while True:
        # Each pass takes out the copies it finds; a reply heard twice needs a second pass.
        words = [re.sub(r"[^a-z0-9']", "", tokens[i].lower()) for i in keep]
        idx = [k for k, w in enumerate(words) if w]  # punctuation-only tokens don't count
        sm = difflib.SequenceMatcher(None, [words[k] for k in idx], target, autojunk=False)
        drop: set[int] = set()
        for block in sm.get_matching_blocks():
            if block.size >= ECHO_MIN_WORDS:
                drop.update(idx[block.a + j] for j in range(block.size))
        if not drop:
            break
        removed += len(drop)
        keep = [i for k, i in enumerate(keep) if k not in drop]
    rest = " ".join(tokens[i] for i in keep)
    if removed:
        rest = rest.strip(" ,;:")
    return rest, removed


def _only_fillers(text: str) -> bool:
    return all(w in ECHO_FILLERS for w in _words(text) if w)


_STOP_RE = re.compile(
    r"(?:^|(?<=[\s.,!?]))(?<![a-z'])("
    + "|".join(re.escape(p).replace(r"\ ", r"\s+") for p in sorted(STOP_PHRASES, key=len, reverse=True))
    + r")(?:[\s,]+please)?\s*(?:[.,!?]|$)",
    re.IGNORECASE,
)
_NEGATIONS = ("don't", "dont", "do not", "not", "never", "can't", "cant", "won't", "wont", "didn't", "didnt")


def _is_stop(text: str, names: tuple[str, ...]) -> bool:
    """True if a sentence ends with a stop phrase ("Stop.", "Shut up!", "Stop, Lorelai."),
    not "Stop the music" or "Don't stop."."""
    clean = text
    for name in names:
        clean = re.sub(rf"\b{re.escape(name)}\b", "", clean, flags=re.IGNORECASE)
    for m in _STOP_RE.finditer(clean):
        before = clean[: m.start()].rstrip(" ,").lower()
        if not any(before.endswith(n) for n in _NEGATIONS):
            return True
    return False


_LEADING_FILLER = re.compile(r"^(?:hey|hello|hi|ok|okay|oh|um|uh)\b[\s,.!]*", re.IGNORECASE)
_LEADING_FILLER_WORDS = {"hey", "hello", "hi", "ok", "okay", "oh", "um", "uh"}


def _strip_name(text: str, names: tuple[str, ...]) -> str:
    """The request without the assistant's name: "Lorelai, set a timer for 10 seconds"
    -> "set a timer for 10 seconds". Same fuzzy match as _name_match; digits are kept."""
    words = list(re.finditer(r"[A-Za-z]+", text))
    best, span = 0.0, None
    for name in names:
        target = re.sub(r"[^a-z]", "", name.lower())
        for i in range(len(words)):
            for k in (1, 2):
                if i + k <= len(words):
                    joined = "".join(w.group(0).lower() for w in words[i : i + k])
                    ratio = difflib.SequenceMatcher(None, joined, target).ratio()
                    if ratio > best:
                        best, span = ratio, (words[i].start(), words[i + k - 1].end())
    if span is None or best < NAME_THRESHOLD:
        return text.strip()
    out = text[: span[0]] + text[span[1] :]
    out = re.sub(r"^[\s,.!?:;-]+", "", out)
    out = _LEADING_FILLER.sub("", out)
    out = re.sub(r"\s*,\s*([.!?])", r"\1", out)
    out = re.sub(r"\s+", " ", out).strip(" ,")
    return out


def strip_addressed_name(text: str, names: tuple[str, ...]) -> str:
    """The request without a name that opens it: "hey jarvis, play X" -> "play X".

    Strips only when the fuzzy-matched name starts the request (or follows a single
    filler such as "hey") and words remain after it, so a request about something
    named like the assistant ("play Jarvis") is passed through untouched.
    """
    score, _, pos, rest = _name_match(text, names)
    if score < NAME_THRESHOLD or pos < 0 or pos > 1:
        return text
    if pos == 1:
        first = re.findall(r"[a-z]+", text.lower())
        if not first or first[0] not in _LEADING_FILLER_WORDS:
            return text
    if not rest.strip(" .,!?"):
        return text
    stripped = _strip_name(text, names)
    return stripped if stripped.strip(" .,!?") else text


def issue_id(kind: str, entry_id: str) -> str:
    """Repair issue id for an entry ("agent" or "classifier")."""
    return f"{kind}_unavailable_{entry_id}"


def append_line(path: str, line: str) -> None:
    """One JSON line to the decision log, rotated when it grows too long."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if os.path.exists(path) and os.path.getsize(path) > LOG_MAX_BYTES:
        os.replace(path, path + ".1")
    with open(path, "a", encoding="utf-8") as f:
        f.write(line + "\n")