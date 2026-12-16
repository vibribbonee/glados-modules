"""Every module in this repository, loaded by GLaDOS the way the marketplace installs it.

Run from a ha-glados checkout next to this one:

    ./test.sh            (with ha-glados checked out next to this folder)
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
import shutil

from homeassistant.core import Context
from homeassistant.helpers import llm

from tests.conftest import NOW
from tests.sim import setup

HERE = Path(__file__).resolve().parent.parent / "glados_modules"


def _install(hass, tmp_path: Path) -> None:
    hass.config.config_dir = str(tmp_path)
    shutil.copytree(HERE, tmp_path / "glados_modules")


CTX = llm.LLMContext(platform="t", context=Context(), language="en", assistant="c", device_id=None)


async def _tools(hass) -> dict:
    api = await llm.async_get_api(hass, "glados", CTX)
    return {t.name: t for t in api.tools}


async def _ask(hass, name: str) -> dict:
    return (await (await _tools(hass))[name].async_call(hass, llm.ToolInput(name, {}), CTX)).data


def _listen(monkeypatch, key: str) -> list[str]:
    """What the module asks her to say."""
    import sys
    said: list[str] = []

    async def announce(hass, request, context=None):
        said.append(request.facts)
        return {"spoken": True}

    monkeypatch.setattr(sys.modules[f"glados_modules.{key}"], "async_announce", announce)
    return said


async def test_a_house_without_them(home, tmp_path: Path) -> None:
    from custom_components.glados.modules.local import ERRORS
    _install(home.hass, tmp_path)
    await setup(home.hass, {})
    tools = await _tools(home.hass)
    assert "post" not in tools and "printer_status" not in tools
    assert not home.hass.data.get(ERRORS)  # loaded fine, just not offered


async def test_letterbox(home, tmp_path: Path, monkeypatch) -> None:
    hass = home.hass
    home.entity("binary_sensor.letterbox_flap", "off", friendly_name="Letterbox flap")
    _install(hass, tmp_path)
    await setup(hass, {})
    said = _listen(monkeypatch, "letterbox")
    hass.states.async_set("binary_sensor.letterbox_flap", "on")
    await hass.async_block_till_done()
    assert len((await _ask(hass, "post"))["post_today_at"]) == 1
    hass.states.async_set("binary_sensor.letterbox_flap", "off")
    hass.states.async_set("binary_sensor.letterbox_flap", "on")  # the flap again: one delivery
    await hass.async_block_till_done()
    assert len((await _ask(hass, "post"))["post_today_at"]) == 1
    assert said in ([], ["The post has arrived."])  # spoken only when someone is home


async def test_printer(home, tmp_path: Path, monkeypatch) -> None:
    hass = home.hass
    status = {"options": ["idle", "printing", "paused", "finished", "failed"], "friendly_name": "Prusa status",
              "device_class": "enum"}
    home.entity("sensor.prusa_status", "printing", **status)
    _install(hass, tmp_path)
    await setup(hass, {})
    said = _listen(monkeypatch, "printer3d")
    assert (await _ask(hass, "printer_status"))["printers"][0]["status"] == "printing"
    hass.states.async_set("sensor.prusa_status", "failed", status)
    await hass.async_block_till_done()
    assert said and "failed" in said[0]
    hass.states.async_set("sensor.prusa_status", "printing", status)
    hass.states.async_set("sensor.prusa_status", "finished", status)
    await hass.async_block_till_done()
    assert "The 3D print has finished" in said[-1]


async def test_parcels_module(home) -> None:
    from homeassistant.helpers import llm
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from glados_modules import parcels
    hass = home.hass
    await setup(hass, {})
    assert not parcels.parcel_sensors(hass)  # a house without parcel tracking: no module
    hass.states.async_set("sensor.packages_out_for_delivery", "2", {"friendly_name": "Out for delivery",
                                                                    "packages": [{"name": "Shoes"}, {"name": "Cable"}]})
    hass.states.async_set("sensor.postnl_parcel_shoes", "In transit", {"window": "14:00-16:00"})
    assert parcels.briefing(hass, True) == ["2 parcels are out for delivery today."]
    assert parcels.briefing(hass, False) == []
    result = await parcels.Parcels(None).run(hass, {}, None)
    assert isinstance(result, llm.ToolResult) and result.data["out_for_delivery_today"] == 2
    assert {"name": "postnl parcel shoes", "state": "In transit", "window": "14:00-16:00"} in [
        {**s, "name": s["name"].lower()} for s in result.data["sensors"]]


async def test_a_thirsty_plant(home, freezer) -> None:
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from glados_modules.plants import Plants
    hass = home.hass
    freezer.move_to(NOW.replace(hour=11))
    entry, run = await setup(hass, {})
    home.entity("sensor.monstera_soil_moisture", "12", area=home.bedroom, device_class="moisture",
                unit_of_measurement="%", friendly_name="Monstera soil moisture")
    home.entity("sensor.bathroom_moisture", "80", area=home.office, device_class="moisture")  # a leak sensor
    plants = Plants(hass, entry.runtime_data)
    first = await plants.async_tick()
    assert first["spoken"] and "Monstera" in first["speech"]
    assert await plants.async_tick() is None  # once a day
    freezer.tick(timedelta(days=1))
    assert (await plants.async_tick())["spoken"]
    freezer.tick(timedelta(days=1))
    assert await plants.async_tick() is None  # twice at most
    hass.states.async_set("sensor.monstera_soil_moisture", "60", {"device_class": "moisture"})
    await plants.async_tick()
    assert entry.runtime_data.memory.get("plant sensor.monstera_soil_moisture") is None  # watered
