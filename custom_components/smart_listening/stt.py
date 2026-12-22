"""STT proxy platform: the transcript gate in front of the Assist pipeline.

This is where Smart Listening decides. An STT entity the pipeline transcribes
with first; the gate decides whether the transcript was addressed to the
assistant at all. Rejected speech is withheld -- an empty
transcript makes the pipeline raise ``stt-no-text-recognized``, so nothing is
answered, spoken or saved to the chat history. The conversation agent
(conversation.py) judges nothing: whatever reaches it is forwarded.

There is deliberately no dry-run mode: a gate that logs rejections while
forwarding them lets TV ghost wakes reach the agent with real side effects,
and the decision log serves tuning just as well.

Accepted speech is forwarded as the command it contains: a repeated address is
removed ("hey jarvis, play X" -> "play X") and, when part of the assistant's
own reply was heard over, only what the person said over it is passed on.

The rules live in gates.py. Three deliberate choices, all in favour of letting
speech through:

1. A stop phrase ("stop", "shut up") is always accepted -- at this layer the
   microphone is not ours to close; rejecting it would silence the reply, and
   forwarding it ends the conversation just the same.
2. With no conversation agent to peek at (a pipeline talking to another
   assistant), echo rules fall back to the proxy's own satellite listeners:
   they know when a reply ended but not what it said, so whole-echo detection
   degrades to timing and partial-echo stripping is skipped.
3. Classifier failures are logged, counted, and nagged about once under
   Settings > Repairs; speech keeps flowing on the text rules meanwhile.

One deliberate choice runs the other way, because letting it through cuts
people off: a name put back from a wake word hint alone must carry real
content. Music bleed transcribes as a lone garbled word ("Service."), the
wake word model "hears" the name in it, and the classifier scores the garble
as a command with full confidence -- every such false accept opens a new run
over whatever was playing. Below HINT_REQUEST_MIN_WORDS content words, a
hinted name is not evidence; follow-ups and ask-backs are still judged on
their own evidence.

Transcription failures fall back to a second engine when one is configured (the
audio is buffered per request for replay, up to STT_BUFFER_MAX_BYTES); when both
engines fail, the pipeline sees the same failure the delegate would have produced
without the gate. A bug in the gate itself, however, never blocks speech that
was transcribed fine: the transcript is passed on and the failure is logged.
"""

from __future__ import annotations

import asyncio
import difflib
import json
import logging
import time
from dataclasses import dataclass, replace
from typing import Any, AsyncIterable

