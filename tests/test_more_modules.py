"""The household modules: each offered only when its house has the thing, each doing its job.

Run with ./test.sh (ha-glados checked out next to this folder).
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
import shutil

from homeassistant.core import Context
from homeassistant.helpers import llm
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_mock_service

from tests.sim import setup

HERE = Path(__file__).resolve().parent.parent / "glados_modules"
CTX = llm.LLMContext(platform="t", context=Context(), language="en", assistant="c", device_id=None)
NEW = ("routines", "bins", "weather_warnings", "energy", "car", "vacuum", "doorbell", "pets",
       "buses", "receipt_printer", "focus", "music", "plants")
TOOLS = {"run_routine", "bins", "weather_warnings", "energy", "car", "vacuum", "doorbell", "pets",
         "pet_fed", "next_bus", "print_receipt", "play_music"}


async def _start(hass, tmp_path: Path) -> None:
    hass.config.config_dir = str(tmp_path)
    shutil.copytree(HERE, tmp_path / "glados_modules")
    await setup(hass, {})


async def _tools(hass) -> dict:
    api = await llm.async_get_api(hass, "glados", CTX)
    return {t.name: t for t in api.tools}


async def _call(hass, tool: str, **args) -> dict:
    return (await (await _tools(hass))[tool].async_call(hass, llm.ToolInput(tool, args), CTX)).data


async def test_an_empty_house_offers_none_of_them(home, tmp_path: Path) -> None:
    from custom_components.glados.modules.local import ERRORS, LOADED
    await _start(home.hass, tmp_path)
    assert not home.hass.data.get(ERRORS)
    assert set(NEW) <= set(home.hass.data.get(LOADED) or {})
    # focus works in any house; the rest need something to read
    assert not (TOOLS & set(await _tools(home.hass)))


async def test_every_manifest_is_complete() -> None:
    import json
    for folder in sorted(HERE.iterdir()):
        if not (folder / "glados_module.json").exists():
            continue
        manifest = json.loads((folder / "glados_module.json").read_text())
        assert manifest["name"] and manifest["what"] and manifest["icon"].startswith("mdi:"), folder.name
        assert manifest.get("image") == "icon.svg" and (folder / "icon.svg").exists(), folder.name
        assert manifest.get("settings"), f"{folder.name} has no settings"
        for item in manifest["settings"]:
            assert item["name"] and item.get("label") and "selector" in item, (folder.name, item)


async def test_routines(home, tmp_path: Path) -> None:
    hass = home.hass
    home.entity("script.movie_night", "off", friendly_name="Movie night")
    home.entity("scene.dinner", "scening", friendly_name="Dinner")
    from homeassistant.helpers import label_registry as lr, entity_registry as er
    label = lr.async_get(hass).async_create("routine")
    for e in ("script.movie_night", "scene.dinner"):
        er.async_get(hass).async_update_entity(e, labels={label.label_id})
    started = async_mock_service(hass, "script", "turn_on")
    await _start(hass, tmp_path)
    found = await _call(hass, "run_routine", name="movie night")
    assert found == {"ran": "Movie night"} and started[-1].data["entity_id"] == "script.movie_night"
    assert (await _call(hass, "run_routine", name="launch the rockets"))["ran"] is None


async def test_bins(home, tmp_path: Path) -> None:
    hass = home.hass
    tomorrow = (dt_util.now() + timedelta(days=1)).date().isoformat()
    home.entity("sensor.waste_paper", tomorrow, friendly_name="Paper bin")
    await _start(hass, tmp_path)
    found = await _call(hass, "bins")
    assert found["collections"][0]["what"] == "Paper bin" and found["collections"][0]["in_days"] == 1


async def test_weather_warnings(home, tmp_path: Path) -> None:
    hass = home.hass
    from homeassistant.helpers import entity_registry as er
    er.async_get(hass).async_get_or_create("binary_sensor", "meteoalarm", "nl", suggested_object_id="meteoalarm")
    hass.states.async_set("binary_sensor.meteoalarm", "on", dict( friendly_name="Meteoalarm", awareness_level="3; orange; Severe",
                awareness_type="1; Wind", event="Orange wind warning", headline="Strong wind gusts"))
    await _start(hass, tmp_path)
    found = await _call(hass, "weather_warnings")
    assert "wind" in str(found).lower()


async def test_energy_cheapest_hours(home, tmp_path: Path) -> None:
    hass = home.hass
    start = dt_util.now().replace(minute=0, second=0, microsecond=0)
    today = [{"start": (start + timedelta(hours=h)).isoformat(), "value": 0.30 - (0.2 if h == 3 else 0)}
             for h in range(12)]
    home.entity("sensor.electricity_price", "0.30", friendly_name="Electricity price",
                unit_of_measurement="EUR/kWh", raw_today=today)
    await _start(hass, tmp_path)
    found = await _call(hass, "energy", hours=1)
    assert "cheapest" in str(found).lower() or "starts" in str(found)


async def test_vacuum(home, tmp_path: Path) -> None:
    hass = home.hass
    home.entity("vacuum.robot", "docked", friendly_name="Robot")
    started = async_mock_service(hass, "vacuum", "start")
    await _start(hass, tmp_path)
    await _call(hass, "vacuum", action="start")
    assert started and started[-1].data["entity_id"] == "vacuum.robot"


async def test_doorbell(home, tmp_path: Path, monkeypatch) -> None:
    import sys
    hass = home.hass
    home.entity("binary_sensor.front_doorbell", "off", friendly_name="Front doorbell")
    await _start(hass, tmp_path)
    said: list[str] = []

    async def announce(hass, request, context=None):
        said.append(request.facts)
        return {"spoken": True}

    monkeypatch.setattr(sys.modules["glados_modules.doorbell"], "async_announce", announce)
    hass.states.async_set("binary_sensor.front_doorbell", "on")
    await hass.async_block_till_done()
    assert said == ["Someone is at the front door."]


async def test_pets(home, tmp_path: Path) -> None:
    hass = home.hass
    await _start(hass, tmp_path)
    from custom_components.glados.addon import save_module_settings
    save_module_settings(hass, "pets", {"names": "Pixel"})
    entry = hass.config_entries.async_entries("glados")[0]
    await hass.config_entries.async_reload(entry.entry_id)  # her page does this after a save
    await hass.async_block_till_done()
    await _call(hass, "pet_fed", pet="Pixel")
    assert "pixel" in str(await _call(hass, "pets")).lower()


async def test_focus_keeps_the_room_quiet(home, tmp_path: Path) -> None:
    import sys
    hass = home.hass
    await _start(hass, tmp_path)
    await _call(hass, "focus", minutes=25)
    focus = sys.modules["glados_modules.focus"]
    assert "*" in focus.quiet(hass)
    assert (await _call(hass, "focus"))["minutes_left"] > 20
    await _call(hass, "focus", minutes=0)
    assert not focus.quiet(hass)


async def test_picked_entities_win(home, tmp_path: Path) -> None:
    """An entity picked in the settings is used even when its name says nothing."""
    hass = home.hass
    home.entity("vacuum.a", "docked", friendly_name="A")
    home.entity("vacuum.b", "docked", friendly_name="B")
    await _start(hass, tmp_path)
    from custom_components.glados.addon import save_module_settings
    save_module_settings(hass, "vacuum", {"vacuums": ["vacuum.b"]})
    import sys
    assert sys.modules["glados_modules.vacuum"].vacuums(hass) == ["vacuum.b"]


async def test_bed_warmer(home, tmp_path: Path, freezer, monkeypatch) -> None:
    """Warmed before bedtime and off after its run; a warm night skipped; 'warm my bed'."""
    import sys
    hass = home.hass
    freezer.move_to(dt_util.now().replace(hour=21, minute=50))
    home.entity("switch.electric_blanket", "off", area=home.bedroom, friendly_name="Electric blanket")
    await _start(hass, tmp_path)
    module = sys.modules["glados_modules.bed_warmer"]
    on = async_mock_service(hass, "homeassistant", "turn_on")
    off = async_mock_service(hass, "homeassistant", "turn_off")
    said: list[str] = []

    async def announce(hass, request, context=None):
        said.append(request.facts)
        return {"spoken": True}

    monkeypatch.setattr(module, "async_announce", announce)
    bed = dt_util.now().replace(hour=22, minute=15, second=0, microsecond=0)
    monkeypatch.setattr(module, "bedtime", lambda hass, area, now: bed)
    warmer = module.Warmer(hass)
    [done] = await warmer.tick()  # 21:50, bedtime 22:15, 30 minutes before: warm
    assert done["warming"] == "switch.electric_blanket" and on and "ready at 22:15" in said[0]
    assert await warmer.tick() == []  # once a night
    hass.states.async_set("switch.electric_blanket", "on")
    freezer.tick(timedelta(minutes=61))
    assert (await warmer.tick()) == [{"off": "switch.electric_blanket"}] and off
    # A warm night: skipped.
    hass.states.async_set("switch.electric_blanket", "off")
    hass.states.async_set("sensor.bedroom_temperature", "23", {"device_class": "temperature"})
    bed = bed + timedelta(days=1)
    freezer.move_to(bed - timedelta(minutes=20))
    [done] = await warmer.tick()
    assert done["skipped"] == "switch.electric_blanket"
    # Asked for: on now.
    result = await _call(hass, "warm_bed", minutes=20)
    assert result["warming"].lower() == "electric blanket"


async def test_guests(home, tmp_path: Path) -> None:
    hass = home.hass
    home.entity("switch.router_guest_wifi_5g", "off", friendly_name="Router Guest WIFI 5G")
    await _start(hass, tmp_path)
    on = async_mock_service(hass, "switch", "turn_on")
    off = async_mock_service(hass, "switch", "turn_off")
    result = await _call(hass, "guests", on=True)
    assert result["guest_wifi"] == "on" and on[-1].data["entity_id"] == ["switch.router_guest_wifi_5g"]
    assert (await _call(hass, "guests"))["guest_mode"]
    await _call(hass, "guests", on=False)
    assert off[-1].data["entity_id"] == ["switch.router_guest_wifi_5g"]
    assert not (await _call(hass, "guests"))["guest_mode"]


async def test_hvc_bins_and_street_cleaning(home, tmp_path: Path) -> None:
    """HVC Groep: a date per bin with days_until_pickup; the summary sensors left out;
    street cleaning said as its own line."""
    import sys
    from homeassistant.helpers import entity_registry as er
    hass = home.hass
    tomorrow = (dt_util.now() + timedelta(days=1)).date()
    reg = er.async_get(hass)
    for key, name, state, attrs in (
            ("gft", "Green bin (organic)", tomorrow.strftime("%d-%m-%Y"), {"days_until_pickup": 1, "day": "tomorrow"}),
            ("cleaning", "Cleaning", tomorrow.isoformat(), {"days_until_pickup": 1}),
            ("pickup_tomorrow", "Pickup tomorrow", "gft", {})):
        reg.async_get_or_create("sensor", "hvcgroep", key, suggested_object_id=f"hvc_{key}")
        hass.states.async_set(f"sensor.hvc_{key}", state, {"friendly_name": name, **attrs})
    await _start(hass, tmp_path)
    bins = sys.modules["glados_modules.bins"]
    found = await bins.collections(hass)
    assert {c["what"] for c in found} == {"Green bin (organic)", "Cleaning"}
    [line] = bins.briefing(hass, morning=False)
    assert line.startswith("Green bin (organic) goes out tonight") and "street is cleaned tomorrow" in line


async def test_receipt_printer_lists_by_any_name(home, tmp_path: Path) -> None:
    """A list by its name, its alias or another name from the settings; the printer's own
    list layout; a store goes to Household Shopping."""
    import sys
    from homeassistant.config_entries import ConfigEntryState
    from homeassistant.helpers import entity_registry as er
    from pytest_homeassistant_custom_component.common import MockConfigEntry
    hass = home.hass
    printer = MockConfigEntry(domain="epson_receipt_printer", title="Epson")
    printer.add_to_hass(hass)
    printer.mock_state(hass, ConfigEntryState.LOADED)
    reg = er.async_get(hass)
    for key, name in (("shopping_list", "Shopping list"), ("byte", "Byte's list")):
        reg.async_get_or_create("todo", "local_todo", key, suggested_object_id=key)
        hass.states.async_set(f"todo.{key}", "2", {"friendly_name": name})
    reg.async_update_entity("todo.byte", aliases={"the cat's list"})
    await _start(hass, tmp_path)
    from custom_components.glados.addon import save_module_settings
    save_module_settings(hass, "receipt_printer", {"other_names": "Shopping list: boodschappen, groceries"})
    module = sys.modules["glados_modules.receipt_printer"]
    assert module._find_list(hass, "boodschappen", None) == "todo.shopping_list"
    assert module._find_list(hass, "the cat's list", None) == "todo.byte"
    assert module._find_list(hass, "byte", None) == "todo.byte"
    assert module._find_list(hass, "", None) == "todo.shopping_list"
    assert module._find_list(hass, "rocket parts", None) is None
    printed = async_mock_service(hass, "epson_receipt_printer", "print_shopping_list")
    trips = async_mock_service(hass, "household_shopping", "request")
    await hass.config_entries.async_reload(hass.config_entries.async_entries("glados")[0].entry_id)
    await hass.async_block_till_done()
    assert (await _call(hass, "print_receipt", what="list", list_name="groceries"))["printed"]
    assert printed[-1].data["entity_id"] == "todo.shopping_list"
    missing = await _call(hass, "print_receipt", what="list", list_name="rocket parts")
    assert not missing["printed"] and "Byte's list" in missing["lists"]
    await _call(hass, "print_receipt", what="list", store="Albert Heijn")
    assert trips[-1].data == {"operation": "start", "store": "Albert Heijn"}


async def test_person_profiles_fill_in_bedtime_and_answer_food(home, tmp_path: Path) -> None:
    """Unshared bedtimes reach her; food on request; care notes never."""
    import sys
    from homeassistant.core import SupportsResponse
    hass = home.hass

    async def get(call):
        return {"people": {"person.morgan": {"bedtime": "23:15", "allergies": ["peanuts"],
                                             "diet": "vegetarian", "medical_notes": "private"}}}

    hass.services.async_register("person_profiles", "get", get, supports_response=SupportsResponse.ONLY)
    await _start(hass, tmp_path)
    await hass.async_block_till_done()
    from custom_components.glados.people import profile, real_people
    morgan = next(p for p in real_people(hass) if p.entity_id == "person.morgan")
    assert profile(hass, morgan, "bedtime") == "23:15"
    assert profile(hass, morgan, "medical_notes") is None
    food = await _call(hass, "food_preferences", person="morgan")
    [only] = food["people"].values()
    assert only == {"allergies": ["peanuts"], "diet": "vegetarian"}
    assert "medical_notes" not in str(sys.modules["glados_modules.person_profiles"].PROFILES)


async def test_printer_plug_and_filament_dryer(home, tmp_path: Path) -> None:
    """Plugs found by name; the plug offered off once a print has cooled, never during
    one; a drying run switches the dryer off at its end."""
    import sys
    from datetime import timedelta
    hass = home.hass
    home.entity("switch.3d_printer", "on", friendly_name="3D Printer")
    home.entity("switch.filament_dryer", "off", friendly_name="Filament Dryer")
    home.entity("switch.filament_dryer_outlet_control_protect", "on", friendly_name="Filament Dryer Outlet control protect")
    home.entity("sensor.p1s_print_status", "printing", friendly_name="P1S Print status",
                options=["printing", "finish", "idle"], device_class="enum")
    await _start(hass, tmp_path)
    switched = async_mock_service(hass, "switch", "turn_off")
    on = async_mock_service(hass, "switch", "turn_on")
    module = sys.modules["glados_modules.printer3d"]
    assert module.printer_plug(hass) == "switch.3d_printer" and module.dryer(hass) == "switch.filament_dryer"
    off = await _call(hass, "printer_power", on=False)
    assert off["done"] is False and not switched
    from custom_components.glados.addon import save_module_settings
    save_module_settings(hass, "printer3d", {"ask_first": False})
    plugs = module.Plugs(hass)
    plugs.memory = hass.config_entries.async_entries("glados")[0].runtime_data.memory
    hass.states.async_set("sensor.p1s_print_status", "finish", {"options": ["printing", "finish", "idle"]})
    plugs.memory.set(module.PRINTED, dt_util.now().isoformat())
    await plugs.tick(dt_util.now() + timedelta(minutes=10))
    assert not switched
    await plugs.tick(dt_util.now() + timedelta(minutes=31))
    assert switched[-1].data["entity_id"] == "switch.3d_printer"
    dry = await _call(hass, "dry_filament", hours=4)
    assert dry["drying"] and on[-1].data["entity_id"] == "switch.filament_dryer"
    hass.states.async_set("switch.filament_dryer", "on")
    await plugs.tick(dt_util.now() + timedelta(hours=4, minutes=1))
    assert switched[-1].data["entity_id"] == "switch.filament_dryer"


async def test_focus_timer_lights(home, tmp_path: Path, freezer) -> None:
    """Green while there's time, amber for the last minutes, red at the end, then back."""
    import sys
    from custom_components.glados.addon import save_module_settings
    hass = home.hass
    home.entity("light.desk_strip", "off", friendly_name="Desk strip", supported_color_modes=["rgb"],
                effect_list=["Solid", "Rainbow"])
    home.entity("light.plain", "off", friendly_name="Plain", supported_color_modes=["brightness"])
    await _start(hass, tmp_path)
    save_module_settings(hass, "focus", {"default_minutes": 25, "say_when_over": False,
                                         "lights": ["light.desk_strip", "light.plain"],
                                         "amber_minutes": 5, "red_minutes": 2})
    on = async_mock_service(hass, "light", "turn_on")
    async_mock_service(hass, "scene", "create")
    back = async_mock_service(hass, "scene", "turn_on")
    focus = sys.modules["glados_modules.focus"]
    watch = focus.Watch(hass)
    start = dt_util.now()
    await _call(hass, "focus", minutes=25)
    await hass.async_block_till_done()
    assert on[-1].data["rgb_color"] == focus.COLOURS["green"]
    assert {c.data["entity_id"] for c in on} == {"light.desk_strip"}  # only colour lights
    assert on[-1].data["effect"] == "Solid"
    freezer.move_to(start + timedelta(minutes=21))
    await watch.tick()
    await hass.async_block_till_done()
    assert on[-1].data["rgb_color"] == focus.COLOURS["amber"]
    freezer.move_to(start + timedelta(minutes=25, seconds=5))
    await watch.tick()
    await hass.async_block_till_done()
    assert on[-1].data["rgb_color"] == focus.COLOURS["red"] and not back
    hass.states.async_set("scene.glados_focus_everywhere", "unknown")
    freezer.move_to(start + timedelta(minutes=27, seconds=10))
    await watch.tick()
    await hass.async_block_till_done()
    assert back and back[-1].data["entity_id"] == "scene.glados_focus_everywhere"
    assert len(on) == 3  # no repeats in between


