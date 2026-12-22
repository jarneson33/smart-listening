"""The STT proxy (0.10.0): the agent's decision rules applied to a transcript before
the pipeline runs, and every verdict is enforced.

Run: pytest tests (needs the homeassistant package installed).
"""

from __future__ import annotations

import asyncio
import datetime as dt
import inspect
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from homeassistant.components.stt import (  # noqa: E402
    SpeechResult,
    SpeechResultState,
    SpeechToTextEntity,
)
from homeassistant.util import dt as dt_util  # noqa: E402

from custom_components.smart_listening import stt as slp  # noqa: E402
from custom_components.smart_listening.config_flow import _validate_stt  # noqa: E402
from custom_components.smart_listening.const import (  # noqa: E402
    CONF_ADDRESS_THRESHOLD,
    CONF_CLASSIFIER,
    CONF_DECISION_LOG,
    CONF_FOLLOWUP_SECONDS,
    CONF_FOLLOWUP_THRESHOLD,
    CONF_NAMES,
    CONF_STT_DELEGATE,
    CONF_STT_FALLBACK,
    CONF_WAKE_WORD_THRESHOLD,
    DEFAULTS,
    DOMAIN,
)
from custom_components.smart_listening.stt import Gate, GateInputs  # noqa: E402

SAT = "assist_satellite.kitchen"


class StubClassifier:
    """Fixed classifier answers, in the shape Classifier.address/followup returns."""

    def __init__(self, address=0.99, followup=0.0, error=False):
        self.p_address, self.p_followup, self.error = address, followup, error

    async def address(self, text, assistant):
        return {"ms": 1, "error": "boom"} if self.error else {"ms": 1, "p": self.p_address}

    async def followup(self, prev, text, assistant):
        return {"ms": 1, "error": "boom"} if self.error else {"ms": 1, "p": self.p_followup}


def gate(classifier=None, **kw):
    opts = dict(
        address_threshold=0.95,
        wake_word_threshold=0.6,
        followup_threshold=0.9,
        followup_seconds=30.0,
    )
    opts.update(kw)
    return Gate(("Nova", "Alexa"), "Nova (also called Alexa)", classifier=classifier, **opts)


async def judge(text, classifier=None, inputs=None, **gate_opts):
    return await gate(classifier, **gate_opts).judge(GateInputs(text=text, **(inputs or {})))


# The gate's rules ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_stop_is_always_accepted():
    # The spec's fast path: whatever else the gate thinks, stopping gets through.
    for text in ("stop", "Stop.", "Nova stop", "shut up"):
        v = await judge(text)
        assert v.answer and v.source == "stop-rule", text


@pytest.mark.asyncio
async def test_stop_mid_sentence_is_not_a_stop():
    v = await judge("stop the music and turn the lights on")
    assert not (v.source == "stop-rule")


@pytest.mark.asyncio
async def test_stop_word_inside_side_talk_is_not_a_stop():
    # Real decision-log line (v0.10.5): side talk containing a stray "Stop."
    # sentence was accepted by the stop rule, and the reply it produced opened
    # a follow-up window that swallowed the next speech.
    for text in ("Stop. You do not have a PhD.", "Don't stop. Keep going."):
        v = await judge(text)
        assert not v.answer, text
        assert v.source != "stop-rule", text


@pytest.mark.asyncio
async def test_stop_with_name_and_courtesy_is_still_a_stop():
    for text in ("Nova, stop!", "Stop, please.", "Stop. Thank you.", "Nova, shut up now"):
        v = await judge(text)
        assert v.answer and v.source == "stop-rule", text


@pytest.mark.asyncio
async def test_named_stop_with_music_bleed_is_still_a_stop():
    # Music playing, user says "Hey Jarvis stop": lyric words ride along before
    # and after, so the whole-utterance rule cannot apply -- but naming the
    # assistant makes the cancellation clear.
    for text in ("Hey Nova stop", "hey nova stop singin in the rain", "Nova stop the noise"):
        v = await judge(text)
        assert v.answer and v.source == "stop-rule", text


@pytest.mark.asyncio
async def test_named_stop_negated_or_described_is_not_a_stop_command():
    # The guard on the named route: a stop phrase framed as a negation or a
    # description is not a cancellation, even with the name in the utterance.
    for text in ("Nova don't stop", "why did Nova stop working", "is Nova stopping the music"):
        v = await judge(text)
        assert v.source != "stop-rule", text


@pytest.mark.asyncio
async def test_name_only_is_rejected():
    v = await judge("Nova", StubClassifier())
    assert not v.answer and v.reason == "name only"


@pytest.mark.asyncio
async def test_possessive_side_talk_is_not_addressed_to_the_assistant():
    v = await judge("Nova's favorite song")
    assert not v.answer


@pytest.mark.asyncio
async def test_short_command_with_name_is_accepted():
    v = await judge("Nova thanks")
    assert v.answer and v.reason == "short command"


@pytest.mark.asyncio
async def test_echo_of_the_reply_is_rejected():
    # The reply heard back, soon after, by someone who did not address the assistant.
    v = await judge(
        "It's five twenty-eight in the afternoon.",
        StubClassifier(),
        inputs=dict(reply_text="It's five twenty-eight in the afternoon.", reply_age=3.0),
    )
    assert not v.answer and v.reason == "echo of last reply"


@pytest.mark.asyncio
async def test_an_extended_reply_is_not_rejected_as_an_echo():
    # The copied reply is removed first; the person's new request must still be judged.
    v = await judge(
        "The lights are off. Turn them off.",
        StubClassifier(followup=0.95),
        inputs=dict(reply_text="The lights are off.", reply_age=3.0),
    )
    assert v.answer and v.reason == "follow-up"
    assert v.request == "Turn them off."


