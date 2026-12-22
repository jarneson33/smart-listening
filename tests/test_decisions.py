"""Agent tests (0.10.0): classifier wire formats, config flow, naming, forwarding health.

The judging decisions themselves are tested where they happen now -- at the STT
gate (test_stt.py). What is left here is everything around them: the
classifier clients' measured request shapes, the config flow's switching rules,
the agent's naming, and what happens when the target agent is slow, broken or
gone.

Run: pytest tests (needs the homeassistant package installed).
"""

from __future__ import annotations

import asyncio
import base64
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from homeassistant.helpers import intent as ha_intent  # noqa: E402

from custom_components.smart_listening import classifier as cl  # noqa: E402
from custom_components.smart_listening import conversation as slc  # noqa: E402
from custom_components.smart_listening.const import (  # noqa: E402
    CLASSIFIER_CLEF,
    CONF_AGENT_TIMEOUT,
    CONF_BACKUP_AGENT,
    CONF_CLASSIFIER,
    CONF_NAMES,
    CONF_TARGET_AGENT,
)
from custom_components.smart_listening.conversation import SmartListeningAgent  # noqa: E402
from custom_components.smart_listening.gates import _name_match, parse_names  # noqa: E402


def make_agent(**opts):
    entry = SimpleNamespace(
        entry_id="e1",
        title="Nova",
        data={},
        options={CONF_TARGET_AGENT: "conversation.llm", CONF_NAMES: "Nova, Alexa",
                 CONF_CLASSIFIER: CLASSIFIER_CLEF, **opts},
    )
    return SmartListeningAgent(entry)


def test_parse_names():
    assert parse_names("Nova, Alexa") == ("Nova", "Alexa")
    assert parse_names(" Sam \n") == ("Sam",)
    assert parse_names("") == ()


def test_name_match_fuzzy():
    score, name, pos, rest = _name_match("Novva, what's the temperature outside?", ("Nova", "Alexa"))
    assert score >= 0.75 and name == "Nova" and pos == 0


def test_agent_named_like_mcp_assist():
    agent = make_agent()
    assert agent.name == "Smart Listening - Nova"
    assert agent._attr_suggested_object_id == "smart_listening_nova"
    info = agent.device_info
    assert info["name"] == "Smart Listening - Nova" and info["manufacturer"] == "Smart Listening"
    assert info["model"] == "Clef" and ("smart_listening", "e1") in info["identifiers"]


# Classifier wire formats ----------------------------------------------------------


def test_openai_compatible_classifier_is_removed():
    from custom_components.smart_listening.const import CLASSIFIERS

    assert "openai" not in CLASSIFIERS
    assert not hasattr(cl, "OpenAIClassifier")
    assert cl.make_classifier(None, "openai", "http://llm/v1", "model", "") is None


class _SOResp:
    def __init__(self, answers):
        self._answers = answers

    def raise_for_status(self):
        pass

    def json(self):
        return {"model": "x", "answers": self._answers, "usage": {}}


class _SOClient:
    def __init__(self):
        self.sent = []

    async def post(self, url, **kw):
        self.sent.append((url, kw))
        return _SOResp({k: {"type": "choice", "probabilities": {c: 0.5 for c in q["criteria"]}}
                        for k, q in kw["json"]["questions"].items()})


@pytest.mark.asyncio
async def test_clef_payload_is_as_measured(monkeypatch):
    client = _SOClient()
    monkeypatch.setattr(cl, "get_async_client", lambda hass: client)
    c = cl.ClefClassifier(None, "http://clef:8080/v1/systemone")
    await c.ask("Transcript: x", cl.kind_question("Nova") | cl.address_questions("Nova"))
    url, kw = client.sent[0]
    body = kw["json"]
    assert body["model"] == "clef" and body["images"] == [] and "Authorization" not in kw["headers"]
    assert list(body["questions"]) == [cl.KIND, cl.ADDRESS]
    assert "question" in body["questions"][cl.ADDRESS] and "instructions" not in body["questions"][cl.ADDRESS]