async def test_focus_survives_a_restart(home, tmp_path: Path, freezer) -> None:
    """A restart mid-session: the timer goes on, and the lights go back as they were."""
    import sys
    from custom_components.glados.addon import save_module_settings
    hass = home.hass
    home.entity("light.desk_strip", "on", friendly_name="Desk strip", supported_color_modes=["rgb"],
                brightness=120, rgb_color=[10, 20, 30])
    await _start(hass, tmp_path)
    save_module_settings(hass, "focus", {"say_when_over": False, "lights": ["light.desk_strip"],
                                         "red_minutes": 1})
    on = async_mock_service(hass, "light", "turn_on")
    focus = sys.modules["glados_modules.focus"]
    start = dt_util.now()
    await _call(hass, "focus", minutes=10)
    for kept in (focus.SESSIONS, focus.PHASES, focus.BEFORE, focus.ENDED):
        kept.clear()  # she restarted: the scene snapshot is gone too
    watch = focus.Watch(hass)
    watch.start(hass, None)()
    assert "*" in focus.quiet(hass)
    freezer.move_to(start + timedelta(minutes=10, seconds=5))
    await watch.tick()  # time's up: red
    freezer.move_to(start + timedelta(minutes=11, seconds=10))
    await watch.tick()  # red over: back as it was
    await hass.async_block_till_done()
    assert on[-1].data == {"entity_id": "light.desk_strip", "brightness": 120, "rgb_color": [10, 20, 30]}
    assert not focus.SESSIONS and not focus.PHASES


