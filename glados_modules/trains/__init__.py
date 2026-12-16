"""Trains: which one to catch, a heads-up, and leave now.

Offered when a railway integration's departure sensors are there (found by themselves,
or picked in this module's settings); off while the old separate trains add-on is
installed.

Any integration that gives a train's departure as a timestamp sensor works.
When the sensor also carries Dutch Railways (NS) details, they are used: the
planned and actual time, the platform, the destination, and the status, such
as cancelled or replacement transport.

One reminder per person, kept in GLaDOS's memory, said in that person's room:

- a heads-up some minutes before leaving home (setting; 30), with live data;
  a delay moves the time to leave;
- "leave now" when it is time to walk to the station, then one GLaDOS remark;
- a cancellation is said at once, and the reminder is dropped.

She speaks through GLaDOS: in that person's room, never while they sleep, on Do
Not Disturb or during a video; then it goes to that person's phone.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
import json
import random
import re
from typing import Any

from homeassistant.helpers import entity_registry as er
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import llm
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import dt as dt_util
import probatio as p

from custom_components.glados.addon import (
    VOICE_ANNOUNCER,
    AnnounceRequest,
    GladosTool,
    async_announce,
    days_away,
    glados_data,
    parse_time,
    people_home,
    person_area,
    phones,
    who_is_asking,
)


SOON = 120  # minutes: from here on the time left is worth saying
CONF_SENSORS = "departure_sensors"  # picked by hand; empty: found by themselves
CONF_WALK = "walk_minutes"  # from home to the station
CONF_HEADS_UP = "heads_up_minutes"  # before leaving home; 0: none
DEFAULTS: dict[str, Any] = {CONF_SENSORS: [], CONF_WALK: 15, CONF_HEADS_UP: 30}

DOMAIN = "trains"


MEMORY_KEY = "train reminder"  # + " <person entity id>", or alone for the household
CHECK_EVERY = timedelta(seconds=30)
CATCH_UP = timedelta(minutes=5)

_GLADOS_LEAVE = (
    "Run, if you must. It's the only exercise you get.",
    "The train won't wait. Unlike me, it has somewhere to be.",
    "Go. I'll note the time you actually leave. For comparison.",
)


@dataclass
class Departure:
    """One train, as the sensor sees it now."""

    entity_id: str
    at: datetime  # actual departure, local
    planned: str  # HH:MM
    actual: str  # HH:MM
    platform: str = ""
    to: str = ""
    status: str = ""
    arrives: str = ""  # HH:MM, actual
    arrives_planned: str = ""
    changes: int | None = None
    bus: str = ""  # "from Schagen to Heerhugowaard": the part by replacement bus

    @property
    def delayed(self) -> bool:
        return self.actual != self.planned

    @property
    def cancelled(self) -> bool:
        return "cancel" in self.status.lower()

    @property
    def replaced(self) -> bool:
        return ("alternative" in self.status.lower() or "replace" in self.status.lower()
                or bool(self.bus))

    def trip(self) -> str:
        """The trip in one sentence, when there is more to it than the departure."""
        bits = []
        if self.replaced:
            bits.append(f"part of the trip is by replacement bus, {self.bus}" if self.bus
                        else "replacement transport on part of the route")
        if self.changes:
            bits.append(f"{self.changes} change{'s' if self.changes != 1 else ''}")
        if self.arrives:
            late = f", planned {self.arrives_planned}" if (
                self.arrives_planned and self.arrives_planned != self.arrives) else ""
            bits.append(f"arrives {self.arrives}{late}")
        return ", ".join(bits)


def bus_leg(route: list[str]) -> str:
    """The stretch by replacement bus, from a route that lists bus stops.

    NS lists a stop as "Town, stop name" ("Schagen, NS-halte Stationslaan")
    and a station as its plain name, so a run of stops with a comma is the bus.
    """
    stops = [i for i, name in enumerate(route) if "," in str(name)]
    if not stops:
        return ""
    first, last = str(route[stops[0]]).split(",")[0], str(route[stops[-1]]).split(",")[0]
    return f"from {first.strip()} to {last.strip()}" if first != last else f"at {first.strip()}"


@dataclass
class Reminder:
    planned: str
    departs: str  # ISO
    leave: str  # ISO
    heads_up: str  # ISO, "" for none
    said: list[str]
    person: str = ""  # person entity id; "" for whoever is home


def _settings(hass: HomeAssistant) -> dict[str, Any]:
    """This module's settings; the sensors found by themselves when none are picked.

    Before it was a marketplace module, trains lived in GLaDOS's own settings: those
    values carry over until the module's own are saved."""
    from custom_components.glados.addon import MODULE_SETTINGS, module_settings
    data = glados_data(hass)
    options = {**DEFAULTS}
    if data:
        options.update({k: data.options[k] for k in DEFAULTS if data.options.get(k) not in (None, "")})
        if data.memory.get(MODULE_SETTINGS.format(DOMAIN)):
            options.update(module_settings(hass, DOMAIN))
    if not options.get(CONF_SENSORS):
        options[CONF_SENSORS] = found_sensors(hass)
    return options


