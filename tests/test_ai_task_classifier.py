"""The decision-model connection (registered ai_task entities) and its config-flow picker."""
import asyncio
from types import SimpleNamespace

import pytest

import custom_components.smart_listening.classifier as cl
import custom_components.smart_listening.config_flow as cf
from custom_components.smart_listening.const import (
    CLASSIFIER_CLEF,
    CLASSIFIER_CLEF_CLOUD,
    CLASSIFIER_JEV,
    CLASSIFIER_NAME_ONLY,
    CLASSIFIER_OPENAI,
    CONF_ADDRESS_THRESHOLD,
    CONF_CLASSIFIER,
    CONF_CLASSIFIER_ACCOUNT,
    CONF_CLASSIFIER_API_KEY,
    CONF_CLASSIFIER_ENTITY,
    CONF_CLASSIFIER_MODEL,
    CONF_CLASSIFIER_URL,
    CONF_NAMES,
    CONF_TARGET_AGENT,
)


def _state(entity_id, name, features):
    return SimpleNamespace(entity_id=entity_id, name=name, attributes={"supported_features": features})


def _hass(reply=None, states=()):
    """A minimal hass: the service records calls and replies with a canned response."""
    calls: list[tuple] = []

    async def async_call(domain, service, data=None, **kwargs):
        calls.append((domain, service, data, kwargs))
        return reply

    return SimpleNamespace(
        services=SimpleNamespace(async_call=async_call),
        states=SimpleNamespace(
            async_all=lambda domain: [s for s in states if s.entity_id.split(".")[0] == domain],
            get=lambda entity_id: next((s for s in states if s.entity_id == entity_id), None),
        ),
    ), calls


DECIDER = _state("ai_task.decider", "Halogen decider", 10)  # EVALUATE set
IMG = _state("ai_task.img", "Image gen", 6)  # EVALUATE clear

NO_REPLY = {"answers": {"ok": {"type": "noul", "noul": 0.9}}}


def _choice_reply(**probs):
    return {"ms": 1, "answers": {"q2": {"type": "choice", "probabilities": dict(probs)}}}


@pytest.mark.asyncio
async def test_address_sends_instructions_and_parses_probabilities():
    hass, calls = _hass(reply=_choice_reply(yes=0.85, no=0.15), states=[DECIDER])
    c = cl.AITaskClassifier(hass, DECIDER.entity_id)
    rec = await c.address("hey jarvis what is the weather", "Jarvis")
    assert "error" not in rec
    assert rec["p"] == 0.85
    domain, service, data, kwargs = calls[0]
    assert (domain, service) == ("ai_task", "evaluate")
    assert kwargs == {"blocking": True, "return_response": True}
    assert data["entity_id"] == DECIDER.entity_id
    assert data["state"] == 'Transcript: "hey jarvis what is the weather"'
    qs = data["questions"]
    # kind question first (as measured on Clef), then the address question
    assert list(qs) == ["q3", "q2"]
    for q in qs.values():
        assert "instructions" in q and "question" not in q
    assert qs["q2"]["type"] == "choice"
    assert qs["q2"]["criteria"]["yes"].startswith("Yes, it is a request")


@pytest.mark.asyncio
async def test_reads_service_response_wrapper():
    inner = {"answers": {"f": {"type": "choice", "probabilities": {"followup": 0.9, "not": 0.1}}}}
    hass, calls = _hass(reply=SimpleNamespace(response=inner), states=[DECIDER])
    c = cl.AITaskClassifier(hass, DECIDER.entity_id)
    rec = await c.followup("Lights are off.", "Make it brighter please", "Jarvis")
    assert "error" not in rec
    assert rec["p"] == 0.9
    assert list(calls[0][2]["questions"]) == ["f"]


@pytest.mark.asyncio
async def test_noul_answers_map_to_probabilities():
    hass, _ = _hass(reply={"answers": {"ok": {"type": "noul", "noul": 0.94}}}, states=[DECIDER])
    c = cl.AITaskClassifier(hass, DECIDER.entity_id)
    rec = await c.ask("ok", {"ok": {"type": "noul", "question": "Is this a test?"}})
    assert rec["answers"] == {"ok": {"noul": 0.94}}


