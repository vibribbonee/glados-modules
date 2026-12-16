"""Parcels (a module): what is on its way, and what comes today.

Reads the sensors of a parcel integration (17track, PostNL, Parcel app, AfterShip,
DHL, ...) or sensors named like parcels. A tool tells her what is coming when asked
("any parcels?"), with whatever the sensor carries (the shop, the status, the window);
the morning briefing says how many are out for delivery today.
"""

from __future__ import annotations

import re
from typing import Any

from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import entity_registry as er, llm
import probatio as p

from custom_components.glados.addon import Addon, GladosTool, module_settings

DOMAIN = "parcels"
PLATFORMS = ("seventeentrack", "postnl", "parcelapp", "aftership", "dhl", "ups", "fedex",
             "packages", "parcel", "dpd", "gls", "bpost", "vinted", "mail_and_packages")
_NAME = re.compile(r"parcel|pakket|paket|colis|zending|sendung|shipment|packages?_(in_transit|out_for_delivery|delivered|ready)", re.I)
_TODAY = re.compile(r"out_for_delivery|delivery_today|today|vandaag|heute|onderweg_vandaag", re.I)
_SKIP_ATTRS = {"friendly_name", "icon", "unit_of_measurement", "attribution", "device_class",
               "state_class", "entity_picture"}
PROMPT = ("For parcels and deliveries, use the parcels tool and say what is on its way, from "
          "where, and when, as returned.")


def parcel_sensors(hass: HomeAssistant) -> list[State]:
    picked = [e for e in module_settings(hass, DOMAIN).get("sensors") or [] if isinstance(e, str)]
    if picked:
        return [s for e in picked if (s := hass.states.get(e)) and s.state not in ("unavailable", "unknown")]
    reg = er.async_get(hass)
    found = []
    for state in hass.states.async_all("sensor"):
        entry = reg.async_get(state.entity_id)
        platform = entry.platform if entry else ""
        if (platform in PLATFORMS or _NAME.search(state.entity_id)) and \
                state.state not in ("unavailable", "unknown"):
            found.append(state)
    return found


def _short(value: Any, depth: int = 0) -> Any:
    """Attributes kept small enough for the chat agent."""
    if isinstance(value, dict):
        return {k: _short(v, depth + 1) for k, v in list(value.items())[:12]} if depth < 3 else "…"
    if isinstance(value, (list, tuple)):
        return [_short(v, depth + 1) for v in list(value)[:10]] if depth < 3 else "…"
    text = str(value) if not isinstance(value, (int, float, bool)) or value is None else value
    return text[:200] if isinstance(text, str) else text


def out_today(hass: HomeAssistant) -> int:
    """Parcels out for delivery today, from the sensors that count them."""
    total = 0
    for state in parcel_sensors(hass):
        if _TODAY.search(state.entity_id):
            try:
                total += int(float(state.state))
            except ValueError:
                continue
    return total


class Parcels(GladosTool):
    name = "parcels"
    description = ("Parcels on their way and deliveries: 'any parcels?', 'when does my package "
                   "come?'. Returns each parcel sensor with what it says.")
    parameters = p.Schema({})

    async def run(self, hass, args, llm_context):
        sensors = parcel_sensors(hass)
        return llm.ToolResult(data={
            "out_for_delivery_today": out_today(hass),
            "sensors": [{"name": s.name, "state": s.state,
                         **{k: _short(v) for k, v in s.attributes.items() if k not in _SKIP_ATTRS}}
                        for s in sensors],
        })


def briefing(hass: HomeAssistant, morning: bool) -> list[str]:
    if not morning or not module_settings(hass, DOMAIN).get("in_briefing", True) or not (count := out_today(hass)):
        return []
    return ["One parcel is out for delivery today." if count == 1
            else f"{count} parcels are out for delivery today."]


def addon(hass: HomeAssistant) -> Addon:
    return Addon(domain=DOMAIN, name="Parcels", tools=lambda data: [Parcels(data)],
                 prompt=lambda hass: PROMPT, briefing=briefing)


def available(hass: HomeAssistant) -> bool:
    return bool(parcel_sensors(hass))
