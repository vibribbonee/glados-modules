"""Label printing by voice, through the Brother label printer integration.

"Print a label that says Spices", "print today's date", "print today's date and
Soup": the date on the first line and the text under it. Offered only when a
Brother label printer is set up. With more than one, the printer in the room the
request came from, or she asks which (a name works: "on the tape printer", "the
QL").
"""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.util import dt as dt_util

PRINTER_DOMAIN = "brother_label_printer"
DATE_FORMAT = "%d-%m-%Y"


def printers(hass: HomeAssistant) -> list[tuple[str, str, str | None]]:
    """(config entry id, title, area) of each label printer that is up."""
    found = []
    reg = dr.async_get(hass)
    for entry in hass.config_entries.async_entries(PRINTER_DOMAIN):
        if entry.state is not ConfigEntryState.LOADED:
            continue
        area = next((d.area_id for d in dr.async_entries_for_config_entry(reg, entry.entry_id)
                     if d.area_id), None)
        found.append((entry.entry_id, entry.title, area))
    return found


def label_text(text: str = "", date: bool = False, today=None, date_format: str = "") -> str:
    """The date on its own line first, then the text."""
    lines = []
    if date:
        lines.append((today or dt_util.now().date()).strftime(date_format or DATE_FORMAT))
    if text.strip():
        lines.append(text.strip())
    return "\n".join(lines)


def pick_printer(hass: HomeAssistant, area: str | None, wanted: str = "") -> tuple[str | None, list[str]]:
    """(entry id, or None with the names to ask between)."""
    found = printers(hass)
    if wanted:
        w = wanted.lower()
        named = [p for p in found if w in p[1].lower()
                 or any(word in p[1].lower() for word in w.replace("printer", "").split())]
        if len(named) == 1:
            return named[0][0], []
    if len(found) == 1:
        return found[0][0], []
    here = [p for p in found if area and p[2] == area]
    if len(here) == 1:
        return here[0][0], []
    return None, [p[1] for p in found]


def _tool():
    import probatio as p

    from homeassistant.helpers import llm

    from custom_components.glados.llm_api import GladosTool, _error, _here, _who
    from custom_components.glados.people import person_area

    class PrintLabel(GladosTool):
        name = "print_label"
        title = "Print a label"
        description = (
            "Print a label: 'print a label that says Spices' (text), 'print today's date' "
            "(date true, no text), 'print today's date and Soup' (date true and text: the "
            "date goes on the first line, the text under it). Text exactly as they want "
            "it on the label. printer only when they name one. When it returns which, ask "
            "which printer. Confirm in a few words."
        )
        parameters = p.Schema({
            p.Optional("text"): str,
            p.Optional("date", default=False): bool,
            p.Optional("printer", description="Only when they name one."): str,
            p.Optional("copies", default=1): p.All(p.Coerce(int), p.Range(min=1, max=20)),
        })

        async def run(self, hass, args, llm_context):
            from custom_components.glados.addon import module_settings
            text = label_text(str(args.get("text") or ""), args["date"],
                              date_format=str(module_settings(hass, "label_printer").get("date_format") or ""))
            if not text:
                return _error("Nothing to print: say what the label should say.")
            person = _who(hass, llm_context, "")
            area = _here(hass, llm_context) or (person_area(hass, person) if person else None)
            entry, ask = pick_printer(hass, area, str(args.get("printer") or ""))
            if entry is None:
                return llm.ToolResult(data={"which": ask})
            data: dict[str, Any] = {"config_entry_id": entry, "text": text}
            if args["copies"] > 1:
                data["copies"] = args["copies"]
            await hass.services.async_call(PRINTER_DOMAIN, "print_label", data, blocking=True,
                                           context=llm_context.context)
            title = next((t for e, t, _ in printers(hass) if e == entry), "the printer")
            return llm.ToolResult(data={"printed": text.replace("\n", " / "), "on": title})

    return PrintLabel


def available(hass: HomeAssistant) -> bool:
    return bool(printers(hass))


def addon(hass: HomeAssistant):
    from custom_components.glados.addon import Addon
    return Addon(domain="label_printer", name="Label printer", tools=lambda data: [_tool()(data)],
                 prompt=lambda hass: "To print a label, use the print_label tool.")
