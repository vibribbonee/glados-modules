"""3D printer: she says when a print finishes or fails, and how far one is.

Works with any printer integration that has a status sensor (OctoPrint, Bambu Lab,
PrusaLink, Moonraker/Klipper, Elegoo, Creality and others): a sensor whose state is
"printing" now and then, found by itself, with the progress and time-left sensors on
the same device. Several printers are fine.

A finished print is said in the rooms where people are, and pushed to phones when
nobody hears it. A failed or paused one says so first, plainly: someone may want to
look at a hot printer.
"""

from __future__ import annotations

from typing import Any

import probatio as p

from homeassistant.core import CALLBACK_TYPE, Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er, llm
from homeassistant.helpers.event import async_track_state_change_event

from custom_components.glados.addon import (
    VOICE_ANNOUNCER,
    Addon,
    AnnounceRequest,
    GladosTool,
    async_announce,
    module_settings,
    people_home,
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
        if state in DONE and not settings.get("say_done", True) or state in FAILED | PAUSED and not settings.get("say_problems", True):
            return
        if state in DONE or (state in {"idle", "ready", "operational"} and old.state.lower() in PRINTING):
            line = f"{name} has finished printing."
        elif state in FAILED:
            line = f"{name} stopped: the print failed or was cancelled ({new.state})."
        elif state in PAUSED and old.state.lower() in PRINTING:
            line = f"{name} has paused its print and is waiting for someone."
        else:
            return
        hass.async_create_task(_tell(hass, line))

    return async_track_state_change_event(hass, printers(hass), changed)


async def _tell(hass: HomeAssistant, line: str) -> None:
    result = await async_announce(hass, AnnounceRequest(facts=line, voice=VOICE_ANNOUNCER))
    if result.get("spoken") or not module_settings(hass, DOMAIN).get("push", True):
        return
    home = people_home(hass)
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
    return bool(printers(hass))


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
    return said


def addon(hass: HomeAssistant) -> Addon:
    return Addon(domain=DOMAIN, name="3D printer", tools=lambda data: [Printing(data)],
                 prompt=lambda hass: "For the 3D printer, use the printer_status tool.",
                 start=_started, briefing=briefing)
