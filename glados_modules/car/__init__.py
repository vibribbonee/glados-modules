"""Car: charged, locked, where.

"Is the car charged?", "did I lock the car?", "where's the car?". She finds cars by
their integration (Tesla, Volvo, BMW, Renault, Kia, Hyundai, Škoda, Volkswagen,
Polestar, Mercedes, Toyota, Nissan, …) and reads what is on the same device: battery,
range, charging, locks, location. Several cars are fine.

At bedtime, a car below the charge level in this module's settings and not charging is
mentioned in the briefing. She never unlocks or locks a car: that stays with its app.
"""

from __future__ import annotations

from typing import Any

import probatio as p

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er, llm

from custom_components.glados.addon import Addon, GladosTool, module_settings

DOMAIN = "car"
PLATFORMS = {"tesla_fleet", "teslemetry", "tessie", "tesla_custom", "volvo", "volvooncall", "bmw_connected_drive",
             "renault", "kia_uvo", "hyundai_kia_connect", "myskoda", "skodaconnect", "volkswagencarnet",
             "volkswagen_we_connect_id", "polestar_api", "mbapi2020", "mercedes_me", "toyota", "nissan_leaf",
             "smartcar", "audiconnect", "porscheconnect", "ford_fordpass", "fordpass", "peugeot", "stellantis",
             "psa_car_controller", "mg_saic", "byd", "lynkco", "jlrincontrol", "subaru", "mazda", "leaf2mqtt"}


def cars(hass: HomeAssistant) -> list[dict[str, Any]]:
    registry = er.async_get(hass)
    devices = dr.async_get(hass)
    by_device: dict[str, list[er.RegistryEntry]] = {}
    from custom_components.glados.addon import module_settings
    wanted = set(module_settings(hass, "car").get("cars") or [])
    for entry in registry.entities.values():
        if entry.device_id and (entry.device_id in wanted if wanted else entry.platform in PLATFORMS):
            by_device.setdefault(entry.device_id, []).append(entry)
    found = []
    for device_id, entries in by_device.items():
        device = devices.async_get(device_id)
        car: dict[str, Any] = {"car": (device.name_by_user or device.name) if device else "The car"}
        for entry in entries:
            state = hass.states.get(entry.entity_id)
            if state is None or state.state in ("unknown", "unavailable"):
                continue
            cls = state.attributes.get("device_class") or entry.original_device_class
            key = entry.entity_id.lower()
            unit = state.attributes.get("unit_of_measurement") or ""
            if entry.domain == "sensor" and cls == "battery" and "battery" not in car:
                car["battery"] = f"{state.state}{unit}"
                try:
                    car["_level"] = float(state.state)
                except ValueError:
                    pass
            elif entry.domain == "sensor" and ("range" in key or "distance_to_empty" in key) and "range" not in car:
                car["range"] = f"{state.state} {unit}".strip()
            elif entry.domain == "binary_sensor" and (cls in ("battery_charging", "plug") or "charging" in key):
                car["charging" if cls != "plug" else "plugged_in"] = state.state == "on"
            elif entry.domain == "sensor" and "charging" in key and "state" in key:
                car["charging"] = state.state.lower() in ("charging", "on", "true")
            elif entry.domain == "lock":
                car.setdefault("locks", {})[state.name] = state.state
            elif entry.domain == "device_tracker":
                car["where"] = state.state
        if len(car) > 1:
            found.append(car)
    return found


class Car(GladosTool):
    name = "car"
    description = "The car: battery, range, charging, locked, where: 'is the car charged?', 'did I lock the car?'."
    parameters = p.Schema({})

    async def run(self, hass: HomeAssistant, args: dict, llm_context: llm.LLMContext) -> llm.ToolResult:
        return llm.ToolResult(data={"cars": [{k: v for k, v in c.items() if not k.startswith("_")}
                                             for c in cars(hass)]})


def briefing(hass: HomeAssistant, morning: bool) -> list[str]:
    if morning:
        return []
    least = float(module_settings(hass, DOMAIN).get("charge_below") or 40)
    return [f"{c['car']} is at {c['battery']} and not charging." for c in cars(hass)
            if c.get("_level") is not None and c["_level"] < least and not c.get("charging")]


def available(hass: HomeAssistant) -> bool:
    return bool(cars(hass))


def addon(hass: HomeAssistant) -> Addon:
    return Addon(domain=DOMAIN, name="Car", tools=lambda data: [Car(data)],
                 prompt=lambda hass: "For the car (battery, range, charging, locks, location), use car.",
                 briefing=briefing)