@pytest.mark.asyncio
async def test_filler_only_after_a_reply_is_rejected():
    v = await judge(
        "Yeah.",
        StubClassifier(followup=0.05),
        inputs=dict(reply_text="Anything else?", reply_age=5.0, invited=True),
    )
    assert not v.answer


@pytest.mark.asyncio
async def test_followup_after_a_reply_is_answered():
    v = await judge(
        "What about the bedroom lights?",
        StubClassifier(followup=0.95),
        inputs=dict(reply_text="The lights are off.", reply_age=10.0),
    )
    assert v.answer and v.reason == "follow-up"


@pytest.mark.asyncio
async def test_wake_word_restores_a_clipped_name():
    v = await judge(
        "what time is it",
        StubClassifier(address=0.65),
        wake_word_threshold=0.6,
        inputs=dict(wake_hint="Nova"),
    )
    assert v.answer and v.reason == "wake word + classifier" and v.request == "Nova, what time is it"


@pytest.mark.asyncio
async def test_lone_garble_under_a_wake_hint_is_not_a_request():
    # The failure mode seen in the decision log during music playback: bleed
    # transcribes as a single garbled word, the wake word model "hears" the name
    # in it, and the classifier scores the garble as a command with full
    # confidence. Every false accept cut off whatever was playing.
    v = await judge(
        "Service.",
        StubClassifier(address=0.89),
        address_threshold=0.5,
        inputs=dict(wake_hint="Nova"),
    )
    assert not v.answer and v.reason == "thin request under wake hint"


@pytest.mark.asyncio
async def test_a_garbled_but_substantive_request_still_gets_through():
    # The same misheard name, but with a real request behind it: the guard must
    # not swallow it.
    v = await judge(
        "Service, what are you doing?",
        StubClassifier(address=0.89),
        address_threshold=0.5,
        inputs=dict(wake_hint="Nova"),
    )
    assert v.answer and v.reason == "name + classifier"


@pytest.mark.asyncio
async def test_thin_hint_does_not_block_a_confident_followup():
    # The guard only withholds name-based acceptance; a follow-up is still
    # answered on its own evidence.
    v = await judge(
        "Service.",
        StubClassifier(followup=0.95),
        inputs=dict(reply_text="Shall I play something?", reply_age=5.0, wake_hint="Nova"),
    )
    assert v.answer and v.reason == "follow-up"


@pytest.mark.asyncio
async def test_name_at_start_without_a_classifier():
    v = await judge("Nova what time is it")
    assert v.answer and v.reason == "name at start"
    v = await judge("the cat is sitting on the mat")
    assert not v.answer


@pytest.mark.asyncio
async def test_classifier_failure_falls_back_to_name_position():
    v = await judge("Nova please turn the lights off", StubClassifier(error=True))
    assert v.answer and v.reason == "classifier failed, name position" and v.classifier_errors == 1


@pytest.mark.asyncio
async def test_ask_back_is_answered_by_a_nameless_restated_request():
    v = await judge(
        "the weather for tomorrow",
        StubClassifier(address=0.99, followup=0.1),
        inputs=dict(reply_text="Which Service?", reply_age=8.0, invited=True),
    )
    assert v.answer and v.reason == "ask-back"


# Audio buffering ---------------------------------------------------------------------------


def test_buffer_marks_a_crossing_chunk_truncated_at_the_limit():
    buffer = slp._Buffer(limit=4)
    buffer.add(b"12345")
    assert buffer._size == 4
    assert buffer.chunks == [b"1234"]
    assert buffer.truncated is True


def test_empty_chunk_does_not_mark_a_full_buffer_truncated():
    buffer = slp._Buffer(limit=4)
    buffer.add(b"1234")
    buffer.add(b"")
    assert buffer._size == 4
    assert buffer.truncated is False


# The proxy entity ------------------------------------------------------------------------


class FakeEngine(SpeechToTextEntity):
    def __init__(
        self,
        text="transcribed speech",
        fail=False,
        result_state=SpeechResultState.SUCCESS,
        consume=True,
    ):
        self.text, self.fail, self.result_state = text, fail, result_state
        self.consume = consume
        self.seen: list[bytes] = []

    @property
    def supported_languages(self):
        return ["en-US", "de-DE"]

    @property
    def supported_formats(self):
        return []

    @property
    def supported_codecs(self):
        return []

    @property
    def supported_bit_rates(self):
        return []

    @property
    def supported_sample_rates(self):
        return []

    @property
    def supported_channels(self):
        return []

    async def internal_async_process_audio_stream(self, metadata, stream):
        if not self.consume:
            raise RuntimeError("engine down")
        async for chunk in stream:
            self.seen.append(chunk)
        if self.fail:
            raise RuntimeError("engine down")
        return SpeechResult(text=self.text, result=self.result_state)


async def audio(*chunks):
    for c in chunks:
        yield c


def make_proxy(monkeypatch, engines, fallback="", classifier=None):
    entry = SimpleNamespace(entry_id="e1", title="Nova", data={}, options={})
    opts = {
        **DEFAULTS,
        CONF_NAMES: "Nova, Alexa",
        CONF_STT_DELEGATE: "stt.whisper",
        CONF_STT_FALLBACK: fallback,
        CONF_ADDRESS_THRESHOLD: 0.95,
        CONF_WAKE_WORD_THRESHOLD: 0.6,
        CONF_FOLLOWUP_THRESHOLD: 0.9,
        CONF_FOLLOWUP_SECONDS: 30.0,
        CONF_DECISION_LOG: False,
    }
    proxy = slp.SmartListeningSTTProxy(entry, opts)
    proxy.hass = SimpleNamespace(
        states=SimpleNamespace(get=lambda e: None), data={}, config=SimpleNamespace(path=lambda p: p)
    )
    proxy._satellite_devices = {SAT: "dev"}
    proxy._run_started[SAT] = dt_util.utcnow()
    proxy._is_speech_run = lambda dev, sat: True  # a speech run unless a test says otherwise
    proxy._wake_hint = lambda dev, sat: None  # no real registry behind the fake hass
    proxy._gate._classifier = classifier
    records: list = []
    proxy._record = lambda *a, **k: records.append((a, k))
    monkeypatch.setattr(slp, "async_get_speech_to_text_engine", lambda hass, eid: engines.get(eid))
    # No real issue registry behind the fake hass: record create/delete calls instead.
    monkeypatch.setattr(
        slp, "ir",
        SimpleNamespace(
            IssueSeverity=SimpleNamespace(WARNING="warning"),
            async_create_issue=lambda hass, domain, iid, **kw: created.append(iid),
            async_delete_issue=lambda hass, domain, iid: deleted.append(iid),
        ),
    )
    created: list = []
    deleted: list = []
    proxy._issues_created = created
    proxy._issues_deleted = deleted
    return proxy, records


