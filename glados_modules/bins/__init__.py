"""Bins: which bin goes out, and when.

"The paper bin goes out tonight: it's collected tomorrow." She reads:
- sensors from Waste Collection Schedule, Afvalwijzer and similar integrations, or any
  sensor named after bins or waste (afval, Müll, container, …) whose state is a date,
  "today", "tomorrow" or "in 3 days", or that has a daysTo attribute;
- calendars named after bins or waste: events today and tomorrow.

The evening before a collection (at the time in this module's settings) the Announcer
says it in the rooms where people are, once; nobody home, it goes to the phones of the
people who live here. "When is the bin collected?" answers any time, and it's in the
bedtime briefing.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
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
    people_home,
    phones,
)

DOMAIN = "bins"
PLATFORMS = {"waste_collection_schedule", "afvalwijzer", "afvalbeheer", "mijnafvalwijzer",
             "rova", "recycleapp", "hacs_waste_collection_schedule", "wastecollection"}
NAMES = re.compile(r"\bbins?\b|waste|garbage|rubbish|trash|recycl|afval|gft|papier|paper|plastic|pmd|"
                   r"glass|glas|restafval|müll|muell|tonne|container|kliko|compost|organic", re.I)
SAID_KEY = "bins said {}"
CHECK = timedelta(minutes=1)


def _picked(hass: HomeAssistant, name: str) -> list[str]:
    """Entities picked in this module's settings; empty means she finds them herself."""
    from custom_components.glados.addon import module_settings
    value = module_settings(hass, 'bins').get(name) or []
    return [value] if isinstance(value, str) else [e for e in value if isinstance(e, str)]


def _sensors(hass: HomeAssistant) -> list[str]:
    if picked := _picked(hass, "sensors"):
        return picked
    registry = er.async_get(hass)
    found = []
    for state in hass.states.async_all("sensor"):
        entry = registry.async_get(state.entity_id)
        if (entry and entry.platform in PLATFORMS) or NAMES.search(state.name or "") \
                or NAMES.search(state.entity_id.split(".", 1)[1].replace("_", " ")):
            if _when(state.state, state.attributes) is not None:
                found.append(state.entity_id)
    return found


def _calendars(hass: HomeAssistant) -> list[str]:
    if picked := _picked(hass, "calendars"):
        return picked
    return [s.entity_id for s in hass.states.async_all("calendar")
            if NAMES.search(s.name or "") or NAMES.search(s.entity_id.replace("_", " "))]


def _when(state: str, attributes: dict[str, Any]) -> date | None:
    """The collection day from a sensor's state or attributes."""
    today = dt_util.now().date()
    days = attributes.get("daysTo", attributes.get("days_to", attributes.get("days")))
    if isinstance(days, (int, float)) or (isinstance(days, str) and days.isdigit()):
        return today + timedelta(days=int(days))
    text = (state or "").strip().lower()
    if text in ("today", "vandaag", "heute"):
        return today
    if text in ("tomorrow", "morgen"):
        return today + timedelta(days=1)
    if m := re.search(r"(?:in|over)\s+(\d+)\s+(?:days?|dagen|tagen?)", text):
        return today + timedelta(days=int(m.group(1)))
    if parsed := dt_util.parse_datetime(state or ""):
        return dt_util.as_local(parsed).date()
    if parsed_day := dt_util.parse_date((state or "")[:10]):
        return parsed_day
    return None


def _kind(name: str, attributes: dict[str, Any]) -> str:
    types = attributes.get("types") or attributes.get("type")
    if isinstance(types, list) and types:
        return ", ".join(str(t) for t in types)
    if isinstance(types, str) and types:
        return types
    return re.sub(r"(?i)\b(next|volgende|collection|ophaal(dag|datum)?|pickup|date)\b", "", name).strip(" -:") or name


