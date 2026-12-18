"""Forwarding and tracking (0.10.0): the conversation agent judges nothing.

Everything it receives goes to the target agent verbatim -- rejecting is the STT
gate's job (test_stt_proxy.py) -- and what it tracks while answering (last reply,
open-microphone invitations, run starts) is what the gate peeks at through
``stt_context``. Ordinary requests write nothing to the decision log; only the
late replies it is asked to speak are recorded.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from custom_components.smart_listening import conversation as slc  # noqa: E402
from custom_components.smart_listening.const import (  # noqa: E402
    CONF_NAMES,
    CONF_TARGET_AGENT,
)

SAT = "assist_satellite.kitchen"


class _Services:
    """Captures service calls as (domain, service, payload) tuples."""

    def __init__(self):
        self.calls: list[tuple] = []

    async def async_call(self, domain, service, data=None, blocking=True):
        self.calls.append((domain, service, data))


class Room:
    """A SmartListeningAgent with a captured log and no judging hooks left to patch."""

    def __init__(self, monkeypatch, **opts):
        entry = SimpleNamespace(
            entry_id="e1",
            title="Nova",
            data={},
            options={CONF_TARGET_AGENT: "conversation.llm", CONF_NAMES: "Nova, Alexa", **opts},
        )
        self.agent = slc.SmartListeningAgent(entry)
        self.logged: list[dict] = []
        self.agent._log = self.logged.append
        self.agent.hass = SimpleNamespace(states=SimpleNamespace(get=lambda e: None))
        self.agent._show_thinking = lambda device_id: None  # no entity registry behind the fake hass
        monkeypatch.setattr(
            slc, "ir",
            SimpleNamespace(
                IssueSeverity=SimpleNamespace(WARNING="warning"),
                async_create_issue=lambda *a, **k: None,
                async_delete_issue=lambda *a, **k: None,
            ),
        )


def _ui(text, device_id="dev"):
    return SimpleNamespace(
        text=text, device_id=device_id, conversation_id="c1", context=None, language="en",
        satellite_id=None, extra_system_prompt=None,
    )


def _res(speech="", continue_conversation=False):
    return SimpleNamespace(
        response=SimpleNamespace(speech={"plain": {"speech": speech}}),
        continue_conversation=continue_conversation,
    )


@pytest.mark.asyncio
async def test_everything_is_forwarded_verbatim(monkeypatch):
    """No names stripped, no stop phrases swallowed, no filler rejected: all of it arrives."""
    room = Room(monkeypatch)
    a = room.agent
    seen: list[tuple[str, str]] = []

    async def fake_call(agent_id, user_input):
        seen.append((agent_id, user_input.text))
        return _res("Done."), None

    a._call_agent = fake_call
    texts = ["turn the lights off", "stop", "yeah ok", "Nova, what time is it?", "ugh whatever"]
    for text in texts:
        result = await a.async_process(_ui(text))
        assert result.response.speech["plain"]["speech"] == "Done."
    assert seen == [("conversation.llm", t) for t in texts]
    assert room.logged == []  # ordinary requests are not decisions; the gate logs those


@pytest.mark.asyncio
async def test_open_mic_invitation_is_tracked_for_the_gate(monkeypatch):
    room = Room(monkeypatch)
    a = room.agent
    a._satellite = lambda d: SAT

    async def asking(agent_id, user_input):
        return _res("Want me to turn it off?", True), None

    a._call_agent = asking
    await a.async_process(_ui("turn the light off"))
    invited_at, why = a._invited["dev"]
    assert why == "reply" and time.monotonic() - invited_at < 5

    a._invited.clear()

    async def answering(agent_id, user_input):
        return _res("Done.", False), None

    a._call_agent = answering
    await a.async_process(_ui("turn the light off"))
    assert "dev" not in a._invited


def test_stt_context_exposes_what_the_gate_gathers(monkeypatch):
    room = Room(monkeypatch)
    a = room.agent
    a._satellite = lambda device_id: SAT
    assert a.stt_context(None) is None
    assert a.stt_context("nobody")["reply_text"] == ""

    a._last_reply["dev"] = (time.monotonic() - 3, "It is noon.")
    a._invited["dev"] = (time.monotonic() - 1, "reply")
    a._run_after_reply[SAT] = True
    a._run_started[SAT] = object()
    ctx = a.stt_context("dev")
    assert ctx["reply_text"] == "It is noon."
    assert 2 < ctx["reply_age"] < 4
    assert 0 < ctx["invited_age"] < 2
    assert ctx["run_after_reply"] is True and ctx["run_started"] is True

    a._run_after_reply.pop(SAT)
    a._run_started.pop(SAT)
    assert a.stt_context("dev")["run_after_reply"] is False
    assert a.stt_context("dev")["run_started"] is False