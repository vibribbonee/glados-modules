"""Vacuum: start it, ask after it, hear when it's stuck.

"Start the vacuum", "send the vacuum home", "where's the vacuum?". Any robot vacuum in
Home Assistant; with several, the one named, else the one in the room asked from, else
she asks which.

When one stops with an error (stuck, full bin, lost) she says so once, in the rooms
where people are, else to phones. With the setting on, when everyone has left and it
hasn't cleaned today, the phones get a "Start cleaning" button: it only starts when
someone presses it.
"""

from __future__ import annotations

from datetime import datetime, timedelta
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

DOMAIN = "vacuum"
ACTION = "glados-vacuum-start-{}"
OFFERED = "vacuum offered {}"
CLEANED = "vacuum cleaned {}"
EMPTY_FOR = timedelta(minutes=10)


def _picked(hass: HomeAssistant, name: str) -> list[str]:
    """Entities picked in this module's settings; empty means she finds them herself."""
    from custom_components.glados.addon import module_settings
    value = module_settings(hass, 'vacuum').get(name) or []
    return [value] if isinstance(value, str) else [e for e in value if isinstance(e, str)]


def vacuums(hass: HomeAssistant) -> list[str]:
    return _picked(hass, "vacuums") or hass.states.async_entity_ids("vacuum")


def _pick(hass: HomeAssistant, which: str, area: str | None) -> tuple[str | None, list[str]]:
    found = vacuums(hass)
    if len(found) == 1:
        return found[0], []
    if which:
        named = [v for v in found if which.lower() in (hass.states.get(v).name or v).lower()]
        if len(named) == 1:
            return named[0], []
    if area:
        from custom_components.glados.registry import area_of
        here = [v for v in found if area_of(hass, v) == area]
        if len(here) == 1:
            return here[0], []
    return None, [hass.states.get(v).name for v in found]


class Vacuum(GladosTool):
    name = "vacuum"
    description = ("The robot vacuum: action status (default), start, stop, home (back to the dock), "
                   "locate. Start only when someone asks. which: its name when there are several.")
    parameters = p.Schema({p.Optional("action", default="status"): p.In(["status", "start", "stop", "home", "locate"]),
                           p.Optional("which", default=""): str})

    async def run(self, hass: HomeAssistant, args: dict, llm_context: llm.LLMContext) -> llm.ToolResult:
        if args["action"] == "status":
            return llm.ToolResult(data={"vacuums": [{"name": s.name, "state": s.state,
                                                     "battery": s.attributes.get("battery_level")}
                                                    for v in vacuums(hass) if (s := hass.states.get(v))]})
        from custom_components.glados.llm_api import _here
        entity_id, which = _pick(hass, args["which"], _here(hass, llm_context) if llm_context else None)
        if entity_id is None:
            return llm.ToolResult(data={"which": which})
        service = {"start": "start", "stop": "stop", "home": "return_to_base", "locate": "locate"}[args["action"]]
        await hass.services.async_call("vacuum", service, {"entity_id": entity_id}, blocking=False)
        return llm.ToolResult(data={"done": args["action"], "vacuum": hass.states.get(entity_id).name})


class Watch:
    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.empty_since: datetime | None = None

    def start(self, hass: HomeAssistant, data: Any) -> CALLBACK_TYPE:
        stops = [async_track_state_change_event(hass, vacuums(hass), self._changed),
                 async_track_time_interval(hass, self.tick, timedelta(minutes=1)),
                 hass.bus.async_listen("mobile_app_notification_action", self._button)]
        return lambda: [stop() for stop in stops]

    @callback
    def _changed(self, event: Event[EventStateChangedData]) -> None:
        old, new = event.data["old_state"], event.data["new_state"]
        if new is None or old is None or new.state == old.state:
            return
        data = glados_data(self.hass)
        if new.state == "cleaning" and data:
            data.memory.set(CLEANED.format(dt_util.now().date().isoformat()), "yes")
        if new.state == "error":
            error = new.attributes.get("error") or new.attributes.get("status") or "it stopped with an error"
            self.hass.async_create_task(self._tell(f"{new.name} needs help: {error}."))

    async def _tell(self, line: str) -> None:
        result = await async_announce(self.hass, AnnounceRequest(facts=line, voice=VOICE_ANNOUNCER))
        if not result.get("spoken"):
            from custom_components.glados.people import phones, household_people
            targets = sorted({t for p_ in household_people(self.hass) for t in phones(self.hass, p_)})
            if targets:
                await self.hass.services.async_call("notify", "send_message",
                                                    {"entity_id": targets, "title": "Vacuum", "message": line})

    async def tick(self, now: datetime | None = None) -> bool:
        data = glados_data(self.hass)
        if data is None or not module_settings(self.hass, DOMAIN).get("offer_when_out"):
            return False
        now = dt_util.now()
        if people_home(self.hass):
            self.empty_since = None
            return False
        self.empty_since = self.empty_since or now
        today = now.date().isoformat()
        if now - self.empty_since < EMPTY_FOR or data.memory.get(OFFERED.format(today)) \
                or data.memory.get(CLEANED.format(today)) or not 8 <= now.hour < 20:
            return False
        docked = [v for v in vacuums(self.hass) if (s := self.hass.states.get(v)) and s.state in ("docked", "idle")]
        if not docked:
            return False
        data.memory.set(OFFERED.format(today), "yes")
        from custom_components.glados.people import app_phones, household_people
        tag = ACTION.format(today)
        for person in household_people(self.hass):
            for service in app_phones(self.hass, person):
                await self.hass.services.async_call("notify", service, {
                    "title": "Vacuum", "message": "Everyone's out. Clean now?",
                    "data": {"tag": tag, "actions": [{"action": tag, "title": "Start cleaning"}]}}, blocking=True)
        return True

    async def _button(self, event: Event) -> None:
        if str(event.data.get("action") or "") != ACTION.format(dt_util.now().date().isoformat()):
            return
        for entity_id in vacuums(self.hass):
            if (s := self.hass.states.get(entity_id)) and s.state in ("docked", "idle"):
                await self.hass.services.async_call("vacuum", "start", {"entity_id": entity_id}, blocking=False)


def available(hass: HomeAssistant) -> bool:
    return bool(vacuums(hass))


def addon(hass: HomeAssistant) -> Addon:
    watch = Watch(hass)
    return Addon(domain=DOMAIN, name="Vacuum", tools=lambda data: [Vacuum(data)],
                 prompt=lambda hass: "For the robot vacuum, use vacuum.", start=watch.start)