_TRAIN = re.compile(r"train|trein|zug|rail|spoor|departure|vertrek|abfahrt", re.I)
RAIL_PLATFORMS = ("nederlandse_spoorwegen", "nmbs", "deutsche_bahn", "db", "trafikverket_train",
                  "irish_rail_transport", "rejseplanen", "london_underground", "vasttrafik")


def found_sensors(hass: HomeAssistant) -> list[str]:
    """Departure sensors from a railway integration, or named like a train's departure."""
    reg = er.async_get(hass)
    found = []
    for state in hass.states.async_all("sensor"):
        entry = reg.async_get(state.entity_id)
        rail = entry is not None and entry.platform in RAIL_PLATFORMS
        if (rail or _TRAIN.search(state.entity_id)) and (
                state.attributes.get("device_class") == "timestamp" or rail):
            found.append(state.entity_id)
    return found


def departures(hass: HomeAssistant, sensors: list[str]) -> list[Departure]:
    """Every configured train sensor that has a departure, soonest first."""
    found = []
    for entity_id in sensors:
        state = hass.states.get(entity_id)
        at = dt_util.parse_datetime(state.state) if state else None
        if at is None:
            continue
        at = dt_util.as_local(at)
        attrs = state.attributes
        planned = str(attrs.get("departure_time_planned") or at.strftime("%H:%M"))
        route = attrs.get("route") or []
        found.append(Departure(
            entity_id=entity_id,
            at=at,
            planned=planned,
            actual=str(attrs.get("departure_time_actual") or planned),
            platform=str(attrs.get("departure_platform_actual") or attrs.get("departure_platform_planned") or ""),
            to=str(route[-1]) if route else "",
            status=str(attrs.get("status") or ""),
            arrives=str(attrs.get("arrival_time_actual") or attrs.get("arrival_time_planned") or ""),
            arrives_planned=str(attrs.get("arrival_time_planned") or ""),
            changes=attrs.get("transfers") if isinstance(attrs.get("transfers"), int) else None,
            bus=bus_leg([str(r) for r in route]),
        ))
    _share_route_status(hass, found)
    return sorted(found, key=lambda d: d.at)


def _share_route_status(hass: HomeAssistant, found: list[Departure]) -> None:
    """A "train after that" sensor of the same route gets the route's works.

    NS gives the route, status and changes only on the first departure; the next
    one is a bare time. Works on the line hold for both, so the replacement bus
    (not the arrival time, which is not known) carries over within one route.
    """
    reg = er.async_get(hass)
    by_device: dict[str, list[Departure]] = {}
    for d in found:
        entry = reg.async_get(d.entity_id)
        if entry and entry.device_id:
            by_device.setdefault(entry.device_id, []).append(d)
    for trains in by_device.values():
        source = next((d for d in trains if d.replaced), None)
        if source is None:
            continue
        for d in trains:
            if not d.status and not d.bus:
                d.status, d.bus, d.to = source.status, source.bus, d.to or source.to
                d.changes = d.changes if d.changes is not None else source.changes


def _live(hass: HomeAssistant, sensors: list[str], planned: str) -> Departure | None:
    return next((d for d in departures(hass, sensors) if d.planned == planned), None)


def _hm(value: datetime) -> str:
    return dt_util.as_local(value).strftime("%H:%M")


def _to(d: Departure | None) -> str:
    return f" to {d.to}" if d and d.to else ""


