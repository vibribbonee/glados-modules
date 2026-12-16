"""3D printer: she says when a print finishes or fails, and how far one is.

Works with any printer integration that has a status sensor (OctoPrint, Bambu Lab,
PrusaLink, Moonraker/Klipper, Elegoo, Creality and others): a sensor whose state is
"printing" now and then, found by itself, with the progress and time-left sensors on
the same device. Several printers are fine.

A finished print is said in the rooms where people are, and pushed to phones when
nobody hears it. A failed or paused one says so first, plainly: someone may want to
look at a hot printer.

Plugs, when the house has them: the printer's own plug goes off once a finished print
has cooled down (asked first, by a button on the phone, unless set otherwise; never
during a print), and "switch the printer on" works. A filament dryer on a plug runs for
the hours asked ("dry the filament for six hours") and goes off after; one left heating
far longer gets a push with an off button.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import re
from typing import Any

import probatio as p

from homeassistant.core import CALLBACK_TYPE, Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er, llm
from homeassistant.helpers.event import async_track_state_change_event, async_track_time_interval
from homeassistant.util import dt as dt_util

from custom_components.glados.setpieces import printer_lines
from custom_components.glados.addon import (
    VOICE_ANNOUNCER,
    Addon,
    AnnounceRequest,
    GladosTool,
    async_announce,
    module_settings,
    glados_data,
    household_people,
    phones,
)

DOMAIN = "printer3d"
PRINTING = {"printing", "running", "busy", "prepare", "preparing", "heating", "slicing"}
DONE = {"finish", "finished", "complete", "completed", "success", "done"}
FAILED = {"failed", "error", "cancelled", "canceled", "stopped", "attention"}
PAUSED = {"paused", "pause", "pausing"}
KNOWN = PRINTING | DONE | FAILED | PAUSED | {"idle", "ready", "standby", "operational", "offline"}
PLATFORMS = {"octoprint", "bambu_lab", "prusalink", "moonraker", "elegoo_printer", "creality", "duet3d"}


def printers(hass: HomeAssistant) -> list[str]:
    """Status sensors: picked in the settings, else on a printer integration, or with a
    state only a printer has."""
    picked = [e for e in module_settings(hass, DOMAIN).get("sensors") or [] if isinstance(e, str)]
    if picked:
        return picked
    registry = er.async_get(hass)
    found = []
    for state in hass.states.async_all("sensor"):
        entry = registry.async_get(state.entity_id)
        options = [str(o).lower() for o in state.attributes.get("options") or []]
        status_like = "status" in state.entity_id or "state" in state.entity_id or "stage" in state.entity_id
        if entry and entry.platform in PLATFORMS and status_like and (
                state.state.lower() in KNOWN or set(options) & PRINTING):
            found.append(state.entity_id)
        elif set(options) & PRINTING and set(options) & (DONE | FAILED | {"idle"}):
            found.append(state.entity_id)  # an enum sensor that lists printing states
    return found


def _siblings(hass: HomeAssistant, entity_id: str) -> dict[str, Any]:
    """Name, progress and time left from the same device."""
    registry = er.async_get(hass)
    entry = registry.async_get(entity_id)
    device = dr.async_get(hass).async_get(entry.device_id) if entry and entry.device_id else None
    name = (device.name_by_user or device.name) if device else (hass.states.get(entity_id).name or "The printer")
    found: dict[str, Any] = {"printer": name}
    if not device:
        return found
    for other in er.async_entries_for_device(registry, device.id):
        state = hass.states.get(other.entity_id)
        if not state or state.state in ("unknown", "unavailable"):
            continue
        key = other.entity_id.lower()
        if "progress" in key and "progress" not in found:
            found["progress"] = state.state + (state.attributes.get("unit_of_measurement") or "")
        elif ("remaining" in key or "time_left" in key or "time_to_end" in key) and "left" not in found:
            found["left"] = state.state + " " + (state.attributes.get("unit_of_measurement") or "")
        elif ("end_time" in key or "finish_time" in key or "estimated_finish" in key) and "ends" not in found:
            found["ends"] = state.state
    return found


def _started(hass: HomeAssistant, data: Any) -> CALLBACK_TYPE:
    @callback
    def changed(event: Event[EventStateChangedData]) -> None:
        old, new = event.data["old_state"], event.data["new_state"]
        if not old or not new or old.state.lower() not in PRINTING | PAUSED:
            return
        state = new.state.lower()
        name = _siblings(hass, new.entity_id)["printer"]
        settings = module_settings(hass, DOMAIN)
        if (state in DONE and not settings.get("say_done", True)) or (state in FAILED | PAUSED and not settings.get("say_problems", True)):
            return
        remark = ""
        which = name if len(printers(hass)) > 1 else ""  # one printer: no need to say which
        if state in DONE or (state in {"idle", "ready", "operational"} and old.state.lower() in PRINTING):
            line, remark = printer_lines("", False, printer=which)
        elif state in FAILED:
            line, remark = printer_lines("", True, printer=which)
        elif state in PAUSED and old.state.lower() in PRINTING:
            line = f"{name} has paused its print and is waiting for someone."
        else:
            return
        hass.async_create_task(_tell(hass, line, remark))

    return async_track_state_change_event(hass, printers(hass), changed)


async def _tell(hass: HomeAssistant, line: str, remark: str = "") -> None:
    # The facts by the Announcer, then her remark (the chosen character's, if another).
    result = await async_announce(hass, AnnounceRequest(facts=line, voice=VOICE_ANNOUNCER, glados_line=remark))
    if result.get("spoken") or not module_settings(hass, DOMAIN).get("push", True):
        return
    home = [p for p in household_people(hass) if p.home]
    targets = sorted({t for person in home for t in phones(hass, person)})
    if targets:
        await hass.services.async_call("notify", "send_message",
                                       {"entity_id": targets, "title": "3D printer", "message": line})


class Printing(GladosTool):
    name = "printer_status"
    description = "The 3D printers: printing or not, progress, time left: 'how's the print?'."
    parameters = p.Schema({})

    async def run(self, hass: HomeAssistant, args: dict, llm_context: llm.LLMContext) -> llm.ToolResult:
        found = []
        for entity_id in printers(hass):
            state = hass.states.get(entity_id)
            found.append({**_siblings(hass, entity_id), "status": state.state if state else "unknown"})
        return llm.ToolResult(data={"printers": found})


def available(hass: HomeAssistant) -> bool:
    return bool(printers(hass) or printer_plug(hass) or dryer(hass))


def briefing(hass: HomeAssistant, morning: bool) -> list[str]:
    if not module_settings(hass, DOMAIN).get("in_briefing", True):
        return []
    said = []
    for entity_id in printers(hass):
        state = hass.states.get(entity_id)
        if state and state.state.lower() in PRINTING:
            info = _siblings(hass, entity_id)
            left = f", {info['left'].strip()} left" if info.get("left") else ""
            said.append(f"{info['printer']} is still printing{left}.")
    if not morning and not said and (plug := printer_plug(hass)) and hass.states.is_state(plug, "on"):
        said.append("The 3D printer is switched on, with nothing printing.")
    return said


# Plugs ---------------------------------------------------------------------------------
_NOT_POWER = re.compile(r"protect|indicator|lock|led|light|lamp|power.on.behav", re.I)
_PRINTER_PLUG = re.compile(r"3d.?print|printer.?plug|bambu|prusa|ender|voron|creality|elegoo|anycubic", re.I)
_DRYER = re.compile(r"filament|dryer|droger|trockner", re.I)
PRINTED = "printer3d printed"  # a print ended while the plug was on: it may go off once cool
ASKED = "printer3d asked off"
DRY_UNTIL = "printer3d dry until"
DRY_WARNED = "printer3d dryer warned"
ACTION_OFF = "GLADOS_PRINTER_OFF_{}"


def _switch(hass: HomeAssistant, setting: str, pattern: re.Pattern) -> str | None:
    picked = module_settings(hass, DOMAIN).get(setting)
    if isinstance(picked, str) and picked:
        return picked
    for state in hass.states.async_all("switch"):
        if pattern.search(f"{state.entity_id} {state.name}") and not _NOT_POWER.search(state.name or ""):
            return state.entity_id
    return None


def printer_plug(hass: HomeAssistant) -> str | None:
    found = _switch(hass, "power", _PRINTER_PLUG)
    return None if found and _DRYER.search(found) else found


def dryer(hass: HomeAssistant) -> str | None:
    return _switch(hass, "dryer", _DRYER)


def _watts(hass: HomeAssistant, entity_id: str) -> float | None:
    """What a plug draws now, from the power sensor on its device."""
    registry = er.async_get(hass)
    entry = registry.async_get(entity_id)
    if not entry or not entry.device_id:
        return None
    for other in er.async_entries_for_device(registry, entry.device_id):
        state = hass.states.get(other.entity_id)
        if state and state.attributes.get("device_class") == "power":
            try:
                return float(state.state)
            except ValueError:
                return None
    return None


def _busy(hass: HomeAssistant) -> bool:
    return any((s := hass.states.get(e)) and s.state.lower() in PRINTING | PAUSED for e in printers(hass))


async def _switch_to(hass: HomeAssistant, entity_id: str, on: bool) -> None:
    await hass.services.async_call("switch", "turn_on" if on else "turn_off", {"entity_id": entity_id}, blocking=True)


class Plugs:
    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass

    def start(self, hass: HomeAssistant, data: Any) -> CALLBACK_TYPE:
        self.memory = data.memory
        stops = [_started(hass, data), hass.bus.async_listen("mobile_app_notification_action", self._button),
                 async_track_time_interval(hass, self.tick, timedelta(minutes=1))]
        if printers(hass):
            stops.append(async_track_state_change_event(hass, printers(hass), self._ended))
        return lambda: [stop() for stop in stops]

    @callback
    def _ended(self, event: Event[EventStateChangedData]) -> None:
        old, new = event.data["old_state"], event.data["new_state"]
        if old and new and old.state.lower() in PRINTING and new.state.lower() not in PRINTING | PAUSED:
            self.memory.set(PRINTED, dt_util.now().isoformat())

    async def tick(self, now: datetime | None = None) -> None:
        now = now or dt_util.now()
        settings = module_settings(self.hass, DOMAIN)
        # The printer's plug: off once a finished print has had time to cool.
        plug = printer_plug(self.hass)
        ended = self.memory.get(PRINTED)
        if plug and ended and self.hass.states.is_state(plug, "on") and not _busy(self.hass):
            since = dt_util.parse_datetime(str(ended))
            wait = int(settings.get("off_after") or 30)
            if since and now - since >= timedelta(minutes=wait) and wait > 0:
                self.memory.forget(PRINTED)
                if settings.get("ask_first", True):
                    await self._push("The print is done and the printer has cooled. Switch it off?",
                                     ACTION_OFF.format(plug), "Switch off")
                else:
                    await _switch_to(self.hass, plug, False)
        elif plug and ended and self.hass.states.is_state(plug, "off"):
            self.memory.forget(PRINTED)
        # The filament dryer: off at the end of a run she started.
        dry = dryer(self.hass)
        until = dt_util.parse_datetime(str(self.memory.get(DRY_UNTIL) or ""))
        if dry and until and now >= until:
            self.memory.forget(DRY_UNTIL)
            if self.hass.states.is_state(dry, "on"):
                await _switch_to(self.hass, dry, False)
        # ...and one left heating far longer than any filament needs.
        state = self.hass.states.get(dry) if dry else None
        too_long = timedelta(hours=float(settings.get("dryer_max_hours") or 12))
        if (state and state.state == "on" and not until and now - state.last_changed >= too_long
                and (_watts(self.hass, dry) or 0) > 5 and self.memory.get(DRY_WARNED) != state.last_changed.isoformat()):
            self.memory.set(DRY_WARNED, state.last_changed.isoformat())
            hours = int((now - state.last_changed).total_seconds() // 3600)
            await self._push(f"The filament dryer has been heating for {hours} hours. Switch it off?",
                             ACTION_OFF.format(dry), "Switch off")

    async def _push(self, message: str, action: str, title: str) -> None:
        targets = sorted({x for person in household_people(self.hass) if person.home for x in phones(self.hass, person)})
        for target in targets:
            service = target.split(".", 1)[1]
            if self.hass.services.has_service("notify", service):
                await self.hass.services.async_call("notify", service, {
                    "title": "3D printer", "message": message,
                    "data": {"tag": "glados-printer3d", "actions": [{"action": action, "title": title}]}},
                    blocking=True)

    async def _button(self, event: Event) -> None:
        action = str(event.data.get("action") or "")
        if not action.startswith("GLADOS_PRINTER_OFF_"):
            return
        entity_id = action.removeprefix("GLADOS_PRINTER_OFF_")
        if entity_id in (printer_plug(self.hass), dryer(self.hass)) and not (
                entity_id == printer_plug(self.hass) and _busy(self.hass)):
            await _switch_to(self.hass, entity_id, False)


class PrinterPower(GladosTool):
    name = "printer_power"
    description = ("Switch the 3D printer's plug on or off, only when asked. Off is refused while it prints; "
                   "say so.")
    parameters = p.Schema({p.Required("on"): bool})

    async def run(self, hass: HomeAssistant, args: dict, llm_context: llm.LLMContext) -> llm.ToolResult:
        plug = printer_plug(hass)
        if plug is None:
            return llm.ToolResult(data={"error": "no printer plug"})
        if not args["on"] and _busy(hass):
            return llm.ToolResult(data={"done": False, "why": "it is printing"})
        await _switch_to(hass, plug, args["on"])
        return llm.ToolResult(data={"done": True, "on": args["on"]})


class DryFilament(GladosTool):
    name = "dry_filament"
    description = ("The filament dryer: start a run (hours as asked; 0 for the usual), stop it (stop true), or "
                   "only ask how it's going (status true).")
    parameters = p.Schema({p.Optional("hours", default=0): p.All(p.Coerce(float), p.Range(min=0, max=48)),
                           p.Optional("stop", default=False): bool, p.Optional("status", default=False): bool})

    async def run(self, hass: HomeAssistant, args: dict, llm_context: llm.LLMContext) -> llm.ToolResult:
        dry = dryer(hass)
        data = glados_data(hass)
        if dry is None or data is None:
            return llm.ToolResult(data={"error": "no filament dryer"})
        state = hass.states.get(dry)
        until = data.memory.get(DRY_UNTIL)
        if args["status"]:
            return llm.ToolResult(data={"on": bool(state and state.state == "on"), "until": until,
                                        "watts": _watts(hass, dry)})
        if args["stop"]:
            data.memory.forget(DRY_UNTIL)
            await _switch_to(hass, dry, False)
            return llm.ToolResult(data={"stopped": True})
        hours = args["hours"] or float(module_settings(hass, DOMAIN).get("dryer_hours") or 6)
        ends = dt_util.now() + timedelta(hours=hours)
        data.memory.set(DRY_UNTIL, ends.isoformat())
        await _switch_to(hass, dry, True)
        return llm.ToolResult(data={"drying": True, "hours": hours, "until": ends.strftime("%H:%M")})


def addon(hass: HomeAssistant) -> Addon:
    plugs = Plugs(hass)

    def tools(data: Any) -> list[Any]:
        found: list[Any] = [Printing(data)] if printers(hass) else []
        if printer_plug(hass):
            found.append(PrinterPower(data))
        if dryer(hass):
            found.append(DryFilament(data))
        return found

    return Addon(domain=DOMAIN, name="3D printer", tools=tools,
                 prompt=lambda hass: "For the 3D printer and the filament dryer, use their tools.",
                 start=plugs.start, briefing=briefing)
