"""Config and options flow for Smart Listening.

One entry per assistant: the conversation agent that answers, the names it answers to,
and how overheard speech is judged.
"""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowHandler
from homeassistant.helpers import selector

try:  # ai_task is a core building block (Home Assistant 2026.11+); its entities that can
    # evaluate questions are the "decision models" the picker below offers.
    from homeassistant.components.ai_task.const import AITaskEntityFeature

    _EVALUATE_FEATURE = int(AITaskEntityFeature.EVALUATE)
except ImportError:  # older Home Assistant: the constant's known value
    _EVALUATE_FEATURE = 8

from .classifier import make_classifier
from .const import (
    CLASSIFIER_CLEF,
    CLASSIFIER_CLEF_CLOUD,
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
    CONF_PREFER_LOCAL,
    CONF_CLASSIFIER,
    CONF_CLASSIFIER_ACCOUNT,
    CONF_CLASSIFIER_API_KEY,
    CONF_CLASSIFIER_ENTITY,
    CONF_CLASSIFIER_MODEL,
    CONF_CLASSIFIER_URL,
    CONF_CLEF_FIELD,
    CONF_DECISION_LOG,
    CONF_FOLLOWUP_SECONDS,
    CONF_NAME_PAUSE,
    CONF_FOLLOWUP_THRESHOLD,
    CONF_KEEP_LISTENING,
    CONF_REPLY_SCRIPT,
    CONF_NAMES,
    CONF_TARGET_AGENT,
    CONF_WAKE_WORD_THRESHOLD,
    DECISION_MODEL_CAPABLE,
    DEFAULTS,
    DOMAIN,
    JEV_MODEL,
    JEV_URL,
)
from .conversation import parse_names

