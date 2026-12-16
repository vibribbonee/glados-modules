"""Letterbox: she says when post comes, and knows whether it came today.

Finds the letterbox by itself: a door or opening sensor (or any binary sensor) named
letterbox, mailbox, mail or post (in English, Dutch or German), or one with the label
"letterbox". When it opens, the Announcer says so in the rooms where people are, at
most once an hour. Nobody home: nothing is said, and "any post today?" answers later.
"""

from __future__ import annotations

from datetime import timedelta
import re
from typing import Any

import probatio as p

from homeassistant.core import CALLBACK_TYPE, Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er, label_registry as lr, llm
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.util import dt as dt_util

from custom_components.glados.addon import (
    VOICE_ANNOUNCER,
    Addon,
    AnnounceRequest,
    GladosTool,
    async_announce,
    module_settings,
    people_home,
)

DOMAIN = "letterbox"
NAMES = re.compile(r"letter ?box|mail ?box|\bmail\b|\bpost\b|brievenbus|briefkasten", re.I)


def letterboxes(hass: HomeAssistant) -> list[str]:
    picked = [e for e in module_settings(hass, DOMAIN).get("sensors") or [] if isinstance(e, str)]
    if picked:
        return picked
    labelled = {l.label_id for l in lr.async_get(hass).async_list_labels() if l.name.lower() == "letterbox"}
    registry = er.async_get(hass)
    found = []
    for state in hass.states.async_all("binary_sensor"):
        entry = registry.async_get(state.entity_id)
        if (entry and labelled & set(entry.labels)) or NAMES.search(state.name or "") \
                or NAMES.search(state.entity_id.replace("_", " ")):
            found.append(state.entity_id)
    return found


class _Post:
    def __init__(self) -> None:
        self.times: list[Any] = []

    def today(self) -> list[str]:
        start = dt_util.start_of_local_day()
        return [t.strftime("%H:%M") for t in self.times if t >= start]

    def start(self, hass: HomeAssistant, data: Any) -> CALLBACK_TYPE:
        @callback
        def changed(event: Event[EventStateChangedData]) -> None:
            old, new = event.data["old_state"], event.data["new_state"]
            if not new or new.state != "on" or not old or old.state != "off":
                return
            now = dt_util.now()
            settings = module_settings(hass, DOMAIN)
            if self.times and now - self.times[-1] < timedelta(minutes=float(settings.get("quiet_minutes") or 60)):
                return
            self.times = [t for t in self.times if t >= now - timedelta(days=2)] + [now]
            if people_home(hass) and settings.get("say_it", True):
                hass.async_create_task(async_announce(hass, AnnounceRequest(
                    facts="The post has arrived.", voice=VOICE_ANNOUNCER, chatter=True)))

        return async_track_state_change_event(hass, letterboxes(hass), changed)


POST = _Post()


class Post(GladosTool):
    name = "post"
    description = "Whether post came today, and when: 'any post?', 'has the mail come?'."
    parameters = p.Schema({})

    async def run(self, hass: HomeAssistant, args: dict, llm_context: llm.LLMContext) -> llm.ToolResult:
        return llm.ToolResult(data={"post_today_at": POST.today()})


def available(hass: HomeAssistant) -> bool:
    return bool(letterboxes(hass))


def briefing(hass: HomeAssistant, morning: bool) -> list[str]:
    if morning or not module_settings(hass, DOMAIN).get("in_briefing", True) or not (times := POST.today()):
        return []
    return [f"Post came today at {times[0]}."]


def addon(hass: HomeAssistant) -> Addon:
    return Addon(domain=DOMAIN, name="Letterbox", tools=lambda data: [Post(data)],
                 prompt=lambda hass: "For whether post came, use the post tool.",
                 start=POST.start, briefing=briefing)
