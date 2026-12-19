"""Config and options flow for Smart Listening.

One entry per assistant: the conversation agent that answers, the names it answers to,
and how overheard speech is judged.
"""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers import selector

try:  # ai_task is a core building block (Home Assistant 2026.11+); its entities that can
    # evaluate questions are the "decision models" the picker below offers.
    from homeassistant.components.ai_task.const import AITaskEntityFeature

    _EVALUATE_FEATURE = int(AITaskEntityFeature.EVALUATE)
except ImportError:  # older Home Assistant: the constant's known value
    _EVALUATE_FEATURE = 8

from .classifier import make_classifier
from .const import (
    CLASSIFIER_AI_TASK,
    CLASSIFIER_CLEF,
    CLASSIFIER_DEFAULTS,
    CLASSIFIER_JEV,
    CLASSIFIER_NAME_ONLY,
    CLASSIFIER_OPENAI,
    CLASSIFIERS,
    CLEF_CLOUD_MODEL,
    CLEF_CLOUD_MODELS,
    CLEF_CLOUD_URL,
    CONF_ADDRESS_THRESHOLD,
    CONF_AGENT_TIMEOUT,
    CONF_BACKUP_AGENT,
    CONF_CLASSIFIER,
    CONF_CLASSIFIER_ACCOUNT,
    CONF_CLASSIFIER_API_KEY,
    CONF_CLASSIFIER_ENTITY,
    CONF_CLASSIFIER_MODEL,
    CONF_CLASSIFIER_URL,
    CONF_CLEF_FIELD,
    CONF_DECISION_LOG,
    CONF_FOLLOWUP_SECONDS,
    CONF_FOLLOWUP_THRESHOLD,
    CONF_NAMES,
    CONF_STT_DELEGATE,
    CONF_STT_FALLBACK,
    CONF_TARGET_AGENT,
    CONF_WAKE_WORD_THRESHOLD,
    DEFAULTS,
    DOMAIN,
    JEV_MODEL,
    JEV_URL,
)
from .conversation import parse_names

_AGENT = selector.EntitySelector(selector.EntitySelectorConfig(domain="conversation"))
_TEXT = selector.TextSelector()
_URL = selector.TextSelector(selector.TextSelectorConfig(type=selector.TextSelectorType.URL))
_PASSWORD = selector.TextSelector(selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD))
_CLASSIFIER = selector.SelectSelector(
    selector.SelectSelectorConfig(
        options=CLASSIFIERS, translation_key="classifier", mode=selector.SelectSelectorMode.DROPDOWN
    )
)
_PROBABILITY = selector.NumberSelector(
    selector.NumberSelectorConfig(min=0, max=1, step=0.01, mode=selector.NumberSelectorMode.BOX)
)
_SECONDS = selector.NumberSelector(
    selector.NumberSelectorConfig(
        min=0, max=120, step=1, unit_of_measurement="s", mode=selector.NumberSelectorMode.BOX
    )
)
_TIMEOUT = selector.NumberSelector(
    selector.NumberSelectorConfig(
        min=5, max=300, step=1, unit_of_measurement="s", mode=selector.NumberSelectorMode.BOX
    )
)
_BOOL = selector.BooleanSelector()
# The STT gate's transcription engines, picked from what is registered.
_STT_ENGINE = selector.EntitySelector(selector.EntitySelectorConfig(domain="stt"))


def _decision_models(hass) -> list[dict[str, str]]:
    """The registered decision models: ai_task entities that can evaluate questions.

    Offered as dropdown options (value = entity id, label = friendly name), the same way
    Home Assistant's own AI task pickers list them."""
    return [
        {"value": state.entity_id, "label": state.name or state.entity_id}
        for state in sorted(hass.states.async_all("ai_task"), key=lambda s: s.entity_id)
        if state.attributes.get("supported_features", 0) & _EVALUATE_FEATURE
    ]


def _validate_basics(data: dict[str, Any], errors: dict[str, str]) -> None:
    if not parse_names(data.get(CONF_NAMES)):
        errors[CONF_NAMES] = "no_names"
    if data.get(CONF_TARGET_AGENT, "").startswith("conversation.smart_listening"):
        errors[CONF_TARGET_AGENT] = "target_is_self"
    if (data.get(CONF_BACKUP_AGENT) or "").startswith("conversation.smart_listening"):
        errors[CONF_BACKUP_AGENT] = "backup_is_self"