@pytest.mark.asyncio
async def test_enforce_withholds_rejected_speech(monkeypatch):
    proxy, records = make_proxy(monkeypatch, {"stt.whisper": FakeEngine("what time is it")}, classifier=StubClassifier(address=0.1))
    result = await proxy.async_process_audio_stream(None, audio(b"abc"))
    assert result.result == SpeechResultState.SUCCESS and result.text == ""
    assert records and records[0][0][0].answer is False


@pytest.mark.asyncio
async def test_enforce_forwards_the_command_not_the_address(monkeypatch):
    proxy, records = make_proxy(monkeypatch, {"stt.whisper": FakeEngine("Nova what time is it")})
    result = await proxy.async_process_audio_stream(None, audio(b"abc"))
    assert result.text == "what time is it"  # the repeated address is removed on the way out
    assert records[0][0][0].answer is True


@pytest.mark.asyncio
async def test_fallback_replays_the_buffered_audio(monkeypatch):
    primary, fallback = FakeEngine(fail=True), FakeEngine("Nova recovered transcript")
    proxy, _ = make_proxy(
        monkeypatch,
        {"stt.whisper": primary, "stt.backup": fallback},
        fallback="stt.backup",
        classifier=StubClassifier(address=0.99),  # accept whatever comes back
    )
    result = await proxy.async_process_audio_stream(None, audio(b"a" * 100, b"b" * 100))
    assert fallback.seen == [b"a" * 100, b"b" * 100]
    assert result.text == "recovered transcript"  # accepted, minus the leading address


@pytest.mark.asyncio
async def test_primary_error_result_replays_to_the_fallback(monkeypatch):
    primary = FakeEngine("Nova wrong engine", result_state=SpeechResultState.ERROR)
    fallback = FakeEngine("Nova recovered transcript")
    proxy, _ = make_proxy(
        monkeypatch,
        {"stt.whisper": primary, "stt.backup": fallback},
        fallback="stt.backup",
        classifier=StubClassifier(address=0.99),
    )
    result = await proxy.async_process_audio_stream(None, audio(b"abc"))
    assert fallback.seen == [b"abc"]
    assert result.result == SpeechResultState.SUCCESS
    assert result.text == "recovered transcript"


@pytest.mark.asyncio
async def test_primary_failure_before_consuming_replays_unread_audio(monkeypatch):
    fallback = FakeEngine("Nova recovered transcript")
    proxy, _ = make_proxy(
        monkeypatch,
        {
            "stt.whisper": FakeEngine(fail=True, consume=False),
            "stt.backup": fallback,
        },
        fallback="stt.backup",
        classifier=StubClassifier(address=0.99),
    )
    result = await proxy.async_process_audio_stream(None, audio(b"abc"))
    assert fallback.seen == [b"abc"]
    assert result.result == SpeechResultState.SUCCESS
    assert result.text == "recovered transcript"


@pytest.mark.asyncio
async def test_primary_error_result_is_not_treated_as_success(monkeypatch):
    proxy, _ = make_proxy(
        monkeypatch,
        {"stt.whisper": FakeEngine("Nova not a command", result_state=SpeechResultState.ERROR)},
    )
    result = await proxy.async_process_audio_stream(None, audio(b"abc"))
    assert result.result == SpeechResultState.ERROR
    assert result.text == ""


@pytest.mark.asyncio
async def test_fallback_error_result_is_not_treated_as_success(monkeypatch):
    proxy, _ = make_proxy(
        monkeypatch,
        {
            "stt.whisper": FakeEngine(fail=True),
            "stt.backup": FakeEngine("Nova not a command", result_state=SpeechResultState.ERROR),
        },
        fallback="stt.backup",
    )
    result = await proxy.async_process_audio_stream(None, audio(b"abc"))
    assert result.result == SpeechResultState.ERROR
    assert result.text == ""


@pytest.mark.asyncio
async def test_truncated_audio_is_not_replayed_to_the_fallback(monkeypatch):
    real_buffer = slp._Buffer
    monkeypatch.setattr(slp, "_Buffer", lambda: real_buffer(limit=4))
    fallback = FakeEngine("Nova recovered transcript")
    proxy, _ = make_proxy(
        monkeypatch,
        {"stt.whisper": FakeEngine(fail=True), "stt.backup": fallback},
        fallback="stt.backup",
        classifier=StubClassifier(address=0.99),
    )
    result = await proxy.async_process_audio_stream(None, audio(b"12345"))
    assert result.result == SpeechResultState.ERROR
    assert fallback.seen == []


@pytest.mark.asyncio
async def test_audio_source_error_during_fallback_buffering_is_an_error(monkeypatch):
    fallback = FakeEngine("Nova recovered transcript")
    proxy, _ = make_proxy(
        monkeypatch,
        {"stt.whisper": FakeEngine(fail=True, consume=False), "stt.backup": fallback},
        fallback="stt.backup",
    )

    async def broken_stream():
        yield b"abc"
        raise RuntimeError("stream broke")

    result = await proxy.async_process_audio_stream(None, broken_stream())
    assert result.result == SpeechResultState.ERROR
    assert result.text == ""
    assert fallback.seen == []


