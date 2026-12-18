"""The STT proxy (0.10.0): the agent's decision rules applied to a transcript before
the pipeline runs, in shadow (log only) and enforce (withhold) modes.

Run: pytest tests (needs the homeassistant package installed).
"""

from __future__ import annotations

import datetime as dt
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

from custom_components.smart_listening import stt_proxy as slp  # noqa: E402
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
    CONF_STT_GATE,
    CONF_STT_MODE,
    CONF_WAKE_WORD_THRESHOLD,
    DEFAULTS,
    DOMAIN,
    STT_MODE_ENFORCE,
    STT_MODE_SHADOW,
)
from custom_components.smart_listening.stt_proxy import Gate, GateInputs  # noqa: E402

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
async def test_name_only_is_rejected():
    v = await judge("Nova", StubClassifier())
    assert not v.answer and v.reason == "name only"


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


# The proxy entity ------------------------------------------------------------------------


class FakeEngine(SpeechToTextEntity):
    def __init__(self, text="transcribed speech", fail=False):
        self.text, self.fail = text, fail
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
        async for chunk in stream:
            self.seen.append(chunk)
        if self.fail:
            raise RuntimeError("engine down")
        return SpeechResult(text=self.text, result=SpeechResultState.SUCCESS)


async def audio(*chunks):
    for c in chunks:
        yield c


def make_proxy(monkeypatch, engines, mode=STT_MODE_ENFORCE, fallback="", classifier=None):
    entry = SimpleNamespace(entry_id="e1", title="Nova", data={}, options={})
    opts = {
        **DEFAULTS,
        CONF_NAMES: "Nova, Alexa",
        CONF_STT_GATE: True,
        CONF_STT_DELEGATE: "stt.whisper",
        CONF_STT_FALLBACK: fallback,
        CONF_STT_MODE: mode,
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
async def test_shadow_rejects_on_paper_but_passes_everything(monkeypatch):
    proxy, records = make_proxy(
        monkeypatch,
        {"stt.whisper": FakeEngine("what time is it")},
        mode=STT_MODE_SHADOW,
        classifier=StubClassifier(address=0.1),
    )
    result = await proxy.async_process_audio_stream(None, audio(b"abc"))
    assert result.text == "what time is it"  # passed on despite the "reject"
    assert records[0][0][0].answer is False  # but logged as what it would have done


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


def test_options_need_an_engine():
    errors: dict = {}
    _validate_stt({CONF_STT_GATE: True}, errors)
    assert list(errors) == [CONF_STT_DELEGATE]
    errors = {}
    _validate_stt({CONF_STT_GATE: True, CONF_STT_DELEGATE: "stt.a", CONF_STT_FALLBACK: "stt.a"}, errors)
    assert list(errors) == [CONF_STT_FALLBACK]
    errors = {}
    _validate_stt({CONF_STT_GATE: False}, errors)
    assert errors == {}


@pytest.mark.asyncio
async def test_setup_skips_unless_the_entry_asks_for_a_gate():
    added = []

    def collect(ents):  # HA's async_add_entities callback is sync
        added.extend(ents)

    entry = SimpleNamespace(entry_id="e1", title="Nova", data={}, options={})
    await slp.async_setup_entry(None, entry, collect)
    assert added == []  # gate off: nothing added

    entry.options = {CONF_STT_GATE: True, CONF_STT_DELEGATE: "stt.whisper"}
    await slp.async_setup_entry(None, entry, collect)
    assert len(added) == 1 and added[0]._delegate_id == "stt.whisper"

    entry.options = {CONF_STT_GATE: True, CONF_STT_DELEGATE: ""}
    await slp.async_setup_entry(None, entry, collect)
    assert len(added) == 1  # no engine: refused, nothing added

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