@pytest.mark.asyncio
async def test_check_probes_with_tiny_noul_question():
    hass, calls = _hass(reply={"answers": {"ok": {"type": "noul", "noul": 0.94}}}, states=[DECIDER])
    await cl.AITaskClassifier(hass, DECIDER.entity_id).check()  # must not raise
    assert calls[0][2]["questions"] == {"ok": {"type": "noul", "instructions": "Is this a test?"}}


@pytest.mark.asyncio
async def test_check_raises_when_entity_cannot_answer():
    hass, _ = _hass(reply={"answers": {}}, states=[DECIDER])
    with pytest.raises(ValueError, match="returned no answer"):
        await cl.AITaskClassifier(hass, DECIDER.entity_id).check()


@pytest.mark.asyncio
async def test_service_failure_is_an_error_not_a_crash():
    async def boom(*args, **kwargs):
        raise ValueError("entity not available")

    hass = SimpleNamespace(services=SimpleNamespace(async_call=boom))
    rec = await cl.AITaskClassifier(hass, "ai_task.x").ask("ok", {"ok": {"type": "noul", "question": "q"}})
    assert "ValueError" in rec["error"]


@pytest.mark.asyncio
async def test_slow_entity_times_out(monkeypatch):
    monkeypatch.setattr(cl, "CLASSIFIER_TIMEOUT", 0.05)

    async def slow(domain, service, data=None, **kwargs):
        await asyncio.sleep(0.5)
        return {}

    hass = SimpleNamespace(services=SimpleNamespace(async_call=slow))
    rec = await cl.AITaskClassifier(hass, "ai_task.x").address("hello", "Jarvis")
    assert "timed out" in rec["error"]


# --- the decision model is a connection source for the Clef-family types only ---


def test_make_classifier_routes_only_clef_family_through_the_entity():
    # a stored decision model routes the Clef-family types through the ai_task entity
    for kind in (CLASSIFIER_CLEF, CLASSIFIER_CLEF_CLOUD):
        c = cl.make_classifier(None, kind, "", "", "", entity_id=DECIDER.entity_id)
        assert isinstance(c, cl.AITaskClassifier)
        assert c.entity_id == DECIDER.entity_id
    # without one, or for a type that cannot carry one, it is the plain endpoint backend
    assert isinstance(cl.make_classifier(None, CLASSIFIER_CLEF, "http://x/v1/systemone", "clef", ""), cl.ClefClassifier)
    jev = cl.make_classifier(None, CLASSIFIER_JEV, "http://x", "jev-1.14.0", "k", entity_id=DECIDER.entity_id)
    assert isinstance(jev, cl.JevClassifier) and not isinstance(jev, cl.AITaskClassifier)
    openai = cl.make_classifier(None, CLASSIFIER_OPENAI, "http://x/v1", "m", "", entity_id=DECIDER.entity_id)
    assert isinstance(openai, cl.OpenAIClassifier)
    assert cl.make_classifier(None, CLASSIFIER_NAME_ONLY, "", "", "") is None


def test_picker_lists_only_evaluate_capable_entities():
    states = [
        IMG,
        _state("ai_task.plain", "Plain task", 0),
        DECIDER,
        _state("ai_task.z_unnamed", "", 8),  # EVALUATE, no friendly name
    ]
    hass = SimpleNamespace(states=SimpleNamespace(async_all=lambda domain: states))
    assert cf._decision_models(hass) == [
        {"value": "ai_task.decider", "label": "Halogen decider"},
        {"value": "ai_task.z_unnamed", "label": "ai_task.z_unnamed"},
    ]


def test_connection_choice_appears_only_with_a_capable_entity():
    empty, _ = _hass(states=[])
    assert cf._connection_options(empty) == [cf.CONNECTION_MANUAL]
    full, _ = _hass(states=[DECIDER])
    assert cf._connection_options(full) == [cf.CONNECTION_MANUAL, cf.CONNECTION_DECISION_MODEL]
    # a stored pick keeps the choice on the screen even while the entity is unavailable
    assert cf._connection_options(empty, stored_entity="ai_task.gone") == [
        cf.CONNECTION_MANUAL,
        cf.CONNECTION_DECISION_MODEL,
    ]


# --- validation follows the chosen connection ---


@pytest.mark.asyncio
async def test_validate_rejects_an_entity_without_the_evaluate_feature():
    hass, _ = _hass(states=[DECIDER, IMG])
    errors = {}
    await cf._validate_classifier(hass, {CONF_CLASSIFIER: CLASSIFIER_CLEF, CONF_CLASSIFIER_ENTITY: IMG.entity_id}, errors)
    assert errors == {CONF_CLASSIFIER_ENTITY: "not_a_decision_model"}