@pytest.mark.asyncio
async def test_stalled_audio_source_during_fallback_buffering_is_bounded(monkeypatch):
    monkeypatch.setattr(slp, "STT_SPEECH_TIMEOUT", 0.01)
    fallback = FakeEngine("Nova recovered transcript")
    proxy, _ = make_proxy(
        monkeypatch,
        {"stt.whisper": FakeEngine(fail=True, consume=False), "stt.backup": fallback},
        fallback="stt.backup",
    )

    async def stalled_stream():
        yield b"abc"
        await asyncio.Event().wait()

    result = await asyncio.wait_for(proxy.async_process_audio_stream(None, stalled_stream()), 0.2)
    assert result.result == SpeechResultState.ERROR
    assert fallback.seen == []


@pytest.mark.asyncio
async def test_fallback_buffering_stops_when_the_buffer_becomes_truncated(monkeypatch):
    real_buffer = slp._Buffer
    monkeypatch.setattr(slp, "_Buffer", lambda: real_buffer(limit=4))
    fallback = FakeEngine("Nova recovered transcript")
    proxy, _ = make_proxy(
        monkeypatch,
        {"stt.whisper": FakeEngine(fail=True, consume=False), "stt.backup": fallback},
        fallback="stt.backup",
    )
    chunks = []

    async def stream():
        for chunk in (b"12345", b"extra"):
            chunks.append(chunk)
            yield chunk

    result = await proxy.async_process_audio_stream(None, stream())
    assert result.result == SpeechResultState.ERROR
    assert chunks == [b"12345"]
    assert fallback.seen == []


@pytest.mark.asyncio
async def test_two_failures_surface_as_an_error(monkeypatch):
    proxy, records = make_proxy(
        monkeypatch,
        {"stt.whisper": FakeEngine(fail=True), "stt.backup": FakeEngine(fail=True)},
        fallback="stt.backup",
    )
    result = await proxy.async_process_audio_stream(None, audio(b"abc"))
    assert result.result == SpeechResultState.ERROR


@pytest.mark.asyncio
async def test_a_gate_bug_never_blocks_transcribed_speech(monkeypatch):
    proxy, records = make_proxy(monkeypatch, {"stt.whisper": FakeEngine("Nova hello")})

    async def boom(*a, **k):
        raise ValueError("gate bug")

    proxy._gate.judge = boom
    result = await proxy.async_process_audio_stream(None, audio(b"abc"))
    assert result.result == SpeechResultState.SUCCESS and result.text == "Nova hello"


@pytest.mark.asyncio
async def test_button_requests_pass_through_ungated(monkeypatch):
    proxy, records = make_proxy(monkeypatch, {"stt.whisper": FakeEngine("anything at all")}, classifier=StubClassifier(address=0.0))
    proxy._is_speech_run = lambda dev, sat: False
    result = await proxy.async_process_audio_stream(None, audio(b"abc"))
    assert result.text == "anything at all"


@pytest.mark.asyncio
async def test_a_recent_invitation_does_not_gate_a_button_run(monkeypatch):
    proxy, records = make_proxy(
        monkeypatch,
        {"stt.whisper": FakeEngine("anything at all")},
        classifier=StubClassifier(address=0.0),
    )
    proxy._is_speech_run = lambda dev, sat: False
    proxy.hass.data = {
        DOMAIN: {
            "agents_by_entry": {
                "e1": SimpleNamespace(
                    stt_context=lambda dev: {
                        "reply_text": "Want me to turn it off?",
                        "reply_age": 10.0,
                        "invited_age": 5.0,
                        "run_after_reply": True,
                        "run_started": True,
                    }
                )
            }
        }
    }
    result = await proxy.async_process_audio_stream(None, audio(b"abc"))
    assert result.text == "anything at all"
    assert records and records[0][1]["reason"] == "not a speech run"


@pytest.mark.asyncio
async def test_an_invited_open_microphone_run_is_gated(monkeypatch):
    proxy, records = make_proxy(
        monkeypatch,
        {"stt.whisper": FakeEngine("the bedroom lights")},
        classifier=StubClassifier(address=0.0, followup=0.0),
    )
    proxy._is_speech_run = lambda dev, sat: True  # an open-microphone run, not a button
    proxy.hass.data = {
        DOMAIN: {
            "agents_by_entry": {
                "e1": SimpleNamespace(
                    stt_context=lambda dev: {
                        "reply_text": "Want me to turn it off?",
                        "reply_age": 10.0,
                        "invited_age": 5.0,
                        "run_after_reply": True,
                        "run_started": True,
                    }
                )
            }
        }
    }
    result = await proxy.async_process_audio_stream(None, audio(b"abc"))
    assert result.text == ""
    assert records and records[0][0][0].answer is False


def test_reply_timing_alone_does_not_invent_an_invitation(monkeypatch):
    proxy, _ = make_proxy(monkeypatch, {"stt.whisper": FakeEngine("anything")})
    proxy._run_after_reply[SAT] = True
    proxy._reply_ended[SAT] = dt_util.utcnow() - dt.timedelta(seconds=5)
    inputs = proxy._gather("anything", "dev", SAT)
    assert inputs.reply_age == 5.0
    assert inputs.invited is False


@pytest.mark.asyncio
async def test_capabilities_mirror_the_delegate(monkeypatch):
    proxy, _ = make_proxy(monkeypatch, {"stt.whisper": FakeEngine()})
    assert proxy.supported_languages == ["en-US", "de-DE"]
    assert proxy.supported_formats == []


