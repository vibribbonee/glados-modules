"""Buses and trams: the next departures from the stops near home, and when to leave.

"When's the next bus?", "when do I need to leave for the tram?". Any public transport
integration whose sensors give a departure time (GTFS, Entur, HVV, RMV, Wiener Linien,
9292, OVapi, Trafiklab, … or a timestamp sensor named bus, tram, metro, ferry, stop,
halte, Haltestelle): picked in this module's settings, else found by themselves.

She subtracts the walk to the stop (a setting) to say when to leave. Trains have their
own module.
"""

from __future__ import annotations

from datetime import timedelta
import re
from typing import Any

import probatio as p

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er, llm
from homeassistant.util import dt as dt_util

from custom_components.glados.addon import Addon, GladosTool, module_settings

DOMAIN = "buses"
PLATFORMS = {"gtfs", "gtfs2", "entur_public_transport", "hvv_departures", "rmvtransport", "wienerlinien",
             "ovapi", "9292", "trafiklab", "resrobot", "dublin_bus_transport", "londonbus", "ztm",
             "bvg_berlin_public_transport", "db_infoscreen", "ruter", "hsl", "stib", "delijn", "tfl"}
NAMES = re.compile(r"\bbus\b|tram|metro|subway|u-?bahn|s-?bahn|ferry|veer|halte|haltestelle|\bstop\b|departure", re.I)
TRAIN = re.compile(r"train|trein|\bzug\b|\bns\b", re.I)
LINE_KEYS = ("line", "route", "route_short_name", "Route", "lijn", "linie", "line_name")
TO_KEYS = ("destination", "direction", "headsign", "to", "Destination", "richting", "trip_headsign")


def sources(hass: HomeAssistant) -> list[str]:
    picked = [e for e in module_settings(hass, DOMAIN).get("sensors") or [] if isinstance(e, str)]
    if picked:
        return picked
    registry = er.async_get(hass)
    found = []
    for state in hass.states.async_all("sensor"):
        entry = registry.async_get(state.entity_id)
        text = state.entity_id + " " + (state.name or "")
        if TRAIN.search(text) and not (entry and entry.platform in PLATFORMS):
            continue
        if (entry and entry.platform in PLATFORMS) or (
                NAMES.search(text) and state.attributes.get("device_class") == "timestamp"):
            found.append(state.entity_id)
    return found


def departures(hass: HomeAssistant, line: str = "") -> list[dict[str, Any]]:
    now = dt_util.now()
    walk = timedelta(minutes=float(module_settings(hass, DOMAIN).get("walk_minutes") or 5))
    found = []
    for entity_id in sources(hass):
        state = hass.states.get(entity_id)
        if state is None:
            continue
        at = dt_util.parse_datetime(state.state)
        if at is None:
            continue
        at = dt_util.as_local(at)
        if at < now - timedelta(minutes=1):
            continue
        a = state.attributes
        item = {"stop": state.name, "departs": at.strftime("%H:%M"),
                "in_minutes": max(0, round((at - now).total_seconds() / 60)),
                "leave_home_by": (at - walk).strftime("%H:%M"),
                "line": next((str(a[k]) for k in LINE_KEYS if a.get(k)), ""),
                "to": next((str(a[k]) for k in TO_KEYS if a.get(k)), "")}
        if line and line.lower() not in " ".join(str(v) for v in item.values()).lower():
            continue
        found.append(item)
    return sorted(found, key=lambda d: d["in_minutes"])[:8]


class NextDeparture(GladosTool):
    name = "next_bus"
    description = ("Next buses, trams, metros and ferries near home, and when to leave: 'when's the next "
                   "bus?', 'when do I leave for the tram?'. line: a line number or destination, optional.")
    parameters = p.Schema({p.Optional("line", default=""): str})

    async def run(self, hass: HomeAssistant, args: dict, llm_context: llm.LLMContext) -> llm.ToolResult:
        return llm.ToolResult(data={"departures": departures(hass, args["line"]),
                                    "now": dt_util.now().strftime("%H:%M")})


def available(hass: HomeAssistant) -> bool:
    return bool(sources(hass))


def addon(hass: HomeAssistant) -> Addon:
    return Addon(domain=DOMAIN, name="Buses and trams", tools=lambda data: [NextDeparture(data)],
                 prompt=lambda hass: "For buses, trams, metros and ferries, use next_bus. Say the times as returned.")