@pytest.mark.asyncio
async def test_valid_entity_clears_endpoint_fields_and_probes_via_the_service():
    hass, calls = _hass(reply=NO_REPLY, states=[DECIDER])
    errors = {}
    data = {
        CONF_CLASSIFIER: CLASSIFIER_CLEF,
        CONF_CLASSIFIER_URL: "http://leftover/v1/systemone",
        CONF_CLASSIFIER_MODEL: "clef",
        CONF_CLASSIFIER_API_KEY: "k",
        CONF_CLASSIFIER_ACCOUNT: "a",
        CONF_CLASSIFIER_ENTITY: f" {DECIDER.entity_id} ",
    }
    await cf._validate_classifier(hass, data, errors)
    assert not errors
    assert data[CONF_CLASSIFIER_ENTITY] == DECIDER.entity_id  # stored stripped
    # the entity brings its own connection; the leftover endpoint details go away
    for key in (CONF_CLASSIFIER_URL, CONF_CLASSIFIER_MODEL, CONF_CLASSIFIER_API_KEY, CONF_CLASSIFIER_ACCOUNT):
        assert data[key] == ""
    # the probe went through the service, not the network
    assert calls and calls[-1][0] == "ai_task"


@pytest.mark.asyncio
async def test_entity_is_ignored_for_types_that_cannot_carry_one():
    hass, _ = _hass(states=[DECIDER])
    errors = {}
    data = {CONF_CLASSIFIER: CLASSIFIER_JEV, CONF_CLASSIFIER_ENTITY: DECIDER.entity_id}
    await cf._validate_classifier(hass, data, errors)
    # Jev cannot carry an ai_task entity: it drops it and validates as a manual connection
    assert data[CONF_CLASSIFIER_ENTITY] == ""
    assert errors == {CONF_CLASSIFIER_API_KEY: "no_api_key"}


@pytest.mark.asyncio
async def test_manual_connection_still_needs_a_url():
    hass, _ = _hass(states=[])
    errors = {}
    await cf._validate_classifier(hass, {CONF_CLASSIFIER: CLASSIFIER_CLEF}, errors)
    assert errors == {CONF_CLASSIFIER_URL: "invalid_url"}


def test_switch_classifier_clears_endpoint_fields_for_self_filling_types():
    current = {
        CONF_CLASSIFIER: CLASSIFIER_CLEF,
        CONF_CLASSIFIER_URL: "http://x/v1/systemone",
        CONF_CLASSIFIER_MODEL: "clef",
        CONF_CLASSIFIER_API_KEY: "***",
        CONF_CLASSIFIER_ENTITY: "",
        CONF_ADDRESS_THRESHOLD: 0.5,
    }
    cand = {**current, CONF_CLASSIFIER: CLASSIFIER_JEV}
    cf._switch_classifier(current, cand)
    assert cand[CONF_CLASSIFIER_URL] == ""
    assert cand[CONF_CLASSIFIER_MODEL] == ""


def test_leaving_a_clef_type_for_a_non_capable_one_drops_the_entity():
    current = {
        CONF_CLASSIFIER: CLASSIFIER_CLEF,
        CONF_CLASSIFIER_URL: "",
        CONF_CLASSIFIER_MODEL: "",
        CONF_CLASSIFIER_API_KEY: "",
        CONF_CLASSIFIER_ENTITY: DECIDER.entity_id,
        CONF_ADDRESS_THRESHOLD: 0.5,
    }
    cand = {**current, CONF_CLASSIFIER: CLASSIFIER_JEV}
    cf._switch_classifier(current, cand)
    assert cand[CONF_CLASSIFIER_ENTITY] == ""


def test_switching_between_clef_types_keeps_the_entity():
    current = {
        CONF_CLASSIFIER: CLASSIFIER_CLEF,
        CONF_CLASSIFIER_URL: "",
        CONF_CLASSIFIER_MODEL: "",
        CONF_CLASSIFIER_API_KEY: "",
        CONF_CLASSIFIER_ENTITY: DECIDER.entity_id,
        CONF_ADDRESS_THRESHOLD: 0.5,
    }
    cand = {**current, CONF_CLASSIFIER: CLASSIFIER_CLEF_CLOUD}
    cf._switch_classifier(current, cand)
    assert cand[CONF_CLASSIFIER_ENTITY] == DECIDER.entity_id