_AGENT = selector.EntitySelector(selector.EntitySelectorConfig(domain="conversation"))
_SCRIPT = selector.EntitySelector(selector.EntitySelectorConfig(domain="script"))
_TEXT = selector.TextSelector()
_URL = selector.TextSelector(selector.TextSelectorConfig(type=selector.TextSelectorType.URL))
_PASSWORD = selector.TextSelector(selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD))
_CLASSIFIER = selector.SelectSelector(
    selector.SelectSelectorConfig(
        options=CLASSIFIERS, translation_key="classifier", mode=selector.SelectSelectorMode.LIST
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
_PAUSE = selector.NumberSelector(
    selector.NumberSelectorConfig(
        min=0, max=2000, step=50, unit_of_measurement="ms", mode=selector.NumberSelectorMode.BOX
    )
)
_TIMEOUT = selector.NumberSelector(
    selector.NumberSelectorConfig(
        min=5, max=300, step=1, unit_of_measurement="s", mode=selector.NumberSelectorMode.BOX
    )
)
_BOOL = selector.BooleanSelector()


def _decision_models(hass) -> list[dict[str, str]]:
    """The registered decision models: ai_task entities that can evaluate questions.

    Offered as dropdown options (value = entity id, label = friendly name), the same way
    Home Assistant's own AI task pickers list them."""
    return [
        {"value": state.entity_id, "label": state.name or state.entity_id}
        for state in sorted(hass.states.async_all("ai_task"), key=lambda s: s.entity_id)
        if state.attributes.get("supported_features", 0) & _EVALUATE_FEATURE
    ]


# Where a Clef-family classifier gets its connection from. A decision model is an
# optional registered ai_task entity that answers the questions instead of a manually
# entered endpoint; "manual" keeps the usual URL / model / key fields.
CONNECTION_MANUAL = "manual"
CONNECTION_DECISION_MODEL = "decision_model"
CONF_CONNECTION = "classifier_connection"


def _connection_selector(options: list[str]) -> selector.SelectSelector:
    return selector.SelectSelector(
        selector.SelectSelectorConfig(
            options=options, translation_key="connection", mode=selector.SelectSelectorMode.LIST
        )
    )


def _connection_options(hass, stored_entity: str = "") -> list[str]:
    """The connection choices actually offered for this setup.

    The decision-model choice only appears when at least one capable entity is
    registered (or one is already stored, so an entry is never stranded without its
    connection)."""
    options = [CONNECTION_MANUAL]
    if stored_entity or _decision_models(hass):
        options.append(CONNECTION_DECISION_MODEL)
    return options


def _validate_basics(data: dict[str, Any], errors: dict[str, str]) -> None:
    if not parse_names(data.get(CONF_NAMES)):
        errors[CONF_NAMES] = "no_names"
    if data.get(CONF_TARGET_AGENT, "").startswith("conversation.smart_listening"):
        errors[CONF_TARGET_AGENT] = "target_is_self"
    if (data.get(CONF_BACKUP_AGENT) or "").startswith("conversation.smart_listening"):
        errors[CONF_BACKUP_AGENT] = "backup_is_self"


def _clear_omitted(user_input: dict[str, Any], candidate: dict[str, Any], keys: tuple[str, ...]) -> None:
    """An optional field left empty is left out of the form's data: clear it."""
    for key in keys:
        if key not in user_input:
            candidate[key] = ""


def _entity_fields(hass, stored: str = "") -> tuple[dict[Any, Any], dict[str, Any]]:
    """The decision-model picker step: one dropdown of the registered ai_task entities.

    The entity's integration owns its server, model and key, so there is nothing
    else to configure. ``stored`` keeps an entry's current pick visible even while the
    entity is unavailable, so reopening the step never loses the selection."""
    options = _decision_models(hass)
    if stored and stored not in [option["value"] for option in options]:
        options.append({"value": stored, "label": stored})
    return (
        {
            vol.Required(CONF_CLASSIFIER_ENTITY): selector.SelectSelector(
                selector.SelectSelectorConfig(options=options, mode=selector.SelectSelectorMode.DROPDOWN)
            )
        },
        {CONF_CLASSIFIER_ENTITY: stored},
    )


def _classifier_fields(
    kind: str, hass, prefilled: dict[str, Any] | None = None
) -> tuple[dict[Any, Any], dict[str, Any]]:
    """The endpoint settings a manually connected classifier backend needs, as
    (schema fields, suggestions).

    Only the selected backend's fields are ever shown: a direct HTTP backend (Clef,
    Jev, Clef on Cloudflare, OpenAI-compatible) is given its URL, model and key here.
    ``prefilled`` seeds the suggestions with an entry's stored values (options flow);
    the setup flow passes nothing and gets each backend's defaults instead."""
    prefilled = prefilled or {}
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
    if kind == CLASSIFIER_CLEF_CLOUD:
        return (
            {
                vol.Required(CONF_CLASSIFIER_ACCOUNT): _TEXT,
                vol.Required(CONF_CLASSIFIER_API_KEY): _PASSWORD,
                vol.Required(CONF_CLASSIFIER_MODEL): _TEXT,
            },
            {
                CONF_CLASSIFIER_ACCOUNT: prefilled.get(CONF_CLASSIFIER_ACCOUNT, ""),
                CONF_CLASSIFIER_API_KEY: prefilled.get(CONF_CLASSIFIER_API_KEY, ""),
                CONF_CLASSIFIER_MODEL: prefilled.get(CONF_CLASSIFIER_MODEL) or CLEF_CLOUD_MODEL,
            },
        )
    if kind == CLASSIFIER_CLEF:
        return (
            {
                vol.Required(CONF_CLASSIFIER_URL): _URL,
                vol.Optional(CONF_CLASSIFIER_MODEL): _TEXT,
            },
            {
                CONF_CLASSIFIER_URL: prefilled.get(CONF_CLASSIFIER_URL, ""),
                CONF_CLASSIFIER_MODEL: prefilled.get(CONF_CLASSIFIER_MODEL) or "clef",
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
    """Check the classifier settings and probe the connection that will actually be used.

    A stored decision model (a registered ai_task entity with the evaluate feature)
    answers a Clef-family backend's questions instead of its endpoint: the registering
    integration owns the server, model and key, so those fields are cleared rather than
    validated. Every other setup is checked as a manual connection."""
    kind = data.get(CONF_CLASSIFIER, CLASSIFIER_NAME_ONLY)
    if kind == CLASSIFIER_NAME_ONLY:
        return
    entity = data.get(CONF_CLASSIFIER_ENTITY, "").strip()
    if entity and kind in DECISION_MODEL_CAPABLE:
        state = hass.states.get(entity)
        if state is None or not state.attributes.get("supported_features", 0) & _EVALUATE_FEATURE:
            errors[CONF_CLASSIFIER_ENTITY] = "not_a_decision_model"
            return
        data[CONF_CLASSIFIER_ENTITY] = entity
        # The entity brings its own connection; never keep endpoint details around unused.
        for key in (
            CONF_CLASSIFIER_URL,
            CONF_CLASSIFIER_MODEL,
            CONF_CLASSIFIER_API_KEY,
            CONF_CLASSIFIER_ACCOUNT,
        ):
            data[key] = ""
    else:
        data[CONF_CLASSIFIER_ENTITY] = ""  # manual connection (or a type that cannot carry one)
        if kind == CLASSIFIER_CLEF_CLOUD:
            account = data.get(CONF_CLASSIFIER_ACCOUNT, "").strip()
            model = data.get(CONF_CLASSIFIER_MODEL, "").strip() or CLEF_CLOUD_MODEL
            if not account:
                errors[CONF_CLASSIFIER_ACCOUNT] = "no_account"
                return
            if model not in CLEF_CLOUD_MODELS:
                errors[CONF_CLASSIFIER_MODEL] = "invalid_clef_model"
                return
            if not data.get(CONF_CLASSIFIER_API_KEY, "").strip():
                errors[CONF_CLASSIFIER_API_KEY] = "no_api_key"
                return
            data[CONF_CLASSIFIER_ACCOUNT] = account
            data[CONF_CLASSIFIER_MODEL] = model
            data[CONF_CLASSIFIER_URL] = CLEF_CLOUD_URL.format(account=account, model=model)
        if kind == CLASSIFIER_JEV:
            data.setdefault(CONF_CLASSIFIER_URL, "")
            data[CONF_CLASSIFIER_URL] = data[CONF_CLASSIFIER_URL] or JEV_URL
            data[CONF_CLASSIFIER_MODEL] = data.get(CONF_CLASSIFIER_MODEL) or JEV_MODEL
            if not data.get(CONF_CLASSIFIER_API_KEY, "").strip():
                errors[CONF_CLASSIFIER_API_KEY] = "no_api_key"
                return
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
    (Jev and Clef on Cloudflare fill in their own), drop a stored decision model when
    the new type cannot carry one, and use the new one's measured request threshold,
    unless that threshold was changed on the same screen."""
    kind = candidate[CONF_CLASSIFIER]
    if kind == current[CONF_CLASSIFIER]:
        return
    if kind in (CLASSIFIER_JEV, CLASSIFIER_CLEF_CLOUD):
        for key in (CONF_CLASSIFIER_URL, CONF_CLASSIFIER_MODEL):
            if candidate.get(key) == current.get(key):
                candidate[key] = ""
    if kind not in DECISION_MODEL_CAPABLE:
        candidate[CONF_CLASSIFIER_ENTITY] = ""  # this type cannot carry a decision model
    defaults = CLASSIFIER_DEFAULTS.get(kind, {})
    if candidate[CONF_ADDRESS_THRESHOLD] == current[CONF_ADDRESS_THRESHOLD]:
        candidate[CONF_ADDRESS_THRESHOLD] = defaults.get(CONF_ADDRESS_THRESHOLD, DEFAULTS[CONF_ADDRESS_THRESHOLD])
    for key, value in defaults.items():
        if key != CONF_ADDRESS_THRESHOLD:
            candidate[key] = value


class _ClassifierSteps(FlowHandler):
    """The classifier connection steps shared by both flows.

    After the backend type is chosen, a Clef-family type asks where its connection
    comes from -- a registered decision model, or manual details -- while Jev and the
    OpenAI-compatible backend go straight to their endpoint fields (their question
    shapes cannot travel through an ai_task entity). The two flows differ only in
    ``_commit``, which stores the finished settings."""

    hass: Any
    config_entry: Any

    def _commit(self, candidate: dict[str, Any]) -> ConfigFlowResult:  # pragma: no cover
        raise NotImplementedError

    async def async_step_connection(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            if user_input.get(CONF_CONNECTION) == CONNECTION_DECISION_MODEL:
                return await self.async_step_entity()
            # Manual: never route through a decision model stored from before.
            self._data = {**self._data, CONF_CLASSIFIER_ENTITY: ""}
            return await self.async_step_endpoint()
        stored = self._data.get(CONF_CLASSIFIER_ENTITY, "")
        return self.async_show_form(
            step_id="connection",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(
                    {vol.Required(CONF_CONNECTION): _connection_selector(_connection_options(self.hass, stored))}
                ),
                {CONF_CONNECTION: CONNECTION_DECISION_MODEL if stored else CONNECTION_MANUAL},
            ),
            description_placeholders={"classifier": self._data[CONF_CLASSIFIER]},
            errors=errors,
        )

    async def async_step_entity(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            candidate = {**self._data, **user_input}
            await _validate_classifier(self.hass, candidate, errors)
            if not errors:
                return self._commit(candidate)
        fields, suggested = _entity_fields(self.hass, self._data.get(CONF_CLASSIFIER_ENTITY, ""))
        return self.async_show_form(
            step_id="entity",
            data_schema=self.add_suggested_values_to_schema(vol.Schema(fields), {**suggested, **(user_input or {})}),
            description_placeholders={"classifier": self._data[CONF_CLASSIFIER]},
            errors=errors,
        )

    async def async_step_endpoint(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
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
                    CONF_CLASSIFIER_ENTITY,  # a manual connection never keeps a stored entity
                ),
            )
            await _validate_classifier(self.hass, candidate, errors)
            if not errors:
                return self._commit(candidate)
        fields, suggested = _classifier_fields(kind, self.hass, prefilled=self._data)
        return self.async_show_form(
            step_id="endpoint",
            data_schema=self.add_suggested_values_to_schema(vol.Schema(fields), {**suggested, **(user_input or {})}),
            description_placeholders={"classifier": kind},
            errors=errors,
        )


class SmartListeningConfigFlow(_ClassifierSteps, ConfigFlow, domain=DOMAIN):
    """Add a Smart Listening agent."""

    VERSION = 1

    def __init__(self) -> None:
        self._data: dict[str, Any] = {}

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return SmartListeningOptionsFlow()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            _validate_basics(user_input, errors)
            if not errors:
                self._data = {**DEFAULTS, **user_input}
                kind = user_input[CONF_CLASSIFIER]
                if kind == CLASSIFIER_NAME_ONLY:
                    return self._commit(self._data)
                if kind in DECISION_MODEL_CAPABLE:
                    return await self.async_step_connection()
                return await self.async_step_endpoint()
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(
                    {
                        vol.Required(CONF_TARGET_AGENT): _AGENT,
                        vol.Required(CONF_NAMES): _TEXT,
                        vol.Required(CONF_CLASSIFIER, default=CLASSIFIER_CLEF): _CLASSIFIER,
                    }
                ),
                user_input or {},
            ),
            errors=errors,
        )

    def _commit(self, candidate: dict[str, Any]) -> ConfigFlowResult:
        self._data = candidate
        self._data.update(CLASSIFIER_DEFAULTS.get(self._data[CONF_CLASSIFIER], {}))
        title = parse_names(self._data[CONF_NAMES])[0]
        self._data[CONF_NAMES] = ", ".join(parse_names(self._data[CONF_NAMES]))
        return self.async_create_entry(title=title, data={}, options=self._data)


class SmartListeningOptionsFlow(_ClassifierSteps, OptionsFlow):
    """Change an agent's settings (the entry reloads; no restart needed).

    The steps mirror the setup flow: the general settings first, then -- for a
    Clef-family classifier -- where its connection comes from, then only that
    connection's own fields. A decision model's server, model and key belong to the
    integration that registered it, so its step is just the entity picker."""

    def __init__(self) -> None:
        self._data: dict[str, Any] = {}

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        current = {**DEFAULTS, **self.config_entry.options}
        if user_input is not None:
            candidate = {**current, **user_input}
            _clear_omitted(user_input, candidate, (CONF_BACKUP_AGENT, CONF_REPLY_SCRIPT))
            _switch_classifier(current, candidate)
            _validate_basics(candidate, errors)
            if not errors:
                kind = candidate[CONF_CLASSIFIER]
                if kind == CLASSIFIER_NAME_ONLY:
                    return self._commit(candidate)
                self._data = candidate
                if kind in DECISION_MODEL_CAPABLE:
                    return await self.async_step_connection()
                return await self.async_step_endpoint()
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(
                    {
                        vol.Required(CONF_TARGET_AGENT): _AGENT,
                        vol.Optional(CONF_BACKUP_AGENT): _AGENT,
                        vol.Required(CONF_PREFER_LOCAL): _BOOL,
                        vol.Required(CONF_AGENT_TIMEOUT): _TIMEOUT,
                        vol.Required(CONF_NAMES): _TEXT,
                        vol.Required(CONF_CLASSIFIER): _CLASSIFIER,
                        vol.Required(CONF_ADDRESS_THRESHOLD): _PROBABILITY,
                        vol.Required(CONF_WAKE_WORD_THRESHOLD): _PROBABILITY,
                        vol.Required(CONF_FOLLOWUP_THRESHOLD): _PROBABILITY,
                        vol.Required(CONF_FOLLOWUP_SECONDS): _SECONDS,
                        vol.Required(CONF_KEEP_LISTENING): _BOOL,
                        vol.Required(CONF_NAME_PAUSE): _PAUSE,
                        vol.Optional(CONF_REPLY_SCRIPT): _SCRIPT,
                        vol.Required(CONF_DECISION_LOG): _BOOL,
                    }
                ),
                user_input or {
                    k: v for k, v in current.items() if not (k in (CONF_BACKUP_AGENT, CONF_REPLY_SCRIPT) and not v)
                },
            ),
            errors=errors,
        )

    def _commit(self, candidate: dict[str, Any]) -> ConfigFlowResult:
        candidate[CONF_NAMES] = ", ".join(parse_names(candidate[CONF_NAMES]))
        return self.async_create_entry(data=candidate)
