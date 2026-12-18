"""Open-mic follow-ups (0.4.2): HA may keep listening after a reply that asks a question,
and Smart Listening judges that run before passing it on."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from custom_components.smart_listening import conversation as slc  # noqa: E402
from custom_components.smart_listening.const import (  # noqa: E402
    CLASSIFIER_CLEF,
    CONF_CLASSIFIER,
    CONF_NAMES,
    CONF_TARGET_AGENT,
)
from test_decisions import FakeClassifier  # noqa: E402

SAT = "assist_satellite.kitchen"


class Room:
    def __init__(self, monkeypatch, followup=0.95, address=0.95, ask_back=True):
        self.forwarded, self.logged = [], []
        entry = SimpleNamespace(entry_id="e1", title="Nova", data={}, options={
            CONF_TARGET_AGENT: "conversation.main", CONF_NAMES: "Nova, Alexa", CONF_CLASSIFIER: CLASSIFIER_CLEF})
        a = slc.SmartListeningAgent(entry)
        a.hass = SimpleNamespace(states=SimpleNamespace(get=lambda e: None))
        a._classifier = FakeClassifier(address=address, followup=followup)
        a._classifier_cleared = True
        a._log = self.logged.append
        a._show_thinking = lambda d: None
        a._wake_hint = lambda d: None
        a._satellite = lambda d: SAT
        self.speech_run = True
        a._is_speech_run = lambda d: self.speech_run
        self.ask_back = ask_back

        async def forward(user_input):
            self.forwarded.append(user_input.text)
            response = slc.intent.IntentResponse(language="en")
            response.async_set_speech("It's 5:28. Anything else?")
            result = slc.conversation.ConversationResult(
                response=response, conversation_id="c1", continue_conversation=self.ask_back)
            a._last_reply["dev"] = (slc.time.monotonic(), "It's 5:28. Anything else?")
            return result, {"answered_by": "conversation.main"}

        a._forward = forward
        self.agent = a

    async def say(self, text):
        ui = SimpleNamespace(text=text, device_id="dev", conversation_id="c1", context=None, language="en",
                             satellite_id=SAT, extra_system_prompt=None)
        result = await self.agent.async_process(ui)
        return result, self.logged[-1]


@pytest.mark.asyncio
async def test_agent_asking_back_keeps_the_microphone_open(monkeypatch):
    room = Room(monkeypatch)
    result, rec = await room.say("Nova, what time is it?")
    assert result.continue_conversation is True and rec["continue"] is True
    assert "dev" in room.agent._invited


@pytest.mark.asyncio
async def test_open_mic_run_is_judged_and_answered(monkeypatch):
    room = Room(monkeypatch, followup=0.95)
    await room.say("Nova, what time is it?")
    room.speech_run = False                      # HA's open-mic run, not a speech run
    room.agent._run_after_reply[SAT] = True      # started straight after the reply
    result, rec = await room.say("What time is sunrise tomorrow?")
    assert rec["kind"] == "open_mic" and rec["answer"] and rec["reason"] == "follow-up"
    assert room.forwarded[-1] == "What time is sunrise tomorrow?"
    assert "dev" in room.agent._invited          # the new reply asked back again


@pytest.mark.asyncio
async def test_open_mic_side_talk_is_dropped(monkeypatch):
    room = Room(monkeypatch, followup=0.05)
    await room.say("Nova, what time is it?")
    room.speech_run = False
    room.agent._run_after_reply[SAT] = True
    result, rec = await room.say("Yeah.")
    assert rec["kind"] == "open_mic" and not rec["answer"]
    assert result.response.speech["plain"]["speech"] == "" and room.forwarded == ["what time is it?"]


@pytest.mark.asyncio
async def test_ask_back_is_answered_by_a_nameless_restated_request(monkeypatch):
    # Live 2026-12-17 22:10: the agent asked "which Service?", the request came back
    # without its name, and the follow-up vote split 0.55/0.45 while the address
    # classifier was at 0.94. The restated request now answers the ask-back.
    room = Room(monkeypatch, followup=0.05, address=0.95)
    await room.say("Nova, what time is it?")
    room.speech_run = False
    room.agent._run_after_reply[SAT] = True
    result, rec = await room.say("What is the weather going to be tomorrow?")
    assert rec["kind"] == "open_mic" and rec["answer"] and rec["reason"] == "ask-back"
    assert room.forwarded[-1] == "What is the weather going to be tomorrow?"


@pytest.mark.asyncio
async def test_ask_back_still_needs_a_confident_address(monkeypatch):
    room = Room(monkeypatch, followup=0.05, address=0.95)
    await room.say("Nova, what time is it?")
    room.agent._classifier.p_address = 0.3           # not confident it is addressed
    room.speech_run = False
    room.agent._run_after_reply[SAT] = True
    result, rec = await room.say("The weather tomorrow looks like rain over here.")
    assert rec["kind"] == "open_mic" and not rec["answer"]
    assert room.forwarded == ["what time is it?"]


@pytest.mark.asyncio
async def test_ask_back_needs_at_least_two_words(monkeypatch):
    # One-word side talk ("Yeah.", "Both.") is dropped even with a confident address:
    # the address classifier above returns 0.95 for everything, so only the word floor
    # keeps this test honest.
    room = Room(monkeypatch, followup=0.05, address=0.95)
    await room.say("Nova, what time is it?")
    room.speech_run = False
    room.agent._run_after_reply[SAT] = True
    result, rec = await room.say("Lights.")
    assert rec["kind"] == "open_mic" and not rec["answer"]
    assert room.forwarded == ["what time is it?"]


@pytest.mark.asyncio
async def test_button_press_after_a_question_is_passed_through(monkeypatch):
    room = Room(monkeypatch, followup=0.05)
    await room.say("Nova, what time is it?")
    room.speech_run = False
    room.agent._run_after_reply[SAT] = False     # idle first, then listening: a button press
    result, rec = await room.say("Turn on the lights")
    assert rec["kind"] == "passthrough" and room.forwarded[-1] == "Turn on the lights"


@pytest.mark.asyncio
async def test_no_invitation_means_passthrough(monkeypatch):
    room = Room(monkeypatch, ask_back=False)
    await room.say("Nova, what time is it?")
    assert "dev" not in room.agent._invited
    room.speech_run = False
    room.agent._run_after_reply[SAT] = True
    result, rec = await room.say("hello")
    assert rec["kind"] == "passthrough"


@pytest.mark.asyncio
async def test_old_invitation_expires(monkeypatch):
    room = Room(monkeypatch)
    await room.say("Nova, what time is it?")
    when, why = room.agent._invited["dev"]
    room.agent._invited["dev"] = (when - slc.OPEN_MIC_WINDOW - 1, why)
    room.speech_run = False
    room.agent._run_after_reply[SAT] = True
    result, rec = await room.say("hello")
    assert rec["kind"] == "passthrough"


@pytest.mark.asyncio
async def test_mic_stays_closed_when_the_agent_does_not_ask_back(monkeypatch):
    room = Room(monkeypatch, ask_back=False)       # the agent did not ask anything
    result, rec = await room.say("Nova, what time is it?")
    assert result.continue_conversation is False and not rec.get("continue")
    assert "dev" not in room.agent._invited


@pytest.mark.asyncio
async def test_name_alone_is_ignored_like_side_talk(monkeypatch):
    # Fork change: the name on its own is ignored, exactly like ignored side talk —
    # no "Hi, how can I help?" greeting and no open microphone.
    room = Room(monkeypatch, address=0.05)         # the classifier is not asked
    result, rec = await room.say("Nova.")
    assert rec["reason"] == "name only" and rec["answer"] is False
    assert result.response.speech["plain"]["speech"] == ""
    assert room.forwarded == [] and "dev" not in room.agent._invited
    for text in ("Hey Nova", "Nova?"):
        _, rec = await room.say(text)
        assert rec["reason"] == "name only", text




@pytest.mark.parametrize("heard, rest", [
    ("Hi, how can I help?", ""),
    ("Hi how can I help you?", "you?"),
    ("How can I help? Turn the lights off.", "Turn the lights off."),
    ("Turn the lights off.", "Turn the lights off."),
    ("Hi, what's the weather?", "Hi, what's the weather?"),
    ("Oh my god! How can I help? Shut up.", "Oh my god! Shut up."),
])
def test_remove_echo_strips_any_spoken_line(heard, rest):
    assert slc._remove_echo(heard, "Hi, how can I help?")[0] == rest


# Live 2026-11-16 18:27: the reply played on the Sonos, the open-mic run heard its second
# half with "Stop." in the middle, missed the echo check (0.58 < 0.6) and was answered.
LIGHTS_REPLY = ("Alrighty , the Living Room has two lights: the Side Lamps and the Living Room Spotlights, "
                "and they're both currently on. Did you want me to switch them both off, or just one of them? "
                "(Also, \"lighters\" , are we lighting candles, or is that just autocorrect having a moment?)")
LIGHTS_HEARD = ("Living room spotlights are currently on. Did you want me to switch them both off or just one of "
                "them? Stop. Also, lighters. Are we lighting candles or is that just autocorrect having a moment?")


def test_remove_echo_of_a_reply_keeps_what_was_said_over_it():
    rest, removed = slc._remove_echo(LIGHTS_HEARD, LIGHTS_REPLY)
    assert removed >= 20 and "Stop." in rest and "candles" not in rest


@pytest.mark.parametrize("text, stop", [
    ("Stop.", True), ("Stop", True), ("Shut up!", True), ("Stop, Nova.", True), ("Nova, stop.", True),
    ("Oh my god! Shut up.", True), ("Okay, that's enough.", True), ("Never mind.", True),
    ("Living room spotlights are currently on. Stop.", True), ("Stop please.", True),
    ("Stop the music.", False), ("Don't stop.", False), ("Can you cancel the timer?", False),
    ("What's the bus stop called?", False), ("Yes please.", False), ("", False),
])
def test_is_stop(text, stop):
    assert slc._is_stop(text, ("Nova", "Alexa")) is stop


def _replied_room(monkeypatch, reply):
    room = Room(monkeypatch, followup=0.95, address=0.95)
    room.agent._last_reply["dev"] = (slc.time.monotonic() - 20, reply)
    room.agent._invited["dev"] = (slc.time.monotonic(), "reply")
    room.speech_run = False
    room.agent._run_after_reply[SAT] = True
    return room


@pytest.mark.asyncio
async def test_stop_said_over_the_reply_echo_ends_the_conversation(monkeypatch):
    room = _replied_room(monkeypatch, LIGHTS_REPLY)
    result, rec = await room.say(LIGHTS_HEARD)
    assert rec["reason"] == "stop" and rec["answer"] is False and room.forwarded == []
    assert result.response.speech["plain"]["speech"] == "" and result.continue_conversation is False
    assert "dev" not in room.agent._invited


@pytest.mark.asyncio
async def test_reply_echo_alone_is_ignored(monkeypatch):
    room = _replied_room(monkeypatch, LIGHTS_REPLY)
    result, rec = await room.say("Did you want me to switch them both off or just one of them?")
    assert rec["reason"] == "echo of last reply" and room.forwarded == []


@pytest.mark.asyncio
async def test_followup_over_the_reply_echo_is_passed_on_without_it(monkeypatch):
    room = _replied_room(monkeypatch, LIGHTS_REPLY)
    result, rec = await room.say("Did you want me to switch them both off or just one of them? Just the side lamps.")
    assert rec["answer"] and room.forwarded == ["Just the side lamps."]


@pytest.mark.asyncio
async def test_plain_stop_in_a_followup_ends_the_conversation(monkeypatch):
    room = _replied_room(monkeypatch, "It's 5:28. Anything else?")
    result, rec = await room.say("Stop.")
    assert rec["reason"] == "stop" and room.forwarded == []



@pytest.mark.asyncio
async def test_stop_the_music_in_a_followup_is_still_a_request(monkeypatch):
    room = _replied_room(monkeypatch, "It's 5:28. Anything else?")
    result, rec = await room.say("Stop the music.")
    assert rec["answer"] and room.forwarded == ["Stop the music."]


class _Services:
    def __init__(self):
        self.calls = []

    async def async_call(self, domain, service, data, blocking=False):
        self.calls.append((domain, service, data))
