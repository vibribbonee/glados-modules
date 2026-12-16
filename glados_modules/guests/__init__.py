"""Guests: guest mode for when people visit.

"We have guests", or a guest's person entity coming home (a Guest person, the HA Guest
integration), turns guest mode on: the guest WiFi goes on, and she minds her manners.
She keeps the residents' private things (calendars, messages, health, who is where)
to herself unless a resident asks, and keeps the sarcasm gentle. Optionally she stays
quiet with her own unprompted remarks meanwhile. "The guests have left" ends it, and so
does the guest person leaving; the guest WiFi goes off again if she switched it on.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import re
from typing import Any

import probatio as p

from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant
from homeassistant.helpers import llm
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.util import dt as dt_util

from custom_components.glados.addon import Addon, GladosTool, glados_data, module_settings

DOMAIN = "guests"
ON = "guests until"  # memory: guest mode on until this moment
WIFI_BY_US = "guests wifi switched"  # memory: the guest WiFi we switched on
WIFI = re.compile(r"guest.?(wi.?fi|wlan|network)|gast.?(wifi|netwerk|wlan)|wifi.?guest", re.I)
GUEST = re.compile(r"\b(guest|gast|visitor|bezoek)", re.I)
PROMPT = ("Guests are visiting. Be a polite host: keep any sarcasm gentle and never at a guest. "
          "Do not bring up the residents' private things (calendars, messages, health, sleep, who is "
          "where) unless a resident asks. To end guest mode, use guests with on false.")


def _settings(hass: HomeAssistant) -> dict[str, Any]:
    return module_settings(hass, DOMAIN)


def guest_wifi(hass: HomeAssistant) -> list[str]:
    picked = [e for e in _settings(hass).get("wifi") or [] if isinstance(e, str)]
    return picked or sorted(s.entity_id for s in hass.states.async_all("switch")
                            if WIFI.search(f"{s.entity_id} {s.name}"))


def guest_people(hass: HomeAssistant) -> list[str]:
    picked = [e for e in _settings(hass).get("people") or [] if isinstance(e, str)]
    return picked or sorted(s.entity_id for s in hass.states.async_all("person")
                            if GUEST.search(f"{s.entity_id} {s.name}"))


def active(hass: HomeAssistant, now: datetime | None = None) -> bool:
    data = glados_data(hass)
    until = dt_util.parse_datetime((data.memory.get(ON) if data else None) or "")
    return until is not None and until > (now or dt_util.now())


async def set_guests(hass: HomeAssistant, on: bool, hours: float | None = None) -> dict[str, Any]:
    data = glados_data(hass)
    if data is None:
        return {"error": "GLaDOS is not loaded"}
    result: dict[str, Any] = {"guest_mode": on}
    if on:
        hours = float(hours or _settings(hass).get("hours") or 12)
        data.memory.set(ON, (dt_util.now() + timedelta(hours=hours)).isoformat())
        if _settings(hass).get("wifi_on", True):
            off = [e for e in guest_wifi(hass) if hass.states.is_state(e, "off")]
            if off:
                await hass.services.async_call("switch", "turn_on", {"entity_id": off}, blocking=True)
                data.memory.set(WIFI_BY_US, ",".join(off))
                result["guest_wifi"] = "on"
            elif guest_wifi(hass):
                result["guest_wifi"] = "already on"
    else:
        data.memory.forget(ON)
        ours = [e for e in (data.memory.get(WIFI_BY_US) or "").split(",") if e]
        data.memory.forget(WIFI_BY_US)
        if ours and _settings(hass).get("wifi_off", True):
            await hass.services.async_call("switch", "turn_off", {"entity_id": ours}, blocking=True)
            result["guest_wifi"] = "off"
    return result


class Guests(GladosTool):
    name = "guests"
    description = ("Guest mode, for when people visit: 'we have guests' (on true), 'the guests have left' "
                   "(on false). Switches the guest WiFi on and off. Empty: whether guest mode is on.")
    parameters = p.Schema({p.Optional("on"): bool, p.Optional("hours"): p.Any(int, float, None)})

    async def run(self, hass: HomeAssistant, args: dict, llm_context: llm.LLMContext) -> llm.ToolResult:
        if "on" not in args:
            return llm.ToolResult(data={"guest_mode": active(hass), "guest_wifi": [
                hass.states.get(e).state for e in guest_wifi(hass) if hass.states.get(e)]})
        return llm.ToolResult(data=await set_guests(hass, bool(args["on"]), args.get("hours")))


def quiet(hass: HomeAssistant) -> dict[str, str]:
    if _settings(hass).get("quiet", False) and active(hass):
        return {"*": "guests are visiting"}
    return {}


def start(hass: HomeAssistant, data: Any) -> CALLBACK_TYPE | None:
    people = guest_people(hass)
    if not people:
        return None

    async def changed(event: Event) -> None:
        new, old = event.data.get("new_state"), event.data.get("old_state")
        if new is None or old is None or new.state == old.state:
            return
        if new.state == "home" and not active(hass):
            await set_guests(hass, True)
        elif old.state == "home" and active(hass) and not any(
                hass.states.is_state(e, "home") for e in people):
            await set_guests(hass, False)

    return async_track_state_change_event(hass, people, changed)


def available(hass: HomeAssistant) -> bool:
    return True  # any house has guests now and then


def addon(hass: HomeAssistant) -> Addon:
    return Addon(domain=DOMAIN, name="Guests", tools=lambda data: [Guests(data)], start=start, quiet=quiet,
                 prompt=lambda hass: PROMPT if active(hass) else "When guests arrive or leave, use guests.")
