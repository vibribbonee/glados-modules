"""Energy: the cheap hours, and the sun on the roof.

"When is power cheapest?", "is now a good time for the washer?". She reads hourly (or
quarter-hourly) prices from Nord Pool, ENTSO-e, Frank Energie, Tibber-style and similar
sensors (any sensor with a list of prices and times), and solar production from the
inverter (SolarEdge, Enphase, Fronius, SMA, … or a power sensor named solar or PV).

The morning briefing says today's cheapest stretch. When the setting is on, she also
says, once a day, when the cheapest stretch starts or the sun gives more than enough:
a good moment for the dishwasher or the washer (optional talk: never while someone
sleeps).
"""

from __future__ import annotations

from datetime import datetime, timedelta
import re
from typing import Any

import probatio as p

from homeassistant.core import CALLBACK_TYPE, HomeAssistant
from homeassistant.helpers import entity_registry as er, llm
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import dt as dt_util

from custom_components.glados.addon import (
    Addon,
    AnnounceRequest,
    GladosTool,
    async_announce,
    glados_data,
    module_settings,
)

DOMAIN = "energy"
SOLAR_PLATFORMS = {"solaredge", "enphase_envoy", "fronius", "sma", "solax", "growatt_server", "huawei_solar",
                   "goodwe", "solarman", "sungrow", "apsystems", "hoymiles", "opendtu", "forecast_solar", "fusion_solar"}
SOLAR = re.compile(r"solar|\bpv\b|zonnepan|zon\b|photovolt|inverter|omvormer|wechselrichter", re.I)
TIME_KEYS = ("start", "time", "from", "startsAt", "starts_at", "datetime", "date", "readingDate")
VALUE_KEYS = ("value", "price", "total", "marketPrice", "market_price", "price_ct_per_kwh", "electricity_price")
SAID = "energy said {}"
CHECK = timedelta(minutes=1)