@pytest.mark.asyncio
async def test_the_agent_bridge_supplies_reply_text(monkeypatch):
    # Coexistence: the agent tracked a reply for this device; the gate must use its
    # text (echo detection) instead of guessing from timing alone.
    proxy, _ = make_proxy(monkeypatch, {"stt.whisper": FakeEngine("The lights are off.")})
    proxy.hass.data = {
        DOMAIN: {
            "agents_by_entry": {
                "e1": SimpleNamespace(
                    stt_context=lambda dev: {
                        "reply_text": "The lights are off.",
                        "reply_age": 2.0,
                        "invited_age": None,
                        "run_after_reply": False,
                        "run_started": True,
                    }
                )
            }
        }
    }
    result = await proxy.async_process_audio_stream(None, audio(b"abc"))
    assert result.text == ""  # the reply heard back, rejected and withheld in enforce


@pytest.mark.asyncio
async def test_classifier_failures_raise_one_repair_issue_then_clear(monkeypatch):
    from custom_components.smart_listening.const import CLASSIFIER_ISSUE_AFTER

    # No name to lean on and a classifier that always fails: every request is judged
    # on the text rules alone, with the errors counted.
    proxy, _ = make_proxy(
        monkeypatch,
        {"stt.whisper": FakeEngine("Nova what time is it")},
        classifier=StubClassifier(error=True),
    )
    for _ in range(CLASSIFIER_ISSUE_AFTER - 1):
        await proxy.async_process_audio_stream(None, audio(b"abc"))
        assert proxy._issues_created == []
    await proxy.async_process_audio_stream(None, audio(b"abc"))
    assert proxy._issues_created == ["classifier_unavailable_e1"]
    assert proxy._issues_deleted == []

    # A clean verdict clears it, and leaves it cleared after that.
    proxy._gate._classifier = None
    proxy._gate._names = ("Nova",)
    result = await proxy.async_process_audio_stream(None, audio(b"abc"))
    assert result.text == "what time is it" and proxy._issues_deleted == ["classifier_unavailable_e1"]


# Setup and options validation -----------------------------------------------------------


def test_fallback_must_be_a_different_engine():
    errors: dict = {}
    _validate_stt({}, errors)
    assert errors == {}  # no engine chosen: simply no gate, nothing to complain about
    errors = {}
    _validate_stt({CONF_STT_DELEGATE: "stt.a", CONF_STT_FALLBACK: "stt.a"}, errors)
    assert list(errors) == [CONF_STT_FALLBACK]
    errors = {}
    _validate_stt({CONF_STT_DELEGATE: "stt.a", CONF_STT_FALLBACK: "stt.b"}, errors)
    assert errors == {}


@pytest.mark.asyncio
async def test_setup_skips_unless_the_entry_asks_for_a_gate(monkeypatch):
    added = []

    def collect(ents):  # HA's async_add_entities callback is sync
        added.extend(ents)

    # The success path now clears any stale gate-setup issue; a real HA always has
    # an issue registry, so record the cleanup instead of needing one behind the fake.
    deleted = []
    monkeypatch.setattr(
        slp,
        "ir",
        SimpleNamespace(
            IssueSeverity=SimpleNamespace(WARNING="warning"),
            async_create_issue=lambda *a, **k: None,
            async_delete_issue=lambda hass, domain, iid: deleted.append(iid),
        ),
    )

    entry = SimpleNamespace(entry_id="e1", title="Nova", data={}, options={})
    await slp.async_setup_entry(None, entry, collect)
    assert added == []  # no engine chosen: no gate, nothing added

    entry.options = {CONF_STT_DELEGATE: "stt.whisper"}
    await slp.async_setup_entry(None, entry, collect)
    assert len(added) == 1 and added[0]._delegate_id == "stt.whisper"
    assert deleted == ["gate_setup_failed_e1"]  # success clears a stale setup issue

    entry.options = {}
    await slp.async_setup_entry(None, entry, collect)
    assert len(added) == 1  # no engine: refused, nothing added

@pytest.mark.asyncio
async def test_saved_removed_classifier_uses_name_only_rules(monkeypatch):
    # Removed saved backends have always degraded to the text rules; make that
    # contract explicit instead of accidentally turning it into a different gate mode.
    monkeypatch.setattr(slp, "ir", SimpleNamespace(async_delete_issue=lambda *a, **k: None))
    entry = SimpleNamespace(
        entry_id="e1",
        title="Nova",
        data={CONF_CLASSIFIER: "openai", CONF_NAMES: "Nova"},
        options={CONF_STT_DELEGATE: "stt.whisper"},
    )
    added = []
    await slp.async_setup_entry(None, entry, added.extend)
    assert len(added) == 1
    proxy = added[0]
    proxy.hass = None
    proxy._setup_classifier()
    assert proxy._gate._classifier is None

    named = await proxy._gate.judge(GateInputs(text="Nova what time is it"))
    nameless = await proxy._gate.judge(GateInputs(text="the cat is sitting on the mat"))
    assert named.answer and named.reason == "name at start"
    assert not nameless.answer


def test_candidates_include_satellites_discovered_in_states(monkeypatch):
    # A satellite never seen in a state event can still be attributed when HA knows it.
    proxy, _ = make_proxy(monkeypatch, {"stt.whisper": FakeEngine("what time is it")})
    proxy._run_started.clear()
    proxy._reply_ended.clear()
    living = "assist_satellite.living"
    proxy.hass.states.async_entity_ids = lambda d: [living, "light.kitchen", "not_an_entity"]
    proxy._satellite_devices = {living: "dev2"}
    proxy._run_started[living] = dt_util.utcnow()
    dev, sat = proxy._attribute()
    assert (dev, sat) == ("dev2", living)


def _state(value, when):
    return SimpleNamespace(state=value, last_changed=when)


def fake_run_entities(monkeypatch, run_for):
    """Patch the entity lookup: device id -> its Smart Listening run sensor (or None)."""
    monkeypatch.setattr(
        slp, "_device_entity",
        lambda hass, dev, suffix: run_for.get(dev) if suffix == slp.DEVICE_RUN else None,
    )