class _StaticSOClient:
    def __init__(self, answers):
        self.answers = answers

    async def post(self, url, **kw):
        return _SOResp(self.answers)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "answers",
    [
        {},
        {cl.ADDRESS: {"type": "choice"}},
        {cl.ADDRESS: {"type": "choice", "probabilities": {"yes": "high", "no": 0.1}}},
        {cl.ADDRESS: {"type": "choice", "probabilities": {"yes": 1.4, "no": -0.4}}},
    ],
)
async def test_classifier_rejects_missing_or_invalid_confidence(monkeypatch, answers):
    monkeypatch.setattr(cl, "get_async_client", lambda hass: _StaticSOClient(answers))
    rec = await cl.ClefClassifier(None, "http://clef:8080/v1/systemone").address("Nova, what time is it?", "Nova")
    assert "error" in rec


@pytest.mark.asyncio
async def test_clef_health_uses_request_authentication(monkeypatch):
    client = _HealthClient()
    monkeypatch.setattr(cl, "get_async_client", lambda hass: client)
    c = cl.ClefClassifier(None, "http://clef:8080/v1/systemone", api_key=UNIT_KEY)
    await c.check()
    assert client.sent[0][1]["headers"] == c._headers()
    assert client.sent[0][1]["headers"]


class _JevClient(_SOClient):
    async def post(self, url, **kw):
        self.sent.append((url, kw))
        answers = {}
        for k, q in kw["json"]["questions"].items():
            if q["type"] == "noul":
                answers[k] = {"type": "noul", "noul": 0.83}
            else:
                answers[k] = {"type": "choice", "probabilities": {c: 0.5 for c in q["criteria"]}}
        return _SOResp(answers)


@pytest.mark.asyncio
async def test_jev_address_request(monkeypatch):
    client = _JevClient()
    monkeypatch.setattr(cl, "get_async_client", lambda hass: client)
    c = cl.make_classifier(None, "jev", "", "", "secret")
    r = await c.address("Nova, what time is it?", "Nova")
    url, kw = client.sent[0]
    body = kw["json"]
    assert url == "https://api.typesafe.ai/v1/systemone" and body["model"] == "jev-1.14.0"
    assert kw["headers"]["Authorization"].split()[0] == base64.b64decode("QmVhcmVyIA==").decode().strip()
    assert "images" not in body
    assert body["state"]["transcript"] == "Nova, what time is it?" and "setting" in body["state"]
    assert list(body["questions"]) == [cl.KIND, cl.JEV_ADDRESS]
    n1 = body["questions"][cl.JEV_ADDRESS]
    assert n1["type"] == "noul" and set(n1) == {"type", "instructions", "criteria"} and set(n1["criteria"]) == {"true", "false"}
    assert r["p"] == 0.83


@pytest.mark.asyncio
async def test_jev_followup_request(monkeypatch):
    client = _JevClient()
    monkeypatch.setattr(cl, "get_async_client", lambda hass: client)
    r = await cl.make_classifier(None, "jev", "", "", "k").followup("Timer set.", "Make it fifteen.", "Nova")
    body = client.sent[0][1]["json"]
    assert body["state"]["assistant_said"] == "Timer set." and body["state"]["new_speech"] == "Make it fifteen."
    assert list(body["questions"]) == [cl.FOLLOWUP] and "instructions" in body["questions"][cl.FOLLOWUP]
    assert r["p"] == 0.5


class _CFResp(_SOResp):
    def json(self):
        return {"result": {"model": "clef", "answers": self._answers}, "success": True, "errors": []}


class _CFClient(_SOClient):
    async def post(self, url, **kw):
        self.sent.append((url, kw))
        answers = {}
        for k, q in kw["json"]["questions"].items():
            if q["type"] == "noul":
                answers[k] = {"type": "noul", "noul": 0.5}
            else:
                answers[k] = {"type": "choice", "probabilities": {c: 0.9 if c in ("yes", "command") else 0.05 for c in q["criteria"]}}
        return _CFResp(answers)


class _HealthClient(_CFClient):
    """Also answers the GET /health probe a local Clef server's check() makes."""

    async def get(self, url, **kw):
        self.sent.append((url, kw))
        return _SOResp({})