def _validate_stt(data: dict[str, Any], errors: dict[str, str]) -> None:
    """The gate exists when an engine is chosen; it just needs a sensible fallback."""
    if data.get(CONF_STT_FALLBACK) and data.get(CONF_STT_FALLBACK) == data.get(CONF_STT_DELEGATE):
        errors[CONF_STT_FALLBACK] = "fallback_is_delegate"


def _clear_omitted(user_input: dict[str, Any], candidate: dict[str, Any], keys: tuple[str, ...]) -> None:
    """An optional field left empty is left out of the form's data: clear it."""
    for key in keys:
        if key not in user_input:
            candidate[key] = ""


def _classifier_fields(
    kind: str, hass, prefilled: dict[str, Any] | None = None
) -> tuple[dict[Any, Any], dict[str, Any]]:
    """The endpoint settings one classifier backend needs, as (schema fields, suggestions).

    Only the selected backend's fields are ever shown: a direct HTTP backend (Clef --
    local or, with a Cloudflare account ID, on Workers AI -- Jev and OpenAI-compatible)
    is given its fields here, while the decision-model backend only picks the registered
    ai_task entity -- that entity's integration owns the server, model and key, so there
    is nothing else to configure. ``prefilled`` seeds the suggestions with an entry's
    stored values (options flow); the setup flow passes nothing and gets each backend's
    defaults instead."""
    prefilled = prefilled or {}
    if kind == CLASSIFIER_AI_TASK:
        return (
            {
                vol.Required(CONF_CLASSIFIER_ENTITY): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=_decision_models(hass), mode=selector.SelectSelectorMode.DROPDOWN
                    )
                )
            },
            {CONF_CLASSIFIER_ENTITY: prefilled.get(CONF_CLASSIFIER_ENTITY, "")},
        )
    if kind == CLASSIFIER_JEV:
        return (
            {
                vol.Required(CONF_CLASSIFIER_API_KEY): _PASSWORD,
                vol.Required(CONF_CLASSIFIER_MODEL): _TEXT,
                vol.Required(CONF_CLASSIFIER_URL): _URL,
            },
            {
                CONF_CLASSIFIER_API_KEY: prefilled.get(CONF_CLASSIFIER_API_KEY, ""),
                CONF_CLASSIFIER_MODEL: prefilled.get(CONF_CLASSIFIER_MODEL) or JEV_MODEL,
                CONF_CLASSIFIER_URL: prefilled.get(CONF_CLASSIFIER_URL) or JEV_URL,
            },
        )
    if kind == CLASSIFIER_CLEF:
        # One Clef entry, two places it runs: enter the local server's URL, or leave it
        # empty and enter a Cloudflare account ID (plus an API token) to run the same
        # model on Workers AI instead.
        return (
            {
                vol.Optional(CONF_CLASSIFIER_ACCOUNT): _TEXT,
                vol.Optional(CONF_CLASSIFIER_URL): _URL,
                vol.Optional(CONF_CLASSIFIER_MODEL): _TEXT,
                vol.Optional(CONF_CLASSIFIER_API_KEY): _PASSWORD,
            },
            {
                CONF_CLASSIFIER_ACCOUNT: prefilled.get(CONF_CLASSIFIER_ACCOUNT, ""),
                CONF_CLASSIFIER_URL: prefilled.get(CONF_CLASSIFIER_URL, ""),
                CONF_CLASSIFIER_MODEL: prefilled.get(CONF_CLASSIFIER_MODEL) or "clef",
                CONF_CLASSIFIER_API_KEY: prefilled.get(CONF_CLASSIFIER_API_KEY, ""),
            },
        )
    # OpenAI-compatible endpoint: model required, key only when the server wants one.
    return (
        {
            vol.Required(CONF_CLASSIFIER_URL): _URL,
            vol.Required(CONF_CLASSIFIER_MODEL): _TEXT,
            vol.Optional(CONF_CLASSIFIER_API_KEY): _PASSWORD,
        },
        {
            CONF_CLASSIFIER_URL: prefilled.get(CONF_CLASSIFIER_URL, ""),
            CONF_CLASSIFIER_MODEL: prefilled.get(CONF_CLASSIFIER_MODEL, ""),
            CONF_CLASSIFIER_API_KEY: prefilled.get(CONF_CLASSIFIER_API_KEY, ""),
        },
    )