def test_a_streaming_satellite_owns_the_stream_over_a_fresher_other_device(monkeypatch):
    # Regression: an always-listening satellite captured the user's request to the
    # Echo Dot. Attribution stamped it with the Dot (whose entity transitioned more
    # recently), the Dot has no run sensor, so the capture read as a button request
    # and passed through ungated -- the Dot's requests were answered out loud twice.
    proxy, _ = make_proxy(monkeypatch, {"stt.whisper": FakeEngine("anything")})
    dot = "assist_satellite.echo_dot"
    now = dt_util.utcnow()
    proxy._run_started.clear()
    proxy._reply_ended.clear()
    proxy._satellite_devices = {SAT: "dev-sat1", dot: "dev-dot"}
    proxy._run_started[dot] = now  # the Dot looks most recently active
    proxy.hass.states.async_entity_ids = lambda d: [SAT, dot]
    fake_run_entities(monkeypatch, {"dev-sat1": "binary_sensor.sat1_run"})
    proxy.hass.states.get = (
        lambda e: _state("on", now - dt.timedelta(seconds=5)) if e == "binary_sensor.sat1_run" else None
    )
    dev, sat = proxy._attribute()
    assert (dev, sat) == ("dev-sat1", SAT)  # positive run-sensor evidence wins


def test_without_a_running_sensor_attribution_still_follows_recency(monkeypatch):
    proxy, _ = make_proxy(monkeypatch, {"stt.whisper": FakeEngine("anything")})
    dot = "assist_satellite.echo_dot"
    now = dt_util.utcnow()
    proxy._run_started.clear()
    proxy._reply_ended.clear()
    proxy._satellite_devices = {SAT: "dev-sat1", dot: "dev-dot"}
    proxy._run_started[SAT] = now - dt.timedelta(seconds=20)
    proxy._run_started[dot] = now
    proxy.hass.states.async_entity_ids = lambda d: [SAT, dot]
    fake_run_entities(monkeypatch, {})  # no run sensors anywhere
    proxy.hass.states.get = lambda e: None
    dev, sat = proxy._attribute()
    assert (dev, sat) == ("dev-dot", dot)  # unchanged fallback behaviour


def test_a_stale_run_sensor_does_not_capture_attribution(monkeypatch):
    proxy, _ = make_proxy(monkeypatch, {"stt.whisper": FakeEngine("anything")})
    dot = "assist_satellite.echo_dot"
    now = dt_util.utcnow()
    proxy._run_started.clear()
    proxy._reply_ended.clear()
    proxy._satellite_devices = {SAT: "dev-sat1", dot: "dev-dot"}
    proxy._run_started[dot] = now
    proxy._run_started[SAT] = now - dt.timedelta(seconds=200)
    proxy.hass.states.async_entity_ids = lambda d: [SAT, dot]
    fake_run_entities(monkeypatch, {"dev-sat1": "binary_sensor.sat1_run"})
    proxy.hass.states.get = (
        lambda e: _state("on", now - dt.timedelta(seconds=130)) if e == "binary_sensor.sat1_run" else None
    )
    dev, sat = proxy._attribute()
    assert (dev, sat) == ("dev-dot", dot)  # ON but ancient: past the staleness bound


def test_a_newer_run_start_beats_another_satellites_late_reply_end(monkeypatch):
    proxy, _ = make_proxy(monkeypatch, {"stt.whisper": FakeEngine("anything")})
    dot = "assist_satellite.echo_dot"
    now = dt_util.utcnow()
    proxy._run_started.clear()
    proxy._reply_ended.clear()
    proxy._satellite_devices = {SAT: "dev-sat1", dot: "dev-dot"}
    proxy._run_started[SAT] = now - dt.timedelta(seconds=10)
    proxy._run_started[dot] = now - dt.timedelta(seconds=100)
    proxy._reply_ended[dot] = now - dt.timedelta(seconds=5)
    proxy.hass.states.async_entity_ids = lambda d: [SAT, dot]
    fake_run_entities(monkeypatch, {})
    proxy.hass.states.get = lambda e: None
    dev, sat = proxy._attribute()
    assert (dev, sat) == ("dev-sat1", SAT)


def test_the_newest_run_sensor_wins_when_two_satellites_stream(monkeypatch):
    proxy, _ = make_proxy(monkeypatch, {"stt.whisper": FakeEngine("anything")})
    upstairs = "assist_satellite.upstairs"
    now = dt_util.utcnow()
    proxy._run_started.clear()
    proxy._reply_ended.clear()
    proxy._satellite_devices = {SAT: "dev-sat1", upstairs: "dev-sat2"}
    proxy.hass.states.async_entity_ids = lambda d: [SAT, upstairs]
    fake_run_entities(
        monkeypatch, {"dev-sat1": "binary_sensor.sat1_run", "dev-sat2": "binary_sensor.sat2_run"}
    )
    proxy.hass.states.get = lambda e: {
        "binary_sensor.sat1_run": _state("on", now - dt.timedelta(seconds=10)),
        "binary_sensor.sat2_run": _state("on", now - dt.timedelta(seconds=2)),
    }.get(e)
    dev, sat = proxy._attribute()
    assert (dev, sat) == ("dev-sat2", upstairs)