# A throwaway value for the tests' fake Workers AI permission; never a real secret.
UNIT_KEY = "***"


@pytest.mark.asyncio
async def test_clef_on_cloudflare_via_account_id(monkeypatch):
    from custom_components.smart_listening.config_flow import _validate_classifier

    client = _CFClient()
    monkeypatch.setattr(cl, "get_async_client", lambda hass: client)
    data = {"classifier": "clef", "cloudflare_account_id": " abc123 ", "classifier_model": "",
            "classifier_api_key": UNIT_KEY}
    errors = {}
    await _validate_classifier(None, data, errors)  # sends one tiny test decision
    assert errors == {}
    url = "https://api.cloudflare.com/client/v4/accounts/abc123/ai/run/@cf/cloudflare/clef"
    assert data["classifier_url"] == url and data["classifier_model"] == "clef"

    # The account ID is what marks the entry as Cloudflare-hosted: the one Clef type
    # routes to the cloud classifier off the Workers AI URL validation built from it.
    c = cl.make_classifier(None, "clef", data["classifier_url"], data["classifier_model"], data["classifier_api_key"])
    assert isinstance(c, cl.ClefCloudClassifier)
    r = await c.address("Nova, what time is it?", "Nova")
    sent_url, kw = client.sent[-1]
    body = kw["json"]
    assert sent_url == url
    auth = kw["headers"].get("Authorization", "")
    assert auth.startswith("Bearer ") and auth.endswith(UNIT_KEY)
    assert body["model"] == "clef" and "images" not in body
    assert list(body["questions"]) == [cl.KIND, cl.ADDRESS]
    assert "instructions" in body["questions"][cl.ADDRESS] and "question" not in body["questions"][cl.ADDRESS]
    assert r["p"] == 0.9  # unwrapped from Cloudflare's {"result": ...}


@pytest.mark.asyncio
async def test_clef_local_mode_keeps_its_own_url(monkeypatch):
    from custom_components.smart_listening.config_flow import _validate_classifier

    client = _HealthClient()
    monkeypatch.setattr(cl, "get_async_client", lambda hass: client)
    data = {"classifier": "clef", "classifier_url": "http://clef:8080/v1/systemone",
            "classifier_model": "", "cloudflare_account_id": ""}
    errors = {}
    await _validate_classifier(None, data, errors)
    assert errors == {}
    assert data["classifier_model"] == "clef"  # what servers call the model by default
    assert data["cloudflare_account_id"] == ""
    assert client.sent[0][0] == "http://clef:8080/health"  # the local check() probe
    c = cl.make_classifier(None, "clef", data["classifier_url"], data["classifier_model"], "")
    assert isinstance(c, cl.ClefClassifier)


@pytest.mark.asyncio
async def test_clef_cloud_validation_errors():
    from custom_components.smart_listening.config_flow import _validate_classifier

    for data, field, code in (
        ({"classifier": "clef", "cloudflare_account_id": "a", "classifier_model": "llama", "classifier_api_key": "***"},
         "classifier_model", "invalid_clef_model"),
        ({"classifier": "clef", "cloudflare_account_id": "a"}, "classifier_api_key", "no_api_key"),
    ):
        errors = {}
        await _validate_classifier(None, data, errors)
        assert errors == {field: code}


def test_pre_merge_clef_cloud_type_routes_nowhere():
    # Breaking change (0.9.0): the pre-merge "Clef on Cloudflare" type was removed
    # with no migration shim. An entry saved under it stops gating until it is
    # re-saved as Clef with a Cloudflare account ID.
    cf_url = "https://api.cloudflare.com/client/v4/accounts/abc123/ai/run/@cf/cloudflare/clef"
    assert cl.make_classifier(None, "clef_cloud", cf_url, "clef", UNIT_KEY) is None


