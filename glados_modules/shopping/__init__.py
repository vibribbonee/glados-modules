"""Shopping: a push when you're at a shop and the list has something on it.

When someone's phone arrives in a shop's zone (a zone picked in the settings, else
any zone named like a shop: supermarket, Albert Heijn, Lidl, …) and the shopping list
has open items, their phone gets the list. Once per visit, and not again within
the hour.
"""

from __future__ import annotations

from datetime import timedelta
import re
from typing import Any

from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.util import dt as dt_util

from custom_components.glados.addon import Addon, phones

DOMAIN = "shopping"
_SHOP = re.compile(r"shop|store|super|market|mart|grocer|albert heijn|\bah\b|jumbo|lidl|aldi|plus|"
                   r"coop|dirk|spar|tesco|sainsbury|rewe|edeka|carrefour|walmart|target|costco|winkel",
                   re.I)
_LIST = re.compile(r"shop|grocer|boodschap|einkauf|course", re.I)
AGAIN_AFTER = timedelta(hours=1)
_LAST: dict[str, Any] = {}  # person -> when they last got the list


def _settings(hass: HomeAssistant) -> dict:
    from custom_components.glados.addon import module_settings
    return module_settings(hass, DOMAIN)


def shop_zones(hass: HomeAssistant) -> list[str]:
    """Zone names that count as shops."""
    picked = _settings(hass).get("zones") or []
    if picked:
        return [st.name for z in picked if (st := hass.states.get(z))]
    return [st.name for st in hass.states.async_all("zone") if _SHOP.search(st.name or "")]


def shopping_lists(hass: HomeAssistant) -> list[str]:
    picked = _settings(hass).get("lists") or []
    if picked:
        return picked
    return [st.entity_id for st in hass.states.async_all("todo")
            if _LIST.search(f"{st.entity_id} {st.name}")]


async def open_items(hass: HomeAssistant) -> list[str]:
    items: list[str] = []
    for entity_id in shopping_lists(hass):
        try:
            found = await hass.services.async_call(
                "todo", "get_items", {"entity_id": entity_id, "status": "needs_action"},
                blocking=True, return_response=True)
        except Exception:  # noqa: BLE001 - a list that can't be read is skipped
            continue
        for result in (found or {}).values():
            items += [i.get("summary", "") for i in result.get("items", []) if i.get("summary")]
    return items


class Watch:
    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass

    def start(self, hass: HomeAssistant, data: Any) -> CALLBACK_TYPE:
        @callback
        def changed(event: Event) -> None:
            hass.async_create_task(self.arrived(event.data["entity_id"]))
        people = [st.entity_id for st in hass.states.async_all("person")]
        return async_track_state_change_event(hass, people, changed)

    async def arrived(self, person_id: str) -> bool:
        hass = self.hass
        state = hass.states.get(person_id)
        if state is None or state.state not in shop_zones(hass):
            return False
        now = dt_util.now()
        if (last := _LAST.get(person_id)) and now - last < AGAIN_AFTER:
            return False
        items = await open_items(hass)
        if not items:
            return False
        from custom_components.glados.people import real_people
        person = next((p for p in real_people(hass) if p.entity_id == person_id), None)
        targets = phones(hass, person) if person else []
        if not targets:
            return False
        _LAST[person_id] = now
        shown = ", ".join(items[:15]) + (f" and {len(items) - 15} more" if len(items) > 15 else "")
        await hass.services.async_call("notify", "send_message", {
            "entity_id": targets, "title": f"At {state.state}: {len(items)} on the list",
            "message": f"{shown}. You were going to forget. I can tell."}, blocking=True)
        return True


def available(hass: HomeAssistant) -> bool:
    return bool(shopping_lists(hass))


def addon(hass: HomeAssistant) -> Addon:
    watch = Watch(hass)
    return Addon(domain=DOMAIN, name="Shopping", start=watch.start)