async def test_shopping_list_at_the_shop(home, tmp_path: Path) -> None:
    """Arriving at a shop with items on the list: the list goes to their phone, once."""
    import sys
    from homeassistant.core import SupportsResponse
    hass = home.hass
    hass.states.async_set("zone.lidl", "0", {"friendly_name": "Lidl"})
    hass.states.async_set("todo.shopping_list", "2", {"friendly_name": "Shopping list"})
    await _start(hass, tmp_path)
    async_mock_service(hass, "todo", "get_items", supports_response=SupportsResponse.ONLY,
                       response={"todo.shopping_list": {"items": [{"summary": "milk"}, {"summary": "eggs"}]}})
    sent = async_mock_service(hass, "notify", "send_message")
    watch = sys.modules["glados_modules.shopping"].Watch(hass)
    hass.states.async_set("person.morgan", "Lidl", hass.states.get("person.morgan").attributes)
    await hass.async_block_till_done()  # her running watch sends it
    [push] = sent
    assert "milk, eggs" in push.data["message"] and "2 on the list" in push.data["title"]
    assert not await watch.arrived("person.morgan")  # not again within the hour


async def test_thirsty_plant_skips_who_wants_no_notices(home, tmp_path: Path, freezer) -> None:
    """The evening push goes to everyone, except who set Household notices to Never."""
    import sys
    from homeassistant.helpers import entity_registry as er
    from custom_components.glados.people import all_people, phones
    from .conftest import NOW
    from .sim import add_person
    hass = home.hass
    kim = add_person(home, "kim", "Office")
    freezer.move_to(NOW.replace(hour=20, minute=0))
    hass.states.async_set("sensor.fern_moisture", "5", {"device_class": "moisture", "friendly_name": "Fern"})
    await _start(hass, tmp_path)
    people = {p.entity_id: phones(hass, p) for p in all_people(hass)}
    plants = sys.modules["glados_modules.plants"]
    memory = hass.config_entries.async_entries("glados")[0].runtime_data.memory
    watch = plants.Plants(hass, hass.config_entries.async_entries("glados")[0].runtime_data)
    sent = async_mock_service(hass, "notify", "send_message")
    key = plants.TOLD.format("sensor.fern_moisture")
    memory.set(key, "2020-01-01 0")
    await watch.async_tick()
    assert set(sent[-1].data["entity_id"]) == {*people[kim], *people["person.morgan"]}
    select = er.async_get(hass).async_get_entity_id("select", "glados", f"household_notices_{kim}")
    await hass.services.async_call("select", "select_option", {"entity_id": select, "option": "Never"}, blocking=True)
    memory.set(key, "2020-01-01 0")
    await watch.async_tick()
    assert len(sent) == 2 and sent[-1].data["entity_id"] == people["person.morgan"]