def _slots(value: Any, day: datetime) -> list[tuple[datetime, float]]:
    """A price list attribute as (start, price), whatever its shape."""
    slots = []
    if not isinstance(value, list) or not value:
        return slots
    if all(isinstance(v, (int, float)) or v is None for v in value):
        step = timedelta(minutes=1440 // len(value)) if len(value) in (24, 48, 96, 92, 100, 23, 25) else timedelta(hours=1)
        start = dt_util.start_of_local_day(day)
        return [(start + i * step, float(v)) for i, v in enumerate(value) if v is not None]
    for item in value:
        if not isinstance(item, dict):
            continue
        when = next((item[k] for k in TIME_KEYS if item.get(k) is not None), None)
        price = next((item[k] for k in VALUE_KEYS if isinstance(item.get(k), (int, float))), None)
        moment = when if isinstance(when, datetime) else dt_util.parse_datetime(str(when)) if when else None
        if moment is not None and price is not None:
            slots.append((dt_util.as_local(moment), float(price)))
    return sorted(slots)


def _picked(hass: HomeAssistant, name: str) -> list[str]:
    """Entities picked in this module's settings; empty means she finds them herself."""
    from custom_components.glados.addon import module_settings
    value = module_settings(hass, 'energy').get(name) or []
    return [value] if isinstance(value, str) else [e for e in value if isinstance(e, str)]


def prices(hass: HomeAssistant) -> tuple[str, list[tuple[datetime, float]]]:
    """(unit, slots) from the first sensor with a price list; today and tomorrow."""
    now = dt_util.now()
    picked = [s for e in _picked(hass, "price_sensor") if (s := hass.states.get(e))]
    for state in picked or hass.states.async_all("sensor"):
        a = state.attributes
        unit_text = str(a.get("unit_of_measurement") or a.get("unit") or "").lower()
        if not picked and "/kwh" not in unit_text and "/mwh" not in unit_text and "price" not in state.entity_id:
            continue  # only price sensors: a solar forecast has lists of values too
        slots = []
        for key in ("raw_today", "prices_today", "today", "prices"):
            slots += _slots(a.get(key), now)
        for key in ("raw_tomorrow", "prices_tomorrow", "tomorrow"):
            slots += _slots(a.get(key), now + timedelta(days=1))
        if len(slots) >= 12:
            unit = str(a.get("unit_of_measurement") or a.get("unit") or "")
            return unit, sorted({s[0]: s for s in slots}.values())
    return "", []


def cheapest(slots: list[tuple[datetime, float]], hours: float, after: datetime,
             before: datetime | None = None) -> dict[str, Any] | None:
    future = [s for s in slots if s[0] >= after - timedelta(minutes=59) and (before is None or s[0] < before)]
    if len(future) < 2:
        return None
    step = (future[1][0] - future[0][0]) or timedelta(hours=1)
    count = max(1, round(timedelta(hours=hours) / step))
    best = None
    for i in range(0, len(future) - count + 1):
        window = future[i:i + count]
        if window[-1][0] - window[0][0] != step * (count - 1):
            continue
        average = sum(p for _, p in window) / count
        if best is None or average < best[0]:
            best = (average, window[0][0], window[-1][0] + step)
    if best is None:
        return None
    return {"from": best[1].strftime("%H:%M"), "until": best[2].strftime("%H:%M"),
            "day": "today" if best[1].date() == after.date() else "tomorrow", "average_price": round(best[0], 4),
            "starts": best[1]}


def solar_kw(hass: HomeAssistant) -> float | None:
    registry = er.async_get(hass)
    total, found = 0.0, False
    picked = [s for e in _picked(hass, "solar_sensors") if (s := hass.states.get(e))]
    for state in picked or hass.states.async_all("sensor"):
        if not picked and state.attributes.get("device_class") != "power":
            continue
        entry = registry.async_get(state.entity_id)
        if not picked and not ((entry and entry.platform in SOLAR_PLATFORMS) or SOLAR.search(state.entity_id + " " + (state.name or ""))):
            continue
        if "forecast" in state.entity_id or "consumption" in state.entity_id:
            continue
        try:
            value = float(state.state)
        except ValueError:
            continue
        unit = state.attributes.get("unit_of_measurement")
        total += value / 1000 if unit == "W" else value
        found = True
    return round(total, 2) if found else None


class Energy(GladosTool):
    name = "energy"
    description = ("Power prices and solar: 'when is power cheapest?', 'is now a good time for the "
                   "washer?'. hours: how long the appliance runs.")
    parameters = p.Schema({p.Optional("hours", default=2.0): float})

    async def run(self, hass: HomeAssistant, args: dict, llm_context: llm.LLMContext) -> llm.ToolResult:
        unit, slots = prices(hass)
        now = dt_util.now()
        current = next((p for t, p in reversed(slots) if t <= now), None)
        best = cheapest(slots, args["hours"], now)
        if best:
            best.pop("starts")
        today = [p for t, p in slots if t.date() == now.date()]
        return llm.ToolResult(data={"price_now": current, "unit": unit, "cheapest": best,
                                    "today_lowest": min(today) if today else None,
                                    "today_highest": max(today) if today else None,
                                    "solar_kw_now": solar_kw(hass)})


class Watch:
    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass

    def start(self, hass: HomeAssistant, data: Any) -> CALLBACK_TYPE:
        return async_track_time_interval(hass, self.tick, CHECK)

    async def tick(self, now: datetime | None = None) -> str:
        settings = module_settings(self.hass, DOMAIN)
        data = glados_data(self.hass)
        if not settings.get("say_good_moments") or data is None:
            return ""
        now = dt_util.now()
        if not 8 <= now.hour < 21:
            return ""
        key = SAID.format(now.date().isoformat())
        if data.memory.get(key):
            return ""
        line = ""
        _, slots = prices(self.hass)
        best = cheapest(slots, 2, dt_util.start_of_local_day(now).replace(hour=8),
                        dt_util.start_of_local_day(now).replace(hour=21))
        if best and timedelta(0) <= now - best["starts"] < timedelta(minutes=5):
            line = f"Power is at its cheapest from now until {best['until']}: a good time for the washer or dishwasher."
        elif (kw := solar_kw(self.hass)) is not None and kw >= float(settings.get("solar_kw") or 2.5):
            line = f"The solar panels are giving {kw:g} kilowatts: a good time for the washer or dishwasher."
        if not line:
            return ""
        data.memory.set(key, "said")
        await async_announce(self.hass, AnnounceRequest(facts=line, chatter=True))
        return line


def briefing(hass: HomeAssistant, morning: bool) -> list[str]:
    if not morning:
        return []
    _, slots = prices(hass)
    now = dt_util.now()
    best = cheapest(slots, 2, now, dt_util.start_of_local_day(now) + timedelta(days=1))
    return [f"Power is cheapest today from {best['from']} until {best['until']}."] if best else []


def available(hass: HomeAssistant) -> bool:
    return bool(prices(hass)[1]) or solar_kw(hass) is not None


def addon(hass: HomeAssistant) -> Addon:
    watch = Watch(hass)
    return Addon(domain=DOMAIN, name="Energy", tools=lambda data: [Energy(data)],
                 prompt=lambda hass: "For power prices, the cheapest hours and solar production, use energy.",
                 start=watch.start, briefing=briefing)
