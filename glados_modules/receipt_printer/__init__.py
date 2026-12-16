"""Receipt printer: the day, a list or a note on paper.

"Print my day", "print the shopping list", "print a note: back at six". Through the
Epson receipt printer integration. With several printers, the one in the room asked
from, else the first.

"Print my day" prints the briefing's facts for today (calendar, weather, leave times),
as plain lines; a list prints a to-do list's open items (your own list, or one named);
anything else prints as it was said.
"""

from __future__ import annotations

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


def _find_list(hass: HomeAssistant, name: str, person: Any) -> str | None:
    lists = hass.states.async_entity_ids("todo")
    from custom_components.glados.addon import module_settings
    usual = str(module_settings(hass, "receipt_printer").get("list") or "")
    if name:
        named = [e for e in lists if name.lower() in (hass.states.get(e).name or e).lower()]
        if named:
            return named[0]
    if person is not None:
        from custom_components.glados.people import own_list
        if own := own_list(hass, person):
            return own
    if usual in lists and not name:
        return usual
    shopping = [e for e in lists if "shopping" in e or "boodschap" in e]
    return (shopping or lists or [None])[0]


class PrintReceipt(GladosTool):
    name = "print_receipt"
    description = ("Print on the receipt printer, only when asked: what 'day' (today's plan), 'list' (a to-do "
                   "or shopping list; list_name optional) or 'text' (the words in text).")
    parameters = p.Schema({p.Required("what"): p.In(["day", "list", "text"]),
                           p.Optional("text", default=""): str, p.Optional("list_name", default=""): str})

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
            person = who_is_asking(hass, llm_context) if llm_context else None
            todo = _find_list(hass, args["list_name"], person)
            if todo is None:
                return llm.ToolResult(data={"printed": False, "why": "no to-do list found"})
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
    return Addon(domain=DOMAIN, name="Receipt printer", tools=lambda data: [PrintReceipt(data)],
                 prompt=lambda hass: "To print the day, a list or a note on paper, use print_receipt.")
