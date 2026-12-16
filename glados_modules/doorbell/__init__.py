"""Doorbell: who rang, said in the rooms where people are.

When a doorbell rings (an event entity of the doorbell kind, or a binary sensor named
doorbell, ding, visitor, deurbel, Klingel, …), the Announcer says "Someone is at the
front door" in the rooms where people are; nobody home, it goes to the phones.

With "Describe who is there" on, she first asks an AI task (Home Assistant's own
ai_task, with an agent that can see images) to describe a snapshot from the camera on
the same device or in the same room: "a delivery driver holding a parcel". That sends
the picture to that agent, so it is off by default. "Who was at the door?" answers
with the last rings.
"""

from __future__ import annotations

from datetime import timedelta
import re
from typing import Any

import probatio as p

from homeassistant.core import CALLBACK_TYPE, Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er, llm
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.util import dt as dt_util

from custom_components.glados.addon import (
    VOICE_ANNOUNCER,
    Addon,
    AnnounceRequest,
    GladosTool,
    async_announce,
    module_settings,
    people_home,
)
from custom_components.glados.registry import area_of

DOMAIN = "doorbell"
NAMES = re.compile(r"door ?bell|\bding\b|visitor|deurbel|klingel|sonnette", re.I)
QUIET_FOR = timedelta(seconds=45)


def _picked(hass: HomeAssistant, name: str) -> list[str]:
    """Entities picked in this module's settings; empty means she finds them herself."""
    from custom_components.glados.addon import module_settings
    value = module_settings(hass, 'doorbell').get(name) or []
    return [value] if isinstance(value, str) else [e for e in value if isinstance(e, str)]


def doorbells(hass: HomeAssistant) -> list[str]:
    if picked := _picked(hass, "doorbells"):
        return picked
    found = [s.entity_id for s in hass.states.async_all("event") if s.attributes.get("device_class") == "doorbell"]
    found += [s.entity_id for s in hass.states.async_all("binary_sensor")
              if NAMES.search(s.entity_id) or NAMES.search(s.name or "")
              if s.attributes.get("device_class") in (None, "occupancy", "sound", "vibration")]
    return found


def camera_for(hass: HomeAssistant, bell: str) -> str | None:
    if picked := _picked(hass, "camera"):
        return picked[0]
    registry = er.async_get(hass)
    entry = registry.async_get(bell)
    if entry and entry.device_id:
        same = [e.entity_id for e in er.async_entries_for_device(registry, entry.device_id) if e.domain == "camera"]
        if same:
            return same[0]
    area = area_of(hass, bell)
    here = [c for c in hass.states.async_entity_ids("camera") if area and area_of(hass, c) == area]
    return here[0] if here else None


def _place(name: str) -> str:
    place = re.sub(r"(?i)\b(doorbell|deurbel|klingel|button|ding|ring|visitor|event|press(ed)?)\b", "", name).strip(" -_")
    place = place.lower()
    if not place:
        return "the door"
    # "Front doorbell" is the front door; "Gate bell" stays the gate.
    return f"the {place}" if re.search(r"door|gate|poort|deur|tür|porte", place) else f"the {place} door"


class Watch:
    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.rings: list[dict[str, Any]] = []

    def start(self, hass: HomeAssistant, data: Any) -> CALLBACK_TYPE:
        return async_track_state_change_event(hass, doorbells(hass), self._changed)

    @callback
    def _changed(self, event: Event[EventStateChangedData]) -> None:
        old, new = event.data["old_state"], event.data["new_state"]
        if new is None or new.state in ("unknown", "unavailable"):
            return
        if new.domain == "binary_sensor" and not (new.state == "on" and old is not None and old.state == "off"):
            return
        if new.domain == "event" and old is not None and old.state == new.state:
            return
        now = dt_util.now()
        if self.rings and now - self.rings[-1]["at"] < QUIET_FOR:
            return
        ring = {"at": now, "where": _place(new.name or ""), "described": ""}
        self.rings = (self.rings + [ring])[-10:]
        self.hass.async_create_task(self.ring(new.entity_id, ring))

    async def ring(self, bell: str, ring: dict[str, Any]) -> str:
        settings = module_settings(self.hass, DOMAIN)
        if settings.get("describe") and (camera := camera_for(self.hass, bell)):
            ring["described"] = await self._describe(camera, settings.get("ai_task") or "")
        line = f"Someone is at {ring['where']}" + (f": {ring['described']}" if ring["described"] else ".")
        line = line if line.endswith(".") else line + "."
        if people_home(self.hass):
            result = await async_announce(self.hass, AnnounceRequest(facts=line, voice=VOICE_ANNOUNCER,
                                                                     ignore_schedule=True, important=True))
            if result.get("spoken"):
                return line
        from custom_components.glados.people import phones, household_people
        targets = sorted({t for person in household_people(self.hass) for t in phones(self.hass, person)})
        if targets:
            await self.hass.services.async_call("notify", "send_message",
                                                {"entity_id": targets, "title": "Doorbell", "message": line})
        return line

    async def _describe(self, camera: str, entity_id: str) -> str:
        if not self.hass.services.has_service("ai_task", "generate_data"):
            return ""
        data: dict[str, Any] = {
            "task_name": "doorbell",
            "instructions": "In one short sentence of plain words, describe who is at the door and what they "
                            "carry, for someone inside the house. No names, no guesses about identity.",
            "attachments": [{"media_content_id": f"media-source://camera/{camera}",
                             "media_content_type": "image/jpeg"}]}
        if entity_id:
            data["entity_id"] = entity_id
        try:
            reply = await self.hass.services.async_call("ai_task", "generate_data", data, blocking=True,
                                                        return_response=True)
        except Exception:  # noqa: BLE001 - no description is fine
            return ""
        text = str((reply or {}).get("data") or "").strip().rstrip(".")
        return text[:200]


WATCH: dict[str, Watch] = {}


class Doorbell(GladosTool):
    name = "doorbell"
    description = "Who rang the doorbell recently, and when: 'who was at the door?'."
    parameters = p.Schema({})

    async def run(self, hass: HomeAssistant, args: dict, llm_context: llm.LLMContext) -> llm.ToolResult:
        watch = WATCH.get("watch")
        rings = watch.rings if watch else []
        return llm.ToolResult(data={"rings": [{"at": r["at"].strftime("%H:%M"), "day": r["at"].date().isoformat(),
                                               "where": r["where"], "described": r["described"]}
                                              for r in reversed(rings)]})


def available(hass: HomeAssistant) -> bool:
    return bool(doorbells(hass))


def addon(hass: HomeAssistant) -> Addon:
    WATCH["watch"] = watch = Watch(hass)
    return Addon(domain=DOMAIN, name="Doorbell", tools=lambda data: [Doorbell(data)],
                 prompt=lambda hass: "For who rang the doorbell, use doorbell.", start=watch.start)
