"""Classifier backends: does overheard speech need an answer from the assistant?

Each backend answers "choice" questions and returns, per question, a probability for
each choice: {"ms": 67, "answers": {"q2": {"yes": 0.93, "no": 0.07}}}, or
{"ms": ..., "error": "..."} on failure. Callers never retry.

The question keys, wording and order are the ones the default thresholds were measured
with on Clef (2026-11-03/04). Clef scores shift when keys, field names or the order of
questions change, so keep them as they are. Jev has its own wording (see JevClassifier).
"""

from __future__ import annotations

import asyncio
import math
import time
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.httpx_client import get_async_client

from .const import (
    CLEF_CLOUD_BASE,
    CLASSIFIER_AI_TASK,
    CLASSIFIER_CLEF,
    CLASSIFIER_JEV,
    CLASSIFIER_TIMEOUT,
    JEV_MODEL,
    JEV_URL,
)


ADDRESS = "q2"
KIND = "q3"
FOLLOWUP = "f"
JEV_ADDRESS = "n1"


def address_questions(assistant: str) -> dict[str, Any]:
    """Is the speech a request for the assistant? (the one the thresholds use)"""
    return {
        ADDRESS: {
            "type": "choice",
            "question": f"A smart speaker overheard this speech. Is someone giving the voice assistant named {assistant} a request or question to act on?",
            "criteria": {
                "yes": f"Yes, it is a request or question for the voice assistant {assistant}",
                "no": "No, it is conversation, TV, radio, or talk about the assistant",
            },
        },
    }


def kind_question(assistant: str) -> dict[str, Any]:
    """Diagnostic only (logged, not used for decisions): command, mention or other."""
    return {
        KIND: {
            "type": "choice",
            "question": f"This is a transcript of speech overheard by a smart speaker in a family home. The home's voice assistant is called {assistant}. Which best describes the speech?",
            "criteria": {
                "command": f"The speaker is talking directly to the voice assistant {assistant}, asking it to do something or answer a question",
                "mention": f"{assistant} is mentioned or talked about, or a character or person with a similar name is spoken to, but nobody is asking the voice assistant to do anything",
                "other": "Ordinary conversation, TV, radio or background speech not directed at the voice assistant",
            },
        },
    }


FOLLOWUP_QUESTIONS = {
    FOLLOWUP: {
        "type": "choice",
        "question": "A voice assistant just replied to someone in a family home, and the smart speaker then heard the new speech below, with no wake word. Is the new speech a follow-up said to the assistant?",
        "criteria": {
            "followup": "Yes, it continues the conversation with the assistant: a correction, an addition or a related request or question for it",
            "not": "No, it is said to another person, is a reaction, or is TV, radio or background speech",
        },
    }
}


class Classifier:
    """Base class."""

    # Ask the diagnostic "kind" question in the same request. On Clef the thresholds were
    # measured with it included; elsewhere it would be a second model call, so skip it.
    asks_kind = False

    def __init__(self, hass: HomeAssistant, url: str, model: str = "", api_key: str = "") -> None:
        self.hass = hass
        self.url = url.strip()
        self.model = model.strip()
        self.api_key = api_key.strip()

    async def address(self, text: str, assistant: str) -> dict[str, Any]:
        """Probability ("p") that the speech is a request for the assistant."""
        questions = address_questions(assistant)
        if self.asks_kind:
            # Kind first: on Clef this order let 1/28 named side talk through at 0.8,
            # against 5/28 the other way round (2026-11-04 test set).
            questions = kind_question(assistant) | questions
        rec = await self.ask(f'Transcript: "{text}"', questions)
        _set_confidence(rec, ADDRESS, "yes")
        return rec

    async def followup(self, said: str, text: str, assistant: str) -> dict[str, Any]:
        """Probability ("p") that the speech continues the conversation after a reply."""
        rec = await self.ask(f'Assistant said: "{said[:500]}"\nNew speech: "{text}"', FOLLOWUP_QUESTIONS)
        _set_confidence(rec, FOLLOWUP, "followup")
        return rec

    async def ask(self, state: Any, questions: dict[str, Any], text_field: str | None = None) -> dict[str, Any]:
        start = time.monotonic()
        try:
            answers = await self._ask(state, questions, text_field)
            return {"ms": round((time.monotonic() - start) * 1000), "answers": answers}
        except Exception as err:  # noqa: BLE001  (never retry; the server may be shared)
            return {"ms": round((time.monotonic() - start) * 1000), "error": repr(err)[:200]}

    async def _ask(
        self, state: Any, questions: dict[str, Any], text_field: str | None = None
    ) -> dict[str, dict[str, float]]:
        raise NotImplementedError

    async def check(self) -> None:
        """Raise if the server cannot be reached (used by the setup screen)."""
        raise NotImplementedError


