"""Focus: a timer that keeps a room quiet.

"Focus for 25 minutes", "I need an hour of quiet". The room the request came from
goes quiet for that long: no unprompted talk there (alarms and safety still get
through). At the end the Announcer says time's up, in that room only. "Stop focus"
ends it early; "how long is left?" answers.

Timer lights (optional): colour lights picked in the settings work like a traffic-light
timer. Green while there's time, a hard cut to amber for the last minutes, red when
time is up. A glance is enough, without a sound. Only the picked lights in the room of
the session change; afterwards each goes back to how it was.

A restart keeps a running timer: the sessions and how the lights were are stored in
her memory, and picked up again when she starts.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import json
from typing import Any

import probatio as p

from homeassistant.core import CALLBACK_TYPE, HomeAssistant
from homeassistant.helpers import llm
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import dt as dt_util

from custom_components.glados.addon import VOICE_ANNOUNCER, Addon, AnnounceRequest, GladosTool, async_announce

DOMAIN = "focus"
SESSIONS: dict[str, datetime] = {}  # area id ("*" when unknown) -> until
PHASES: dict[str, str] = {}  # area -> the colour its timer lights show now
BEFORE: dict[str, dict[str, dict]] = {}  # area -> light -> how it was, for after a restart
STORE = "focus timers"
REASON = "someone is focusing"
COLOURS = {"green": [0, 200, 60], "amber": [255, 150, 0], "red": [255, 0, 0]}
_COLOUR_MODES = {"hs", "rgb", "rgbw", "rgbww", "xy"}


def _settings(hass: HomeAssistant) -> dict:
    from custom_components.glados.addon import module_settings
    return module_settings(hass, "focus")


def timer_lights(hass: HomeAssistant, area: str) -> list[str]:
    """The picked colour lights in that room ("*": all of them)."""
    from custom_components.glados.registry import area_of
    picked = _settings(hass).get("lights") or []
    lights = []
    for entity_id in picked:
        state = hass.states.get(entity_id)
        if state is None or not _COLOUR_MODES & set(state.attributes.get("supported_color_modes") or []):
            continue
        if area == "*" or area_of(hass, entity_id) == area:
            lights.append(entity_id)
    return lights


def _scene(area: str) -> str:
    return "glados_focus_" + ("everywhere" if area == "*" else area)


async def _show(hass: HomeAssistant, area: str, phase: str) -> None:
    lights = timer_lights(hass, area)
    if not lights or PHASES.get(area) == phase:
        return
    if area not in PHASES:
        BEFORE[area] = {e: _how(hass, e) for e in lights}
        if hass.services.has_service("scene", "create"):
            # How the lights were, to put them back afterwards.
            await hass.services.async_call("scene", "create", {
                "scene_id": _scene(area), "snapshot_entities": lights}, blocking=True)
    PHASES[area] = phase
    _save(hass)
    for entity_id in lights:
        call = {"entity_id": entity_id, "rgb_color": COLOURS[phase], "brightness_pct": 80, "transition": 0}
        state = hass.states.get(entity_id)
        if state and "Solid" in (state.attributes.get("effect_list") or []):
            call["effect"] = "Solid"  # a WLED strip keeps its running effect otherwise
        await hass.services.async_call("light", "turn_on", call, blocking=False)


def _how(hass: HomeAssistant, entity_id: str) -> dict:
    state = hass.states.get(entity_id)
    if state is None or state.state != "on":
        return {"on": False}
    how: dict[str, Any] = {"on": True}
    for key in ("brightness", "rgb_color", "color_temp_kelvin", "effect"):
        if state.attributes.get(key) is not None:
            how[key] = state.attributes[key]
    return how


async def _restore(hass: HomeAssistant, area: str) -> None:
    if PHASES.pop(area, None) is None:
        return
    before = BEFORE.pop(area, {})
    _save(hass)
    scene = f"scene.{_scene(area)}"
    if hass.states.get(scene) is not None:
        await hass.services.async_call("scene", "turn_on", {"entity_id": scene}, blocking=False)
        return
    # The scene is gone (she restarted): put each light back from what she stored.
    for entity_id in before or {e: {"on": False} for e in timer_lights(hass, area)}:
        how = before.get(entity_id, {"on": False})
        if not how.get("on"):
            await hass.services.async_call("light", "turn_off", {"entity_id": entity_id}, blocking=False)
            continue
        call = {"entity_id": entity_id, **{k: v for k, v in how.items() if k != "on"}}
        if "color_temp_kelvin" in call:
            call.pop("rgb_color", None)
        await hass.services.async_call("light", "turn_on", call, blocking=False)


def _memory(hass: HomeAssistant):
    from custom_components.glados.addon import glados_data
    data = glados_data(hass)
    return data.memory if data else None


def _save(hass: HomeAssistant) -> None:
    if (memory := _memory(hass)) is None:
        return
    memory.set(STORE, json.dumps({
        "sessions": {a: t.isoformat() for a, t in SESSIONS.items()},
        "ended": {a: t.isoformat() for a, t in ENDED.items()},
        "phases": PHASES, "before": BEFORE}))


def _load(hass: HomeAssistant) -> None:
    """After a restart: the timers that were running, and how their lights were."""
    if (memory := _memory(hass)) is None or not (raw := memory.get(STORE)):
        return
    try:
        saved = json.loads(raw)
        SESSIONS.update({a: dt_util.parse_datetime(t) for a, t in saved.get("sessions", {}).items()})
        ENDED.update({a: dt_util.parse_datetime(t) for a, t in saved.get("ended", {}).items()})
        PHASES.update(saved.get("phases", {}))
        BEFORE.update(saved.get("before", {}))
    except (ValueError, TypeError, AttributeError):
        return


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
            ENDED.pop(area, None)
            await _restore(hass, area)
            _save(hass)
            return llm.ToolResult(data={"stopped": True})
        until = now + timedelta(minutes=min(float(minutes), 600))
        SESSIONS[area] = until
        ENDED.pop(area, None)
        _save(hass)
        await _show(hass, area, _phase(hass, until, now))
        return llm.ToolResult(data={"focus_until": until.strftime("%H:%M"), "room_quiet": area != "*"})


ENDED: dict[str, datetime] = {}  # area -> when its time was up (the lights stay red a while)


def _phase(hass: HomeAssistant, until: datetime, now: datetime) -> str:
    warn = float(_settings(hass).get("amber_minutes") or 5)
    return "amber" if until - now <= timedelta(minutes=warn) else "green"


class Watch:
    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass

    def start(self, hass: HomeAssistant, data: Any) -> CALLBACK_TYPE:
        _load(hass)
        return async_track_time_interval(hass, self.tick, timedelta(seconds=10))

    async def tick(self, now: datetime | None = None) -> list[str]:
        now = dt_util.now()
        hass = self.hass
        for area, until in list(SESSIONS.items()):
            if until > now:
                await _show(hass, area, _phase(hass, until, now))
        red = timedelta(minutes=float(_settings(hass).get("red_minutes") or 2))
        for area, ended in list(ENDED.items()):
            if now - ended >= red:
                ENDED.pop(area, None)
                await _restore(hass, area)
        done = [area for area, until in SESSIONS.items() if until <= now]
        say = _settings(hass).get("say_when_over", True)
        for area in done:
            SESSIONS.pop(area, None)
            if area in PHASES:
                await _show(hass, area, "red")
                ENDED[area] = now
            _save(hass)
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