def test_switching_classifier_resets_endpoint_and_threshold():
    from custom_components.smart_listening.config_flow import _switch_classifier

    current = {"classifier": "clef", "classifier_url": "http://clef:8080/v1/systemone", "classifier_model": "",
               "address_threshold": 0.8}
    to_jev = {**current, "classifier": "jev", "classifier_api_key": "***"}
    _switch_classifier(current, to_jev)
    assert to_jev["classifier_url"] == "" and to_jev["address_threshold"] == 0.7

    to_jev_tuned = {**current, "classifier": "jev", "address_threshold": 0.65}
    _switch_classifier(current, to_jev_tuned)
    assert to_jev_tuned["address_threshold"] == 0.65  # changed on the same screen: kept

    # Back to Clef: whatever endpoint Jev left behind is dropped rather than suggested
    # as the local server's URL, and the measured Clef threshold returns.
    back = {"classifier": "clef", "classifier_url": "http://clef:8080/v1/systemone", "address_threshold": 0.7}
    _switch_classifier({**back, "classifier": "jev"}, back)
    assert back["address_threshold"] == 0.5 and back["classifier_url"] == ""


def test_switching_classifier_clears_all_stored_connection_fields():
    from custom_components.smart_listening.config_flow import _switch_classifier

    current = {
        "classifier": "clef",
        "classifier_url": "http://clef:8080/v1/systemone",
        "classifier_model": "clef",
        "classifier_api_key": "old-key",
        "cloudflare_account_id": "old-account",
        "classifier_entity": "ai_task.old",
        "address_threshold": 0.8,
    }
    candidate = {**current, "classifier": "jev"}
    _switch_classifier(current, candidate)
    for key in (
        "classifier_url",
        "classifier_model",
        "classifier_api_key",
        "cloudflare_account_id",
        "classifier_entity",
    ):
        assert candidate[key] == ""

    # A value entered for the new backend on this screen is not an old credential.
    candidate = {**current, "classifier": "jev", "classifier_api_key": "new-key"}
    _switch_classifier(current, candidate)
    assert candidate["classifier_api_key"] == "new-key"


@pytest.mark.asyncio
async def test_new_clef_entries_use_instructions(monkeypatch):
    from custom_components.smart_listening.const import CLASSIFIER_DEFAULTS

    client = _SOClient()
    monkeypatch.setattr(cl, "get_async_client", lambda hass: client)
    field = CLASSIFIER_DEFAULTS["clef"]["clef_question_field"]
    assert field == "instructions" and CLASSIFIER_DEFAULTS["clef"]["address_threshold"] == 0.5
    c = cl.make_classifier(None, "clef", "http://clef:30000/v1/systemone", "Cloudflare/clef", "", field)
    await c.address("Nova, what time is it?", "Nova")
    body = client.sent[0][1]["json"]
    assert body["model"] == "Cloudflare/clef" and body["images"] == []
    assert list(body["questions"]) == [cl.KIND, cl.ADDRESS]
    assert "instructions" in body["questions"][cl.ADDRESS] and "question" not in body["questions"][cl.ADDRESS]


def test_switching_to_clef_sets_its_field():
    from custom_components.smart_listening.config_flow import _switch_classifier

    current = {"classifier": "jev", "classifier_url": "https://api.typesafe.ai/v1/systemone", "address_threshold": 0.7}
    to_clef = {**current, "classifier": "clef", "classifier_url": "http://clef:30000/v1/systemone"}
    _switch_classifier(current, to_clef)
    assert to_clef["clef_question_field"] == "instructions" and to_clef["address_threshold"] == 0.5


def test_options_clear_an_emptied_backup():
    from custom_components.smart_listening.config_flow import _clear_omitted, _validate_basics

    candidate = {"backup_agent": "conversation.backup"}
    _clear_omitted({"target_agent": "conversation.main"}, candidate, ("backup_agent",))
    assert candidate["backup_agent"] == ""
    candidate = {"backup_agent": "conversation.new"}
    _clear_omitted({"backup_agent": "conversation.new"}, candidate, ("backup_agent",))
    assert candidate["backup_agent"] == "conversation.new"
    errors = {}
    _validate_basics({"assistant_names": "Nova", "target_agent": "conversation.main",
                      "backup_agent": "conversation.smart_listening_nova"}, errors)
    assert errors == {"backup_agent": "backup_is_self"}


