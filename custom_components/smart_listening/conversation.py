"""Smart Listening conversation agent -- a forwarder, not a judge.

Every request that reaches this agent is handed to the target conversation agent
(then the backup, then the "isn't available" reply). Whether the speech was
addressed to the assistant is decided once, upstream, by the entry's STT gate
(stt_proxy.py): in enforce mode, speech the gate rejects never arrives here at
all; in shadow mode the gate only observes. An entry without a gate forwards
everything -- use Home Assistant's pipeline-level options (sentence triggers,
"prefer handling commands locally") for anything that used to be handled here.

What remains in the agent is plumbing and memory the STT gate borrows: target
and backup selection with timeouts, health repair issues, the reply service
that speaks from a Voice PE, late-reply routing, and the tracking (last reply
text, open-microphone invitations, run starts) the gate peeks at through
``stt_context`` while this agent answers the entry's requests.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, Literal

from homeassistant.components import conversation
from homeassistant.components.conversation.agent_manager import async_get_agent
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_STATE_CHANGED, MATCH_ALL
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er, intent
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.start import async_at_started
from homeassistant.util import dt as dt_util

from .const import (
    AGENT_ISSUE_AFTER,
    CLASSIFIER_DISPLAY_NAMES,
    CONF_AGENT_TIMEOUT,
    CONF_BACKUP_AGENT,
    CONF_CLASSIFIER,
    CONF_DECISION_LOG,
    CONF_NAMES,
    CONF_TARGET_AGENT,
    DEFAULTS,
    DEVICE_THINKING,
    DOMAIN,
    LOG_FILE,
    OPEN_MIC_GAP,
    REPLY_RECENT,
    REPLY_WAIT,
    STARTUP_CHECK_DELAY,
    UNAVAILABLE_MESSAGE,
)
from .gates import append_line, issue_id, parse_names

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities) -> None:
    async_add_entities([SmartListeningAgent(entry)])


def _speech(result: conversation.ConversationResult) -> str:
    try:
        return result.response.speech.get("plain", {}).get("speech", "") or ""
    except Exception:  # noqa: BLE001
        return ""


def _unavailable(user_input: conversation.ConversationInput, name: str) -> conversation.ConversationResult:
    """Spoken reply when no agent could answer a forwarded request."""
    response = intent.IntentResponse(language=user_input.language)
    response.async_set_error(intent.IntentResponseErrorCode.UNKNOWN, UNAVAILABLE_MESSAGE.format(name=name))
    return conversation.ConversationResult(
        response=response, conversation_id=user_input.conversation_id, continue_conversation=False
    )


class SmartListeningAgent(conversation.ConversationEntity):
    """Forwards every request to the target agent, with backup, health and reply routing."""

    _attr_has_entity_name = False
    _attr_supported_features = conversation.ConversationEntityFeature.CONTROL

    def __init__(self, entry: ConfigEntry) -> None:
        opts = {**DEFAULTS, **entry.data, **entry.options}
        self._target_agent: str = opts[CONF_TARGET_AGENT]
        self._backup_agent: str = opts.get(CONF_BACKUP_AGENT) or ""
        self._agent_timeout = float(opts[CONF_AGENT_TIMEOUT])
        self._entry_id = entry.entry_id
        self._title = entry.title
        # Consecutive failures, and whether this agent raised a repair issue. An issue can
        # also be left from before a reload or restart, so the first success clears it.
        self._agent_failures = 0
        self._agent_issue = False
        self._agent_cleared = False
        self._cancel_startup_check = None
        names = parse_names(opts.get(CONF_NAMES) or "")
        self._names = names
        self._classifier_kind = opts[CONF_CLASSIFIER]
        self._decision_log = bool(opts[CONF_DECISION_LOG])
        self._attr_unique_id = entry.entry_id
        # Named like MCP Assist agents ("OpenClaw - Lorelai"), with a service device.
        self._attr_name = f"Smart Listening - {entry.title}"
        self._attr_suggested_object_id = f"smart_listening_{entry.title.lower().replace(' ', '_')}"
        self._attr_device_info = dr.DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=f"Smart Listening - {entry.title}",
            manufacturer="Smart Listening",
            model=CLASSIFIER_DISPLAY_NAMES.get(self._classifier_kind, self._classifier_kind),
            entry_type=dr.DeviceEntryType.SERVICE,
        )
        # device_id -> (monotonic time of the last reply, its text)
        self._last_reply: dict[str, tuple[float, str]] = {}
        # assist_satellite entity_id -> when it last started listening (start of a run)
        self._run_started: dict[str, Any] = {}
        # assist_satellite entity_id -> when it last stopped "responding" (a reply ended),
        # and whether its latest run started straight after that (HA's open microphone).
        self._reply_ended: dict[str, Any] = {}
        self._run_after_reply: dict[str, bool] = {}
        # device_id -> (when the microphone was kept open (monotonic), "reply")
        self._invited: dict[str, tuple[float, str]] = {}
        # device_id -> when Smart Listening last handled a request from it (UTC)
        self._last_process: dict[str, Any] = {}


    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        agents = self.hass.data.setdefault(DOMAIN, {}).setdefault("agents", {})
        agents[self.entity_id] = self
        self.async_on_remove(lambda: agents.pop(self.entity_id, None))
        # Also findable by config entry, so the entry's STT proxy (stt_proxy.py) can
        # peek at what this agent has been tracking for a device.
        by_entry = self.hass.data.setdefault(DOMAIN, {}).setdefault("agents_by_entry", {})
        by_entry[self._entry_id] = self
        self.async_on_remove(lambda: by_entry.pop(self._entry_id, None))

        @callback
        def _is_listening(event_data) -> bool:
            new = event_data.get("new_state")
            return (
                event_data["entity_id"].startswith("assist_satellite.")
                and new is not None
                and new.state == "listening"
            )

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
                event_data["entity_id"].startswith("assist_satellite.")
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

        # Agents (MCP Assist and others) can load late, so check the target a little
        # after Home Assistant has started rather than at setup.
        @callback
        def _started(_hass: HomeAssistant) -> None:
            self._cancel_startup_check = async_call_later(self.hass, STARTUP_CHECK_DELAY, self._startup_check)

        self.async_on_remove(async_at_started(self.hass, _started))
        self.async_on_remove(self._cancel_check)

    @callback
    def _cancel_check(self) -> None:
        if self._cancel_startup_check is not None:
            self._cancel_startup_check()
            self._cancel_startup_check = None

    @callback
    def _startup_check(self, _now: Any) -> None:
        self._cancel_startup_check = None
        if self._agent(self._target_agent) is None:
            _LOGGER.warning(
                "Smart Listening %s: the conversation agent %s was not found after startup",
                self._title,
                self._target_agent,
            )
            self._raise_agent_issue()

    @property
    def supported_languages(self) -> list[str] | Literal["*"]:
        return MATCH_ALL

    def _agent(self, agent_id: str) -> Any:
        try:
            return async_get_agent(self.hass, agent_id)
        except Exception:  # noqa: BLE001
            return None

    def _target(self) -> Any:
        return self._agent(self._target_agent)

    @property
    def supports_streaming(self) -> bool:
        return bool(getattr(self._target(), "supports_streaming", False))

    async def async_prepare(self, language: str | None = None) -> None:
        if (target := self._target()) is not None and hasattr(target, "async_prepare"):
            await target.async_prepare(language)

    # Device entities ----------------------------------------------------------------

    def _device_entity(self, device_id: str | None, suffix: str) -> str | None:
        if not device_id:
            return None
        for ent in er.async_entries_for_device(er.async_get(self.hass), device_id):
            if ent.platform == "esphome" and ent.unique_id.endswith(suffix):
                return ent.entity_id
        return None

    def _uses_me(self, satellite: str) -> bool:
        """Whether the satellite's pipeline sends its speech to this agent."""
        from homeassistant.components.assist_pipeline import async_get_pipeline  # noqa: PLC0415

        try:
            sat = self.hass.data["assist_satellite"].get_entity(satellite)
            pipeline = async_get_pipeline(self.hass, sat._resolve_pipeline() if sat else None)  # noqa: SLF001
        except Exception:  # noqa: BLE001
            return False
        return pipeline.conversation_engine == self.entity_id

    def _satellite(self, device_id: str | None) -> str | None:
        if not device_id:
            return None
        for ent in er.async_entries_for_device(er.async_get(self.hass), device_id):
            if ent.domain == "assist_satellite":
                return ent.entity_id
        return None

    def _show_thinking(self, device_id: str | None) -> None:
        """Ask the device to show its thinking LEDs now that the request is being answered."""
        if entity := self._device_entity(device_id, DEVICE_THINKING):
            self.hass.async_create_task(
                self.hass.services.async_call("button", "press", {"entity_id": entity}, blocking=False)  # noqa: S106
            )

    # Requests -------------------------------------------------------------------------

    async def _call_agent(
        self, agent_id: str, user_input: conversation.ConversationInput
    ) -> tuple[conversation.ConversationResult | None, str | None]:
        """Ask one agent. Returns (result, None), or (None, why it failed)."""
        if self._agent(agent_id) is None:
            return None, "not found"
        try:
            async with asyncio.timeout(self._agent_timeout):
                result = await conversation.async_converse(
                    self.hass,
                    user_input.text,
                    user_input.conversation_id,
                    user_input.context,
                    user_input.language,
                    agent_id,
                    user_input.device_id,
                    user_input.satellite_id,
                    user_input.extra_system_prompt,
                )
        except TimeoutError:
            return None, "timed out"
        except Exception as err:  # noqa: BLE001
            return None, repr(err)[:200]
        response = result.response
        if (
            response.response_type == intent.IntentResponseType.ERROR
            and response.error_code == intent.IntentResponseErrorCode.UNKNOWN
        ):
            # How LLM agents such as MCP Assist report a server failure. Other error codes
            # ("no device called that") are real answers and are passed on as they are.
            return None, f"error response: {_speech(result)[:150]}"
        return result, None

    async def _forward(
        self, user_input: conversation.ConversationInput
    ) -> tuple[conversation.ConversationResult, dict[str, Any]]:
        """Hand the request to the target agent, then the backup; never fail silently."""
        info: dict[str, Any] = {}
        result, err = await self._call_agent(self._target_agent, user_input)
        if err is None:
            info.setdefault("answered_by", self._target_agent)
        else:
            info["agent_error"] = err
            if self._backup_agent and self._backup_agent != self._target_agent:
                result, backup_err = await self._call_agent(self._backup_agent, user_input)
                if backup_err is None:
                    info["answered_by"] = self._backup_agent
                else:
                    info["backup_error"] = backup_err
            if result is None:
                result = _unavailable(user_input, self._names[0] if self._names else self._title)
                info["answered_by"] = None
        self._agent_health(err, info)
        if user_input.device_id:
            self._last_reply[user_input.device_id] = (time.monotonic(), _speech(result))
        return result, info

    # Speaker routing ---------------------------------------------------------------------

    async def _speak(self, satellite: str, message: str, listen: bool) -> None:
        """Say a message from the Voice PE itself, then listen if asked."""
        if listen:
            await self.hass.services.async_call(
                "assist_satellite",
                "start_conversation",
                {"entity_id": satellite, "start_message": message, "preannounce": False},
                blocking=False,
            )
        else:
            await self.hass.services.async_call(
                "assist_satellite",
                "announce",
                {"entity_id": satellite, "message": message, "preannounce": False},
                blocking=False,
            )

    def find_voice_pe(self, area: str | None, satellite: str | None) -> tuple[str, str, float] | None:
        """(device_id, satellite, how recent) for a late reply: the given satellite, the Voice
        PE in the area that uses this agent, or the one this agent last heard a request from."""
        if satellite:
            ent = er.async_get(self.hass).async_get(satellite)
            if ent is None or ent.domain != "assist_satellite" or not ent.device_id:
                return None
            return ent.device_id, satellite, 0.0
        if area:
            areas = ar.async_get(self.hass)
            wanted = area.strip().casefold()
            found = areas.async_get_area(area) or next(
                (a for a in areas.async_list_areas()
                 if a.name.casefold() == wanted or wanted in {x.casefold() for x in (a.aliases or ())}),
                None,
            )
            if found is None:
                return None
            devices = dr.async_get(self.hass)
            for ent in list(er.async_get(self.hass).entities.values()):
                if ent.domain != "assist_satellite" or not ent.device_id:
                    continue
                device = devices.async_get(ent.device_id)
                where = ent.area_id or (device.area_id if device else None)
                if where == found.id and self._uses_me(ent.entity_id):
                    return ent.device_id, ent.entity_id, 0.0
            return None
        now = dt_util.utcnow()
        recent = [(when, device_id) for device_id, when in self._last_process.items()
                  if (now - when).total_seconds() <= REPLY_RECENT]
        if not recent:
            return None
        when, device_id = max(recent)
        sat = self._satellite(device_id)
        return (device_id, sat, (now - when).total_seconds()) if sat else None

    async def async_late_reply(
        self, device_id: str, satellite: str, message: str, listen: bool | None, area: str | None
    ) -> dict[str, Any]:
        """smart_listening.reply: a late answer to a voice request, said from the device."""
        listen = bool(listen)
        # Let a reply still playing ("On it.") finish first.
        for _ in range(int(REPLY_WAIT / 0.25)):
            state = self.hass.states.get(satellite)
            if state is None or state.state != "responding":
                break
            await asyncio.sleep(0.25)
        await self._speak(satellite, message, listen)
        self._last_reply[device_id] = (time.monotonic(), message)
        if listen:
            self._invited[device_id] = (time.monotonic(), "reply")
        self._log({"kind": "late_reply", "device_id": device_id, "area": area, "satellite": satellite,
                   "speaker": "voice_pe", "listen": listen, "reply": message})
        return {"satellite": satellite, "speaker": "voice_pe"}

    async def async_process(self, user_input: conversation.ConversationInput) -> conversation.ConversationResult:
        """Forward the request. Judging happens upstream, at the entry's STT gate."""
        if user_input.device_id:
            self._last_process[user_input.device_id] = dt_util.utcnow()
        self._show_thinking(user_input.device_id)
        result, _info = await self._forward(user_input)
        return self._note_invitation(user_input, result)

    def stt_context(self, device_id: str | None) -> dict[str, Any] | None:
        """What an STT proxy gating this entry needs to know about one device.

        While this agent answers the entry's requests it tracks the last reply (its text
        and when it ended), open-microphone invitations and run starts itself; the proxy
        peeks here instead of duplicating that tracking. Callers fall back to their own
        satellite listeners when this agent is gone -- they know timing but not reply
        text. None when the device is unknown."""
        if not device_id:
            return None
        prev = self._last_reply.get(device_id)
        invited = self._invited.get(device_id)
        sat = self._satellite(device_id) or ""
        return {
            "reply_text": prev[1] if prev else "",
            "reply_age": round(time.monotonic() - prev[0], 1) if prev else None,
            "invited_age": round(time.monotonic() - invited[0], 1) if invited else None,
            "run_after_reply": bool(self._run_after_reply.get(sat)),
            "run_started": sat in self._run_started,
        }

    def _note_invitation(
        self, user_input: conversation.ConversationInput, result: conversation.ConversationResult
    ) -> conversation.ConversationResult:
        """Track when the target agent asks to keep the microphone open, so the STT gate
        can treat the run Home Assistant opens next as a possible follow-up."""
        if user_input.device_id and _speech(result) and result.continue_conversation:
            self._invited[user_input.device_id] = (time.monotonic(), "reply")
        return result

    # Health: warnings and repair issues -----------------------------------------------

    def _agent_name(self, agent_id: str) -> str:
        state = self.hass.states.get(agent_id)
        return (state.attributes.get("friendly_name") if state else None) or agent_id

    def _agent_health(self, err: str | None, info: dict[str, Any]) -> None:
        if err is None:
            if self._agent_failures:
                _LOGGER.info("Smart Listening %s: %s is answering again", self._title, self._target_agent)
            self._agent_failures = 0
            if self._agent_issue or not self._agent_cleared:
                ir.async_delete_issue(self.hass, DOMAIN, issue_id("agent", self._entry_id))
                self._agent_issue = False
                self._agent_cleared = True
            return
        self._agent_failures += 1
        if self._agent_failures == 1:
            answered = info.get("answered_by")
            _LOGGER.warning(
                "Smart Listening %s: %s failed (%s); %s",
                self._title,
                self._target_agent,
                err,
                f"answered by the backup {answered}" if answered else f"replied that {self._title} isn't available",
            )
        if not self._agent_issue and (err == "not found" or self._agent_failures >= AGENT_ISSUE_AFTER):
            self._raise_agent_issue()

    def _raise_agent_issue(self) -> None:
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            issue_id("agent", self._entry_id),
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="agent_unavailable",
            translation_placeholders={"assistant": self._title, "agent": self._agent_name(self._target_agent)},
        )
        self._agent_issue = True

    # Log -------------------------------------------------------------------------------

    def _log(self, rec: dict[str, Any]) -> None:
        """One line to the decision log. The STT gate writes the judging decisions; the
        agent only records the late replies it was asked to speak."""
        _LOGGER.debug("late reply: %s", rec)
        if not self._decision_log:
            return
        line = json.dumps(
            {"ts": dt_util.now().isoformat(timespec="seconds"), "layer": "agent", "agent": self.entity_id, **rec},
            ensure_ascii=False,
        )
        self.hass.async_create_background_task(self._write(line), "smart_listening log")

    async def _write(self, line: str) -> None:
        try:
            await self.hass.async_add_executor_job(append_line, self.hass.config.path(LOG_FILE), line)
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Could not write the decision log")