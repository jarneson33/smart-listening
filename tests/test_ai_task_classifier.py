"""The decision-model classifier (registered ai_task entities) and its config-flow picker."""
import asyncio
from types import SimpleNamespace

import pytest

import custom_components.smart_listening.classifier as cl
import custom_components.smart_listening.config_flow as cf
from custom_components.smart_listening.const import (
    CLASSIFIER_AI_TASK,
    CLASSIFIER_CLEF,
    CLASSIFIER_JEV,
    CLASSIFIER_NAME_ONLY,
    CONF_ADDRESS_THRESHOLD,
    CONF_AGENT_TIMEOUT,
    CONF_BACKUP_AGENT,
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
    CONF_TARGET_AGENT,
    CONF_WAKE_WORD_THRESHOLD,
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


def test_make_classifier_returns_ai_task_only_for_the_entity_backend():
    c = cl.make_classifier(None, CLASSIFIER_AI_TASK, "", "", "", entity_id="ai_task.decider")
    assert isinstance(c, cl.AITaskClassifier)
    assert c.entity_id == "ai_task.decider"
    assert cl.make_classifier(None, CLASSIFIER_CLEF, "http://x/v1/systemone", "clef", "") is not None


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


@pytest.mark.asyncio
async def test_validate_requires_a_registered_decision_model():
    hass, calls = _hass(reply={"answers": {"ok": {"noul": 0.9}}}, states=[DECIDER, IMG])

    errors = {}
    await cf._validate_classifier(hass, {CONF_CLASSIFIER: CLASSIFIER_AI_TASK}, errors)
    assert errors == {CONF_CLASSIFIER_ENTITY: "no_entity"}

    errors = {}
    await cf._validate_classifier(
        hass, {CONF_CLASSIFIER: CLASSIFIER_AI_TASK, CONF_CLASSIFIER_ENTITY: IMG.entity_id}, errors
    )
    assert errors == {CONF_CLASSIFIER_ENTITY: "not_a_decision_model"}

    errors = {}
    data = {CONF_CLASSIFIER: CLASSIFIER_AI_TASK, CONF_CLASSIFIER_ENTITY: f" {DECIDER.entity_id} "}
    await cf._validate_classifier(hass, data, errors)
    assert not errors
    assert data[CONF_CLASSIFIER_ENTITY] == DECIDER.entity_id  # stored stripped
    # the probe went through the service, not the network
    assert calls and calls[-1][0] == "ai_task"
    assert not data.get(CONF_CLASSIFIER_URL) and not data.get(CONF_CLASSIFIER_API_KEY)


@pytest.mark.asyncio
async def test_other_backends_still_need_a_url():
    hass, _ = _hass(states=[])
    errors = {}
    await cf._validate_classifier(hass, {CONF_CLASSIFIER: CLASSIFIER_CLEF}, errors)
    assert errors == {CONF_CLASSIFIER_URL: "invalid_url"}


def test_switch_classifier_clears_endpoint_fields_for_the_entity_backend():
    current = {
        CONF_CLASSIFIER: CLASSIFIER_CLEF,
        CONF_CLASSIFIER_URL: "http://x/v1/systemone",
        CONF_CLASSIFIER_MODEL: "clef",
        CONF_CLASSIFIER_API_KEY: "***",
        CONF_CLASSIFIER_ENTITY: "",
        CONF_ADDRESS_THRESHOLD: 0.5,
    }
    cand = {**current, CONF_CLASSIFIER: CLASSIFIER_AI_TASK}
    cf._switch_classifier(current, cand)
    assert cand[CONF_CLASSIFIER_URL] == ""
    assert cand[CONF_CLASSIFIER_MODEL] == ""
    assert cand[CONF_CLASSIFIER_API_KEY] == ""


def test_leaving_the_entity_backend_clears_the_chosen_entity():
    current = {
        CONF_CLASSIFIER: CLASSIFIER_AI_TASK,
        CONF_CLASSIFIER_URL: "",
        CONF_CLASSIFIER_MODEL: "",
        CONF_CLASSIFIER_API_KEY: "",
        CONF_CLASSIFIER_ENTITY: DECIDER.entity_id,
        CONF_ADDRESS_THRESHOLD: 0.5,
    }
    cand = {**current, CONF_CLASSIFIER: CLASSIFIER_CLEF}
    cf._switch_classifier(current, cand)
    assert cand[CONF_CLASSIFIER_ENTITY] == ""


# --- the options flow shows only the fields the chosen backend needs ---


def _capture(flow):
    """Record what the flow would show the user instead of building HA results."""
    seen: dict = {}

    def show(**kw):
        seen["form"] = kw
        return {"type": "form", **kw}

    def menu(**kw):
        seen["menu"] = kw
        return {"type": "menu", **kw}

    def create(data=None, title=None):
        seen["entry"] = data
        return {"type": "create_entry"}

    def abort(reason=None, **kw):
        seen["abort"] = reason
        return {"type": "abort"}

    flow.async_show_form = show
    flow.async_show_menu = menu
    flow.async_create_entry = create
    flow.async_abort = abort
    return seen


def _field_names(schema):
    return {getattr(key, "schema", key) for key in schema.schema}


def _options_flow(options):
    hass, _calls = _hass(reply={"answers": {"ok": {"type": "noul", "noul": 0.9}}}, states=[DECIDER])

    class _Flow(cf.SmartListeningOptionsFlow):
        """The real options flow with config_entry stubbed (it is a read-only property)."""

        @property
        def config_entry(self):
            return SimpleNamespace(options=dict(options))

    flow = _Flow()
    flow.hass = hass
    return flow, _capture(flow), hass


def test_configure_opens_on_a_menu_splitting_agent_and_gate():
    """The options flow starts with a menu, not one combined form."""
    flow, seen, _ = _options_flow({})
    asyncio.run(flow.async_step_init(None))
    assert seen["menu"]["menu_options"] == ["agent", "gate"]
    assert "form" not in seen


def test_agent_step_offers_only_the_agent_fields():
    """The agent half carries who answers; the gate's classifier and engines stay off its screen."""
    flow, seen, _ = _options_flow({CONF_CLASSIFIER: CLASSIFIER_CLEF, CONF_CLASSIFIER_URL: "http://x/v1/systemone"})
    asyncio.run(flow.async_step_agent(None))
    names = _field_names(seen["form"]["data_schema"])
    assert names == {CONF_TARGET_AGENT, CONF_BACKUP_AGENT, CONF_AGENT_TIMEOUT, CONF_NAMES}
    for gone in (CONF_CLASSIFIER, CONF_ADDRESS_THRESHOLD, CONF_STT_DELEGATE, CONF_CLASSIFIER_URL):
        assert gone not in names


def test_gate_step_offers_only_the_gate_fields():
    """The gate half carries the classifier, thresholds and engines; the agent fields stay off its screen."""
    flow, seen, _ = _options_flow({CONF_CLASSIFIER: CLASSIFIER_CLEF, CONF_CLASSIFIER_URL: "http://x/v1/systemone"})
    asyncio.run(flow.async_step_gate(None))
    names = _field_names(seen["form"]["data_schema"])
    assert names == {
        CONF_CLASSIFIER,
        CONF_ADDRESS_THRESHOLD,
        CONF_WAKE_WORD_THRESHOLD,
        CONF_FOLLOWUP_THRESHOLD,
        CONF_FOLLOWUP_SECONDS,
        CONF_DECISION_LOG,
        CONF_STT_DELEGATE,
        CONF_STT_FALLBACK,
    }
    for gone in (CONF_TARGET_AGENT, CONF_NAMES, CONF_CLASSIFIER_URL, CONF_CLASSIFIER_MODEL):
        assert gone not in names


def test_gate_step_offers_no_endpoint_fields():
    """The URL / model / API key / entity fields are not on the gate screen at all."""
    flow, seen, _ = _options_flow({CONF_CLASSIFIER: CLASSIFIER_CLEF, CONF_CLASSIFIER_URL: "http://x/v1/systemone"})
    asyncio.run(flow.async_step_gate(None))
    names = _field_names(seen["form"]["data_schema"])
    assert CONF_CLASSIFIER in names  # the picker stays
    for gone in (CONF_CLASSIFIER_URL, CONF_CLASSIFIER_MODEL, CONF_CLASSIFIER_API_KEY, CONF_CLASSIFIER_ENTITY):
        assert gone not in names


def test_changing_to_a_decision_model_in_options_asks_only_for_the_entity():
    """Switching the classifier on the gate screen chains straight to the entity picker."""
    flow, seen, _ = _options_flow(
        {
            CONF_CLASSIFIER: CLASSIFIER_CLEF,
            CONF_CLASSIFIER_URL: "http://x/v1/systemone",
            CONF_NAMES: "Nova",
            CONF_TARGET_AGENT: "conversation.main",
        }
    )
    change = {
        CONF_CLASSIFIER: CLASSIFIER_AI_TASK,
        CONF_ADDRESS_THRESHOLD: 0.5,
    }
    asyncio.run(flow.async_step_gate(change))
    # straight on to the classifier step, which offers only the entity picker
    assert _field_names(seen["form"]["data_schema"]) == {CONF_CLASSIFIER_ENTITY}


def test_classifier_step_prefills_the_stored_values():
    _fields, suggested = cf._classifier_fields(
        CLASSIFIER_CLEF,
        None,
        prefilled={CONF_CLASSIFIER_URL: "http://stored/v1/systemone", CONF_CLASSIFIER_MODEL: "clef"},
    )
    assert suggested[CONF_CLASSIFIER_URL] == "http://stored/v1/systemone"
    assert suggested[CONF_CLASSIFIER_MODEL] == "clef"
    _fields, suggested = cf._classifier_fields(CLASSIFIER_JEV, None, prefilled={})
    assert suggested[CONF_CLASSIFIER_URL].startswith("http")  # Jev's defaults, for a fresh setup
    hass, _ = _hass(states=[DECIDER])
    _fields, suggested = cf._classifier_fields(CLASSIFIER_AI_TASK, hass, prefilled={CONF_CLASSIFIER_ENTITY: "ai_task.decider"})
    assert suggested[CONF_CLASSIFIER_ENTITY] == "ai_task.decider"


def test_omitted_optional_stt_engines_clear_stored_values():
    flow, seen, _ = _options_flow(
        {
            CONF_CLASSIFIER: CLASSIFIER_CLEF,
            CONF_NAMES: "Nova",
            CONF_TARGET_AGENT: "conversation.main",
            CONF_STT_DELEGATE: "stt.primary",
            CONF_STT_FALLBACK: "stt.backup",
        }
    )
    asyncio.run(flow.async_step_gate({CONF_CLASSIFIER: CLASSIFIER_NAME_ONLY}))
    assert seen["entry"][CONF_STT_DELEGATE] == ""
    assert seen["entry"][CONF_STT_FALLBACK] == ""
