"""smart_listening.reply: late answers said from the device."""

from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from custom_components import smart_listening as sl  # noqa: E402
from custom_components.smart_listening import conversation as slc  # noqa: E402
from test_followups import SAT, Room, _Services  # noqa: E402


def _agent(monkeypatch, sat_state="idle"):
    room = Room(monkeypatch)
    a = room.agent
    services = _Services()
    states = {SAT: SimpleNamespace(state=sat_state)}
    a.hass = SimpleNamespace(states=SimpleNamespace(get=lambda e: states.get(e)), services=services,
                             async_create_task=lambda coro: coro.close())
    return a, services, states, room


@pytest.mark.asyncio
@pytest.mark.parametrize(("listen", "call"), [
    (True, ("assist_satellite", "start_conversation", {"entity_id": SAT, "start_message": "It came.", "preannounce": False})),
    (False, ("assist_satellite", "announce", {"entity_id": SAT, "message": "It came.", "preannounce": False})),
    (None, ("assist_satellite", "announce", {"entity_id": SAT, "message": "It came.", "preannounce": False})),
])
async def test_late_reply_from_the_voice_pe(monkeypatch, listen, call):
    a, services, _, room = _agent(monkeypatch)
    out = await a.async_late_reply("dev", SAT, "It came.", listen, "Kitchen")
    assert out == {"satellite": SAT, "speaker": "voice_pe"}
    assert services.calls == [call]
    assert a._last_reply["dev"][1] == "It came."
    assert ("dev" in a._invited) is bool(listen)
    assert room.logged[-1]["kind"] == "late_reply" and room.logged[-1]["area"] == "Kitchen"


@pytest.mark.asyncio
async def test_late_reply_waits_for_the_reply_still_playing(monkeypatch):
    a, services, states, _ = _agent(monkeypatch, sat_state="responding")
    sleeps = []

    async def fake_sleep(s):
        sleeps.append(s)
        if len(sleeps) == 3:
            states[SAT] = SimpleNamespace(state="listening")

    monkeypatch.setattr(slc.asyncio, "sleep", fake_sleep)
    await a.async_late_reply("dev", SAT, "It came.", True, None)
    assert len(sleeps) == 3 and len(services.calls) == 1


def _registries(monkeypatch, sat_area="kitchen"):
    sats = {SAT: SimpleNamespace(entity_id=SAT, domain="assist_satellite", device_id="dev", area_id=None)}
    monkeypatch.setattr(slc.er, "async_get", lambda hass: SimpleNamespace(entities=sats, async_get=sats.get))
    areas = [SimpleNamespace(id="kitchen", name="Kitchen", aliases=set()),
             SimpleNamespace(id="living_room", name="Living Room", aliases={"Lounge"})]
    monkeypatch.setattr(slc.ar, "async_get", lambda hass: SimpleNamespace(
        async_get_area=lambda i: next((x for x in areas if x.id == i), None), async_list_areas=lambda: areas))
    monkeypatch.setattr(slc.dr, "async_get", lambda hass: SimpleNamespace(
        async_get=lambda d: SimpleNamespace(area_id=sat_area)))


@pytest.mark.parametrize(("area", "found"), [
    ("Kitchen", True), ("kitchen", True), ("KITCHEN", True), ("Living Room", False), ("Lounge", False), ("Attic", False),
])
def test_find_voice_pe_by_area(monkeypatch, area, found):
    a = Room(monkeypatch).agent
    _registries(monkeypatch)
    a._uses_me = lambda sat: True
    assert (a.find_voice_pe(area, None) == ("dev", SAT, 0.0)) is found


def test_find_voice_pe_skips_satellites_on_other_assistants(monkeypatch):
    a = Room(monkeypatch).agent
    _registries(monkeypatch)
    a._uses_me = lambda sat: False
    assert a.find_voice_pe("Kitchen", None) is None


def test_find_voice_pe_by_last_request(monkeypatch):
    a = Room(monkeypatch).agent
    now = slc.dt_util.utcnow()
    a._last_process = {"old": now - dt.timedelta(hours=2), "dev": now - dt.timedelta(seconds=40)}
    a._satellite = lambda d: SAT if d == "dev" else "assist_satellite.old"
    device, sat, age = a.find_voice_pe(None, None)
    assert (device, sat) == ("dev", SAT) and 39 < age < 60
    a._last_process = {"old": now - dt.timedelta(hours=2)}
    assert a.find_voice_pe(None, None) is None


@pytest.mark.asyncio
async def test_reply_action_errors_when_no_voice_pe(monkeypatch):
    agent = SimpleNamespace(find_voice_pe=lambda area, sat: None)
    hass = SimpleNamespace(data={sl.DOMAIN: {"agents": {"conversation.sl": agent}}})
    with pytest.raises(sl.ServiceValidationError, match="area Attic"):
        await sl.async_reply(hass, {"message": "hi", "area": "Attic"})
    with pytest.raises(sl.ServiceValidationError, match="not a Smart Listening agent"):
        await sl.async_reply(hass, {"message": "hi", "agent": "conversation.other"})


@pytest.mark.asyncio
async def test_reply_action_uses_the_agent_with_the_latest_request(monkeypatch):
    said = []

    def make(name, age):
        async def late(device, sat, message, listen, area):
            said.append(name)
            return {"satellite": sat, "speaker": "voice_pe"}
        return SimpleNamespace(find_voice_pe=lambda area, sat: ("dev", SAT, age), async_late_reply=late)

    hass = SimpleNamespace(data={sl.DOMAIN: {"agents": {"a": make("old", 600.0), "b": make("new", 5.0)}}})
    out = await sl.async_reply(hass, {"message": "It came."})
    assert said == ["new"] and out["speaker"] == "voice_pe"