async def _validate_classifier(hass, data: dict[str, Any], errors: dict[str, str]) -> None:
    kind = data.get(CONF_CLASSIFIER, CLASSIFIER_NAME_ONLY)
    if kind == CLASSIFIER_NAME_ONLY:
        return
    if kind == CLASSIFIER_CLEF:
        account = data.get(CONF_CLASSIFIER_ACCOUNT, "").strip()
        if account:
            # An account ID means the same model on Cloudflare Workers AI: the endpoint
            # is built from it, so there is no URL to type and a token is required.
            model = data.get(CONF_CLASSIFIER_MODEL, "").strip() or CLEF_CLOUD_MODEL
            if model not in CLEF_CLOUD_MODELS:
                errors[CONF_CLASSIFIER_MODEL] = "invalid_clef_model"
                return
            if not data.get(CONF_CLASSIFIER_API_KEY, "").strip():
                errors[CONF_CLASSIFIER_API_KEY] = "no_api_key"
                return
            data[CONF_CLASSIFIER_ACCOUNT] = account
            data[CONF_CLASSIFIER_MODEL] = model
            data[CONF_CLASSIFIER_URL] = CLEF_CLOUD_URL.format(account=account, model=model)
        else:
            # Local server: the URL is checked below; model defaults to what servers call it.
            data[CONF_CLASSIFIER_ACCOUNT] = ""
            data[CONF_CLASSIFIER_MODEL] = data.get(CONF_CLASSIFIER_MODEL, "").strip() or "clef"
    if kind == CLASSIFIER_JEV:
        data.setdefault(CONF_CLASSIFIER_URL, "")
        data[CONF_CLASSIFIER_URL] = data[CONF_CLASSIFIER_URL] or JEV_URL
        data[CONF_CLASSIFIER_MODEL] = data.get(CONF_CLASSIFIER_MODEL) or JEV_MODEL
        if not data.get(CONF_CLASSIFIER_API_KEY, "").strip():
            errors[CONF_CLASSIFIER_API_KEY] = "no_api_key"
            return
    if kind == CLASSIFIER_AI_TASK:
        # A registered decision model: the integration that registered the entity owns the
        # server, model and key, so there is no URL to check -- only that the entity
        # exists and can evaluate questions.
        entity = data.get(CONF_CLASSIFIER_ENTITY, "").strip()
        state = hass.states.get(entity) if entity else None
        if not entity:
            errors[CONF_CLASSIFIER_ENTITY] = "no_entity"
        elif state is None or not state.attributes.get("supported_features", 0) & _EVALUATE_FEATURE:
            errors[CONF_CLASSIFIER_ENTITY] = "not_a_decision_model"
        else:
            data[CONF_CLASSIFIER_ENTITY] = entity
        if errors:
            return
    if kind != CLASSIFIER_AI_TASK:
        if not data.get(CONF_CLASSIFIER_URL, "").startswith(("http://", "https://")):
            errors[CONF_CLASSIFIER_URL] = "invalid_url"
            return
        if kind == CLASSIFIER_OPENAI and not data.get(CONF_CLASSIFIER_MODEL, "").strip():
            errors[CONF_CLASSIFIER_MODEL] = "no_model"
            return
    classifier = make_classifier(
        hass,
        kind,
        data.get(CONF_CLASSIFIER_URL, ""),
        data.get(CONF_CLASSIFIER_MODEL, ""),
        data.get(CONF_CLASSIFIER_API_KEY, ""),
        data.get(CONF_CLEF_FIELD, "question"),
        data.get(CONF_CLASSIFIER_ENTITY, ""),
    )
    try:
        await classifier.check()
    except Exception:  # noqa: BLE001
        errors["base"] = "cannot_connect"


