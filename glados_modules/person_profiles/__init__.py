"""Person Profiles: what people told Person Profiles, for her.

Her core already reads what a profile shares on the person entity (pronouns, a
birthday, a preferred name). This module also brings what a household keeps
unshared there (bedtime, wake-up time, preferred temperature), through the
person_profiles.get action, and answers food questions: "what can I cook when Alex
comes over?" gets diets, allergies and dislikes. Care notes never leave the profile.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import probatio as p

from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.helpers import llm
from homeassistant.helpers.event import async_call_later, async_track_time_interval

from custom_components.glados.addon import Addon, GladosTool, module_settings

DOMAIN = "person_profiles"
PROFILES: dict[str, dict[str, Any]] = {}  # person entity id -> fields she may use
# What she may use for her own work. Contact details, food (unless asked) and care stay out.
FOR_HER = ("preferred_name", "nicknames", "pronoun_subject", "pronoun_object", "pronoun_possessive",
           "pronoun_reflexive", "gender", "birthday", "languages", "lives_here", "notify_entity",
           "preferred_temperature", "wake_time", "bedtime", "favourite_artists", "music_genres")
FOOD = ("diet", "allergies", "intolerances", "dislikes", "favourite_foods")


def available(hass: HomeAssistant) -> bool:
    # Set up but not loaded yet counts: after a restart it may start later than she does.
    return hass.services.has_service(DOMAIN, "get") or bool(hass.config_entries.async_entries(DOMAIN))


async def refresh(hass: HomeAssistant) -> None:
    if not hass.services.has_service(DOMAIN, "get"):
        return  # still starting: its first profile on a person entity brings us back here
    reply = await hass.services.async_call(DOMAIN, "get", {}, blocking=True, return_response=True)
    people = (reply or {}).get("people") or {}
    PROFILES.clear()
    for person, fields in people.items():
        if isinstance(fields, dict):
            PROFILES[person] = {k: v for k, v in fields.items() if k in FOR_HER + FOOD}


def profile(hass: HomeAssistant, person_id: str) -> dict[str, Any]:
    return {k: v for k, v in PROFILES.get(person_id, {}).items() if k in FOR_HER}


class FoodPreferences(GladosTool):
    name = "food_preferences"
    description = ("Diets, allergies, intolerances, dislikes and favourite foods, for cooking, ordering or "
                   "a shopping list: for the person named, or (no person) everyone at home. Allergies are "
                   "facts to respect, never a joke.")
    parameters = p.Schema({p.Optional("person", default=""): str})

    async def run(self, hass: HomeAssistant, args: dict, llm_context: llm.LLMContext) -> llm.ToolResult:
        from custom_components.glados.people import names_of, people_home, real_people
        if not module_settings(hass, DOMAIN).get("food", True):
            return llm.ToolResult(data={"error": "food preferences are switched off"})
        wanted = str(args.get("person") or "").strip().lower()
        people = ([p for p in real_people(hass) if wanted in names_of(p)] if wanted else people_home(hass))
        found = {p.name: {k: v for k, v in PROFILES.get(p.entity_id, {}).items() if k in FOOD}
                 for p in people}
        return llm.ToolResult(data={"people": found} if found else {"error": "nobody by that name"})


class Profiles:
    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self._later: CALLBACK_TYPE | None = None

    def start(self, hass: HomeAssistant, data: Any) -> CALLBACK_TYPE:
        hass.async_create_task(refresh(hass))

        async def tick(_now: Any) -> None:  # async, so it runs in the event loop
            await refresh(hass)

        stop_tick = async_track_time_interval(hass, tick, timedelta(minutes=15))

        @callback
        def changed(event: Event) -> None:
            # A profile saved updates the person entity: read again, once, shortly after.
            if str(event.data.get("entity_id", "")).startswith("person.") and self._later is None:
                async def again(_now: Any) -> None:
                    self._later = None
                    await refresh(hass)
                self._later = async_call_later(hass, 5, again)

        stop_events = hass.bus.async_listen("state_changed", changed)

        def stop() -> None:
            stop_tick()
            stop_events()
            if self._later:
                self._later()
            PROFILES.clear()

        return stop


def addon(hass: HomeAssistant) -> Addon:
    watch = Profiles(hass)
    food = module_settings(hass, DOMAIN).get("food", True)
    return Addon(domain=DOMAIN, name="Person profiles", start=watch.start, profile=profile,
                 tools=lambda data: [FoodPreferences(data)] if food else [],
                 prompt=(lambda hass: "For food, cooking or ordering for people, use food_preferences.")
                 if food else None)