from homeassistant.components.stt import (
    AudioBitRates,
    AudioChannels,
    AudioCodecs,
    AudioFormats,
    AudioSampleRates,
    SpeechMetadata,
    SpeechResult,
    SpeechResultState,
    SpeechToTextEntity,
    async_get_speech_to_text_engine,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_STATE_CHANGED, STATE_ON
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util

from .classifier import make_classifier
from .const import (
    ASK_BACK_MIN_WORDS,
    CLASSIFIER_DISPLAY_NAMES,
    CLASSIFIER_ISSUE_AFTER,
    CONF_ADDRESS_THRESHOLD,
    CONF_CLEF_FIELD,
    CONF_CLASSIFIER,
    CONF_CLASSIFIER_API_KEY,
    CONF_CLASSIFIER_ENTITY,
    CONF_CLASSIFIER_MODEL,
    CONF_CLASSIFIER_URL,
    CONF_DECISION_LOG,
    CONF_FOLLOWUP_SECONDS,
    CONF_FOLLOWUP_THRESHOLD,
    CONF_NAMES,
    CONF_STT_DELEGATE,
    CONF_STT_FALLBACK,
    CONF_WAKE_WORD_THRESHOLD,
    DEFAULTS,
    DEVICE_RUN,
    DEVICE_SWITCH,
    DEVICE_WAKE_WORD,
    DOMAIN,
    ECHO_ADDRESSED_WORDS,
    ECHO_SIMILARITY,
    ECHO_WINDOW,
    HINT_BEFORE_RUN,
    HINT_REQUEST_MIN_WORDS,
    LOG_FILE,
    NAME_ASK_THRESHOLD,
    NAME_ONLY_POSITION,
    NAME_START_WINDOW,
    NAME_THRESHOLD,
    OPEN_MIC_GAP,
    OPEN_MIC_WINDOW,
    RUN_MAX_AGE,
    SHORT_COMMANDS,
    STT_BUFFER_MAX_BYTES,
    STT_SPEECH_TIMEOUT,
)
from .gates import (
    _is_stop,
    _name_match,
    _only_fillers,
    _remove_echo,
    _strip_name,
    append_line,
    issue_id,
    parse_names,
    strip_addressed_name,
)

_LOGGER = logging.getLogger(__name__)


# The decision --------------------------------------------------------------------------


@dataclass
class GateInputs:
    """Everything the gate needs about one transcript, gathered before judging."""

    text: str
    wake_hint: str | None = None
    late_hint: float | None = None
    reply_text: str = ""
    reply_age: float | None = None  # seconds since the last reply ended; None = unknown
    invited: bool = False  # the assistant asked to keep listening (open microphone)


@dataclass
class Verdict:
    """What the gate decided, and the evidence behind it (logged verbatim)."""

    answer: bool = False
    reason: str = ""
    request: str = ""  # the text that would be forwarded (echo stripped)
    source: str = "rule"  # rule | classifier | stop-rule
    name: str | None = None
    name_score: float = 0.0
    name_pos: int = -1
    wake_hint: str | None = None
    late_hint: float | None = None
    since_reply: float | None = None
    echo_words: int = 0
    address: dict[str, Any] | None = None
    followup: dict[str, Any] | None = None
    classifier_errors: int = 0


class Gate:
    """The conversation agent's decision rules, applied to a transcript.

    A faithful port of ``SmartListeningAgent._assess`` minus the parts that need
    Home Assistant state (which the caller gathers into GateInputs): same name
    matching, same echo rules, same classifier questions and thresholds. The
    differences are listed in this module's docstring: stop phrases are always
    accepted, and classifier errors are counted rather than raised as repairs.
    """

    def __init__(
        self,
        names: tuple[str, ...],
        assistant: str,
        address_threshold: float,
        wake_word_threshold: float,
        followup_threshold: float,
        followup_seconds: float,
        classifier: Any = None,
    ) -> None:
        self._names = names
        self._assistant = assistant
        self._address_threshold = address_threshold
        self._wake_word_threshold = wake_word_threshold
        self._followup_threshold = followup_threshold
        self._followup_seconds = followup_seconds
        self._classifier = classifier

    async def judge(self, inp: GateInputs) -> Verdict:
        names = self._names
        text = inp.text.strip()
        # A stop phrase gets through unconditionally, whatever else the gate thinks
        # of it: cancelling playback must never be withheld.
        if _is_stop(text, names):
            return Verdict(True, "stop phrase", request=text, source="stop-rule")
        score, name, pos, rest = _name_match(text, names)
        hint = inp.wake_hint
        restored = False
        if hint and score < NAME_THRESHOLD:
            # The start of the speech (the name) was clipped; the wake word model
            # heard it (same recovery as the agent).
            text = f"{hint}, {text}"
            score, name, pos, rest = _name_match(text, names)
            restored = score >= NAME_THRESHOLD
        v = Verdict(
            request=text,
            name=name,
            name_score=score,
            name_pos=pos,
            wake_hint=hint,
            late_hint=inp.late_hint,
        )

        in_followup = False
        prev_text = inp.reply_text
        if prev_text or inp.reply_age is not None:
            v.since_reply = inp.reply_age
            # An open-microphone run after a reply that asked to keep listening is
            # always a possible follow-up, however long the reply took to play.
            in_followup = bool(prev_text) and (
                inp.invited
                or (inp.reply_age is not None and inp.reply_age <= self._followup_seconds)
            )
            # An echo is the reply heard back soon after it was spoken. Speech that
            # starts with the name, or that the wake word model heard the name in,
            # is a person talking to the assistant, not the reply.
            addressed = hint is not None or (score >= NAME_THRESHOLD and pos == 0)
            if (
                prev_text
                and inp.reply_age is not None
                and inp.reply_age <= ECHO_WINDOW
            ):
                rest_text, removed = _remove_echo(text, prev_text)
                # If copied reply words were found, judge the remaining request
                # below instead of rejecting an extended reply as a pure echo.
                # With no removable copy, retain the similarity fast path for
                # short replies that _remove_echo does not handle.
                if not addressed and not removed and difflib.SequenceMatcher(
                    None, text.lower(), prev_text.lower()
                ).ratio() >= ECHO_SIMILARITY:
                    return replace(v, answer=False, reason="echo of last reply")
                if removed and addressed:
                    # The name opens it: the person may be repeating the reply's
                    # words. Only a long copy with nothing but the name left is the
                    # reply heard back.
                    if removed >= ECHO_ADDRESSED_WORDS and _only_fillers(
                        _strip_name(rest_text, names)
                    ):
                        return replace(
                            v, answer=False, echo_words=removed, reason="echo of last reply"
                        )
                    removed = 0
                if removed:
                    v.echo_words = removed
                    v.request = rest_text
                    if _only_fillers(rest_text):
                        return replace(v, answer=False, reason="echo of last reply")
                    text = rest_text
                    score, name, pos, rest = _name_match(text, names)
                    v.name, v.name_score, v.name_pos = name, score, pos

        named = score >= NAME_THRESHOLD
        if named and not rest.strip(" .,!?"):
            return replace(v, answer=False, reason="name only")
        if named and rest.strip(" .,!?") in SHORT_COMMANDS:
            return replace(v, answer=True, reason="short command")
        # A name the transcript never carried, put back from the wake word model's
        # hint, is weak evidence: music bleed misheard as the name leaves a lone
        # garbled word ("Service."), which the classifier then scores as a command
        # with full confidence -- and every false accept cuts off whatever was
        # playing or being said. Such a request must carry real content beyond the
        # restored name; the follow-up and ask-back paths below still judge it on
        # their own evidence.
        thin_hint = restored and len(rest.split()) < HINT_REQUEST_MIN_WORDS

        if self._classifier is None:
            if named and 0 <= pos < NAME_ONLY_POSITION and not thin_hint:
                return replace(v, answer=True, reason="name at start")
            return replace(v, answer=False)

        if inp.invited or score >= NAME_ASK_THRESHOLD:
            v.address = await self._classifier.address(text, self._assistant)
        if in_followup:
            v.followup = await self._classifier.followup(prev_text, text, self._assistant)
        errors = sum("error" in (d or {}) for d in (v.address, v.followup))
        v.classifier_errors = errors

        yes = (v.address or {}).get("p", 0.0)
        fup = (v.followup or {}).get("p", 0.0)
        if named and "error" in (v.address or {}):
            return replace(
                v,
                answer=0 <= pos < NAME_ONLY_POSITION and not thin_hint,
                reason="thin request under wake hint" if thin_hint else "classifier failed, name position",
                source="rule on error",
            )
        if named and yes >= self._address_threshold and not thin_hint:
            return replace(v, answer=True, reason="name + classifier")
        if hint and named and yes >= self._wake_word_threshold and not thin_hint:
            # The wake word model heard the name too: direct address is very likely.
            return replace(v, answer=True, reason="wake word + classifier")
        if fup >= self._followup_threshold:
            return replace(v, answer=True, reason="follow-up")
        if inp.invited and len(text.split()) >= ASK_BACK_MIN_WORDS and yes >= self._address_threshold:
            # The assistant asked to keep listening and the request came back
            # restated but nameless: inside the window it opened, a confidently
            # addressed request is the answer to the ask-back.
            return replace(v, answer=True, reason="ask-back")
        return replace(v, answer=False, reason="thin request under wake hint" if thin_hint else "")


# Audio plumbing --------------------------------------------------------------------------


class _Buffer:
    """Per-request audio buffer, for replaying to the fallback engine."""

    def __init__(self, limit: int = STT_BUFFER_MAX_BYTES) -> None:
        self._limit = limit
        self.chunks: list[bytes] = []
        self._size = 0
        self.truncated = False

    def add(self, chunk: bytes) -> None:
        if not chunk:
            return
        if self._size >= self._limit:
            self.truncated = True  # stop growing; a failure from here cannot be replayed
            return
        remaining = self._limit - self._size
        if len(chunk) > remaining:
            self.chunks.append(chunk[:remaining])
            self._size += remaining
            self.truncated = True
            return
        self.chunks.append(chunk)
        self._size += len(chunk)


async def _tee(stream: AsyncIterable[bytes], buffer: _Buffer) -> AsyncIterable[bytes]:
    async for chunk in stream:
        buffer.add(chunk)
        yield chunk


async def _replay(buffer: _Buffer) -> AsyncIterable[bytes]:
    for chunk in buffer.chunks:
        yield chunk


def _device_entity(hass: HomeAssistant, device_id: str | None, suffix: str) -> str | None:
    """The esphome entity of a device whose unique id ends with suffix."""
    if not device_id:
        return None
    for ent in er.async_entries_for_device(er.async_get(hass), device_id):
        if ent.platform == "esphome" and ent.unique_id.endswith(suffix):
            return ent.entity_id
    return None


def _device_of(hass: HomeAssistant, satellite: str) -> str | None:
    ent = er.async_get(hass).async_get(satellite)
    return ent.device_id if ent else None


# The entity ------------------------------------------------------------------------------


class SmartListeningSTTProxy(SpeechToTextEntity):
    """An STT entity that transcribes with a delegate and gates the transcript."""

    _attr_name: str
    _attr_unique_id: str
    _attr_suggested_object_id: str
    _attr_device_info: dr.DeviceInfo

    def __init__(self, entry: ConfigEntry, opts: dict[str, Any]) -> None:
        # Options that were never set fall back to their defaults, exactly like the
        # agent's view of an entry does.
        opts = {**DEFAULTS, **(opts or {})}
        self._entry = entry
        self._entry_id = entry.entry_id
        self._delegate_id = opts[CONF_STT_DELEGATE]
        self._fallback_id = opts.get(CONF_STT_FALLBACK) or ""
        # Satellite -> device, resolved on demand for whichever satellite was just
        # heard from; tests may pre-seed it.
        self._satellite_devices: dict[str, str | None] = {}
        self._decision_log = bool(opts[CONF_DECISION_LOG])
        self._names = parse_names(opts.get(CONF_NAMES) or "")
        first, others = (self._names[0], self._names[1:]) if self._names else ("", ())
        self._assistant = f"{first} (also called {', '.join(others)})" if others else first
        # The classifier only exists once hass does (built in _setup_classifier,
        # called from async_added_to_hass). Keep the gate's arguments so it can be
        # rebuilt around the classifier there -- a gate built here and never
        # re-handed the classifier would silently judge every utterance with the
        # bare name rules.
        self._gate_args = (
            self._names,
            self._assistant,
            float(opts[CONF_ADDRESS_THRESHOLD]),
            float(opts[CONF_WAKE_WORD_THRESHOLD]),
            float(opts[CONF_FOLLOWUP_THRESHOLD]),
            float(opts[CONF_FOLLOWUP_SECONDS]),
        )
        self._gate = Gate(*self._gate_args)
        self._classifier_kind = opts[CONF_CLASSIFIER]
        self._classifier_opts = (
            opts[CONF_CLASSIFIER_URL],
            opts[CONF_CLASSIFIER_MODEL],
            opts[CONF_CLASSIFIER_API_KEY],
            opts.get(CONF_CLEF_FIELD, "question"),
            opts.get(CONF_CLASSIFIER_ENTITY, ""),
        )
        self._classifier = None
        # Consecutive classifier failures, and whether a repair issue is raised. An issue
        # can also be left from before a reload or restart, so the first clean verdict
        # clears it (the same pattern the agent's target-agent health uses).
        self._classifier_error_streak = 0
        self._classifier_issue = False
        self._classifier_cleared = False
        # assist_satellite entity_id -> when it last started listening (start of a run),
        # and when it last stopped "responding" (a reply ended). The agent tracks the
        # same things while it answers; these are the fallback for when it does not.
        self._run_started: dict[str, Any] = {}
        self._reply_ended: dict[str, Any] = {}
        self._run_after_reply: dict[str, bool] = {}
        # Seconds into the run of a wake word hint that came too late to count, per device.
        self._late_hint: dict[str, float] = {}
        self._classifier_error_streak = 0

        self._attr_unique_id = f"{entry.entry_id}_stt_gate"
        self._attr_name = f"Smart Listening gate - {entry.title}"
        self._attr_suggested_object_id = f"smart_listening_{entry.title.lower().replace(' ', '_')}_gate"
        self._attr_device_info = dr.DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=f"Smart Listening - {entry.title}",
            manufacturer="Smart Listening",
            model=CLASSIFIER_DISPLAY_NAMES.get(self._classifier_kind, self._classifier_kind),
            entry_type=dr.DeviceEntryType.SERVICE,
        )

    # Capabilities: mirrored from the delegate, so the pipeline sees one engine.

    @property
    def _engine(self) -> Any:
        return async_get_speech_to_text_engine(self.hass, self._delegate_id)

    def _mirror(self, name: str) -> list[Any]:
        engine = self._engine
        return list(getattr(engine, name, []) or []) if engine is not None else []

    @property
    def supported_languages(self) -> list[str]:
        return self._mirror("supported_languages")

    @property
    def supported_formats(self) -> list[AudioFormats]:
        return self._mirror("supported_formats")

    @property
    def supported_codecs(self) -> list[AudioCodecs]:
        return self._mirror("supported_codecs")

    @property
    def supported_bit_rates(self) -> list[AudioBitRates]:
        return self._mirror("supported_bit_rates")

    @property
    def supported_sample_rates(self) -> list[AudioSampleRates]:
        return self._mirror("supported_sample_rates")

    @property
    def supported_channels(self) -> list[AudioChannels]:
        return self._mirror("supported_channels")

    @property
    def audio_processing(self) -> Any:
        engine = self._engine
        return getattr(engine, "audio_processing", None) or super().audio_processing

    # Lifecycle ---------------------------------------------------------------------

    def _setup_classifier(self) -> None:
        """Build the configured classifier, degrading to the text rules if it cannot.

        A classifier that fails to construct must not take the whole entity down
        with it: an entity that never finishes loading is invisible in every
        picker, while a degraded one still gates speech -- the same fail-open
        rule the transcript path follows."""
        try:
            self._classifier = make_classifier(self.hass, self._classifier_kind, *self._classifier_opts)
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning(
                "Smart Listening STT gate: the %s classifier could not start (%r); "
                "decisions fall back to the text rules",
                self._classifier_kind,
                err,
            )
            self._classifier = None
        # The gate predates the classifier; hand it the one just built (None when
        # degraded) so its questions actually reach the classifier.
        self._gate = Gate(*self._gate_args, classifier=self._classifier)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._setup_classifier()
        # The gate watches every assist satellite, not a configured list: whatever uses
        # this pipeline is gated by definition, so attribution simply picks whichever
        # satellite was heard from most recently.

        def _tracked(event_data) -> bool:
            """Any assist satellite state change."""
            return str(event_data.get("entity_id", "")).startswith("assist_satellite.")

        @callback
        def _is_listening(event_data) -> bool:
            new = event_data.get("new_state")
            return _tracked(event_data) and new is not None and new.state == "listening"

        @callback
        def _record(event: Event) -> None:
            entity, new = event.data["entity_id"], event.data["new_state"]
            old = event.data.get("old_state")
            self._run_started[entity] = new.last_changed
            ended = self._reply_ended.get(entity)
            self._run_after_reply[entity] = (old is not None and old.state == "responding") or (
                ended is not None and (new.last_changed - ended).total_seconds() <= OPEN_MIC_GAP
            )

        @callback
        def _left_responding(event_data) -> bool:
            old, new = event_data.get("old_state"), event_data.get("new_state")
            return (
                _tracked(event_data)
                and old is not None
                and old.state == "responding"
                and new is not None
                and new.state != "responding"
            )

        @callback
        def _record_reply_end(event: Event) -> None:
            self._reply_ended[event.data["entity_id"]] = event.data["new_state"].last_changed

        self.async_on_remove(self.hass.bus.async_listen(EVENT_STATE_CHANGED, _record, event_filter=_is_listening))
        self.async_on_remove(
            self.hass.bus.async_listen(EVENT_STATE_CHANGED, _record_reply_end, event_filter=_left_responding)
        )

    async def async_will_remove_from_hass(self) -> None:
        await super().async_will_remove_from_hass()

    # Transcription ------------------------------------------------------------------

    async def _run(self, engine: Any, metadata: SpeechMetadata, feed: AsyncIterable[bytes]) -> SpeechResult:
        if isinstance(engine, SpeechToTextEntity):
            coro = engine.internal_async_process_audio_stream(metadata, feed)
        else:  # legacy Provider
            coro = engine.async_process_audio_stream(metadata, feed)
        async with asyncio.timeout(STT_SPEECH_TIMEOUT):
            return await coro

    async def _transcribe(
        self, metadata: SpeechMetadata, stream: AsyncIterable[bytes]
    ) -> tuple[str, str, str | None]:
        """Transcribe one request. Returns (text, engine used, error or None).

        The primary engine transcribes first; when it fails and a fallback is
        configured, the buffered audio is replayed to it. Errors are returned,
        not raised: a gate that cannot transcribe must fail open, not silence
        the assistant.
        """
        primary = self._engine
        if primary is None:
            return "", self._delegate_id, "engine unavailable"
        buffer = _Buffer()
        try:
            result = await self._run(primary, metadata, _tee(stream, buffer))
            if result.result == SpeechResultState.SUCCESS:
                return (result.text or "").strip(), self._delegate_id, None
            primary_error = f"{self._delegate_id} returned {result.result}"
            _LOGGER.warning("Smart Listening STT gate: %s", primary_error)
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning(
                "Smart Listening STT gate: %s failed on speech (%r)", self._delegate_id, err
            )
            primary_error = repr(err)[:200]
        fallback_id = self._fallback_id
        if not fallback_id or fallback_id == self._delegate_id:
            return "", self._delegate_id, primary_error
        fallback = async_get_speech_to_text_engine(self.hass, fallback_id)
        if fallback is None:
            return "", fallback_id, f"{self._delegate_id} failed; {fallback_id} unavailable"
        if not buffer.truncated:
            try:
                async with asyncio.timeout(STT_SPEECH_TIMEOUT):
                    async for chunk in stream:
                        buffer.add(chunk)
                        if buffer.truncated:
                            break
            except Exception as err:  # a broken or stalled source must not escape the STT result API
                _LOGGER.warning(
                    "Smart Listening STT gate: could not buffer audio for %s (%r)",
                    fallback_id,
                    err,
                )
                return "", self._delegate_id, repr(err)[:200]
        if buffer.truncated:
            _LOGGER.warning(
                "Smart Listening STT gate: cannot replay truncated audio to %s", fallback_id
            )
            return "", self._delegate_id, primary_error
        try:
            result = await self._run(fallback, metadata, _replay(buffer))
            if result.result == SpeechResultState.SUCCESS:
                return (result.text or "").strip(), fallback_id, None
            _LOGGER.error(
                "Smart Listening STT gate: fallback %s returned %s", fallback_id, result.result
            )
            return "", fallback_id, f"{fallback_id} returned {result.result}"
        except Exception as err2:  # noqa: BLE001
            _LOGGER.error("Smart Listening STT gate: fallback %s failed too (%r)", fallback_id, err2)
            return "", fallback_id, repr(err2)[:200]

    async def async_process_audio_stream(
        self, metadata: SpeechMetadata, stream: AsyncIterable[bytes]
    ) -> SpeechResult:
        started = time.monotonic()
        text, engine_used, error = await self._transcribe(metadata, stream)
        ms = round((time.monotonic() - started) * 1000)

        if error is not None:
            # Nothing was transcribed at all: the pipeline sees the same failure the
            # delegate would have produced without the gate in the chain.
            self._record(None, text, engine_used, ms, error=error)
            return SpeechResult(text="", result=SpeechResultState.ERROR)
        if not text:
            # Nothing to judge; the pipeline handles an empty transcript itself.
            self._record(None, "", engine_used, ms, reason="no transcript")
            return SpeechResult(text="", result=SpeechResultState.SUCCESS)

        try:
            device_id, satellite = self._attribute()
            inputs = self._gather(text, device_id, satellite)
            if device_id and not self._is_speech_run(device_id, satellite):
                # A button or wake-word request: the person said they want the
                # assistant's attention, so nothing is withheld (same pass-through as
                # the agent's). An explicitly invited open-microphone run is still
                # speech and must go through the gate.
                self._record(
                    None, text, engine_used, ms, device_id=device_id, satellite=satellite,
                    reason="not a speech run",
                )
                return SpeechResult(text=text, result=SpeechResultState.SUCCESS)
            verdict = await self._gate.judge(inputs)
        except Exception as err:  # noqa: BLE001
            # A bug in the gate itself must never block speech that was transcribed
            # fine: pass it on and say so in the log.
            _LOGGER.exception("Smart Listening STT gate: judging failed (%r); passing the transcript on", err)
            self._record(None, text, engine_used, ms, reason="judging failed")
            return SpeechResult(text=text, result=SpeechResultState.SUCCESS)
        self._classifier_streak(verdict)
        self._record(verdict, text, engine_used, ms, device_id=device_id, satellite=satellite)

        if not verdict.answer:
            # An empty transcript with a SUCCESS state: the pipeline raises
            # stt-no-text-recognized, so the speech is never answered, spoken or
            # saved to the chat history.
            return SpeechResult(text="", result=SpeechResultState.SUCCESS)
        # Forward the command, not the address: a repeated name is removed ("hey
        # jarvis, play X" -> "play X") and, when part of the assistant's own reply
        # was heard over, verdict.request already holds just what the person said.
        forwarded = (verdict.request or text).strip()
        stripped = strip_addressed_name(forwarded, self._names)
        return SpeechResult(text=stripped or forwarded, result=SpeechResultState.SUCCESS)

    # Gathering the gate's inputs ----------------------------------------------------

    def _agent(self) -> Any:
        """This entry's conversation agent, when one is set up (the coexistence bridge)."""
        agents = (getattr(self.hass, "data", None) or {}).get(DOMAIN, {}).get("agents_by_entry", {})
        return agents.get(self._entry_id)

    def _attribute(self) -> tuple[str | None, str]:
        """Whose request this stream is, and its device.

        A device whose run sensor is ON is streaming voice itself: that is positive
        evidence and wins over any recency guess. Otherwise an always-listening
        satellite's own capture can be stamped with another satellite's device just
        because that one transitioned more recently -- and if the stamped device has
        no run sensor, the capture reads as a button or wake-word request and passes
        through ungated. With no device actively streaming, attribution falls back to
        the most recently active satellite.
        """
        streaming = self._streaming_satellites()
        if streaming:
            best = max(streaming)[1]
            dev = self._satellite_devices.get(best) or _device_of(self.hass, best)
            return dev, best
        now = dt_util.utcnow()
        best, best_key = "", None
        for sat in self._candidate_satellites():
            key = self._run_started.get(sat) or self._reply_ended.get(sat)
            if key is None:
                continue
            if (now - key).total_seconds() > RUN_MAX_AGE * 4:
                continue  # stale activity: not this request
            if best_key is None or key > best_key:
                best, best_key = sat, key
        if not best:
            return None, ""
        dev = self._satellite_devices.get(best) or _device_of(self.hass, best)
        return dev, best

    def _streaming_satellites(self) -> tuple[tuple[Any, str], ...]:
        """Satellites whose run sensor is ON right now, newest first.

        The run sensor means "this device decided to send speech it just heard", so
        an ON sensor identifies the stream's owner without guessing. A sensor stuck
        ON past the staleness bound is ignored, letting the recency fallback take
        over; a broken entity registry degrades the same way rather than blocking
        speech.
        """
        now = dt_util.utcnow()
        found: list[tuple[Any, str]] = []
        for sat in self._candidate_satellites():
            dev = self._satellite_devices.get(sat) or _device_of(self.hass, sat)
            try:
                run = _device_entity(self.hass, dev, DEVICE_RUN)
                state = self.hass.states.get(run) if run else None
            except Exception:  # no registry (or a broken one) behind this hass
                continue
            if state is None or state.state != STATE_ON:
                continue
            if (now - state.last_changed).total_seconds() > RUN_MAX_AGE * 4:
                continue  # stale: ended long ago, or firmware never turned it off
            found.append((state.last_changed, sat))
        return tuple(found)

    def _candidate_satellites(self) -> tuple[str, ...]:
        """Every assist satellite: one seen listening/responding recently, or known to HA now.

        The gate judges whatever flows through it, so the candidate space is all
        satellites -- attribution only needs the most recently active one.
        """
        seen = set(self._run_started) | set(self._reply_ended)
        ids = getattr(getattr(self.hass, "states", None), "async_entity_ids", None)
        if callable(ids):
            seen.update(ids("assist_satellite"))
        return tuple(sorted(e for e in seen if str(e).startswith("assist_satellite.")))

    def _gather(self, text: str, device_id: str | None, satellite: str) -> GateInputs:
        """Reply context and wake evidence for one transcript."""
        late = self._late_hint.pop(device_id or "", None)
        hint = self._wake_hint(device_id, satellite)
        agent = self._agent()
        ctx = agent.stt_context(device_id) if agent is not None else None
        if ctx is not None:
            # The agent tracked this device while answering: use its reply text and
            # open-microphone state directly.
            invited_age = ctx.get("invited_age")
            return GateInputs(
                text=text,
                wake_hint=hint,
                late_hint=late,
                reply_text=ctx.get("reply_text") or "",
                reply_age=ctx.get("reply_age"),
                invited=(
                    bool(ctx.get("run_after_reply"))
                    and invited_age is not None
                    and invited_age <= OPEN_MIC_WINDOW
                ),
            )
        # No agent (or none that knows this device): fall back to the proxy's own
        # listeners for reply timing. Timing alone is not evidence that the agent
        # invited another turn, so only an explicit agent invitation sets invited.
        ended = self._reply_ended.get(satellite)
        reply_age = round((dt_util.utcnow() - ended).total_seconds(), 1) if ended else None
        return GateInputs(
            text=text,
            wake_hint=hint,
            late_hint=late,
            reply_text="",
            reply_age=reply_age,
            invited=False,
        )

    def _is_speech_run(self, device_id: str | None, satellite: str) -> bool:
        """True if the device started this request itself on hearing speech.

        The same test as the agent's: a button or wake-word request must not be
        gated -- only speech the device decided to send counts.
        """
        run = _device_entity(self.hass, device_id, DEVICE_RUN)
        state = self.hass.states.get(run) if run else None
        if state is None:
            return False
        switch = _device_entity(self.hass, device_id, DEVICE_SWITCH)
        sw = self.hass.states.get(switch) if switch else None
        switch_on = sw is not None and sw.state == STATE_ON
        if state.state != STATE_ON:
            started = self._run_started.get(satellite)
            return switch_on and started is not None and state.last_changed > started
        if switch_on:
            return True
        # Use the same staleness bound as _streaming_satellites: a run sensor
        # that still looks active to attribution must not fall through as an
        # ungated button request merely because it is 30--120 seconds old.
        return (dt_util.utcnow() - state.last_changed).total_seconds() < RUN_MAX_AGE * 4

    def _wake_hint(self, device_id: str | None, satellite: str) -> str | None:
        """Assistant name the device's wake word model heard during this run."""
        entity = _device_entity(self.hass, device_id, DEVICE_WAKE_WORD)
        state = self.hass.states.get(entity) if entity else None
        if state is None or (dt_util.utcnow() - state.last_changed).total_seconds() >= RUN_MAX_AGE:
            return None
        heard = state.state.strip().lower()
        name = next((n for n in self._names if n.lower() in heard), None)
        if name is None:
            return None
        # The name opens a request. Heard seconds into someone talking (TV, a
        # conversation), it is a false wake.
        started = self._run_started.get(satellite)
        if started is not None:
            after = (state.last_changed - started).total_seconds()
            if after > NAME_START_WINDOW or after < -HINT_BEFORE_RUN:
                self._late_hint[device_id or ""] = round(after, 1)
                return None
        return name

    # Logging --------------------------------------------------------------------------

    def _classifier_streak(self, verdict: Verdict) -> None:
        """Count consecutive classifier failures; nag once, then leave speech flowing."""
        had_error = verdict.classifier_errors > 0
        if had_error:
            self._classifier_error_streak += 1
            if self._classifier_error_streak in (1, 5, 20):
                _LOGGER.warning(
                    "Smart Listening STT gate: the %s classifier has failed %d time(s) in a row; "
                    "decisions fall back to the text rules",
                    self._classifier_kind,
                    self._classifier_error_streak,
                )
            if not self._classifier_issue and self._classifier_error_streak >= CLASSIFIER_ISSUE_AFTER:
                ir.async_create_issue(
                    self.hass,
                    DOMAIN,
                    issue_id("classifier", self._entry_id),
                    is_fixable=False,
                    severity=ir.IssueSeverity.WARNING,
                    translation_key="classifier_unavailable",
                    translation_placeholders={"assistant": self._entry.title},
                )
                self._classifier_issue = True
        else:
            if self._classifier_error_streak:
                _LOGGER.info("Smart Listening STT gate: the classifier is answering again")
            self._classifier_error_streak = 0
            if self._classifier_issue or not self._classifier_cleared:
                ir.async_delete_issue(self.hass, DOMAIN, issue_id("classifier", self._entry_id))
                self._classifier_issue = False
                self._classifier_cleared = True

    def _record(
        self,
        verdict: Verdict | None,
        text: str,
        engine_used: str,
        ms: int,
        device_id: str | None = None,
        satellite: str = "",
        error: str | None = None,
        reason: str | None = None,
    ) -> None:
        """One line per request in the decision log -- the same file the agent writes,
        tagged layer="stt" to tell them apart from the agent's own decisions."""
        if not self._decision_log:
            return
        model = ""
        if device_id:
            dev = dr.async_get(self.hass).async_get(device_id)
            model = getattr(dev, "model", "") or ""
        rec: dict[str, Any] = {
            "ts": dt_util.now().isoformat(timespec="seconds"),
            "layer": "stt",
            "entry": self._entry_id,
            "stt": self.entity_id,
            "stt_engine": engine_used,
            "ms": ms,
            "text": text,
            "device": device_id,
            "device_model": model,
            "satellite": satellite,
        }
        if error is not None:
            rec.update(verdict="passthrough", reason=reason or "transcription failed", error=error)
        elif verdict is None:
            rec.update(verdict="passthrough", reason=reason or "")
        else:
            rec.update(
                verdict="accept" if verdict.answer else "reject",
                reason=verdict.reason,
                request=verdict.request,
                source=verdict.source,
                name=verdict.name,
                name_score=verdict.name_score,
                name_pos=verdict.name_pos,
                wake_hint=verdict.wake_hint,
                late_hint=verdict.late_hint,
                since_reply=verdict.since_reply,
                echo_words=verdict.echo_words,
                classifier=self._classifier_kind,
            )
            if verdict.address is not None:
                rec["address"] = verdict.address
            if verdict.followup is not None:
                rec["followup"] = verdict.followup
            if verdict.classifier_errors:
                rec["classifier_errors"] = verdict.classifier_errors
        _LOGGER.debug("stt decision: %s", rec)
        try:
            line = json.dumps(rec, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            return
        # Hand the task API a coroutine, never the executor job's Future:
        # hass.async_create_task (and asyncio.Task behind it) only accepts
        # coroutines -- passing the Future raised TypeError inside speech-to-text
        # and took the whole request down with it (0.10.3). Same shape as the
        # agent's own writer in conversation.py.
        self.hass.async_create_background_task(self._write(line), "smart_listening log")

    async def _write(self, line: str) -> None:
        """Append one decision line off the event loop. A failed write is logged,
        never raised: bookkeeping must not be able to break speech."""
        try:
            await self.hass.async_add_executor_job(append_line, self.hass.config.path(LOG_FILE), line)
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Could not write the decision log")


# Platform setup -------------------------------------------------------------------------


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities
) -> None:
    """Set up the STT gate for this entry, when it chose a transcription engine."""
    opts = {**DEFAULTS, **entry.data, **entry.options}
    if not opts[CONF_STT_DELEGATE]:
        # No engine chosen: no gate; pipelines transcribe directly. Logged because
        # an entry that looks configured but never grows a gate is otherwise
        # invisible -- the only trace was an orphan "unavailable" entity.
        _LOGGER.info(
            "Smart Listening %s: no transcription engine selected - the STT gate stays disabled",
            entry.title,
        )
        return
    issue = f"gate_setup_failed_{entry.entry_id}"
    try:
        proxy = SmartListeningSTTProxy(entry, opts)
    except Exception as err:  # noqa: BLE001
        # Bad stored options used to propagate out of platform setup and leave the
        # entry half-built. Now: log the traceback, raise a visible repair issue,
        # skip the gate -- the conversation agent keeps working ungated.
        _LOGGER.exception("Smart Listening %s: could not create the STT gate (%r)", entry.title, err)
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="stt_gate_setup_failed",
            translation_placeholders={"assistant": entry.title, "error": repr(err)[:200]},
        )
        return
    ir.async_delete_issue(hass, DOMAIN, issue)  # clear one left by an earlier failed load
    async_add_entities([proxy])