class TrainTool(GladosTool):
    """A train tool: knows the add-on's settings."""

    def __init__(self, data, entry: HomeAssistant) -> None:
        super().__init__(data)
        self.entry = entry

    @property
    def settings(self) -> dict[str, Any]:
        return _settings(self.entry)


class NextTrain(TrainTool):
    name = "next_train"
    title = "Next train"
    description = (
        "When the next trains leave that can still be caught, when to leave home for "
        "them, the platform, delays, cancellations, and a replacement bus on part of the "
        "route (say where, and the arrival time, since the trip takes longer). Say the "
        "times as returned."
    )
    annotations = llm.ToolAnnotations(read_only=True, destructive=False, idempotent=True,
                                      open_world=False)
    parameters = p.Schema({})

    async def run(self, hass, args, llm_context):
        walk = timedelta(minutes=int(self.settings[CONF_WALK]))
        now = dt_util.now()
        trains = []
        for d in departures(hass, list(self.settings[CONF_SENSORS])):
            if d.at - walk <= now and not d.cancelled:
                continue
            item = {"departs": d.actual, "leave_home": _hm(d.at - walk), "day": days_away(d.at, now)}
            if (left := round((d.at - walk - now).total_seconds() / 60)) <= SOON:
                item["time_left_before_leaving"] = f"{left} minute{'' if left == 1 else 's'}" if left > 0 else "none"
            if d.to:
                item["to"] = d.to
            if d.platform:
                item["platform"] = d.platform
            if d.delayed:
                item["delayed_from"] = d.planned
            if d.cancelled:
                item["cancelled"] = True
            if d.arrives:
                item["arrives"] = d.arrives
            if d.changes:
                item["changes"] = d.changes
            if d.replaced:
                item["replacement_bus"] = d.bus or "on part of the route"
            trains.append(item)
        if not trains:
            return llm.ToolResult(data={"error": "No catchable train in the train sensors."}, error=True)
        # Not how long the way to the station takes: a model says that as the time left.
        return llm.ToolResult(data={"trains": trains[:3]})


class SetTrainReminder(TrainTool):
    name = "set_train_reminder"
    title = "Set train reminder"
    description = (
        "'Remind me about the train', 'tell me when to leave for the 8:12': a heads-up "
        "before it is time to leave home, then leave now. No time: the next train that "
        "can still be caught. cancel true clears it. Say the times as returned."
    )
    parameters = p.Schema(
        {
            p.Optional("departure_time", description="The train's departure, such as 08:12."): str,
            p.Optional("someone_else", description="Only when it is for another person they name. Otherwise leave out."): str,
            p.Optional("cancel", default=False): p.Boolean(),
        }
    )

    async def run(self, hass, args, llm_context):
        memory = self.data.memory
        person = who_is_asking(hass, llm_context, args.get("someone_else", ""))
        key = f"{MEMORY_KEY} {person.entity_id}" if person else MEMORY_KEY
        if args["cancel"]:
            memory.forget(key)
            return llm.ToolResult(data={"cancelled": True})
        walk = timedelta(minutes=int(self.settings[CONF_WALK]))
        heads = timedelta(minutes=int(self.settings[CONF_HEADS_UP]))
        now = dt_util.now()
        trains = departures(hass, list(self.settings[CONF_SENSORS]))
        if (t := parse_time(args.get("departure_time"))) is not None:
            at = datetime.combine(now.date(), t, tzinfo=now.tzinfo)
            if at < now:
                at += timedelta(days=1)
            planned = at.strftime("%H:%M")
        else:
            catchable = [d for d in trains if d.at - walk > now and not d.cancelled]
            if not catchable:
                return llm.ToolResult(
                    data={"error": "No catchable train found. Ask for a departure time."}, error=True)
            at, planned = catchable[0].at, catchable[0].planned
        leave = at - walk
        heads_up = leave - heads if heads and leave - heads > now else None
        memory.set(key, json.dumps(asdict(Reminder(
            planned=planned, departs=at.isoformat(), leave=leave.isoformat(),
            heads_up=heads_up.isoformat() if heads_up else "", said=[],
            person=person.entity_id if person else ""))))
        return llm.ToolResult(data={
            "train_departs": _hm(at), "day": days_away(at, now), "leave_home_at": _hm(leave),
            "heads_up_at": _hm(heads_up) if heads_up else "none, it is too soon",
        })


