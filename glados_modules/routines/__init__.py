"""Routines: run a script, scene or automation by saying its name.

"Movie time", "we're leaving", "good night": she runs the routine whose name or alias
(Home Assistant's own entity aliases) matches what was said. Which ones she may run:
the ones picked in this module's settings, else every script and scene labelled
"routine". Nothing else, so a misheard sentence can't start something unexpected.
She lists them when asked "what routines are there?".
"""

from __future__ import annotations

import re

import probatio as p

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er, label_registry as lr, llm

from custom_components.glados.addon import Addon, GladosTool, module_settings

DOMAIN = "routines"
LABEL = "routine"
KINDS = ("script", "scene", "automation")


def routines(hass: HomeAssistant) -> dict[str, list[str]]:
    """{entity id: [its name and aliases, lowercased]} of the routines she may run."""
    picked = [e for e in module_settings(hass, DOMAIN).get("routines") or [] if isinstance(e, str)]
    registry = er.async_get(hass)
    if not picked:
        labels = {l.label_id for l in lr.async_get(hass).async_list_labels() if l.name.lower() == LABEL}
        picked = [e.entity_id for e in registry.entities.values()
                  if e.domain in KINDS and labels & set(e.labels)]
    found = {}
    for entity_id in picked:
        state = hass.states.get(entity_id)
        if state is None or entity_id.split(".")[0] not in KINDS:
            continue
        entry = registry.async_get(entity_id)
        names = {state.name or entity_id} | set(entry.aliases if entry else ())
        found[entity_id] = sorted({_plain(n) for n in names if isinstance(n, str) and n})
    return found


def _plain(text: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", text.lower().replace("'", "")).strip()


def match(hass: HomeAssistant, said: str) -> list[str]:
    """The routines whose name or alias is in what was said, best first."""
    said = _plain(said)
    scored = []
    for entity_id, names in routines(hass).items():
        best = max((len(n) for n in names if n and (n in said or said in n)), default=0)
        if best:
            scored.append((best, entity_id))
    return [e for _, e in sorted(scored, reverse=True)]


class RunRoutine(GladosTool):
    name = "run_routine"
    description = (
        "Run one of the household's routines (a script, scene or automation) by its name, "
        "only when someone clearly asks for it: 'movie time', 'run good night'. Leave "
        "name empty to list the routines."
    )
    parameters = p.Schema({p.Optional("name", default=""): str})

    async def run(self, hass: HomeAssistant, args: dict, llm_context: llm.LLMContext) -> llm.ToolResult:
        known = routines(hass)
        names = {e: (hass.states.get(e).name if hass.states.get(e) else e) for e in known}
        if not args["name"]:
            return llm.ToolResult(data={"routines": sorted(names.values())})
        found = match(hass, args["name"])
        if not found:
            return llm.ToolResult(data={"ran": None, "routines": sorted(names.values())})
        entity_id = found[0]
        kind = entity_id.split(".")[0]
        service = {"script": "turn_on", "scene": "turn_on", "automation": "trigger"}[kind]
        await hass.services.async_call(kind, service, {"entity_id": entity_id}, blocking=False,
                                       context=llm_context.context if llm_context else None)
        return llm.ToolResult(data={"ran": names[entity_id]})


def available(hass: HomeAssistant) -> bool:
    return any(hass.states.async_entity_ids(kind) for kind in KINDS)


def addon(hass: HomeAssistant) -> Addon:
    return Addon(domain=DOMAIN, name="Routines", tools=lambda data: [RunRoutine(data)],
                 prompt=lambda hass: "To run a routine (a script, scene or automation) by name, "
                                     "use run_routine; empty name lists them.")