# Failure handling (0.3.0) ------------------------------------------------------------


def _reply(text, error_code=None):
    response = ha_intent.IntentResponse(language="en")
    if error_code is None:
        response.async_set_speech(text)
    else:
        response.async_set_error(error_code, text)
    return slc.conversation.ConversationResult(response=response, conversation_id="c1", continue_conversation=False)


class Harness:
    """A Smart Listening agent with fake agents and a fake issue registry."""

    def __init__(self, monkeypatch, agents, backup="conversation.backup", timeout=1.0):
        self.agents = agents  # agent id -> callable(text) returning a result, raising, or "missing"
        self.calls: list[str] = []
        self.issues: dict[str, dict] = {}
        self.warnings: list[str] = []
        entry = SimpleNamespace(
            entry_id="e1",
            title="Nova",
            data={},
            options={
                CONF_TARGET_AGENT: "conversation.main",
                CONF_NAMES: "Nova, Alexa",
                CONF_CLASSIFIER: CLASSIFIER_CLEF,
                CONF_BACKUP_AGENT: backup,
                CONF_AGENT_TIMEOUT: timeout,
            },
        )
        self.agent = SmartListeningAgent(entry)
        self.agent.hass = SimpleNamespace(states=SimpleNamespace(get=lambda e: None))
        self.agent._show_thinking = lambda device_id: None
        self.agent._satellite = lambda device_id: None  # no device registry here

        def get_agent(hass, agent_id):
            return None if self.agents.get(agent_id) == "missing" else object()

        async def converse(hass, text, conversation_id, context, language, agent_id, *rest):
            self.calls.append(agent_id)
            return await self.agents[agent_id](text)

        monkeypatch.setattr(slc, "async_get_agent", get_agent)
        monkeypatch.setattr(slc.conversation, "async_converse", converse)
        monkeypatch.setattr(slc.ir, "async_create_issue", lambda hass, domain, issue_id, **kw: self.issues.__setitem__(issue_id, kw))
        monkeypatch.setattr(slc.ir, "async_delete_issue", lambda hass, domain, issue_id: self.issues.pop(issue_id, None))
        monkeypatch.setattr(slc._LOGGER, "warning", lambda msg, *a: self.warnings.append(msg % a))

    async def ask(self, text="Nova, what time is it?"):
        user_input = SimpleNamespace(
            text=text, device_id="dev", conversation_id="c1", context=None, language="en",
            satellite_id=None, extra_system_prompt=None,
        )
        return await self.agent.async_process(user_input)


async def _ok(text):
    return _reply("It is noon.")


async def _boom(text):
    raise RuntimeError("gateway down")


async def _slow(text):
    await asyncio.sleep(5)


async def _server_error(text):
    return _reply("Could not reach the server.", ha_intent.IntentResponseErrorCode.UNKNOWN)


async def _no_device(text):
    return _reply("There is no device called that.", ha_intent.IntentResponseErrorCode.NO_VALID_TARGETS)


def _spoken(result):
    return result.response.speech["plain"]["speech"]


@pytest.mark.asyncio
async def test_target_answers(monkeypatch):
    h = Harness(monkeypatch, {"conversation.main": _ok, "conversation.backup": _ok})
    result = await h.ask()
    assert _spoken(result) == "It is noon." and h.calls == ["conversation.main"]
    assert h.issues == {} and h.warnings == []


@pytest.mark.asyncio
async def test_missing_target_goes_to_backup_and_raises_issue_at_once(monkeypatch):
    h = Harness(monkeypatch, {"conversation.main": "missing", "conversation.backup": _ok})
    result = await h.ask()
    assert _spoken(result) == "It is noon." and h.calls == ["conversation.backup"]
    issue = h.issues["agent_unavailable_e1"]
    assert issue["translation_key"] == "agent_unavailable"
    assert issue["translation_placeholders"] == {"assistant": "Nova", "agent": "conversation.main"}
    assert len(h.warnings) == 1 and "answered by the backup conversation.backup" in h.warnings[0]


