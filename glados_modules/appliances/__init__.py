"""Appliances finishing: "the washing machine is done".

Pick the power sensors in its settings, or label one (or the smart plug's device)
glados_appliance. 3D printers have their own module. When it has
drawn power for a while (a run) and then stays below the idle level for a few
minutes, the cycle is done: the Announcer says so where people are, with how
long it ran, and GLaDOS adds a remark. Nobody home: their phones.

A run needs ten minutes above the running level, so a kettle or a flicker is
not a cycle, and the idle wait lets a washing machine pause mid-cycle.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import json
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from custom_components.glados.announce import AnnounceRequest
from custom_components.glados.addon import module_settings
from custom_components.glados.const import LABEL_APPLIANCE, VOICE_ANNOUNCER
from custom_components.glados.people import household_people, phones
from custom_components.glados.registry import label_entities
from custom_components.glados.setpieces import appliance_lines

RUNNING_ABOVE = 10.0  # watts
IDLE_BELOW = 3.0
MIN_RUN = timedelta(minutes=10)
IDLE_FOR = timedelta(minutes=4)


def _name(hass: HomeAssistant, entity_id: str) -> str:
    """"Washing machine" from its power sensor or the plug's device name; else "utility room appliance"."""
    from custom_components.glados.registry import spoken_name
    return spoken_name(hass, entity_id, "appliance")


class Appliances:
    """Watches labelled power sensors for a finished cycle."""

    def __init__(self, hass: HomeAssistant, data: Any) -> None:
        self.hass = hass
        self.data = data

    def _sensors(self) -> list[str]:
        picked = [e for e in module_settings(self.hass, "appliances").get("sensors") or [] if isinstance(e, str)]
        return sorted(
            e for e in picked or label_entities(self.hass, LABEL_APPLIANCE)
            if e.startswith("sensor.")
            and (s := self.hass.states.get(e)) is not None
            and (s.attributes.get("device_class") == "power"
                 or s.attributes.get("unit_of_measurement") in ("W", "kW"))
        )

    async def async_tick(self, now: datetime | None = None) -> list[dict[str, Any]]:
        now = dt_util.now()
        settings = module_settings(self.hass, "appliances")
        running_above = float(settings.get("running_above") or RUNNING_ABOVE)
        idle_below = float(settings.get("idle_below") or IDLE_BELOW)
        min_run = timedelta(minutes=float(settings.get("min_run") or MIN_RUN.total_seconds() / 60))
        idle_for = timedelta(minutes=float(settings.get("idle_for") or IDLE_FOR.total_seconds() / 60))
        said: list[dict[str, Any]] = []
        for entity_id in self._sensors():
            state = self.hass.states.get(entity_id)
            try:
                watts = float(state.state) * (1000 if state.attributes.get("unit_of_measurement") == "kW" else 1)
            except (TypeError, ValueError):
                continue
            key = f"appliance {entity_id}"
            run = json.loads(self.data.memory.get(key) or "{}")
            if watts > running_above:
                run.setdefault("started", now.isoformat())
                run.pop("idle_since", None)
            elif watts < idle_below and "started" in run:
                started = dt_util.parse_datetime(run["started"])
                run.setdefault("idle_since", now.isoformat())
                idle_since = dt_util.parse_datetime(run["idle_since"])
                if now - idle_since >= idle_for:
                    if idle_since - started >= min_run:
                        minutes = int((idle_since - started).total_seconds() // 60)
                        said.append(await self._done(entity_id, minutes))
                    run = {}
            self.data.memory.set(key, json.dumps(run))
        return said

    async def _say(self, announcer: str, glados: str, entity_id: str) -> dict[str, Any]:
        result = await self.data.announcer.async_announce(AnnounceRequest(
            facts=announcer, voice=VOICE_ANNOUNCER, glados_line=glados))
        if not result.get("spoken"):
            people = household_people(self.hass)
            people = [p for p in people if p.home] or people
            targets = sorted({x for p in people for x in phones(self.hass, p)})
            if targets:
                await self.hass.services.async_call(
                    "notify", "send_message",
                    {"entity_id": targets, "title": "Done", "message": announcer}, blocking=True)
        return {**result, "appliance": entity_id}

    async def _done(self, entity_id: str, minutes: int) -> dict[str, Any]:
        announcer, glados = appliance_lines(_name(self.hass, entity_id), minutes)
        return await self._say(announcer, glados, entity_id)


def available(hass: HomeAssistant) -> bool:
    return any(s.attributes.get("device_class") == "power" for s in hass.states.async_all("sensor"))


def addon(hass: HomeAssistant):
    from homeassistant.helpers.event import async_track_time_interval
    from custom_components.glados.addon import Addon

    def start(hass: HomeAssistant, data: Any):
        return async_track_time_interval(hass, Appliances(hass, data).async_tick, timedelta(seconds=30))

    return Addon(domain="appliances", name="Appliances", start=start)