async def collections(hass: HomeAssistant, days: int = 7) -> list[dict[str, Any]]:
    """Collections in the next days, soonest first: {what, day (ISO), in_days}."""
    today = dt_util.now().date()
    found: dict[tuple[str, date], dict[str, Any]] = {}
    for entity_id in _sensors(hass):
        state = hass.states.get(entity_id)
        if state and (day := _when(state.state, state.attributes)) and 0 <= (day - today).days <= days:
            what = _kind(state.name or entity_id, state.attributes)
            found[(what.lower(), day)] = {"what": what, "day": day.isoformat(), "in_days": (day - today).days}
    calendars = _calendars(hass)
    if calendars and hass.services.has_service("calendar", "get_events"):
        start = dt_util.start_of_local_day()
        try:
            reply = await hass.services.async_call(
                "calendar", "get_events", {"entity_id": calendars, "start_date_time": start.isoformat(),
                                           "end_date_time": (start + timedelta(days=days + 1)).isoformat()},
                blocking=True, return_response=True)
        except Exception:  # noqa: BLE001 - a calendar that fails leaves the sensors
            reply = {}
        for events in (reply or {}).values():
            for event in events.get("events", []):
                start_text = str(event.get("start", ""))
                day = dt_util.parse_date(start_text[:10])
                if day and 0 <= (day - today).days <= days:
                    what = str(event.get("summary") or "bin")
                    found[(what.lower(), day)] = {"what": what, "day": day.isoformat(),
                                                  "in_days": (day - today).days}
    return sorted(found.values(), key=lambda c: (c["day"], c["what"]))


def _line(items: list[dict[str, Any]], when: str) -> str:
    names = [c["what"] for c in items]
    joined = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
    return f"{joined} {'goes' if len(names) == 1 else 'go'} out {when}: collected tomorrow."


class Watch:
    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass

    def start(self, hass: HomeAssistant, data: Any) -> CALLBACK_TYPE:
        return async_track_time_interval(hass, self.tick, CHECK)

    async def tick(self, now: datetime | None = None) -> str:
        settings = module_settings(self.hass, DOMAIN)
        if not settings.get("evening_reminder", True):
            return ""
        now = dt_util.now()
        at = str(settings.get("remind_at") or "19:00:00")[:5]
        if now.strftime("%H:%M") < at:
            return ""
        data = glados_data(self.hass)
        key = SAID_KEY.format(now.date().isoformat())
        if data is None or data.memory.get(key):
            return ""
        tomorrow = [c for c in await collections(self.hass, 1) if c["in_days"] == 1]
        data.memory.set(key, "yes")
        if not tomorrow:
            return ""
        line = _line(tomorrow, "tonight")
        result = await async_announce(self.hass, AnnounceRequest(facts=line, voice=VOICE_ANNOUNCER))
        if not result.get("spoken"):
            from custom_components.glados.people import real_people
            people = people_home(self.hass) or real_people(self.hass)
            targets = sorted({t for person in people for t in phones(self.hass, person)})
            if targets:
                await self.hass.services.async_call("notify", "send_message",
                                                    {"entity_id": targets, "title": "Bins", "message": line})
        return line




class Bins(GladosTool):
    name = "bins"
    description = "Bin collections in the coming week: 'when is the bin collected?', 'which bin tonight?'."
    parameters = p.Schema({})

    async def run(self, hass: HomeAssistant, args: dict, llm_context: llm.LLMContext) -> llm.ToolResult:
        return llm.ToolResult(data={"collections": await collections(hass), "today": dt_util.now().date().isoformat()})


def briefing(hass: HomeAssistant, morning: bool) -> list[str]:
    """From the sensors only (the briefing can't wait for a calendar)."""
    today = dt_util.now().date()
    want = 0 if morning else 1
    items = []
    for entity_id in _sensors(hass):
        state = hass.states.get(entity_id)
        if state and (day := _when(state.state, state.attributes)) and (day - today).days == want:
            items.append({"what": _kind(state.name or entity_id, state.attributes)})
    if not items:
        return []
    names = sorted({i["what"] for i in items})
    joined = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
    return [f"{joined} is collected today." if morning else _line([{"what": n} for n in names], "tonight")]


def available(hass: HomeAssistant) -> bool:
    return bool(_sensors(hass) or _calendars(hass))


def addon(hass: HomeAssistant) -> Addon:
    watch = Watch(hass)
    return Addon(domain=DOMAIN, name="Bins", tools=lambda data: [Bins(data)],
                 prompt=lambda hass: "For bin and waste collection days, use the bins tool.",
                 start=watch.start, briefing=briefing)