async def test_plants_stay_when_sensors_have_not_reported(home, tmp_path: Path) -> None:
    """After a restart a battery sensor has no value yet: the module is there, and quiet."""
    import sys
    hass = home.hass
    hass.states.async_set("sensor.fern_moisture", "unknown", {"device_class": "moisture", "friendly_name": "Fern"})
    await _start(hass, tmp_path)
    plants = sys.modules["glados_modules.plants"]
    assert plants.available(hass) and not plants.thirsty(hass)
    hass.states.async_set("sensor.fern_moisture", "5", {"device_class": "moisture", "friendly_name": "Fern"})
    assert [dry for _, dry in plants.thirsty(hass)] == [True]


async def test_person_profiles_follow_changes(home, tmp_path: Path, freezer) -> None:
    """Started before Person Profiles is ready, she still reads it; a changed profile and
    the quarter-hourly look bring the new values."""
    from datetime import timedelta
    from homeassistant.core import SupportsResponse
    from homeassistant.util import dt as dt_util
    from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed
    from custom_components.glados.people import profile, real_people
    hass = home.hass
    MockConfigEntry(domain="person_profiles").add_to_hass(hass)
    await _start(hass, tmp_path)
    await hass.async_block_till_done()
    morgan = next(p for p in real_people(hass) if p.entity_id == "person.morgan")
    assert profile(hass, morgan, "bedtime") is None
    bedtime = "23:15"

    async def get(call):
        return {"people": {"person.morgan": {"bedtime": bedtime}}}

    async def later(**delta) -> None:
        freezer.tick(timedelta(**delta))
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done(wait_background_tasks=True)

    hass.services.async_register("person_profiles", "get", get, supports_response=SupportsResponse.ONLY)
    state = hass.states.get("person.morgan")
    hass.states.async_set("person.morgan", state.state, {**state.attributes, "diet": "vegan"})
    await hass.async_block_till_done()
    await later(seconds=6)
    assert profile(hass, morgan, "bedtime") == "23:15"
    bedtime = "22:00"
    await later(minutes=16)
    assert profile(hass, morgan, "bedtime") == "22:00"
