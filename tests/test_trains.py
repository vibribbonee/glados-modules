"""The trains module: its tools in GLaDOS, the heads-up, delays and leave now.

Run with ./test.sh (it needs a ha-glados checkout next to this folder)."""

from __future__ import annotations


from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import llm

from datetime import datetime

import pytest
from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from custom_components.glados.addon import async_set_addon_enabled
import shutil
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
from glados_modules.trains import TrainWatch  # noqa: E402

from pytest_homeassistant_custom_component.common import MockConfigEntry, async_mock_service

NOW = datetime(2026, 11, 28, 7, 0, tzinfo=dt_util.get_time_zone("Europe/Amsterdam"))

SENSOR = "sensor.den_helder_to_amsterdam_departure"


def _train(hass: HomeAssistant, planned: str, actual: str, status: str = "normal") -> None:
    h, m = map(int, actual.split(":"))
    at = NOW.replace(hour=h, minute=m)
    hass.states.async_set(SENSOR, at.isoformat(), {
        "device_class": "timestamp", "departure_time_planned": planned,
        "departure_time_actual": actual, "departure_platform_actual": "1",
        "route": ["Den Helder", "Alkmaar", "Amsterdam Centraal"], "status": status,
    })


async def _addon(hass: HomeAssistant) -> MockConfigEntry:
    """Her trains settings, then GLaDOS reloaded so the module is offered."""
    entry = hass.config_entries.async_entries("glados")[0]
    hass.config_entries.async_update_entry(entry, options={
        **entry.options, "departure_sensors": [SENSOR], "walk_minutes": 15, "heads_up_minutes": 30})
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    return entry


@pytest.fixture
async def house(hass: HomeAssistant, freezer, tmp_path):
    """Morgan at home in the bedroom with a Puck; GLaDOS set up, this module installed."""
    hass.config.config_dir = str(tmp_path)
    shutil.copytree(REPO / "glados_modules" / "trains", tmp_path / "glados_modules" / "trains")
    await hass.config.async_set_time_zone("Europe/Amsterdam")
    freezer.move_to(NOW)
    bedroom = ar.async_get(hass).async_create("Bedroom").id
    source = MockConfigEntry(domain="test")
    source.add_to_hass(hass)
    devices = dr.async_get(hass)
    phone = devices.async_get_or_create(config_entry_id=source.entry_id, identifiers={("test", "phone")}).id
    ents = er.async_get(hass)
    for entity_id, device in (("device_tracker.phone", phone), ("notify.phone", phone),
                              ("assist_satellite.puck", None)):
        domain, obj = entity_id.split(".")
        ents.async_get_or_create(domain, "test", entity_id, suggested_object_id=obj, device_id=device)
    ents.async_update_entity("assist_satellite.puck", area_id=bedroom)
    hass.states.async_set("device_tracker.phone", "home")
    hass.states.async_set("notify.phone", "unknown")
    hass.states.async_set("assist_satellite.puck", "idle", {"supported_features": 3})
    hass.states.async_set("person.morgan", "home", {"friendly_name": "morgan",
                                                   "device_trackers": ["device_tracker.phone"]})
    assert await async_setup_component(hass, "homeassistant", {})
    core = MockConfigEntry(domain="glados", title="GLaDOS",
                           options={"chat_agent": "conversation.x",
                                    "announcer_voice": "tts.piper:announcer"})
    core.add_to_hass(hass)
    assert await hass.config_entries.async_setup(core.entry_id)
    await hass.async_block_till_done()
    return hass


async def _api(hass: HomeAssistant) -> llm.APIInstance:
    ctx = llm.LLMContext(platform="t", context=Context(), language="en",
                         assistant="conversation", device_id=None)
    return await llm.async_get_api(hass, "glados", ctx)


async def _call(api: llm.APIInstance, tool: str, **args) -> llm.ToolResult:
    return await api.async_call_tool(llm.ToolInput(tool_name=tool, tool_args=args))


async def test_tools_appear_in_glados(house) -> None:
    hass = house
    _train(hass, "08:12", "08:12")
    await _addon(hass)
    api = await _api(hass)
    assert {"next_train", "set_train_reminder"} <= {t.name for t in api.tools}
    assert "train tools" in api.api_prompt
    result = await _call(api, "next_train")
    assert "minutes_to_the_station" not in result.data  # she took it for the time left
    assert result.data["trains"][0] == {"departs": "08:12", "leave_home": "07:57", "day": "today",
                                        "time_left_before_leaving": "57 minutes", "to": "Amsterdam Centraal", "platform": "1"}
    async_set_addon_enabled(hass, "trains", False)
    assert "next_train" not in {t.name for t in (await _api(hass)).tools}


