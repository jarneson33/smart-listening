"""The decision-model classifier (registered ai_task entities) and its config-flow picker."""
import asyncio
from types import SimpleNamespace

import pytest

import custom_components.smart_listening.classifier as cl
import custom_components.smart_listening.config_flow as cf
from custom_components.smart_listening.const import (
    CLASSIFIER_AI_TASK,
    CLASSIFIER_CLEF,
    CONF_ADDRESS_THRESHOLD,
    CONF_CLASSIFIER,
    CONF_CLASSIFIER_API_KEY,
    CONF_CLASSIFIER_ENTITY,
    CONF_CLASSIFIER_MODEL,
    CONF_CLASSIFIER_URL,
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