# --- the flows: general settings, then where the connection comes from, then its fields ---


def _capture(flow):
    """Record what the flow would show the user instead of building HA results."""
    seen: dict = {}

    def show(**kw):
        seen["form"] = kw
        return {"type": "form", **kw}

    def create(data=None, title=None, **kwargs):
        seen["entry"] = {"title": title, "data": data, **kwargs}
        return {"type": "create_entry"}

    def abort(reason=None, **kw):
        seen["abort"] = reason
        return {"type": "abort"}

    flow.async_show_form = show
    flow.async_create_entry = create
    flow.async_abort = abort
    return seen


def _field_names(schema):
    """Field names of a schema (or of the raw fields dict a helper returned)."""
    items = schema.schema if hasattr(schema, "schema") else schema
    return {getattr(key, "schema", key) for key in items}


def _options_flow(options, states=(DECIDER,)):
    hass, _calls = _hass(reply=NO_REPLY, states=list(states))

    class _Flow(cf.SmartListeningOptionsFlow):
        """The real options flow with config_entry stubbed (it is a read-only property)."""

        @property
        def config_entry(self):
            return SimpleNamespace(options=dict(options))

    flow = _Flow()
    flow.hass = hass
    return flow, _capture(flow), hass


def _setup_flow(states=(DECIDER,)):
    hass, _calls = _hass(reply=NO_REPLY, states=list(states))
    flow = cf.SmartListeningConfigFlow()
    flow.hass = hass
    return flow, _capture(flow), hass


def test_general_options_step_offers_no_endpoint_fields():
    """The URL / model / API key / entity fields are not on the general screen at all."""
    flow, seen, _ = _options_flow({CONF_CLASSIFIER: CLASSIFIER_CLEF, CONF_CLASSIFIER_URL: "http://x/v1/systemone"})
    asyncio.run(flow.async_step_init(None))
    names = _field_names(seen["form"]["data_schema"])
    assert CONF_CLASSIFIER in names  # the picker stays
    for gone in (CONF_CLASSIFIER_URL, CONF_CLASSIFIER_MODEL, CONF_CLASSIFIER_API_KEY, CONF_CLASSIFIER_ENTITY):
        assert gone not in names


def test_setup_clef_asks_where_the_connection_comes_from_then_picks_the_entity():
    flow, seen, _ = _setup_flow()
    asyncio.run(
        flow.async_step_user(
            {CONF_TARGET_AGENT: "conversation.main", CONF_NAMES: "Nova", CONF_CLASSIFIER: CLASSIFIER_CLEF}
        )
    )
    assert seen["form"]["step_id"] == "connection"
    assert _field_names(seen["form"]["data_schema"]) == {cf.CONF_CONNECTION}

    asyncio.run(flow.async_step_connection({cf.CONF_CONNECTION: cf.CONNECTION_DECISION_MODEL}))
    assert seen["form"]["step_id"] == "entity"
    assert _field_names(seen["form"]["data_schema"]) == {CONF_CLASSIFIER_ENTITY}

    result = asyncio.run(flow.async_step_entity({CONF_CLASSIFIER_ENTITY: DECIDER.entity_id}))
    assert result["type"] == "create_entry"
    stored = seen["entry"]["options"]
    assert stored[CONF_CLASSIFIER_ENTITY] == DECIDER.entity_id
    assert not stored[CONF_CLASSIFIER_URL] and not stored[CONF_CLASSIFIER_MODEL]
    assert stored[CONF_ADDRESS_THRESHOLD] == 0.5  # the Clef defaults apply to the connection too