@pytest.mark.asyncio
async def test_an_always_listening_capture_is_gated_not_passed_through(monkeypatch):
    # End to end: Sat1 hears the room while the Dot is being addressed. Its own run
    # is attributed to Sat1 (run sensor ON), the gate judges the nameless command,
    # and it is withheld -- previously the capture rode the Dot's missing run sensor
    # through ungated and was answered out loud.
    proxy, records = make_proxy(
        monkeypatch,
        {"stt.whisper": FakeEngine("seven lights are flickering upstairs")},
        classifier=StubClassifier(address=0.0),
    )
    dot = "assist_satellite.echo_dot"
    now = dt_util.utcnow()
    proxy.__dict__.pop("_is_speech_run")  # use the real rule, not the fixture stub
    proxy._run_started.clear()
    proxy._reply_ended.clear()
    proxy._satellite_devices = {SAT: "dev-sat1", dot: "dev-dot"}
    proxy._run_started[dot] = now
    proxy.hass.states.async_entity_ids = lambda d: [SAT, dot]
    fake_run_entities(monkeypatch, {"dev-sat1": "binary_sensor.sat1_run"})
    proxy.hass.states.get = (
        lambda e: _state("on", now - dt.timedelta(seconds=5)) if e == "binary_sensor.sat1_run" else None
    )
    result = await proxy.async_process_audio_stream(None, audio(b"abc"))
    assert result.result == SpeechResultState.SUCCESS and result.text == ""
    assert records and records[0][0][0].answer is False


@pytest.mark.asyncio
async def test_a_run_sensor_within_the_streaming_bound_is_still_gated(monkeypatch):
    proxy, records = make_proxy(
        monkeypatch,
        {"stt.whisper": FakeEngine("anything")},
        classifier=StubClassifier(address=0.0),
    )
    now = dt_util.utcnow()
    proxy.__dict__.pop("_is_speech_run")  # use the real rule, not the fixture stub
    proxy._run_started.clear()
    proxy._reply_ended.clear()
    proxy._satellite_devices = {SAT: "dev-sat1"}
    proxy._run_started[SAT] = now - dt.timedelta(seconds=60)
    proxy.hass.states.async_entity_ids = lambda d: [SAT]
    fake_run_entities(monkeypatch, {"dev-sat1": "binary_sensor.sat1_run"})
    proxy.hass.states.get = (
        lambda e: _state("on", now - dt.timedelta(seconds=60))
        if e == "binary_sensor.sat1_run"
        else None
    )
    result = await proxy.async_process_audio_stream(None, audio(b"abc"))
    assert result.result == SpeechResultState.SUCCESS and result.text == ""
    assert records and records[0][0][0].answer is False


def test_every_platform_module_is_importable_under_its_own_name():
    # Regression guard: HA forwards each PLATFORMS entry to
    # custom_components.smart_listening.<platform name>. A module living under
    # a different filename (the old stt_proxy.py) imports fine in unit tests
    # but raises ModuleNotFoundError at entry setup in a real HA.
    import importlib

    from custom_components.smart_listening import PLATFORMS

    for platform in PLATFORMS:
        importlib.import_module(f"custom_components.smart_listening.{platform.value}")


@pytest.mark.asyncio
async def test_setup_entry_skips_quietly_without_an_engine():
    # No delegate chosen: zero entities, no issue -- but now a log line explains it.
    entry = SimpleNamespace(entry_id="e1", title="Nova", data={}, options={})
    collected: list = []
    await slp.async_setup_entry(SimpleNamespace(), entry, lambda ents: collected.extend(ents))
    assert collected == []


@pytest.mark.asyncio
async def test_setup_entry_survives_a_broken_gate_and_raises_an_issue(monkeypatch):
    # Stored options that break construction (here: a threshold that is not a
    # number) used to propagate out of platform setup. Now the entry survives,
    # the gate is skipped, and the failure surfaces as a repair issue.
    entry = SimpleNamespace(
        entry_id="e1",
        title="Nova",
        data={},
        options={CONF_STT_DELEGATE: "stt.whisper", CONF_ADDRESS_THRESHOLD: "not-a-number"},
    )
    issues: list = []
    monkeypatch.setattr(
        slp,
        "ir",
        SimpleNamespace(
            IssueSeverity=SimpleNamespace(WARNING="warning"),
            async_create_issue=lambda hass, domain, iid, **kw: issues.append((iid, kw)),
            async_delete_issue=lambda hass, domain, iid: None,
        ),
    )
    collected: list = []
    await slp.async_setup_entry(SimpleNamespace(), entry, lambda ents: collected.extend(ents))
    assert collected == []
    assert len(issues) == 1
    iid, kw = issues[0]
    assert iid == "gate_setup_failed_e1"
    assert kw["translation_key"] == "stt_gate_setup_failed"
    assert "not-a-number" in kw["translation_placeholders"]["error"]


@pytest.mark.asyncio
async def test_setup_entry_clears_a_stale_setup_issue_on_success(monkeypatch):
    entry = SimpleNamespace(entry_id="e1", title="Nova", data={}, options={CONF_STT_DELEGATE: "stt.whisper"})
    deleted: list = []
    monkeypatch.setattr(
        slp,
        "ir",
        SimpleNamespace(
            IssueSeverity=SimpleNamespace(WARNING="warning"),
            async_create_issue=lambda *a, **k: None,
            async_delete_issue=lambda hass, domain, iid: deleted.append(iid),
        ),
    )
    collected: list = []
    await slp.async_setup_entry(SimpleNamespace(), entry, lambda ents: collected.extend(ents))
    assert len(collected) == 1
    assert deleted == ["gate_setup_failed_e1"]


def test_a_classifier_that_cannot_start_degrades_to_the_text_rules(monkeypatch):
    proxy, _ = make_proxy(monkeypatch, {"stt.whisper": FakeEngine()})

    def boom(*args, **kwargs):
        raise RuntimeError("no such backend")

    monkeypatch.setattr(slp, "make_classifier", boom)
    proxy._setup_classifier()
    assert proxy._classifier is None


