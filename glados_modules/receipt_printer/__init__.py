"""Receipt printer: the day, a list or a note on paper.

"Print my day", "print the shopping list", "print a note: back at six". Through the
Epson receipt printer integration. With several printers, the one in the room asked
from, else the first.

"Print my day" prints the briefing's facts for today (calendar, weather, leave times),
as plain lines; a list prints a to-do list's open items (your own list, or one named);
anything else prints as it was said.
"""

from __future__ import annotations

import re

from typing import Any

import probatio as p

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, llm
from homeassistant.util import dt as dt_util

from custom_components.glados.addon import Addon, GladosTool, glados_data, who_is_asking

DOMAIN = "receipt_printer"
PRINTER_DOMAIN = "epson_receipt_printer"


def printers(hass: HomeAssistant) -> list[Any]:
    return [e for e in hass.config_entries.async_entries(PRINTER_DOMAIN) if e.state is ConfigEntryState.LOADED]


def _pick(hass: HomeAssistant, area: str | None) -> Any:
    found = printers(hass)
    if area and len(found) > 1:
        devices = dr.async_get(hass)
        for entry in found:
            if any(d.area_id == area for d in dr.async_entries_for_config_entry(devices, entry.entry_id)):
                return entry
    return found[0] if found else None


async def _list_items(hass: HomeAssistant, entity_id: str) -> list[str]:
    reply = await hass.services.async_call("todo", "get_items", {"entity_id": entity_id, "status": "needs_action"},
                                           blocking=True, return_response=True)
    return [str(i.get("summary")) for i in (reply or {}).get(entity_id, {}).get("items", [])]


def _settings(hass: HomeAssistant) -> dict[str, Any]:
    from custom_components.glados.addon import module_settings
    return module_settings(hass, DOMAIN)


def _plain(text: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", text.lower().replace("'s", "s")).strip()


def list_names(hass: HomeAssistant) -> dict[str, list[str]]:
    """{to-do list: every name it goes by}: its name, its aliases in Home Assistant (the
    names for voice assistants), and the other names given in the settings."""
    from homeassistant.helpers import entity_registry as er
    settings = _settings(hass)
    allowed = [e for e in settings.get("lists") or [] if isinstance(e, str)]
    registry = er.async_get(hass)
    found: dict[str, list[str]] = {}
    for entity_id in allowed or hass.states.async_entity_ids("todo"):
        state = hass.states.get(entity_id)
        if state is None:
            continue
        entry = registry.async_get(entity_id)
        names = [state.name or entity_id, *[a for a in (entry.aliases if entry else ()) if isinstance(a, str)]]
        found[entity_id] = names
    # "Shopping list: boodschappen, groceries", one list per line.
    for line in str(settings.get("other_names") or "").splitlines():
        head, _, rest = line.partition(":")
        target = next((e for e, names in found.items()
                       if _plain(head) in (_plain(n) for n in names) or _plain(head) == e.split(".", 1)[-1]), None)
        if target and rest.strip():
            found[target] += [n.strip() for n in re.split(r"[,;]", rest) if n.strip()]
    return found


def _find_list(hass: HomeAssistant, name: str, person: Any) -> str | None:
    lists = list_names(hass)
    if name:
        wanted = _plain(name).removesuffix(" list").strip()
        exact = [e for e, names in lists.items() if wanted in (_plain(n) for n in names)]
        part = [e for e, names in lists.items() if any(wanted and wanted in _plain(n) for n in names)]
        return (exact or part or [None])[0]
    if person is not None:
        from custom_components.glados.people import own_list
        if (own := own_list(hass, person)) in lists:
            return own
    usual = str(_settings(hass).get("list") or "")
    if usual in lists:
        return usual
    shopping = [e for e, names in lists.items() if any(re.search(r"shopping|boodschap|einkauf|course", n, re.I)
                                                      for n in names)]
    return (shopping or list(lists) or [None])[0]


class PrintReceipt(GladosTool):
    name = "print_receipt"
    description = ("Print on the receipt printer, only when asked: what 'day' (today's plan), 'list' (a to-do "
                   "or shopping list: list_name as said, empty for their own or the shopping list; store when "
                   "they name a shop) or 'text' (the words in text). When the list isn't found, the reply "
                   "lists the ones there are: ask which.")
    parameters = p.Schema({p.Required("what"): p.In(["day", "list", "text"]),
                           p.Optional("text", default=""): str, p.Optional("list_name", default=""): str,
                           p.Optional("store", default=""): str})

    async def run(self, hass: HomeAssistant, args: dict, llm_context: llm.LLMContext) -> llm.ToolResult:
        from custom_components.glados.llm_api import _here
        entry = _pick(hass, _here(hass, llm_context) if llm_context else None)
        if entry is None:
            return llm.ToolResult(data={"printed": False, "why": "no receipt printer is on"})
        title = ""
        if args["what"] == "day":
            from custom_components.glados.briefing import async_facts
            data = glados_data(hass)
            facts = await async_facts(hass, dict(data.options) if data else {}, morning=True)
            title, lines = dt_util.now().strftime("%A %d %B"), [l.strip() for l in facts.split("\n") if l.strip()]
        elif args["what"] == "list":
            store = str(args.get("store") or "").strip()
            if store and not args["list_name"] and hass.services.has_service("household_shopping", "request"):
                # Household Shopping keeps the list per store: a trip prints that store's receipt.
                await hass.services.async_call("household_shopping", "request",
                                               {"operation": "start", "store": store}, blocking=True)
                return llm.ToolResult(data={"printed": True, "trip": store})
            person = who_is_asking(hass, llm_context) if llm_context else None
            todo = _find_list(hass, args["list_name"], person)
            if todo is None:
                return llm.ToolResult(data={"printed": False, "why": "no list by that name",
                                            "lists": [names[0] for names in list_names(hass).values()]})
            if hass.services.has_service(PRINTER_DOMAIN, "print_shopping_list"):
                data = {"config_entry_id": entry.entry_id, "entity_id": todo}
                if store:
                    data["store"] = store
                await hass.services.async_call(PRINTER_DOMAIN, "print_shopping_list", data, blocking=True)
                return llm.ToolResult(data={"printed": True, "list": hass.states.get(todo).name, "on": entry.title})
            title = hass.states.get(todo).name or "List"
            lines = [f"[ ] {item}" for item in await _list_items(hass, todo)] or ["(nothing on it)"]
        else:
            if not args["text"].strip():
                return llm.ToolResult(data={"printed": False, "why": "nothing to print"})
            lines = [args["text"].strip()]
        text = "\n".join(([title.upper(), ""] if title else []) + lines)
        await hass.services.async_call(PRINTER_DOMAIN, "print_text",
                                       {"config_entry_id": entry.entry_id, "text": text}, blocking=True)
        return llm.ToolResult(data={"printed": True, "lines": len(lines), "on": entry.title})


def available(hass: HomeAssistant) -> bool:
    return bool(printers(hass))


def addon(hass: HomeAssistant) -> Addon:
    def prompt(hass: HomeAssistant) -> str:
        names = ", ".join(n for names in list_names(hass).values() for n in names[:3])
        return f"To print the day, a list or a note on paper, use print_receipt. Lists: {names}."

    return Addon(domain=DOMAIN, name="Receipt printer", tools=lambda data: [PrintReceipt(data)], prompt=prompt)
