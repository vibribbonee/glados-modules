"""Pets: fed or not, and the litter box.

"I fed Miso", "has the cat been fed?". She keeps who was fed when, and counts a smart
feeder dispensing (any feeder sensor: PetKit, Petlibro, Tuya, a sensor named feeder,
voerbak, Futter). At each feeding time in this module's settings, half an hour on and
nobody fed them since a little before it, the Announcer says so, once.

Litter boxes (Litter-Robot, PetKit, or a sensor named litter) are reported when asked,
and a full one is mentioned in the bedtime briefing.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import json
import re
from typing import Any

import probatio as p

from homeassistant.core import CALLBACK_TYPE, Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers import llm
from homeassistant.helpers.event import async_track_state_change_event, async_track_time_interval
from homeassistant.util import dt as dt_util

from custom_components.glados.addon import (
    VOICE_ANNOUNCER,
    Addon,
    AnnounceRequest,
    GladosTool,
    async_announce,
    glados_data,
    module_settings,
    people_home,
)

DOMAIN = "pets"
FED = "pets fed"  # memory: {pet: [ISO times]}
SAID = "pets reminded {}"
FEEDER = re.compile(r"feeder|feeding|voerbak|voer|futter|dispens", re.I)
LITTER = re.compile(r"litter|kattenbak|katzenklo", re.I)
FULL = re.compile(r"full|vol\b|drawer|bin", re.I)
LATE = timedelta(minutes=30)
EARLY = timedelta(hours=2)


def pets(hass: HomeAssistant) -> list[str]:
    names = str(module_settings(hass, DOMAIN).get("names") or "")
    return [n.strip() for n in re.split(r"[,;]", names) if n.strip()]


def _picked(hass: HomeAssistant, name: str) -> list[str]:
    return [e for e in module_settings(hass, DOMAIN).get(name) or [] if isinstance(e, str)]


def feeders(hass: HomeAssistant) -> list[str]:
    if picked := _picked(hass, "feeders"):
        return picked
    return [s.entity_id for s in hass.states.async_all(("sensor", "binary_sensor", "event"))
            if FEEDER.search(s.entity_id) and ("last" in s.entity_id or s.domain != "sensor"
                                               or s.attributes.get("device_class") == "timestamp")]


def litter(hass: HomeAssistant) -> list[str]:
    if picked := _picked(hass, "litter"):
        return picked
    return [s.entity_id for s in hass.states.async_all(("sensor", "binary_sensor", "vacuum"))
            if LITTER.search(s.entity_id) or LITTER.search(s.name or "")]


def _fed(hass: HomeAssistant) -> dict[str, list[str]]:
    data = glados_data(hass)
    try:
        return json.loads(data.memory.get(FED) or "{}") if data else {}
    except ValueError:
        return {}


def note_fed(hass: HomeAssistant, pet: str, at: datetime | None = None) -> None:
    data = glados_data(hass)
    if data is None:
        return
    fed = _fed(hass)
    week_ago = (dt_util.now() - timedelta(days=7)).isoformat()
    for name in ([pet] if pet else pets(hass) or ["the pets"]):
        fed[name] = [t for t in fed.get(name, []) if t > week_ago] + [(at or dt_util.now()).isoformat()]
    data.memory.set(FED, json.dumps(fed))


def last_fed(hass: HomeAssistant, pet: str) -> datetime | None:
    times = _fed(hass).get(pet, []) + _fed(hass).get("the pets", [])
    return dt_util.parse_datetime(max(times)) if times else None


def _times(hass: HomeAssistant) -> list[str]:
    text = str(module_settings(hass, DOMAIN).get("feeding_times") or "")
    return [t for t in re.findall(r"\b(\d{1,2}:\d{2})\b", text)]


class Watch:
    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass

    def start(self, hass: HomeAssistant, data: Any) -> CALLBACK_TYPE:
        stops = [async_track_time_interval(hass, self.tick, timedelta(minutes=1)),
                 async_track_state_change_event(hass, feeders(hass), self._feeder)]
        return lambda: [stop() for stop in stops]

    @callback
    def _feeder(self, event: Event[EventStateChangedData]) -> None:
        old, new = event.data["old_state"], event.data["new_state"]
        if new is None or old is None or new.state == old.state or new.state in ("unknown", "unavailable", "off"):
            return
        note_fed(self.hass, "")

    async def tick(self, now: datetime | None = None) -> str:
        data = glados_data(self.hass)
        if data is None or not people_home(self.hass):
            return ""
        now = dt_util.now()
        for at in _times(self.hass):
            hour, minute = map(int, at.split(":"))
            due = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
            key = SAID.format(f"{now.date().isoformat()} {at}")
            if not LATE <= now - due < LATE + timedelta(minutes=30) or data.memory.get(key):
                continue
            hungry = [pet for pet in (pets(self.hass) or ["the pets"])
                      if (last := last_fed(self.hass, pet)) is None or last < due - EARLY]
            data.memory.set(key, "yes")
            if not hungry:
                continue
            names = hungry[0] if len(hungry) == 1 else ", ".join(hungry[:-1]) + " and " + hungry[-1]
            line = f"Nobody has fed {names} yet. It was due at {at}."
            await async_announce(self.hass, AnnounceRequest(facts=line, voice=VOICE_ANNOUNCER))
            return line
        return ""


class PetFed(GladosTool):
    name = "pet_fed"
    description = "Note that a pet was just fed: 'I fed Miso', 'the cat's been fed'. pet: its name, empty for all."
    parameters = p.Schema({p.Optional("pet", default=""): str})

    async def run(self, hass: HomeAssistant, args: dict, llm_context: llm.LLMContext) -> llm.ToolResult:
        known = {n.lower(): n for n in pets(hass)}
        pet = known.get(args["pet"].strip().lower(), args["pet"].strip() if not known else "")
        note_fed(hass, pet)
        return llm.ToolResult(data={"noted": pet or "all pets", "at": dt_util.now().strftime("%H:%M")})


class Pets(GladosTool):
    name = "pets"
    description = "Whether the pets were fed today and when, and the litter box: 'has the cat been fed?'."
    parameters = p.Schema({})

    async def run(self, hass: HomeAssistant, args: dict, llm_context: llm.LLMContext) -> llm.ToolResult:
        today = dt_util.start_of_local_day()
        fed = {}
        for pet in pets(hass) or ["the pets"]:
            last = last_fed(hass, pet)
            fed[pet] = {"last_fed": last.strftime("%H:%M") if last else None,
                        "today": bool(last and last >= today)}
        boxes = [{"name": s.name, "state": s.state} for e in litter(hass) if (s := hass.states.get(e))]
        return llm.ToolResult(data={"fed": fed, "feeding_times": _times(hass), "litter": boxes})


def briefing(hass: HomeAssistant, morning: bool) -> list[str]:
    if morning:
        return []
    said = []
    for entity_id in litter(hass):
        state = hass.states.get(entity_id)
        if state and (FULL.search(entity_id) and state.state in ("on", "full", "true")
                      or state.state.lower() in ("drawer full", "cat sensor fault", "full")):
            said.append(f"{state.name}: the litter box needs emptying.")
    return said[:1]


def available(hass: HomeAssistant) -> bool:
    return bool(pets(hass) or feeders(hass) or litter(hass))


def addon(hass: HomeAssistant) -> Addon:
    watch = Watch(hass)
    return Addon(domain=DOMAIN, name="Pets", tools=lambda data: [PetFed(data), Pets(data)],
                 prompt=lambda hass: "For pets: pet_fed when someone says they fed one, pets to answer "
                                     "whether they were fed and about the litter box.",
                 start=watch.start, briefing=briefing)
