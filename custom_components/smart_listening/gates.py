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
    words = re.findall(r"[a-z0-9]+(?:['’]s)?", text.lower())
    best, best_name, pos, rest = 0.0, None, -1, ""
    for name in names:
        target = re.sub(r"[^a-z]", "", name.lower())
        for i in range(len(words)):
            for k in (1, 2):
                if i + k <= len(words):
                    # "Nova's favorite song" is side talk about Nova, not an
                    # address to Nova. Keep the possessive in the token so it
                    # cannot fuzzy-match the bare assistant name.
                    if any(w.endswith(("'s", "’s")) for w in words[i : i + k]):
                        continue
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


# A stop verdict is whole-utterance: EVERY sentence must be a stop phrase once the
# assistant's name and courtesy words are removed. The old regex matched a stop
# phrase anywhere an utterance had a sentence boundary, which accepted side talk
# like "Stop. You do not have a PhD." as a stop command -- and the reply that
# produced then opened a follow-up window that swallowed the next speech.
# Courtesy-only sentences ("Thank you.") ride along with a real stop.
_STOP_SENTENCE_RE = re.compile(r"[.!?]+")
_STOP_COURTESY = frozenset(
    {
        "please", "oh", "okay", "ok", "um", "uh", "hey", "hello", "hi",
        "thanks", "thank", "you", "so", "much", "now",
    }
)
_STOP_PHRASE_TUPLES = frozenset(
    tuple(re.findall(r"[a-z']+", phrase.lower())) for phrase in STOP_PHRASES
)


def _is_stop(text: str, names: tuple[str, ...]) -> bool:
    """True when the utterance is a stop command, by either route:

    1. The WHOLE utterance is a stop: every sentence, with the assistant's name and
       courtesy words ("please", "thank you") removed, is one of STOP_PHRASES
       ("Stop.", "Shut up!", "Jarvis, stop, please.", "Stop. Thank you.").
    2. The assistant is NAMED and a stop phrase appears unblocked ("Hey Jarvis stop"
       said over playing music, with lyric words riding along). A stop phrase framed
       as a question or a description ("why did Jarvis stop working", "Jarvis, don't
       stop") is not a command and falls through to the normal rules.

    Side talk that merely contains a stop word and never names the assistant --
    "Stop. You do not have a PhD.", "Stop the music" -- is not a stop."""
    if _whole_utterance_is_stop(text, names):
        return True
    return _named_stop(text, names)


def _whole_utterance_is_stop(text: str, names: tuple[str, ...]) -> bool:
    clean = text
    for name in names:
        clean = re.sub(rf"\b{re.escape(name)}\b", "", clean, flags=re.IGNORECASE)
    real = 0
    for clause in _STOP_SENTENCE_RE.split(clean):
        words = re.findall(r"[a-z']+", clause.lower())
        while words and words[0] in _STOP_COURTESY:
            words.pop(0)
        while words and words[-1] in _STOP_COURTESY:
            words.pop()
        if not words:
            continue  # a courtesy-only sentence rides along with the stop
        if tuple(words) in _STOP_PHRASE_TUPLES:
            real += 1
        elif not all(w in _STOP_COURTESY for w in words):
            return False  # a sentence with content of its own: not a stop command
    return real > 0


# Words that turn a stop phrase into a description or a question rather than a
# command: negations ("don't stop"), auxiliaries marking a statement ("why did
# Jarvis stop working", "is Alexa stopping"), and question words. A stop phrase
# preceded by one of these is not a cancellation. Courtesy words ("please",
# "thank you") and fillers ("hey", "um") are NOT in this set -- they ride along.
_STOP_NON_COMMAND_BEFORE = frozenset(
    {
        # negations
        "don't", "dont", "doesn't", "doesnt", "didnt", "didn't", "isn't", "isnt",
        "wasn't", "wasnt", "aren't", "arent", "won't", "wont", "wouldn't",
        "wouldnt", "can't", "cant", "cannot", "never", "not", "no",
        # auxiliaries and copulas that mark a description, not a command
        "am", "is", "are", "was", "were", "be", "been", "being", "do", "does",
        "did", "will", "would", "shall", "should", "can", "could", "may",
        "might", "must", "has", "have", "had", "having", "to",
        # question words
        "why", "what", "when", "where", "who", "how", "whether", "if",
    }
)


def _named_stop(text: str, names: tuple[str, ...]) -> bool:
    """True when the assistant is named AND a stop phrase appears in the utterance.

    The route for "Hey Jarvis stop" said over playing music: the bleed adds words
    before and after, so the whole-utterance rule cannot apply, but the intent to
    cancel is clear once the assistant is named. The stop phrase is matched as a
    consecutive run of words anywhere in the utterance; when the word governing it
    is a negation or an auxiliary ("Jarvis, don't stop", "why did Jarvis stop
    working" -- scanning back over the name and courtesy words), that occurrence
    is a description, not a command, and is skipped -- other occurrences still
    count. Names are matched with the same fuzzy scorer as the rest of the gate."""
    score, _, pos, _ = _name_match(text, names)
    if score < NAME_THRESHOLD or pos < 0:
        return False
    words = re.findall(r"[a-z']+", text.lower())
    names_lower = {n.lower() for n in names}
    for phrase in _STOP_PHRASE_TUPLES:
        n = len(phrase)
        for i in range(len(words) - n + 1):
            if tuple(words[i : i + n]) != phrase:
                continue
            j = i - 1
            while j >= 0 and (words[j] in _STOP_COURTESY or words[j] in names_lower):
                j -= 1  # the name and courtesy words ride along; the word before them rules
            if j >= 0 and words[j] in _STOP_NON_COMMAND_BEFORE:
                continue  # negated or described, not commanded: keep looking
            return True
    return False


_LEADING_FILLER = re.compile(r"^(?:hey|hello|hi|ok|okay|oh|um|uh)\b[\s,.!]*", re.IGNORECASE)
_LEADING_FILLER_WORDS = {"hey", "hello", "hi", "ok", "okay", "oh", "um", "uh"}


def _strip_name(text: str, names: tuple[str, ...]) -> str:
    """The request without the assistant's name: "Lorelai, set a timer for 10 seconds"
    -> "set a timer for 10 seconds". Same fuzzy match as _name_match; digits are kept."""
    words = list(re.finditer(r"[A-Za-z]+(?:['’]s)?", text))
    best, span = 0.0, None
    for name in names:
        target = re.sub(r"[^a-z]", "", name.lower())
        for i in range(len(words)):
            for k in (1, 2):
                if i + k <= len(words):
                    candidate = words[i : i + k]
                    if any(w.group(0).lower().endswith(("'s", "’s")) for w in candidate):
                        continue
                    joined = "".join(w.group(0).lower() for w in candidate)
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
        first = re.findall(r"[a-z0-9]+", text.lower())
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