def test_options_change_to_a_decision_model_walks_the_same_steps():
    options = {
        CONF_CLASSIFIER: CLASSIFIER_CLEF,
        CONF_CLASSIFIER_URL: "http://stored/v1/systemone",
        CONF_CLASSIFIER_MODEL: "clef",
        CONF_NAMES: "Nova",
        CONF_TARGET_AGENT: "conversation.main",
    }
    flow, seen, _ = _options_flow(options)
    change = {
        CONF_TARGET_AGENT: "conversation.main",
        CONF_NAMES: "Nova",
        CONF_CLASSIFIER: CLASSIFIER_CLEF_CLOUD,
    }
    asyncio.run(flow.async_step_init(change))
    # a Clef-family type change goes through the connection step
    assert seen["form"]["step_id"] == "connection"

    asyncio.run(flow.async_step_connection({cf.CONF_CONNECTION: cf.CONNECTION_DECISION_MODEL}))
    assert seen["form"]["step_id"] == "entity"

    result = asyncio.run(flow.async_step_entity({CONF_CLASSIFIER_ENTITY: DECIDER.entity_id}))
    assert result["type"] == "create_entry"
    stored = seen["entry"]["data"]
    assert stored[CONF_CLASSIFIER] == CLASSIFIER_CLEF_CLOUD
    assert stored[CONF_CLASSIFIER_ENTITY] == DECIDER.entity_id
    # the old manual endpoint is gone; the entity owns the connection now
    assert stored[CONF_CLASSIFIER_URL] == "" and stored[CONF_CLASSIFIER_MODEL] == ""


def test_manual_connection_goes_straight_to_the_endpoint_fields():
    flow, seen, _ = _setup_flow(states=[])  # no decision model registered at all
    asyncio.run(
        flow.async_step_user(
            {CONF_TARGET_AGENT: "conversation.main", CONF_NAMES: "Nova", CONF_CLASSIFIER: CLASSIFIER_CLEF}
        )
    )
    assert seen["form"]["step_id"] == "connection"
    assert _field_names(seen["form"]["data_schema"]) == {cf.CONF_CONNECTION}  # manual is the only choice

    asyncio.run(flow.async_step_connection({cf.CONF_CONNECTION: cf.CONNECTION_MANUAL}))
    assert seen["form"]["step_id"] == "endpoint"
    names = _field_names(seen["form"]["data_schema"])
    assert names == {CONF_CLASSIFIER_URL, CONF_CLASSIFIER_MODEL}  # no entity picker, no key for Clef

    # an empty submission comes back with the URL error
    asyncio.run(flow.async_step_endpoint({}))
    assert seen["form"]["step_id"] == "endpoint"
    assert seen["form"]["errors"] == {CONF_CLASSIFIER_URL: "invalid_url"}


def test_jev_skips_the_connection_step_entirely():
    flow, seen, _ = _setup_flow()
    asyncio.run(
        flow.async_step_user(
            {CONF_TARGET_AGENT: "conversation.main", CONF_NAMES: "Nova", CONF_CLASSIFIER: CLASSIFIER_JEV}
        )
    )
    assert seen["form"]["step_id"] == "endpoint"  # no connection question for Jev
    names = _field_names(seen["form"]["data_schema"])
    assert names == {CONF_CLASSIFIER_URL, CONF_CLASSIFIER_MODEL, CONF_CLASSIFIER_API_KEY}


def test_clef_cloud_manual_connection_asks_for_account_and_key_not_url():
    fields, suggested = cf._classifier_fields(CLASSIFIER_CLEF_CLOUD, None, prefilled={})
    assert _field_names(fields) == {CONF_CLASSIFIER_ACCOUNT, CONF_CLASSIFIER_API_KEY, CONF_CLASSIFIER_MODEL}
    assert suggested[CONF_CLASSIFIER_MODEL]  # clef, pre-filled


def test_classifier_fields_prefill_the_stored_values():
    _fields, suggested = cf._classifier_fields(
        CLASSIFIER_CLEF, None, prefilled={CONF_CLASSIFIER_URL: "http://stored/v1/systemone", CONF_CLASSIFIER_MODEL: "clef"}
    )
    assert suggested[CONF_CLASSIFIER_URL] == "http://stored/v1/systemone"
    assert suggested[CONF_CLASSIFIER_MODEL] == "clef"
    _fields, suggested = cf._classifier_fields(CLASSIFIER_JEV, None, prefilled={})
    assert suggested[CONF_CLASSIFIER_URL].startswith("http")  # Jev's defaults, for a fresh setup


def test_entity_step_keeps_a_stored_pick_even_when_the_entity_is_gone():
    hass, _ = _hass(states=[])
    fields, suggested = cf._entity_fields(hass, stored="ai_task.gone")
    config = next(iter(fields.values())).config  # HA keeps selector configs as a dict or an object
    options = config["options"] if isinstance(config, dict) else config.options
    assert {"value": "ai_task.gone", "label": "ai_task.gone"} in options
    assert suggested[CONF_CLASSIFIER_ENTITY] == "ai_task.gone"