def _switch_classifier(current: dict[str, Any], candidate: dict[str, Any]) -> None:
    """When the options change to a different classifier, drop the old one's endpoint
    (Jev fills in its own defaults, Clef's fields depend on whether a Cloudflare
    account ID is entered, and the decision model inherits its connection from the
    integration that registered it) and use the new one's measured request threshold,
    unless that threshold was changed on the same screen."""
    kind = candidate[CONF_CLASSIFIER]
    if kind == current[CONF_CLASSIFIER]:
        return
    if kind in (CLASSIFIER_JEV, CLASSIFIER_CLEF, CLASSIFIER_AI_TASK):
        keys = [CONF_CLASSIFIER_URL, CONF_CLASSIFIER_MODEL]
        if kind == CLASSIFIER_AI_TASK:
            keys.append(CONF_CLASSIFIER_API_KEY)  # never used: the entity brings its own
        for key in keys:
            if candidate.get(key) == current.get(key):
                candidate[key] = ""
    if (
        current[CONF_CLASSIFIER] == CLASSIFIER_AI_TASK
        and candidate.get(CONF_CLASSIFIER_ENTITY) == current.get(CONF_CLASSIFIER_ENTITY)
    ):
        candidate[CONF_CLASSIFIER_ENTITY] = ""  # leaving the decision-model backend
    defaults = CLASSIFIER_DEFAULTS.get(kind, {})
    if candidate[CONF_ADDRESS_THRESHOLD] == current[CONF_ADDRESS_THRESHOLD]:
        candidate[CONF_ADDRESS_THRESHOLD] = defaults.get(CONF_ADDRESS_THRESHOLD, DEFAULTS[CONF_ADDRESS_THRESHOLD])
    for key, value in defaults.items():
        if key != CONF_ADDRESS_THRESHOLD:
            candidate[key] = value


