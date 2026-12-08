"""Tests for the prefer-local option: built-in intents first, agent as fallback."""
from types import SimpleNamespace

import pytest

import custom_components.smart_listening.conversation as slc
from custom_components.smart_listening.const import (
    CONF_CLASSIFIER,
    CONF_NAMES,
    CONF_PREFER_LOCAL,
    CONF_TARGET_AGENT,
    CLASSIFIER_CLEF,
)


def _result(speech="", error_code=None):
    response = slc.intent.IntentResponse(language="en")
    if error_code is None:
        response.async_set_speech(speech)
    else:
        response.response_type = slc.intent.IntentResponseType.ERROR
        response.error_code = error_code
        response.async_set_speech(speech or "Sorry, I didn't understand that.")
    return slc.conversation.ConversationResult(response=response, conversation_id="c1")


def _agent(prefer_local, target="conversation.halogen"):
    entry = SimpleNamespace(entry_id="e1", title="Nova", data={}, options={
        CONF_TARGET_AGENT: target, CONF_PREFER_LOCAL: prefer_local,
        CONF_NAMES: "Nova", CONF_CLASSIFIER: CLASSIFIER_CLEF})
    a = slc.SmartListeningAgent(entry)
    a.hass = SimpleNamespace(states=SimpleNamespace(get=lambda e: None))
    a._agent_health = lambda err, info: None
    return a


def _ui(text="turn on the lights"):
    return SimpleNamespace(text=text, device_id="dev", conversation_id="c1", context=None,
                           language="en", satellite_id="assist_satellite.x",
                           extra_system_prompt=None)


NO_MATCH = slc.intent.IntentResponseErrorCode.NO_INTENT_MATCH


@pytest.mark.asyncio
async def test_local_match_skips_the_agent():
    a = _agent(prefer_local=True)
    calls = []

    async def call(agent_id, user_input):
        calls.append(agent_id)
        return _result("Done."), None

    a._call_agent = call
    result, info = await a._forward(_ui())
    assert calls == [slc.HOME_ASSISTANT_AGENT]
    assert info["answered_by"] == "local intents"
    assert "local_first" not in info


@pytest.mark.asyncio
async def test_no_intent_falls_through_to_the_agent():
    a = _agent(prefer_local=True)
    calls = []

    async def call(agent_id, user_input):
        calls.append(agent_id)
        if agent_id == slc.HOME_ASSISTANT_AGENT:
            return _result(error_code=NO_MATCH), None
        return _result("The garage is warm because..."), None

    a._call_agent = call
    result, info = await a._forward(_ui("why is the garage warm?"))
    assert calls == [slc.HOME_ASSISTANT_AGENT, "conversation.halogen"]
    assert info["answered_by"] == "conversation.halogen"
    assert info["local_first"] == "no intent matched"


@pytest.mark.asyncio
async def test_broken_local_agent_does_not_block_the_agent():
    a = _agent(prefer_local=True)
    calls = []

    async def call(agent_id, user_input):
        calls.append(agent_id)
        if agent_id == slc.HOME_ASSISTANT_AGENT:
            return None, "timed out"
        return _result("Sure."), None

    a._call_agent = call
    result, info = await a._forward(_ui())
    assert calls == [slc.HOME_ASSISTANT_AGENT, "conversation.halogen"]
    assert info["answered_by"] == "conversation.halogen"
    assert info["local_first"] == "timed out"


@pytest.mark.asyncio
async def test_option_off_never_calls_the_built_in_agent():
    a = _agent(prefer_local=False)
    calls = []

    async def call(agent_id, user_input):
        calls.append(agent_id)
        return _result("Sure."), None

    a._call_agent = call
    result, info = await a._forward(_ui())
    assert calls == ["conversation.halogen"]
    assert info["answered_by"] == "conversation.halogen"
    assert "local_first" not in info


@pytest.mark.asyncio
async def test_agent_that_is_the_built_in_is_called_once():
    a = _agent(prefer_local=True, target=slc.HOME_ASSISTANT_AGENT)
    calls = []

    async def call(agent_id, user_input):
        calls.append(agent_id)
        return _result("Done."), None

    a._call_agent = call
    result, info = await a._forward(_ui())
    assert calls == [slc.HOME_ASSISTANT_AGENT]
    assert info["answered_by"] == "conversation.home_assistant"


@pytest.mark.asyncio
async def test_no_valid_targets_falls_through_to_the_agent():
    # An intent matched but nothing it could act on was exposed ("what's the weather?"
    # with no weather entity): the sentence did not apply, so the agent answers it.
    a = _agent(prefer_local=True)
    calls = []

    async def call(agent_id, user_input):
        calls.append(agent_id)
        if agent_id == slc.HOME_ASSISTANT_AGENT:
            response = slc.intent.IntentResponse(language="en")
            response.response_type = slc.intent.IntentResponseType.ERROR
            response.error_code = slc.intent.IntentResponseErrorCode.NO_VALID_TARGETS
            response.async_set_speech("Sorry, no weather is exposed")
            return slc.conversation.ConversationResult(response=response, conversation_id="c1"), None
        return _result("It's currently 34 degrees and clear."), None

    a._call_agent = call
    result, info = await a._forward(_ui("what is the weather?"))
    assert calls == [slc.HOME_ASSISTANT_AGENT, "conversation.halogen"]
    assert info["answered_by"] == "conversation.halogen"
    assert info["local_first"] == "no matching entities"


@pytest.mark.asyncio
async def test_local_error_answer_is_kept_not_falled_through():
    # An intent that matched and had targets but failed ("the garage door is jammed")
    # is a real answer — only "the sentence did not apply" errors fall through.
    a = _agent(prefer_local=True)
    calls = []

    async def call(agent_id, user_input):
        calls.append(agent_id)
        response = slc.intent.IntentResponse(language="en")
        response.response_type = slc.intent.IntentResponseType.ERROR
        response.error_code = slc.intent.IntentResponseErrorCode.FAILED_TO_HANDLE
        response.async_set_speech("Sorry, the garage door is jammed.")
        return slc.conversation.ConversationResult(response=response, conversation_id="c1"), None

    a._call_agent = call
    result, info = await a._forward(_ui())
    assert calls == [slc.HOME_ASSISTANT_AGENT]
    assert info["answered_by"] == "local intents"