async def test_heads_up_delay_and_leave_now(house, freezer) -> None:
    hass = house
    _train(hass, "08:12", "08:12", "alternative_transport")
    await _addon(hass)
    said = async_mock_service(hass, "assist_satellite", "announce")
    result = await _call(await _api(hass), "set_train_reminder")
    assert result.data == {"train_departs": "08:12", "day": "today", "leave_home_at": "07:57",
                           "heads_up_at": "07:27"}
    watch = TrainWatch(hass, hass)

    # Heads-up: the train is now 5 minutes late, so leave at 08:02.
    _train(hass, "08:12", "08:17", "alternative_transport")
    freezer.move_to(NOW.replace(hour=7, minute=27))
    [heads_up] = await watch.async_tick()
    assert "is delayed and now leaves at 08:17, platform 1" in heads_up["line"]
    assert "at 08:02" in heads_up["line"] and "replacement transport" in heads_up["line"].lower()
    assert await watch.async_tick() == []

    # Leave now moved with the delay: nothing at 07:57, then at 08:02.
    freezer.move_to(NOW.replace(hour=7, minute=57))
    assert await watch.async_tick() == []
    freezer.move_to(NOW.replace(hour=8, minute=2))
    [leave] = await watch.async_tick()
    assert "Leave home now for the 08:12 train to Amsterdam Centraal, platform 1, delayed to 08:17" in leave["line"]
    assert leave["after"]  # GLaDOS adds a remark
    assert said  # spoken on the satellite (the Announcer voice, or its own when his is missing)


async def test_cancelled_is_said_at_once(house, freezer) -> None:
    hass = house
    _train(hass, "08:12", "08:12")
    await _addon(hass)
    async_mock_service(hass, "assist_satellite", "announce")
    await _call(await _api(hass), "set_train_reminder")
    _train(hass, "08:12", "08:12", "cancelled")
    [said] = await TrainWatch(hass, hass).async_tick()
    assert "has been cancelled" in said["line"]
    assert await TrainWatch(hass, hass).async_tick() == []


async def test_two_people_two_trains(house) -> None:
    hass = house
    hass.states.async_set("person.byte", "home", {"friendly_name": "byte", "user_id": "u2"})
    _train(hass, "08:12", "08:12")
    await _addon(hass)
    api = await _api(hass)
    await _call(api, "set_train_reminder", someone_else="morgan")
    await _call(api, "set_train_reminder", someone_else="byte", departure_time="09:12")
    from custom_components.glados.addon import glados_data
    keys = sorted(k for k in glados_data(hass).memory.as_dict() if k.startswith("train reminder"))
    assert keys == ["train reminder person.byte", "train reminder person.morgan"]


async def test_replacement_bus_from_the_ns_route(house, freezer) -> None:
    """Works on the line: a bus between two stations, longer trip, more changes."""
    hass = house
    freezer.move_to(NOW.replace(hour=9, minute=30))
    at = NOW.replace(hour=10, minute=39)
    hass.states.async_set(SENSOR, at.isoformat(), {
        "device_class": "timestamp", "departure_time_planned": "10:39",
        "departure_time_actual": "10:39", "departure_platform_actual": "1",
        "arrival_time_planned": "12:08", "arrival_time_actual": "12:08", "transfers": 2,
        "route": ["Den Helder", "Schagen", "Schagen, NS-halte Stationslaan",
                  "Heerhugowaard, Station Busplatform", "Alkmaar", "Amsterdam Centraal"],
        "status": "alternative_transport",
    })
    await _addon(hass)
    api = await _api(hass)
    [train] = (await _call(api, "next_train")).data["trains"]
    assert train["replacement_bus"] == "from Schagen to Heerhugowaard"
    assert train["arrives"] == "12:08" and train["changes"] == 2
    assert "replacement bus" in api.api_prompt

    said = async_mock_service(hass, "assist_satellite", "announce")
    await _call(api, "set_train_reminder", departure_time="10:39")
    freezer.move_to(NOW.replace(hour=9, minute=54))  # heads-up: 30 before leaving at 10:24
    await TrainWatch(hass, hass).async_tick()
    from urllib.parse import unquote
    text = unquote(" ".join(str(c.data) for c in said))
    assert "replacement bus, from Schagen to Heerhugowaard, 2 changes, arrives 12:08" in text


def test_no_bus_without_bus_stops() -> None:
    from glados_modules.trains import bus_leg
    assert bus_leg(["Den Helder", "Alkmaar", "Amsterdam Centraal"]) == ""