class SmartListeningConfigFlow(ConfigFlow, domain=DOMAIN):
    """Add a Smart Listening agent."""

    VERSION = 1

    def __init__(self) -> None:
        self._data: dict[str, Any] = {}

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return SmartListeningOptionsFlow()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """The agent half of the setup: who answers, and what to call them."""
        errors: dict[str, str] = {}
        if user_input is not None:
            _validate_basics(user_input, errors)
            if not errors:
                self._data = {**DEFAULTS, **user_input}
                return await self.async_step_gate()
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(
                    {
                        vol.Required(CONF_TARGET_AGENT): _AGENT,
                        vol.Required(CONF_NAMES): _TEXT,
                    }
                ),
                user_input or {},
            ),
            errors=errors,
        )

    async def async_step_gate(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """The gate half of the setup: how overheard speech is judged."""
        if user_input is not None:
            self._data[CONF_CLASSIFIER] = user_input[CONF_CLASSIFIER]
            if self._data[CONF_CLASSIFIER] == CLASSIFIER_NAME_ONLY:
                return self._create()
            return await self.async_step_classifier()
        return self.async_show_form(
            step_id="gate",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema({vol.Required(CONF_CLASSIFIER, default=CLASSIFIER_CLEF): _CLASSIFIER}),
                {CONF_CLASSIFIER: (user_input or {}).get(CONF_CLASSIFIER) or CLASSIFIER_CLEF},
            ),
        )

    async def async_step_classifier(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        kind = self._data[CONF_CLASSIFIER]
        if user_input is not None:
            candidate = {**self._data, **user_input}
            await _validate_classifier(self.hass, candidate, errors)
            if not errors:
                self._data = candidate
                return self._create()
        if kind == CLASSIFIER_AI_TASK and not _decision_models(self.hass):
            return self.async_abort(reason="no_decision_models")
        fields, suggested = _classifier_fields(kind, self.hass)
        return self.async_show_form(
            step_id="classifier",
            data_schema=self.add_suggested_values_to_schema(vol.Schema(fields), {**suggested, **(user_input or {})}),
            description_placeholders={"classifier": kind},
            errors=errors,
        )

    def _create(self) -> ConfigFlowResult:
        self._data.update(CLASSIFIER_DEFAULTS.get(self._data[CONF_CLASSIFIER], {}))
        title = parse_names(self._data[CONF_NAMES])[0]
        self._data[CONF_NAMES] = ", ".join(parse_names(self._data[CONF_NAMES]))
        return self.async_create_entry(title=title, data={}, options=self._data)


class SmartListeningOptionsFlow(OptionsFlow):
    """Change an agent's settings (the entry reloads; no restart needed).

    Configure opens on a menu that splits the settings the way the integration does:
    the agent (who answers forwarded requests) and the STT gate (how overheard speech
    is judged). The gate chains on to only the endpoint settings the chosen classifier
    actually needs. A decision model inherits its server, model and key from the
    integration that registered it, so that step is just the entity picker -- no URL
    or API key anywhere."""

    def __init__(self) -> None:
        self._data: dict[str, Any] = {}

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return self.async_show_menu(step_id="init", menu_options=["agent", "gate"])

    async def async_step_agent(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """The agent half of the settings: who answers, and what to call them."""
        errors: dict[str, str] = {}
        current = {**DEFAULTS, **self.config_entry.options}
        if user_input is not None:
            candidate = {**current, **user_input}
            _clear_omitted(user_input, candidate, (CONF_BACKUP_AGENT,))
            _validate_basics(candidate, errors)
            if not errors:
                return self._finish(candidate)
        return self.async_show_form(
            step_id="agent",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(
                    {
                        vol.Required(CONF_TARGET_AGENT): _AGENT,
                        vol.Optional(CONF_BACKUP_AGENT): _AGENT,
                        vol.Required(CONF_AGENT_TIMEOUT): _TIMEOUT,
                        vol.Required(CONF_NAMES): _TEXT,
                    }
                ),
                user_input or {
                    k: v for k, v in current.items() if not (k == CONF_BACKUP_AGENT and not v)
                },
            ),
            errors=errors,
        )

    async def async_step_gate(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """The gate half of the settings: how overheard speech is judged and transcribed."""
        errors: dict[str, str] = {}
        current = {**DEFAULTS, **self.config_entry.options}
        if user_input is not None:
            candidate = {**current, **user_input}
            _switch_classifier(current, candidate)
            _validate_stt(candidate, errors)
            if not errors:
                if candidate[CONF_CLASSIFIER] == CLASSIFIER_NAME_ONLY:
                    return self._finish(candidate)
                self._data = candidate
                return await self.async_step_classifier()
        return self.async_show_form(
            step_id="gate",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(
                    {
                        vol.Required(CONF_CLASSIFIER): _CLASSIFIER,
                        vol.Required(CONF_ADDRESS_THRESHOLD): _PROBABILITY,
                        vol.Required(CONF_WAKE_WORD_THRESHOLD): _PROBABILITY,
                        vol.Required(CONF_FOLLOWUP_THRESHOLD): _PROBABILITY,
                        vol.Required(CONF_FOLLOWUP_SECONDS): _SECONDS,
                        vol.Required(CONF_DECISION_LOG): _BOOL,
                        vol.Optional(CONF_STT_DELEGATE): _STT_ENGINE,
                        vol.Optional(CONF_STT_FALLBACK): _STT_ENGINE,
                    }
                ),
                user_input or current,
            ),
            errors=errors,
        )

    async def async_step_classifier(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        kind = self._data[CONF_CLASSIFIER]
        if user_input is not None:
            candidate = {**self._data, **user_input}
            _clear_omitted(
                user_input,
                candidate,
                (
                    CONF_CLASSIFIER_URL,
                    CONF_CLASSIFIER_ACCOUNT,
                    CONF_CLASSIFIER_MODEL,
                    CONF_CLASSIFIER_API_KEY,
                    CONF_CLASSIFIER_ENTITY,
                ),
            )
            await _validate_classifier(self.hass, candidate, errors)
            if not errors:
                return self._finish(candidate)
        if kind == CLASSIFIER_AI_TASK and not _decision_models(self.hass):
            return self.async_abort(reason="no_decision_models")
        fields, suggested = _classifier_fields(kind, self.hass, prefilled=self._data)
        return self.async_show_form(
            step_id="classifier",
            data_schema=self.add_suggested_values_to_schema(vol.Schema(fields), {**suggested, **(user_input or {})}),
            description_placeholders={"classifier": kind},
            errors=errors,
        )

    def _finish(self, candidate: dict[str, Any]) -> ConfigFlowResult:
        candidate[CONF_NAMES] = ", ".join(parse_names(candidate[CONF_NAMES]))
        return self.async_create_entry(data=candidate)
