"""Welcome light: coming home in the dark, a light is already on for you."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
import shutil

from pytest_homeassistant_custom_component.common import async_mock_service

from tests.conftest import NOW
from tests.sim import setup

HERE = Path(__file__).resolve().parent.parent / "glados_modules"


def _welcome(hass, tmp_path: Path):
    """The module, installed the way the marketplace does it."""
    import importlib
    hass.config.config_dir = str(tmp_path)
    if not (tmp_path / "glados_modules" / "welcome_light").exists():
        shutil.copytree(HERE / "welcome_light", tmp_path / "glados_modules" / "welcome_light")
    return importlib.import_module("glados_modules.welcome_light").WelcomeLight


async def test_welcome_light_in_the_dark(home, freezer, tmp_path) -> None:
    hass = home.hass
    freezer.move_to(NOW)
    welcome = _welcome(hass, tmp_path)
    entry, _ = await setup(hass, {})
    from homeassistant.helpers import label_registry as lr
    lr.async_get(hass).async_create("glados_welcome")
    home.entity("light.hall", "off", area=home.office, labels={"glados_welcome"},
                supported_color_modes=["color_temp"])
    lit = async_mock_service(hass, "light", "turn_on")
    light = welcome(hass, entry.runtime_data)
    attrs = hass.states.get("person.morgan").attributes
    await light.async_tick()
    hass.states.async_set("person.morgan", "not_home", attrs)
    await light.async_tick()
    freezer.tick(timedelta(minutes=30))
    hass.states.async_set("sun.sun", "above_horizon")
    hass.states.async_set("person.morgan", "home", attrs)
    assert await light.async_tick() == []  # daylight
    hass.states.async_set("person.morgan", "not_home", attrs)
    await light.async_tick()
    freezer.tick(timedelta(minutes=30))
    hass.states.async_set("sun.sun", "below_horizon")
    hass.states.async_set("person.morgan", "home", attrs)
    [done] = await light.async_tick()
    assert done["welcome_light"] == ["light.hall"]
    assert lit[-1].data == {"entity_id": "light.hall", "brightness_pct": 30,
                            "color_temp_kelvin": 2700}


async def test_welcome_light_waits_for_the_room(home, freezer, tmp_path) -> None:
    hass = home.hass
    freezer.move_to(NOW)
    welcome = _welcome(hass, tmp_path)
    entry, _ = await setup(hass, {"welcome_light": 20})
    from homeassistant.helpers import label_registry as lr
    lr.async_get(hass).async_create("glados_welcome")
    home.entity("light.under_bed", "off", area=home.bedroom, labels={"glados_welcome"},
                supported_color_modes=["xy"])
    hass.states.async_set("binary_sensor.bedroom_presence", "off", {"device_class": "presence"})
    hass.states.async_set("light.bedroom_main", "off")
    hass.states.async_set("sun.sun", "below_horizon")
    lit = async_mock_service(hass, "light", "turn_on")
    light = welcome(hass, entry.runtime_data)
    attrs = hass.states.get("person.morgan").attributes
    hass.states.async_set("person.morgan", "not_home", attrs)
    await light.async_tick()
    freezer.tick(timedelta(minutes=30))
    hass.states.async_set("person.morgan", "home", attrs)
    assert await light.async_tick() == [] and not lit  # still at the door
    hass.states.async_set("binary_sensor.bedroom_presence", "on", {"device_class": "presence"})
    [done] = await light.async_tick()
    assert done["welcome_light"] == ["light.under_bed"]
    assert lit[-1].data == {"entity_id": "light.under_bed", "brightness_pct": 20,
                            "rgb_color": [255, 147, 41]}
    # Next time the main light is already on: left alone.
    lit.clear()
    hass.states.async_set("binary_sensor.bedroom_presence", "off", {"device_class": "presence"})
    hass.states.async_set("person.morgan", "not_home", attrs)
    await light.async_tick()
    freezer.tick(timedelta(minutes=30))
    hass.states.async_set("person.morgan", "home", attrs)
    hass.states.async_set("light.bedroom_main", "on")
    hass.states.async_set("binary_sensor.bedroom_presence", "on", {"device_class": "presence"})
    assert await light.async_tick() == [] and not lit