async def test_replacement_buses_in_the_briefing(house, freezer) -> None:
    from custom_components.glados.briefing import async_facts
    from homeassistant.core import SupportsResponse
    hass = house
    freezer.move_to(NOW.replace(hour=8))
    at = NOW.replace(hour=10, minute=39)
    hass.states.async_set(SENSOR, at.isoformat(), {
        "device_class": "timestamp", "departure_time_planned": "10:39",
        "departure_time_actual": "10:39", "arrival_time_actual": "12:08", "transfers": 2,
        "route": ["Den Helder", "Schagen, NS-halte Stationslaan",
                  "Heerhugowaard, Station Busplatform", "Alkmaar", "Amsterdam Centraal"],
        "status": "alternative_transport",
    })
    await _addon(hass)
    async_mock_service(hass, "calendar", "get_events", supports_response=SupportsResponse.ONLY,
                       response={})
    glados = hass.config_entries.async_entries("glados")[0]
    morning = await async_facts(hass, glados.options, morning=True)
    assert "No trains" not in morning  # nobody is going anywhere today
    hass.states.async_set("input_datetime.leave_home_morgan", NOW.replace(hour=10).strftime("%Y-%m-%d %H:%M:%S"),
                          {"has_date": True, "has_time": True})
    morning = await async_facts(hass, glados.options, morning=True)
    # Travelling: their own train line, which says the bus.
    assert ("Your train is the 10:39 to Amsterdam Centraal. Leave home at 10:24. Part of it "
            "is by bus, from Schagen to Heerhugowaard.") in morning


async def test_the_train_after_that_shares_the_routes_bus(house, freezer) -> None:
    from homeassistant.helpers import device_registry as dr, entity_registry as er
    from glados_modules.trains import departures
    hass = house
    freezer.move_to(NOW.replace(hour=11, minute=15))
    source = MockConfigEntry(domain="nederlandse_spoorwegen")
    source.add_to_hass(hass)
    route = dr.async_get(hass).async_get_or_create(
        config_entry_id=source.entry_id, identifiers={("ns", "denhelder-ams")}).id
    reg = er.async_get(hass)
    for name in ("departure", "next_departure"):
        reg.async_get_or_create("sensor", "ns", name, suggested_object_id=f"ekz_{name}",
                                device_id=route)
    hass.states.async_set("sensor.ekz_departure", NOW.replace(hour=11, minute=39).isoformat(), {
        "device_class": "timestamp", "departure_time_planned": "11:39", "transfers": 2,
        "route": ["Den Helder", "Schagen, NS-halte Stationslaan",
                  "Heerhugowaard, Station Busplatform", "Amsterdam Centraal"],
        "status": "alternative_transport"})
    hass.states.async_set("sensor.ekz_next_departure", NOW.replace(hour=12, minute=9).isoformat(),
                          {"device_class": "timestamp"})
    first, after = departures(hass, ["sensor.ekz_departure", "sensor.ekz_next_departure"])
    assert after.planned == "12:09" and after.bus == "from Schagen to Heerhugowaard"
    assert after.to == "Amsterdam Centraal" and after.replaced



async def test_your_train_in_the_morning(house, freezer) -> None:
    from custom_components.glados.briefing import async_facts
    from homeassistant.core import SupportsResponse
    hass = house
    freezer.move_to(NOW.replace(hour=7))
    _train(hass, "08:42", "08:42")
    await _addon(hass)  # 15 minutes to the station
    async_mock_service(hass, "calendar", "get_events", supports_response=SupportsResponse.ONLY,
                       response={})
    hass.states.async_set("input_datetime.leave_home_morgan", NOW.replace(hour=8, minute=20).strftime("%Y-%m-%d %H:%M:%S"),
                          {"has_date": True, "has_time": True})
    glados = hass.config_entries.async_entries("glados")[0]
    morning = await async_facts(hass, glados.options, morning=True)
    assert "Your train is the 08:42 to Amsterdam Centraal, platform 1. Leave home at 08:27." in morning


async def test_no_trains_no_module(house) -> None:
    assert "next_train" not in {t.name for t in (await _api(house)).tools}


async def test_found_without_picking(house) -> None:
    """A departure sensor named like one is found; no settings needed."""
    hass = house
    _train(hass, "08:12", "08:12")
    entry = hass.config_entries.async_entries("glados")[0]
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert "next_train" in {t.name for t in (await _api(hass)).tools}


async def test_the_old_add_on_wins(house) -> None:
    hass = house
    _train(hass, "08:12", "08:12")
    MockConfigEntry(domain="glados_trains").add_to_hass(hass)
    await _addon(hass)
    assert "next_train" not in {t.name for t in (await _api(hass)).tools}


def test_every_module_is_named_a_module() -> None:
    from custom_components.glados.modules import MODULE_KEYS, all_modules
    assert {m.key for m in all_modules()} == set(MODULE_KEYS)