def _set_confidence(rec: dict[str, Any], question: str, choice: str) -> None:
    """Attach a validated decision probability, or surface a malformed response."""
    if "error" in rec:
        rec["p"] = 0.0
        return
    answers = rec.get("answers")
    probabilities = answers.get(question) if isinstance(answers, dict) else None
    value = probabilities.get(choice) if isinstance(probabilities, dict) else None
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or not 0 <= value <= 1
    ):
        rec["error"] = f"missing or invalid {choice!r} probability for {question!r}"
        rec["p"] = 0.0
    else:
        rec["p"] = float(value)


def _answer_probabilities(raw: dict[str, Any] | None) -> dict[str, dict[str, float]]:
    """Turn a System One / ai_task "answers" mapping into validated probabilities."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("classifier answers must be a mapping")
    answers: dict[str, dict[str, float]] = {}
    for key, value in raw.items():
        if not isinstance(value, dict):
            raise ValueError(f"classifier answer {key!r} must be a mapping")
        # Choice answers carry "probabilities"; yes/no (noul) answers a single "noul".
        probabilities = value.get("probabilities") or ({"noul": value["noul"]} if "noul" in value else None)
        if not isinstance(probabilities, dict) or not probabilities:
            raise ValueError(f"classifier answer {key!r} has no probabilities")
        clean: dict[str, float] = {}
        for choice, probability in probabilities.items():
            if (
                not isinstance(choice, str)
                or isinstance(probability, bool)
                or not isinstance(probability, (int, float))
                or not math.isfinite(probability)
                or not 0 <= probability <= 1
            ):
                raise ValueError(f"classifier answer {key!r} has an invalid probability")
            clean[choice] = float(probability)
        answers[key] = clean
    return answers


class SystemOneClassifier(Classifier):
    """A System One decision server: POST <url> with a state and choice questions."""

    asks_kind = True
    # Field that carries the question text.
    text_field = "instructions"

    def _payload(self, state: Any, questions: dict[str, Any], text_field: str | None = None) -> dict[str, Any]:
        field = text_field or self.text_field
        qs = {}
        for k, q in questions.items():
            qs[k] = {"type": q["type"], field: q["question"]}
            if q.get("criteria") is not None:
                qs[k]["criteria"] = q["criteria"]
        return {"model": self.model, "state": state, "questions": qs}

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}

    async def _ask(
        self, state: Any, questions: dict[str, Any], text_field: str | None = None
    ) -> dict[str, dict[str, float]]:
        resp = await get_async_client(self.hass).post(
            self.url, json=self._payload(state, questions, text_field), headers=self._headers(), timeout=CLASSIFIER_TIMEOUT
        )
        resp.raise_for_status()
        data = resp.json()
        if "answers" not in data and isinstance(data.get("result"), dict):
            data = data["result"]  # Cloudflare's REST API wraps replies in "result"
        return _answer_probabilities(data.get("answers"))


class ClefClassifier(SystemOneClassifier):
    """Self-hosted Clef (Cloudflare/clef or a quantised build, served with SGLang or another
    System One server), with an empty "images" list. The question text goes in
    `text_field`: the documented "instructions" for new entries, or "question" for entries
    tuned before 0.2.0. Clef scores the two differently, so each has its own threshold."""

    def __init__(
        self, hass: HomeAssistant, url: str, model: str = "", api_key: str = "", text_field: str = "question"
    ) -> None:
        super().__init__(hass, url, model or "clef", api_key)
        self.text_field = text_field

    def _payload(self, state: Any, questions: dict[str, Any], text_field: str | None = None) -> dict[str, Any]:
        return {**super()._payload(state, questions, text_field), "images": []}

    async def check(self) -> None:
        base = self.url.split("/v1/")[0].rstrip("/")
        resp = await get_async_client(self.hass).get(
            f"{base}/health", headers=self._headers(), timeout=10
        )
        resp.raise_for_status()


class ClefCloudClassifier(SystemOneClassifier):
    """Clef on Cloudflare Workers AI. The URL holds the account id (built by the setup
    screen when a Cloudflare account ID is entered for the Clef classifier) and the key
    is a Cloudflare API token with Workers AI access. Uses the documented "instructions"
    field, which is what its default threshold was measured on."""

    def __init__(self, hass: HomeAssistant, url: str, model: str = "", api_key: str = "") -> None:
        super().__init__(hass, url, model or "clef", api_key)

    async def check(self) -> None:
        # Workers AI has no free endpoint that proves the token can run the model, so
        # make one tiny decision (a few dozen input tokens).
        resp = await get_async_client(self.hass).post(
            self.url,
            json={"model": self.model, "state": "ok",
                  "questions": {"ok": {"type": "noul", "instructions": "Is this a test?"}}},
            headers=self._headers(),
            timeout=CLASSIFIER_TIMEOUT,
        )
        resp.raise_for_status()


class AITaskClassifier(SystemOneClassifier):
    """A Home Assistant AI task decision entity (``ai_task.evaluate``), registered by an
    integration such as Local OpenAI LLM ("Add decision model"). The entity carries its
    own server, model and API key, so Smart Listening connects nowhere itself: it calls
    the ``ai_task`` service and reads the answers back.

    Sends the same request as self-hosted Clef above (the documented "instructions"
    field, kind question first), so that backend's measured threshold carries over."""

    def __init__(self, hass: HomeAssistant, entity_id: str) -> None:
        super().__init__(hass, "", "")
        self.entity_id = entity_id.strip()

    async def _ask(
        self, state: Any, questions: dict[str, Any], text_field: str | None = None
    ) -> dict[str, dict[str, float]]:
        # ai_task questions take "instructions" (and "criteria" for choices), never the
        # older "question" field, so the text field is fixed rather than configurable.
        qs: dict[str, Any] = {}
        for k, q in questions.items():
            qs[k] = {"type": q["type"], "instructions": q["question"]}
            if q.get("criteria") is not None:
                qs[k]["criteria"] = q["criteria"]
        try:
            async with asyncio.timeout(CLASSIFIER_TIMEOUT):
                resp = await self.hass.services.async_call(
                    "ai_task",
                    "evaluate",
                    {
                        "task_name": "Smart Listening",
                        "entity_id": self.entity_id,
                        "state": state,
                        "questions": qs,
                    },
                    blocking=True,
                    return_response=True,
                )
        except TimeoutError as err:
            raise TimeoutError(f"ai_task.evaluate timed out after {CLASSIFIER_TIMEOUT}s") from err
        data = getattr(resp, "response", None)
        if not isinstance(data, dict):
            data = resp if isinstance(resp, dict) else {}
        return _answer_probabilities(data.get("answers"))

    async def check(self) -> None:
        # There is no free endpoint that proves an entity can evaluate, so make one tiny
        # decision (a few tokens) the same way Clef on Cloudflare does.
        res = await self.ask("ok", {"ok": {"type": "noul", "question": "Is this a test?"}})
        if "error" in res:
            raise RuntimeError(res["error"])
        if not (res.get("answers") or {}).get("ok"):
            raise ValueError(f"{self.entity_id} returned no answer")