class TrainWatch:
    """Says the heads-up and leave now when they are due."""

    def __init__(self, hass: HomeAssistant, entry: HomeAssistant) -> None:
        self.hass = hass
        self.entry = entry

    @callback
    def start(self, hass: HomeAssistant, data) -> CALLBACK_TYPE:
        return async_track_time_interval(hass, self.async_tick, CHECK_EVERY)

    async def async_tick(self, now: datetime | None = None) -> list[dict[str, Any]]:
        data = glados_data(self.hass)
        if data is None:
            return []
        said = []
        for key in [k for k in data.memory.as_dict() if k.startswith(MEMORY_KEY)]:
            if raw := data.memory.get(key):
                said += await self._check(data, key, Reminder(**json.loads(raw)))
        return said

    async def _check(self, data, key: str, rem: Reminder) -> list[dict[str, Any]]:
        settings = _settings(self.entry)
        walk = timedelta(minutes=int(settings[CONF_WALK]))
        now = dt_util.now()
        live = _live(self.hass, list(settings[CONF_SENSORS]), rem.planned)
        departs = dt_util.parse_datetime(rem.departs)
        if now > departs + CATCH_UP:
            data.memory.forget(key)
            return []
        said = []
        if live and live.cancelled and "cancelled" not in rem.said:
            said.append(await self._say(
                f"Notice. The {rem.planned} train{_to(live)} has been cancelled. Please "
                "consult the next departure.", "", rem.person))
            data.memory.forget(key)
            return said
        heads_up = dt_util.parse_datetime(rem.heads_up) if rem.heads_up else None
        if heads_up and "heads_up" not in rem.said and heads_up <= now < heads_up + CATCH_UP:
            leave = dt_util.parse_datetime(rem.leave)
            if live and live.delayed:
                leave = live.at - walk
                rem.leave = leave.isoformat()
            state = (f"is delayed and now leaves at {live.actual}" if live and live.delayed
                     else "leaves on time")
            platform = f", platform {live.platform}" if live and live.platform else ""
            trip = live.trip() if live and live.replaced else ""
            replaced = f" Note: {trip[0].upper() + trip[1:]}." if trip else ""
            minutes = int((leave - now).total_seconds() // 60) + 1
            said.append(await self._say(
                f"Attention. The {rem.planned} train{_to(live)} {state}{platform}. Leave home "
                f"in {minutes} minutes, at {_hm(leave)}.{replaced} Please begin your "
                "preparations.", "", rem.person))
            rem.said.append("heads_up")
        leave = dt_util.parse_datetime(rem.leave)
        if "leave" not in rem.said and leave <= now < leave + CATCH_UP:
            platform = f", platform {live.platform}" if live and live.platform else ""
            delay = f", delayed to {live.actual}" if live and live.delayed else ""
            minutes = int(walk.total_seconds() // 60)
            said.append(await self._say(
                f"Departure time. Leave home now for the {rem.planned} train{_to(live)}"
                f"{platform}{delay}. You need {minutes} minutes to the station."
                + (f" Part of the trip is by bus, {live.bus}." if live and live.bus else ""),
                random.choice(_GLADOS_LEAVE),
                rem.person))
            rem.said.append("leave")
        data.memory.set(key, json.dumps(asdict(rem)))
        return said

    async def _say(self, line: str, glados: str, person_id: str = "") -> dict[str, Any]:
        people = [p for p in people_home(self.hass) if p.entity_id == person_id] if person_id else []
        area = person_area(self.hass, people[0]) if people else None
        result = await async_announce(
            self.hass,
            AnnounceRequest(facts=line, voice=VOICE_ANNOUNCER, ignore_schedule=True,
                            glados_line=glados, area=area, important=True),
        )
        if not result.get("spoken"):
            targets = sorted({x for p in (people or people_home(self.hass)) for x in phones(self.hass, p)})
            if targets:
                await self.hass.services.async_call(
                    "notify", "send_message",
                    {"entity_id": targets, "title": "Train", "message": line}, blocking=True,
                )
        return {**result, "line": line}


def _travelling(hass: HomeAssistant, morning: bool) -> bool:
    """Someone home is going somewhere: a leave time that day, or a train reminder set."""
    data = glados_data(hass)
    if data is not None and any(k.startswith(MEMORY_KEY) for k in data.memory.as_dict()):
        return True
    try:
        from custom_components.glados.people import leave_time
    except ImportError:  # an older GLaDOS: say it, as before
        return True
    day = dt_util.now().date() + timedelta(days=0 if morning else 1)
    return any((at := leave_time(hass, p)) is not None and dt_util.as_local(at).date() == day
               for p in people_home(hass))


def _your_trains(hass: HomeAssistant, entry: HomeAssistant) -> list[str]:
    """In the morning, per person leaving today: the train that fits, and when to go.

    Their train reminder's train when they set one; otherwise the first train
    they can make after their leave time plus the trip to the station.
    """
    data = glados_data(hass)
    try:
        from custom_components.glados.people import leave_time
    except ImportError:
        return []
    settings = _settings(entry)
    walk = timedelta(minutes=int(settings[CONF_WALK]))
    trains = departures(hass, list(settings[CONF_SENSORS]))
    now = dt_util.now()
    home = people_home(hass)
    facts = []
    for person in home:
        chosen = None
        raw = data.memory.get(f"{MEMORY_KEY} {person.entity_id}") if data else None
        if raw:
            rem = json.loads(raw)
            chosen = next((d for d in trains if d.planned == rem.get("planned")), None)
        if chosen is None:
            at = leave_time(hass, person)
            if at is None or dt_util.as_local(at).date() != now.date():
                continue
            ready = dt_util.as_local(at) + walk
            chosen = next((d for d in trains if d.at >= ready and not d.cancelled), None)
        if chosen is None:
            continue
        to = f"{person.name.capitalize()}: your" if len(home) > 1 else "Your"
        platform = f", platform {chosen.platform}" if chosen.platform else ""
        bus = f" Part of it is by bus, {chosen.bus}." if chosen.bus else ""
        facts.append(f"{to} train is the {chosen.planned}{_to(chosen)}{platform}. Leave home "
                     f"at {_hm(chosen.at - walk)}.{bus}")
    return facts


def briefing_facts(hass: HomeAssistant, entry: HomeAssistant, morning: bool) -> list[str]:
    """Replacement buses on the line, for the morning and bedtime briefing.

    In the morning, each traveller's own train comes first (_your_trains). The
    buses only when someone is travelling that day: a leave time, or a reminder.
    The sensors show the trains of now, so at bedtime it is "running now": works
    on the line usually last a few days, and tomorrow's trip needs checking.
    Buses are the subject of the sentence, so a retelling keeps them.
    """
    yours = _your_trains(hass, entry) if morning else []
    replaced = [d for d in departures(hass, list(_settings(entry)[CONF_SENSORS])) if d.replaced]
    if yours or not replaced or not _travelling(hass, morning):
        return yours  # a traveller's own train line already says whether it's by bus
    facts, seen = [], set()
    for d in replaced:
        where = d.bus or "on part of the route"
        if where in seen:
            continue
        seen.add(where)
        stretch = where.replace("from ", "between ", 1).replace(" to ", " and ", 1)
        if morning:
            arrive = f" The {d.planned}{_to(d)} arrives at {d.arrives}." if d.arrives else ""
            facts.append(f"No trains {stretch} today: replacement buses instead, so the trip "
                         f"takes longer.{arrive}")
        else:
            facts.append(f"No trains {stretch} right now: replacement buses instead. If you "
                         "take the train tomorrow, check the trip and allow extra time.")
    return facts


PROMPT = (
    "For trains, use the train tools: next_train for when to leave, set_train_reminder "
    "to be told. Say the times exactly as returned. When a train has a replacement bus "
    "on part of the route, say so and where, and when it arrives."
)


def addon_tools(entry: HomeAssistant):
    """The add-on's tools, for GLaDOS's data."""
    return lambda data: [NextTrain(data, entry), SetTrainReminder(data, entry)]


def available(hass: HomeAssistant) -> bool:
    if hass.config_entries.async_entries("glados_trains"):
        return False  # the old separate add-on is installed: it does this
    return bool(_settings(hass)[CONF_SENSORS])


def addon(hass: HomeAssistant):
    from custom_components.glados.addon import Addon
    watch = TrainWatch(hass, hass)
    return Addon(domain=DOMAIN, name="Trains", tools=addon_tools(hass),
                 prompt=lambda hass: PROMPT, start=watch.start,
                 briefing=lambda hass, morning: briefing_facts(hass, hass, morning))