def test_the_configured_classifier_reaches_the_gate(monkeypatch):
    # Regression: the gate is built in __init__, long before the classifier exists
    # (hass arrives with platform setup). _setup_classifier must re-hand the gate
    # around the classifier it just built -- otherwise every decision silently
    # falls through to the bare name rules and follow-ups can never be classified.
    sentinel = object()
    proxy, _ = make_proxy(monkeypatch, {"stt.whisper": FakeEngine()})
    monkeypatch.setattr(slp, "make_classifier", lambda *a, **k: sentinel)
    proxy._classifier_kind = "ai_task"
    proxy._classifier_opts = ("", "", "", "", "", "ai_task.decider")
    assert proxy._gate._classifier is None  # not wired until setup runs
    proxy._setup_classifier()
    assert proxy._classifier is sentinel
    assert proxy._gate._classifier is sentinel


def test_a_degraded_classifier_leaves_the_gate_on_the_text_rules(monkeypatch):
    proxy, _ = make_proxy(monkeypatch, {"stt.whisper": FakeEngine()})

    def boom(*args, **kwargs):
        raise RuntimeError("no such backend")

    monkeypatch.setattr(slp, "make_classifier", boom)
    proxy._classifier_kind = "ai_task"
    proxy._classifier_opts = ("", "", "", "", "", "ai_task.decider")
    proxy._setup_classifier()
    assert proxy._classifier is None
    assert proxy._gate._classifier is None  # explicit degradation, not an ordering accident


def test_every_event_bus_listener_and_filter_is_a_callback():
    # HA rejects event filters passed to the state-change bus unless they are
    # marked @callback. An undecorated closure raised HomeAssistantError mid
    # entity-add and left the gate as an "unavailable" ghost instead of a live
    # engine. Walk every module: any bare function name handed to
    # bus.async_listen* (handler or filter) must carry the decorator.
    import ast
    import pathlib

    pkg = pathlib.Path(slp.__file__).parent
    problems: list[str] = []
    for path in sorted(pkg.glob("*.py")):
        tree = ast.parse(path.read_text())
        decorated = {
            node.name
            for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
            and any(
                (isinstance(d, ast.Name) and d.id == "callback")
                or (isinstance(d, ast.Call) and isinstance(d.func, ast.Name) and d.func.id == "callback")
                for d in node.decorator_list
            )
        }
        local_funcs = {
            node.name
            for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
        }
        for call in ast.walk(tree):
            if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)):
                continue
            if call.func.attr not in ("async_listen", "async_listen_once"):
                continue
            # args[0] is the event type; the rest are handlers/filters.
            for arg in call.args[1:]:
                if isinstance(arg, ast.Name) and arg.id in local_funcs and arg.id not in decorated:
                    problems.append(f"{path.name}:{call.lineno} passes undecorated {arg.id} to the bus")
            for kw in call.keywords:
                if kw.arg in ("event_filter", "listener") and isinstance(kw.value, ast.Name):
                    if kw.value.id in local_funcs and kw.value.id not in decorated:
                        problems.append(f"{path.name}:{call.lineno} passes undecorated {kw.value.id} to the bus")
    assert not problems, "undecorated bus listener(s): " + "; ".join(problems)


# The decision-log writer ----------------------------------------------------------------------------


def strict_hass(tmp_path):
    """A hass double enforcing what the real task APIs enforce: async_create_task
    (and the asyncio.Task behind it) accepts coroutines only. 0.10.3 handed the
    executor job's Future to it and crashed every logged request inside
    speech-to-text; this double makes that regression fail loudly."""
    pending: list = []

    def _create(target, name=None):
        if not inspect.iscoroutine(target):
            raise TypeError(f"a coroutine was expected, got {type(target).__name__}")
        t = asyncio.ensure_future(target)
        pending.append(t)
        return t

    def _executor(fn, *args):
        return asyncio.get_running_loop().run_in_executor(None, fn, *args)

    hass = SimpleNamespace(
        states=SimpleNamespace(get=lambda e: None),
        data={},
        config=SimpleNamespace(path=lambda p: str(tmp_path / Path(p).name)),
        async_create_task=_create,
        async_create_background_task=_create,
        async_add_executor_job=_executor,
    )
    return hass, pending


def log_proxy(monkeypatch, tmp_path):
    entry = SimpleNamespace(entry_id="e1", title="Nova", data={}, options={})
    proxy = slp.SmartListeningSTTProxy(entry, {**DEFAULTS, CONF_NAMES: "Nova", CONF_DECISION_LOG: True})
    hass, pending = strict_hass(tmp_path)
    proxy.hass = hass
    proxy._entity_id = "stt.nova_gate"
    return proxy, hass, pending


@pytest.mark.asyncio
async def test_decision_log_write_goes_through_the_real_task_api(monkeypatch, tmp_path):
    # Every decision must schedule a coroutine -- never the executor job's
    # Future -- and the line must actually reach the file.
    proxy, hass, pending = log_proxy(monkeypatch, tmp_path)
    proxy._record(verdict=None, text="turn on the lights", engine_used="stt.whisper", ms=12, reason="unit test")
    assert pending, "no background write was scheduled"
    await asyncio.gather(*pending)
    lines = Path(hass.config.path(slp.LOG_FILE)).read_text(encoding="utf-8").strip().splitlines()
    rec = json.loads(lines[-1])
    assert rec["layer"] == "stt" and rec["verdict"] == "passthrough"
    assert rec["text"] == "turn on the lights" and rec["ms"] == 12


@pytest.mark.asyncio
async def test_decision_log_failure_never_breaks_speech(monkeypatch, tmp_path):
    # A logging failure of any kind (disk full, permissions) is logged, never
    # raised: bookkeeping must not be able to take the transcription down.
    proxy, hass, pending = log_proxy(monkeypatch, tmp_path)

    def _boom(fn, *args):
        raise OSError("disk full")

    hass.async_add_executor_job = _boom
    proxy._record(verdict=None, text="hello", engine_used="stt.whisper", ms=3)
    await asyncio.gather(*pending)  # _write swallows the failure
    assert not Path(hass.config.path(slp.LOG_FILE)).exists()