@pytest.mark.asyncio
async def test_raising_target_goes_to_backup(monkeypatch):
    h = Harness(monkeypatch, {"conversation.main": _boom, "conversation.backup": _ok})
    result = await h.ask()
    assert _spoken(result) == "It is noon." and "gateway down" in h.warnings[0]
    assert h.issues == {}  # one failure is not enough for a repair issue


@pytest.mark.asyncio
async def test_server_error_goes_to_backup_but_real_answers_do_not(monkeypatch):
    h = Harness(monkeypatch, {"conversation.main": _server_error, "conversation.backup": _ok})
    result = await h.ask()
    assert _spoken(result) == "It is noon." and "error response" in h.warnings[0]

    h = Harness(monkeypatch, {"conversation.main": _no_device, "conversation.backup": _ok})
    result = await h.ask()
    assert _spoken(result) == "There is no device called that." and h.calls == ["conversation.main"]
    assert h.warnings == []


@pytest.mark.asyncio
async def test_timeout_goes_to_backup(monkeypatch):
    h = Harness(monkeypatch, {"conversation.main": _slow, "conversation.backup": _ok}, timeout=0.01)
    result = await h.ask()
    assert "timed out" in h.warnings[0] and _spoken(result) == "It is noon."


@pytest.mark.asyncio
async def test_no_agent_answers_says_unavailable(monkeypatch):
    h = Harness(monkeypatch, {"conversation.main": _boom, "conversation.backup": "missing"})
    result = await h.ask()
    assert _spoken(result) == "Sorry, Nova isn't available right now."
    assert result.response.response_type == ha_intent.IntentResponseType.ERROR
    assert "replied that Nova isn't available" in h.warnings[0]

    h = Harness(monkeypatch, {"conversation.main": _boom}, backup="")
    result = await h.ask()
    assert _spoken(result) == "Sorry, Nova isn't available right now." and h.calls == ["conversation.main"]


@pytest.mark.asyncio
async def test_issue_after_repeated_failures_and_cleared_on_recovery(monkeypatch):
    h = Harness(monkeypatch, {"conversation.main": _boom, "conversation.backup": _ok})
    for _ in range(3):
        await h.ask()
    assert "agent_unavailable_e1" in h.issues and len(h.warnings) == 1  # warned once, not per request
    h.agents["conversation.main"] = _ok
    result = await h.ask()
    assert _spoken(result) == "It is noon." and h.issues == {}
    h.agents["conversation.main"] = _boom
    await h.ask()
    assert len(h.warnings) == 2  # a new outage warns again


@pytest.mark.asyncio
async def test_leftover_issue_from_before_a_reload_is_cleared(monkeypatch):
    h = Harness(monkeypatch, {"conversation.main": _ok})
    h.issues["agent_unavailable_e1"] = {"translation_key": "agent_unavailable"}  # raised before a reload
    await h.ask()
    assert h.issues == {}
    h.issues["agent_unavailable_e1"] = {"translation_key": "agent_unavailable"}
    h.agents["conversation.main"] = "missing"
    await h.ask()  # a new failure after the reload raises it again
    assert "agent_unavailable_e1" in h.issues


@pytest.mark.asyncio
async def test_failure_straight_after_startup_raises_issue(monkeypatch):
    h = Harness(monkeypatch, {"conversation.main": "missing"}, backup="")
    await h.ask()
    assert "agent_unavailable_e1" in h.issues


@pytest.mark.asyncio
async def test_removing_entry_deletes_the_gate_setup_issue(monkeypatch):
    import custom_components.smart_listening as integration

    deleted = []
    monkeypatch.setattr(
        integration.ir,
        "async_delete_issue",
        lambda hass, domain, issue_id: deleted.append(issue_id),
    )
    entry = SimpleNamespace(entry_id="e1")
    await integration.async_remove_entry(SimpleNamespace(), entry)
    assert deleted == [
        "agent_unavailable_e1",
        "classifier_unavailable_e1",
        "gate_setup_failed_e1",
    ]