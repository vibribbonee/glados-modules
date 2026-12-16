"""Bed warmer: a warm bed at bedtime, not on a warm night.

An electric blanket or heated mattress pad (on a smart plug, or one with its own
integration) goes on a while before the bedtime GLaDOS knows for the people of that
room (their alarm minus their sleep goal, or their usual bedtime), and off again after a
set time. The Announcer says when it will be ready.

On a warm night it stays off. If the bedroom has air conditioning and it is really warm,
her phone offers to switch that on instead (a button: never on unasked). "Warm my bed"
works at any time. "Ask first" turns the evening switch-on into a button as well.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import probatio as p

from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant
from homeassistant.helpers import llm
from homeassistant.helpers.event import async_track_time_interval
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
    phones,
)

DOMAIN = "bed_warmer"
KINDS = ("switch", "climate", "input_boolean", "light", "fan")
WARMED = "bed warmer {} {}"  # memory: entity, date -> done for tonight
UNTIL = "bed warmer until {}"  # memory: entity -> when it goes off
ACTION_WARM = "GLADOS_BED_WARM_{}"
ACTION_AC = "GLADOS_BED_AC_{}"


def _settings(hass: HomeAssistant) -> dict[str, Any]:
    return module_settings(hass, DOMAIN)


def warmers(hass: HomeAssistant) -> list[str]:
    """Picked in the settings, else anything named blanket, heated mattress, …"""
    from custom_components.glados.rooms import BED_WARMER
    picked = [e for e in _settings(hass).get("warmers") or [] if isinstance(e, str)]
    if picked:
        return picked
    return sorted(s.entity_id for s in hass.states.async_all(KINDS)
                  if BED_WARMER.search(f"{s.entity_id} {s.name}"))


def _on(hass: HomeAssistant, entity_id: str) -> bool:
    state = hass.states.get(entity_id)
    return state is not None and state.state not in ("off", "unavailable", "unknown")


async def _switch(hass: HomeAssistant, entity_id: str, on: bool) -> None:
    if entity_id.startswith("climate."):
        await hass.services.async_call("climate", "set_hvac_mode",
                                       {"entity_id": entity_id, "hvac_mode": "heat" if on else "off"}, blocking=True)
    else:
        await hass.services.async_call("homeassistant", "turn_on" if on else "turn_off",
                                       {"entity_id": entity_id}, blocking=True)


def bedtime(hass: HomeAssistant, area: str | None, now: datetime) -> datetime | None:
    """The earliest upcoming bedtime of the people home who sleep in this room (or of
    everyone home, when nobody's bedroom is known)."""
    from custom_components.glados.bedtime import bedtime_for
    from custom_components.glados.ownership import owners
    data = glados_data(hass)
    options = data.options if data else {}
    home = people_home(hass)
    mine = {p.entity_id for p in owners(hass, data.memory, area)} if data and area else set()
    here = [person for person in home if person.entity_id in mine]
    times = []
    for person in here or home:
        bed = bedtime_for(hass, options, person, now)
        when = bed.target or bed.bedtime
        if when is not None and when > now - timedelta(hours=1):
            times.append(when)
    return min(times, default=None)


class Warmer:
    """Each minute: is it time to warm a bed, or to switch one off?"""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass

    def start(self, hass: HomeAssistant, data: Any) -> CALLBACK_TYPE:
        stop_tick = async_track_time_interval(hass, self.tick, timedelta(minutes=1))
        stop_buttons = hass.bus.async_listen("mobile_app_notification_action", self._button)

        def stop() -> None:
            stop_tick()
            stop_buttons()
        return stop

    async def tick(self, now: datetime | None = None) -> list[dict[str, Any]]:
        from custom_components.glados.registry import area_of
        from custom_components.glados.rooms import describe
        hass, now = self.hass, dt_util.now()
        data = glados_data(hass)
        if data is None:
            return []
        settings = _settings(hass)
        memory, done = data.memory, []
        for entity_id in warmers(hass):
            # Off again when its time is up.
            until = dt_util.parse_datetime(memory.get(UNTIL.format(entity_id)) or "")
            if until is not None and now >= until:
                memory.forget(UNTIL.format(entity_id))
                if _on(hass, entity_id):
                    await _switch(hass, entity_id, False)
                    done.append({"off": entity_id})
                continue
            if _on(hass, entity_id) or not settings.get("before_bedtime", True):
                continue
            area = area_of(hass, entity_id)
            bed = bedtime(hass, area, now)
            lead = timedelta(minutes=float(settings.get("minutes_before") or 30))
            if bed is None or not bed - lead <= now < bed:
                continue
            key = WARMED.format(entity_id, bed.date().isoformat())
            if memory.get(key):
                continue
            memory.set(key, now.isoformat())
            ctx = describe(hass, area) if area else None
            warm = float(settings.get("skip_above") or 20)
            if ctx is not None and ctx.temperature is not None and ctx.temperature >= warm:
                done.append(await self._warm_night(entity_id, ctx, settings))
                continue
            if settings.get("ask_first"):
                await self._push(f"Bedtime at {bed:%H:%M}. Warm the bed?", ACTION_WARM.format(entity_id), "Warm it")
                done.append({"asked": entity_id})
                continue
            done.append(await self.warm(entity_id, bed))
        return done

    async def warm(self, entity_id: str, ready: datetime | None = None, minutes: float | None = None) -> dict[str, Any]:
        """On now, off after its run time; said in its room."""
        from custom_components.glados.registry import area_of
        data = glados_data(self.hass)
        now = dt_util.now()
        run = timedelta(minutes=float(minutes or _settings(self.hass).get("run_minutes") or 60))
        await _switch(self.hass, entity_id, True)
        if data is not None:
            data.memory.set(UNTIL.format(entity_id), (now + run).isoformat())
        ready = ready or now + min(run, timedelta(minutes=30))
        line = f"The bed is warming. It will be ready at {ready:%H:%M}, and switches off at {now + run:%H:%M}."
        result = await async_announce(self.hass, AnnounceRequest(
            facts=line, voice=VOICE_ANNOUNCER, area=area_of(self.hass, entity_id), anywhere=False))
        return {**result, "warming": entity_id}

    async def _warm_night(self, entity_id: str, ctx: Any, settings: dict[str, Any]) -> dict[str, Any]:
        from custom_components.glados.units import degrees
        result: dict[str, Any] = {"skipped": entity_id, "temperature": ctx.temperature}
        ac_above = float(settings.get("offer_ac_above") or 24)
        cooler = next((e for e in ctx.coolers if not _on(self.hass, e)), None)
        if settings.get("offer_ac", True) and cooler and ctx.temperature >= ac_above:
            await self._push(f"It is {degrees(ctx.temperature)} degrees in the bedroom: no blanket tonight. "
                             "Cool it down before bed?", ACTION_AC.format(cooler), "Cool it")
            result["offered"] = cooler
        return result

    async def _push(self, message: str, action: str, title: str) -> None:
        targets = sorted({x for person in people_home(self.hass) for x in phones(self.hass, person)})
        for target in targets:
            service = target.split(".", 1)[1]
            if self.hass.services.has_service("notify", service):
                await self.hass.services.async_call("notify", service, {
                    "title": "Bed", "message": message,
                    "data": {"tag": "glados-bed-warmer", "actions": [{"action": action, "title": title}]}},
                    blocking=True)

    async def _button(self, event: Event) -> None:
        action = str(event.data.get("action") or "")
        if action.startswith("GLADOS_BED_WARM_"):
            await self.warm(action.removeprefix("GLADOS_BED_WARM_"))
        elif action.startswith("GLADOS_BED_AC_"):
            entity_id = action.removeprefix("GLADOS_BED_AC_")
            if entity_id.startswith("climate."):
                await self.hass.services.async_call("climate", "set_hvac_mode",
                                                    {"entity_id": entity_id, "hvac_mode": "cool"}, blocking=True)
            else:
                await self.hass.services.async_call("homeassistant", "turn_on", {"entity_id": entity_id}, blocking=True)


WARMER = None


class WarmMyBed(GladosTool):
    name = "warm_bed"
    description = ("Warm the bed with its electric blanket or heated mattress, now: 'warm my bed'. "
                   "minutes: how long (empty: the usual). off: true to switch it off. Only when asked.")
    parameters = p.Schema({p.Optional("minutes"): p.Any(int, float, None), p.Optional("off"): bool})

    async def run(self, hass: HomeAssistant, args: dict, llm_context: llm.LLMContext) -> llm.ToolResult:
        from custom_components.glados.llm_api import _here
        from custom_components.glados.registry import area_of
        found = warmers(hass)
        here = _here(hass, llm_context) if llm_context else None
        entity_id = next((e for e in found if here and area_of(hass, e) == here), found[0] if found else None)
        if entity_id is None:
            return llm.ToolResult(data={"error": "There is no bed warmer."})
        if args.get("off"):
            await _switch(hass, entity_id, False)
            if (data := glados_data(hass)) is not None:
                data.memory.forget(UNTIL.format(entity_id))
            return llm.ToolResult(data={"switched_off": hass.states.get(entity_id).name})
        result = await (WARMER or Warmer(hass)).warm(entity_id, minutes=args.get("minutes"))
        return llm.ToolResult(data={"warming": hass.states.get(entity_id).name,
                                    "until": (glados_data(hass).memory.get(UNTIL.format(entity_id)) or "")[11:16]
                                    if glados_data(hass) else "", "said": bool(result.get("spoken"))})


def available(hass: HomeAssistant) -> bool:
    return bool(warmers(hass))


def addon(hass: HomeAssistant) -> Addon:
    global WARMER
    WARMER = Warmer(hass)
    return Addon(domain=DOMAIN, name="Bed warmer", tools=lambda data: [WarmMyBed(data)],
                 start=WARMER.start, prompt=lambda hass: "To warm someone's bed (electric blanket), use warm_bed.")
