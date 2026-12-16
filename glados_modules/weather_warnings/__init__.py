"""Weather warnings: official warnings, said plainly and first.

Reads Meteoalarm, the German weather service (DWD), NWS alert sensors, KNMI and
others: any warning or alert sensor with a headline or description. A new warning at
or above the level in this module's settings (default orange) is said once by the
Announcer in the rooms where people are: what, where it applies when known, from when
until when. Nobody hears it: it goes to everyone's phone. Asked "any weather
warnings?", she lists them; they are in the morning briefing too.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import hashlib
import re
from typing import Any

import probatio as p

from homeassistant.core import CALLBACK_TYPE, HomeAssistant
from homeassistant.helpers import entity_registry as er, llm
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
)

DOMAIN = "weather_warnings"
PLATFORMS = {"meteoalarm", "dwd_weather_warnings", "nws_alerts", "knmi", "weatheralerts",
             "meteoalarmeu", "met_alerts", "smhi_alerts", "bom", "environment_canada"}
NAMES = re.compile(r"warning|waarschuwing|warnung|alert|alarm|avertissement|varsel|varning", re.I)
LEVELS = {"green": 0, "minor": 1, "yellow": 1, "moderate": 2, "orange": 2, "severe": 3, "red": 3,
          "extreme": 4, "purple": 4}
SAID = "weather warning {}"
CHECK = timedelta(minutes=2)


def _picked(hass: HomeAssistant, name: str) -> list[str]:
    """Entities picked in this module's settings; empty means she finds them herself."""
    from custom_components.glados.addon import module_settings
    value = module_settings(hass, 'weather_warnings').get(name) or []
    return [value] if isinstance(value, str) else [e for e in value if isinstance(e, str)]


def _sources(hass: HomeAssistant) -> list[str]:
    if picked := _picked(hass, "sources"):
        return picked
    registry = er.async_get(hass)
    found = []
    for state in hass.states.async_all(("binary_sensor", "sensor")):
        entry = registry.async_get(state.entity_id)
        if (entry and entry.platform in PLATFORMS) or (
                NAMES.search(state.entity_id) and "weather" in (state.entity_id + (state.name or "")).lower()):
            found.append(state.entity_id)
        elif entry and entry.platform in ("met_eireann", "knmi") and NAMES.search(state.entity_id):
            found.append(state.entity_id)
    return found


def _level(value: Any) -> int:
    text = str(value or "").lower()
    if text.isdigit():
        return min(int(text), 4)
    for word, level in LEVELS.items():
        if word in text:
            return level
    return 2  # unknown: treat as worth saying


def warnings(hass: HomeAssistant) -> list[dict[str, Any]]:
    """Every current warning: {what, details, level, from, until, source}."""
    found = []
    for entity_id in _sources(hass):
        state = hass.states.get(entity_id)
        if state is None or state.state in ("off", "unknown", "unavailable", "0", "none", ""):
            continue
        a = state.attributes
        if a.get("warning_count"):  # DWD: numbered warnings
            for i in range(1, int(a.get("warning_count") or 0) + 1):
                found.append({"what": a.get(f"warning_{i}_headline") or a.get(f"warning_{i}_name") or "",
                              "details": a.get(f"warning_{i}_description") or "",
                              "level": _level(a.get(f"warning_{i}_level")),
                              "from": a.get(f"warning_{i}_start"), "until": a.get(f"warning_{i}_end")})
            continue
        if isinstance(a.get("Alerts"), list):  # NWS alerts
            for alert in a["Alerts"]:
                found.append({"what": alert.get("Headline") or alert.get("Event") or "",
                              "details": alert.get("Description") or "", "level": _level(alert.get("Severity")),
                              "from": alert.get("Onset"), "until": alert.get("Ends") or alert.get("Expires")})
            continue
        what = a.get("headline") or a.get("event") or a.get("title") or a.get("description") or ""
        if not what and state.domain == "sensor" and not str(state.state).isdigit():
            what = state.state
        if not what:
            continue
        found.append({"what": what, "details": a.get("description") if a.get("headline") else "",
                      "level": _level(a.get("awareness_level") or a.get("severity") or a.get("level")
                                      or a.get("color") or a.get("colour")),
                      "from": a.get("onset") or a.get("effective") or a.get("start"),
                      "until": a.get("expires") or a.get("end")})
    for warning in found:
        warning["what"] = str(warning["what"]).strip()
        warning["details"] = re.sub(r"\s+", " ", str(warning["details"] or "")).strip()[:300]
    return [w for w in found if w["what"]]


def _clock(value: Any) -> str:
    moment = dt_util.parse_datetime(str(value or "")) if value else None
    if moment is None:
        return ""
    local = dt_util.as_local(moment)
    day = "" if local.date() == dt_util.now().date() else local.strftime("%A ")
    return f"{day}{local.strftime('%H:%M')}"


def line(warning: dict[str, Any]) -> str:
    when = ""
    if (start := _clock(warning.get("from"))) and (end := _clock(warning.get("until"))):
        when = f" From {start} until {end}."
    elif end := _clock(warning.get("until")):
        when = f" Until {end}."
    details = f" {warning['details']}" if warning["details"] and warning["details"] not in warning["what"] else ""
    return f"Weather warning: {warning['what']}.{when}{details}".replace("..", ".")


class Watch:
    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass

    def start(self, hass: HomeAssistant, data: Any) -> CALLBACK_TYPE:
        return async_track_time_interval(hass, self.tick, CHECK)

    async def tick(self, now: datetime | None = None) -> list[str]:
        data = glados_data(self.hass)
        if data is None:
            return []
        least = _level(module_settings(self.hass, DOMAIN).get("level") or "orange")
        said = []
        for warning in warnings(self.hass):
            if warning["level"] < least:
                continue
            key = SAID.format(hashlib.sha1(f"{warning['what']}|{warning.get('from')}".encode()).hexdigest()[:12])
            if data.memory.get(key):
                continue
            data.memory.set(key, "said")
            text = line(warning)
            result = await async_announce(self.hass, AnnounceRequest(facts=text, voice=VOICE_ANNOUNCER,
                                                                     ignore_schedule=True, important=True))
            if not result.get("spoken"):
                from custom_components.glados.people import phones, real_people
                targets = sorted({t for person in real_people(self.hass) for t in phones(self.hass, person)})
                if targets:
                    await self.hass.services.async_call("notify", "send_message", {
                        "entity_id": targets, "title": "Weather warning", "message": text})
            said.append(text)
        return said


class Warnings(GladosTool):
    name = "weather_warnings"
    description = "Official weather warnings now: 'any weather warnings?', 'is there a storm warning?'."
    parameters = p.Schema({})

    async def run(self, hass: HomeAssistant, args: dict, llm_context: llm.LLMContext) -> llm.ToolResult:
        return llm.ToolResult(data={"warnings": [{**w, "from": _clock(w["from"]), "until": _clock(w["until"])}
                                                 for w in warnings(hass)]})


def briefing(hass: HomeAssistant, morning: bool) -> list[str]:
    least = _level(module_settings(hass, DOMAIN).get("level") or "orange")
    return [line(w) for w in warnings(hass) if w["level"] >= least][:3]


def available(hass: HomeAssistant) -> bool:
    return bool(_sources(hass))


def addon(hass: HomeAssistant) -> Addon:
    watch = Watch(hass)
    return Addon(domain=DOMAIN, name="Weather warnings", tools=lambda data: [Warnings(data)],
                 prompt=lambda hass: "For official weather warnings, use weather_warnings. Say a warning "
                                     "plainly, before any joke.",
                 start=watch.start, briefing=briefing)