class JevClassifier(SystemOneClassifier):
    """TypeSafe Jev, the hosted System One model (needs an API key)."""

    def __init__(self, hass: HomeAssistant, url: str, model: str = "", api_key: str = "") -> None:
        super().__init__(hass, url or JEV_URL, model or JEV_MODEL, api_key)

    async def check(self) -> None:
        base = self.url.split("/v1/")[0].rstrip("/")
        resp = await get_async_client(self.hass).get(f"{base}/v1/models", headers=self._headers(), timeout=10)
        resp.raise_for_status()

    # Measured on jev-1.14.0 (2026-11-04, same test set as Clef): the yes/no question with
    # the setting in a structured state answered 37/38 requests with 1/28 named side
    # talk at 0.7; follow-ups 7/7 with 0/5 false at 0.5-0.8.

    async def address(self, text: str, assistant: str) -> dict[str, Any]:
        state = {
            "transcript": text,
            "setting": f"Speech overheard by a smart speaker in a family home, transcribed automatically. "
            f"The home's voice assistant is called {assistant}. Transcripts can contain recognition "
            "errors, so the assistant's name may be misspelt.",
        }
        questions = kind_question(assistant) | {
            JEV_ADDRESS: {
                "type": "noul",
                "question": f"Is the speaker addressing the voice assistant {assistant} directly, asking it to do something or to answer a question?",
                "criteria": {
                    "true": f"The speech is said to {assistant}: a command, a request or a question for it, even a short one such as 'stop' or 'goodnight'",
                    "false": f"The speech is said to another person, is TV, radio or background talk, or only mentions {assistant} without asking it for anything",
                },
            }
        }
        rec = await self.ask(state, questions)
        rec["p"] = ((rec.get("answers") or {}).get(JEV_ADDRESS) or {}).get("noul", 0.0)
        return rec

    async def followup(self, said: str, text: str, assistant: str) -> dict[str, Any]:
        state = {
            "assistant_said": said[:500],
            "new_speech": text,
            "setting": f"A smart speaker in a family home. Its voice assistant, {assistant}, has just replied, "
            "and the speaker then heard the new speech with no wake word. Transcripts are automatic "
            "and can contain errors.",
        }
        rec = await self.ask(state, FOLLOWUP_QUESTIONS)
        rec["p"] = ((rec.get("answers") or {}).get(FOLLOWUP) or {}).get("followup", 0.0)
        return rec


def make_classifier(
    hass: HomeAssistant,
    kind: str,
    url: str,
    model: str,
    api_key: str,
    clef_field: str = "question",
    entity_id: str = "",
) -> Classifier | None:
    """The configured backend, or None for name-only mode."""
    if kind == CLASSIFIER_CLEF:
        # One Clef entry: a Workers AI URL -- built from the Cloudflare account ID
        # entered on the setup screen -- means the same model hosted on Cloudflare;
        # anything else is the local server.
        if url.startswith(CLEF_CLOUD_BASE):
            return ClefCloudClassifier(hass, url, model, api_key)
        return ClefClassifier(hass, url, model, api_key, clef_field)
    if kind == CLASSIFIER_JEV:
        return JevClassifier(hass, url, model, api_key)
    if kind == CLASSIFIER_AI_TASK:
        return AITaskClassifier(hass, entity_id)
    return None
