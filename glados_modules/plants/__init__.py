"""Plants: she notices a thirsty one.

She likes plants. They are quiet, they grow when treated correctly, and they never ask
her anything. So she notices when one is dry: a soil moisture sensor below its minimum,
or a Plant integration entity that reports a moisture problem.

Said in the plant's room when someone is there in the daytime, once a day, and twice at
most per dry spell. Nobody in that room by the evening of the second day: a push. Watered
(well above the minimum again), it starts over.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import re
from typing import Any

from homeassistant.core import HomeAssistant, State
from homeassistant.util import dt as dt_util

from custom_components.glados.announce import AnnounceRequest
from custom_components.glados.const import LABEL_IGNORE, VOICE_GLADOS
from custom_components.glados.people import household_people, people_home, phones
from custom_components.glados.registry import area_name, area_of, label_entities
from custom_components.glados.rooms import describe
from custom_components.glados.setpieces import plant_line

DRY, WET = 20.0, 35.0  # percent soil moisture, when the plant says nothing itself
DAY_FROM, DAY_UNTIL = 9, 21
PUSH_AT = 19


def _settings(hass: HomeAssistant) -> dict[str, Any]:
    from custom_components.glados.addon import module_settings
    return module_settings(hass, "plants")
TOLD = "plant {}"  # "<first dry date> <times told>"
_PLANT_NAME = re.compile(r"plant|soil|flora|flower|bloem|plant|pflanz|plante|planta|pianta|blom|kasvi|ro[sś]lin|"
                         r"monstera|ficus|cactus|basil|herb|kruid|orchid|fern|palm", re.I)


def _number(state: State | None) -> float | None:
    try:
        return float(state.state) if state is not None else None
    except ValueError:
        return None


def plant_name(hass: HomeAssistant, state: State) -> str:
    """The plant's name: its sensor's or device's name ("Monstera"), else "kitchen plant"."""
    from custom_components.glados.registry import spoken_name
    if state.domain == "plant":
        return state.name or "plant"
    return spoken_name(hass, state.entity_id, "plant")


def _picked(hass: HomeAssistant, name: str) -> list[str]:
    """Entities picked in this module's settings; empty means she finds them herself."""
    from custom_components.glados.addon import module_settings
    value = module_settings(hass, 'plants').get(name) or []
    return [value] if isinstance(value, str) else [e for e in value if isinstance(e, str)]


def thirsty(hass: HomeAssistant) -> list[tuple[State, bool]]:
    """(the plant's state, is it dry) for every plant she can see."""
    found = []
    for state in _plants(hass):
        if state.domain == "plant":
            problem = str(state.attributes.get("problem") or "").lower()
            found.append((state, "moisture low" in problem or "moisture_low" in problem))
        elif (value := _number(state)) is not None:
            found.append((state, value < float(_settings(hass).get("dry_below") or DRY)))
    return found


def _plants(hass: HomeAssistant) -> list[State]:
    """Every plant and soil sensor, also one that has not reported (yet)."""
    ignored = label_entities(hass, LABEL_IGNORE)
    found = []
    for state in hass.states.async_all("plant"):
        if state.entity_id in ignored:
            continue
        found.append(state)
    picked = _picked(hass, "sensors")
    for state in [s for e in picked if (s := hass.states.get(e))] or hass.states.async_all("sensor"):
        if not picked and (state.attributes.get("device_class") != "moisture" or state.entity_id in ignored
                           or not _PLANT_NAME.search(f"{state.entity_id} {state.name}")):
            continue
        found.append(state)
    return found


class Plants:
    """Notices the plants, now and then, on their behalf."""

    def __init__(self, hass: HomeAssistant, data: Any) -> None:
        self.hass = hass
        self.data = data

    async def async_tick(self, now: datetime | None = None) -> dict[str, Any] | None:
        now = dt_util.now()
        memory = self.data.memory
        for state, dry in thirsty(self.hass):
            key = TOLD.format(state.entity_id)
            value = _number(state)
            if not dry:
                if memory.get(key) and (state.domain == "plant" or (value or 0) >= float(_settings(self.hass).get("dry_below") or DRY) + (WET - DRY)):
                    memory.forget(key)  # watered
                continue
            since, _, told = (memory.get(key) or f"{now.date().isoformat()} 0").partition(" ")
            told_n = int(told or 0)
            if memory.get(key) is None:
                memory.set(key, f"{since} 0")
            settings = _settings(self.hass)
            if not settings.get("say_it", True):
                told_n = 2  # never said; the evening push still comes
            if told_n >= 2 or memory.stored_today(f"plant said {state.entity_id}") \
                    or not DAY_FROM <= now.hour < DAY_UNTIL or not people_home(self.hass):
                continue
            area = area_of(self.hass, state.entity_id)
            ctx = describe(self.hass, area) if area else None
            if ctx is not None and ctx.occupied and ctx.satellite:
                name, room = plant_name(self.hass, state), area_name(self.hass, area)
                line = plant_line(name, room, told_n)
                if room and room.lower() in name.lower():  # "kitchen plant" already says where
                    line = line.replace(f" in the {room}", "")
                result = await self.data.announcer.async_announce(AnnounceRequest(
                    facts=line, voice=VOICE_GLADOS, area=area, glados_line=line, chatter=True))
                if result.get("spoken"):
                    memory.set(key, f"{since} {told_n + 1}")
                    memory.set(f"plant said {state.entity_id}", now.isoformat())
                return result
            if settings.get("push", True) and now.hour >= PUSH_AT and since < now.date().isoformat():
                targets = sorted({p for person in household_people(self.hass) for p in phones(self.hass, person)})
                name = plant_name(self.hass, state)
                room = f" in the {area_name(self.hass, area)}" if area and area_name(self.hass, area).lower() not in name.lower() else ""
                message = f"The {name}{room} needs water."
                if targets:
                    await self.hass.services.async_call(
                        "notify", "send_message",
                        {"entity_id": targets, "title": "Thirsty plant", "message": message}, blocking=True)
                memory.set(key, f"{since} 2")
                return {"spoken": False, "pushed": True, "speech": message}
        return None


def available(hass: HomeAssistant) -> bool:
    # Battery sensors have no value for hours after a restart: being there is enough.
    return bool(_plants(hass))


def addon(hass: HomeAssistant):
    from homeassistant.helpers.event import async_track_time_interval
    from custom_components.glados.addon import Addon

    def start(hass: HomeAssistant, data: Any):
        return async_track_time_interval(hass, Plants(hass, data).async_tick, timedelta(seconds=60))

    return Addon(domain="plants", name="Plants", start=start)
