"""Focus: a timer that keeps a room quiet.

"Focus for 25 minutes", "I need an hour of quiet". The room the request came from
goes quiet for that long: no unprompted talk there (alarms and safety still get
through). At the end the Announcer says time's up, in that room only. "Stop focus"
ends it early; "how long is left?" answers.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import probatio as p

from homeassistant.core import CALLBACK_TYPE, HomeAssistant
from homeassistant.helpers import llm
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import dt as dt_util

from custom_components.glados.addon import VOICE_ANNOUNCER, Addon, AnnounceRequest, GladosTool, async_announce

DOMAIN = "focus"
SESSIONS: dict[str, datetime] = {}  # area id ("*" when unknown) -> until
REASON = "someone is focusing"


def quiet(hass: HomeAssistant) -> dict[str, str]:
    now = dt_util.now()
    return {area: REASON for area, until in SESSIONS.items() if until > now}


class Focus(GladosTool):
    name = "focus"
    description = ("A focus timer that keeps this room quiet: 'focus for 25 minutes'. minutes: how long "
                   "(0 stops it; 'default' when no length was said); empty to ask how long is left.")
    parameters = p.Schema({p.Optional("minutes"): p.Any(int, float, "default", None)})

    async def run(self, hass: HomeAssistant, args: dict, llm_context: llm.LLMContext) -> llm.ToolResult:
        from custom_components.glados.llm_api import _here
        area = (_here(hass, llm_context) if llm_context else None) or "*"
        now = dt_util.now()
        minutes = args.get("minutes")
        if minutes == "default":
            from custom_components.glados.addon import module_settings
            minutes = float(module_settings(hass, "focus").get("default_minutes") or 25)
        if minutes is None:
            until = SESSIONS.get(area)
            left = round((until - now).total_seconds() / 60) if until and until > now else 0
            return llm.ToolResult(data={"minutes_left": left})
        if minutes <= 0:
            SESSIONS.pop(area, None)
            return llm.ToolResult(data={"stopped": True})
        until = now + timedelta(minutes=min(float(minutes), 600))
        SESSIONS[area] = until
        return llm.ToolResult(data={"focus_until": until.strftime("%H:%M"), "room_quiet": area != "*"})


class Watch:
    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass

    def start(self, hass: HomeAssistant, data: Any) -> CALLBACK_TYPE:
        return async_track_time_interval(hass, self.tick, timedelta(seconds=20))

    async def tick(self, now: datetime | None = None) -> list[str]:
        now = dt_util.now()
        done = [area for area, until in SESSIONS.items() if until <= now]
        from custom_components.glados.addon import module_settings
        say = module_settings(self.hass, "focus").get("say_when_over", True)
        for area in done:
            SESSIONS.pop(area, None)
            if not say:
                continue
            await async_announce(self.hass, AnnounceRequest(
                facts="Focus time is over.", voice=VOICE_ANNOUNCER, area=None if area == "*" else area,
                anywhere=area == "*"))
        return done


def available(hass: HomeAssistant) -> bool:
    return True


def addon(hass: HomeAssistant) -> Addon:
    watch = Watch(hass)
    return Addon(domain=DOMAIN, name="Focus", tools=lambda data: [Focus(data)],
                 prompt=lambda hass: "For a focus timer that keeps the room quiet, use focus.",
                 start=watch.start, quiet=quiet)
