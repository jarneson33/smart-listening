"""Wake-word-required gate: uninvoked speech with no wake-word hint never
reaches the classifiers (fork change, 0.9.1).

Run: pytest tests (needs the homeassistant package installed).
"""

from __future__ import annotations

import sys
import time
import pytest

from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from custom_components.smart_listening import classifier as cl  # noqa: E402
from custom_components.smart_listening.const import (  # noqa: E402
    CLASSIFIER_CLEF,
    CONF_CLASSIFIER,
    CONF_NAMES,
    CONF_TARGET_AGENT,
)
from custom_components.smart_listening.conversation import SmartListeningAgent  # noqa: E402


class FakeClassifier(cl.Classifier):
    asks_kind = True

    def __init__(self, address=None, followup=None):
        self.p_address, self.p_followup = address, followup
        self.calls: list[str] = []

    async def ask(self, state, questions, text_field=None):
        key = cl.ADDRESS if cl.ADDRESS in questions else next(iter(questions))
        self.calls.append(key)
        if key == cl.ADDRESS:
            return {"ms": 1, "answers": {cl.ADDRESS: {"yes": self.p_address, "no": 1 - self.p_address}}}
        return {"ms": 1, "answers": {cl.FOLLOWUP: {"followup": self.p_followup, "not": 1 - self.p_followup}}}


def make_agent(classifier=None, hint=None, last_reply=None):
    entry = SimpleNamespace(
        entry_id="e1",
        title="Nova",
        data={},
        options={CONF_TARGET_AGENT: "conversation.llm", CONF_NAMES: "Nova, Alexa", CONF_CLASSIFIER: CLASSIFIER_CLEF},
    )
    agent = SmartListeningAgent(entry)
    agent._classifier = classifier
    agent._wake_hint = lambda device_id: hint
    agent._classifier_cleared = True  # no hass; no leftover issue to clear
    if last_reply is not None:
        agent._last_reply["dev"] = (time.monotonic() - last_reply[0], last_reply[1])
    return agent


def speech(text):
    return SimpleNamespace(text=text, device_id="dev")


NAMED_REQUEST = "Nova, turn off the kitchen lights"


@pytest.mark.asyncio
async def test_unhinted_named_speech_never_reaches_classifier():
    clf = FakeClassifier(address=0.95)
    agent = make_agent(clf, hint=None)
    rec = await agent._assess(speech(NAMED_REQUEST))
    assert rec["answer"] is False
    assert rec["reason"] == "no wake word"
    assert clf.calls == []


@pytest.mark.asyncio
async def test_hint_opens_the_conversation():
    clf = FakeClassifier(address=0.95)
    agent = make_agent(clf, hint="nova")
    rec = await agent._assess(speech(NAMED_REQUEST))
    assert rec["answer"] is True
    assert cl.ADDRESS in clf.calls


@pytest.mark.asyncio
async def test_followup_window_still_works_without_hint():
    clf = FakeClassifier(followup=0.9)
    agent = make_agent(clf, hint=None, last_reply=(2.0, "The kitchen lights are off."))
    rec = await agent._assess(speech("and what about tomorrow?"))
    assert rec.get("reason") != "no wake word"
    assert cl.FOLLOWUP in clf.calls
    assert rec["answer"] is True  # 0.9 >= followup threshold (0.8)


@pytest.mark.asyncio
async def test_invited_run_is_not_blocked():
    clf = FakeClassifier(address=0.95)
    agent = make_agent(clf, hint=None)
    rec = await agent._assess(speech("yes, please"), invited=True)
    assert rec.get("reason") != "no wake word"


@pytest.mark.asyncio
async def test_short_commands_still_answer_without_hint():
    clf = FakeClassifier(address=0.95)
    agent = make_agent(clf, hint=None)
    rec = await agent._assess(speech("Nova, stop"))
    assert rec["answer"] is True
    assert rec["reason"] == "short command"
    assert clf.calls == []
