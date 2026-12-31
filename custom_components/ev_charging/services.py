# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Actions of the integration."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.util import dt as dt_util
import voluptuous as vol

from .const import DOMAIN, AssignMode
from .display import shown
from .engine.results import efficiency
from .manager import ChargingManager

PERCENT = vol.All(vol.Coerce(float), vol.Range(min=1, max=100))
ENERGY = vol.All(vol.Coerce(float), vol.Range(min=0, max=300))


def _error(key: str, **placeholders: str) -> ServiceValidationError:
    return ServiceValidationError(
        translation_domain=DOMAIN, translation_key=key, translation_placeholders=placeholders or None
    )


def _manager(hass: HomeAssistant) -> ChargingManager:
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.state is ConfigEntryState.LOADED:
            return entry.runtime_data
    raise _error("not_loaded")


def _find(hass: HomeAssistant, devices: dict[str, Any], value: str) -> str:
    """Resolve a device ID or a name given in YAML."""
    if device := dr.async_get(hass).async_get(value):
        # Identifiers shared with another integration may have more parts.
        for domain, identifier, *_ in device.identifiers:
            if domain == DOMAIN and (key := identifier.removesuffix("_session")) in devices:
                return key
    matches = [key for key, item in devices.items() if item.name.casefold() == value.strip().casefold()]
    if len(matches) == 1:
        return matches[0]
    raise _error("unknown_device", device=value)


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register all actions."""

    async def start(call: ServiceCall) -> None:
        manager = _manager(hass)
        car = call.data.get("car")
        if car and call.data["guest"]:
            raise _error("car_or_guest")
        if (charger := call.data.get("charger")) is None:
            if not car:
                raise _error("charger_or_car")
            await manager.actions.async_start_at_charger_of(
                _find(hass, manager.cars, car), call.data.get("target_soc"), call.data.get("target_energy")
            )
            return
        await manager.actions.async_start(
            _find(hass, manager.chargers, charger),
            _find(hass, manager.cars, car) if car else None,
            call.data.get("target_soc"),
            call.data.get("target_energy"),
            call.data["guest"],
        )

    async def stop(call: ServiceCall) -> None:
        manager = _manager(hass)
        manager.actions.async_stop(_find(hass, manager.chargers, call.data["charger"]))

    async def set_target(call: ServiceCall) -> None:
        manager = _manager(hass)
        manager.targets.async_set(
            _find(hass, manager.chargers, call.data["charger"]),
            call.data.get("target_soc"),
            call.data.get("target_energy"),
        )

    async def assign(call: ServiceCall) -> None:
        manager = _manager(hass)
        charger_id = _find(hass, manager.chargers, call.data["charger"])
        mode = AssignMode(call.data["mode"])
        car_id = None
        if mode is AssignMode.MANUAL:
            if not call.data.get("car"):
                raise _error("car_required")
            car_id = _find(hass, manager.cars, call.data["car"])
        manager.matcher.async_assign(charger_id, mode, car_id)

    async def history(call: ServiceCall) -> ServiceResponse:
        manager = _manager(hass)
        car, charger = call.data.get("car"), call.data.get("charger")
        start_at, end_at = call.data.get("start"), call.data.get("end")
        records = manager.store.query(
            _find(hass, manager.cars, car) if car else None,
            _find(hass, manager.chargers, charger) if charger else None,
            dt_util.as_utc(start_at) if start_at else None,
            dt_util.as_utc(end_at) if end_at else None,
        )
        return {
            "summary": _summary(records),
            "by_car": _grouped(records, "car"),
            "by_charger": _grouped(records, "charger"),
            "sessions": [shown(record) for record in records[: call.data["limit"]]],
        }

    register = hass.services.async_register
    register(
        DOMAIN,
        "start_charging",
        start,
        vol.Schema(
            {
                vol.Optional("charger"): cv.string,
                vol.Optional("car"): cv.string,
                vol.Optional("guest", default=False): cv.boolean,
                vol.Optional("target_soc"): PERCENT,
                vol.Optional("target_energy"): ENERGY,
            }
        ),
    )
    register(DOMAIN, "stop_charging", stop, vol.Schema({vol.Required("charger"): cv.string}))
    register(
        DOMAIN,
        "set_target",
        set_target,
        vol.Schema(
            vol.All(
                {
                    vol.Required("charger"): cv.string,
                    vol.Optional("target_soc"): PERCENT,
                    vol.Optional("target_energy"): ENERGY,
                },
                cv.has_at_least_one_key("target_soc", "target_energy"),
            )
        ),
    )
    register(
        DOMAIN,
        "assign_car",
        assign,
        vol.Schema(
            {
                vol.Required("charger"): cv.string,
                vol.Optional("mode", default=AssignMode.MANUAL.value): vol.In([m.value for m in AssignMode]),
                vol.Optional("car"): cv.string,
            }
        ),
    )
    register(
        DOMAIN,
        "get_history",
        history,
        vol.Schema(
            {
                vol.Optional("car"): cv.string,
                vol.Optional("charger"): cv.string,
                vol.Optional("start"): cv.datetime,
                vol.Optional("end"): cv.datetime,
                vol.Optional("limit", default=50): vol.All(vol.Coerce(int), vol.Range(min=0, max=2000)),
            }
        ),
        supports_response=SupportsResponse.ONLY,
    )


def _summary(records: list[dict[str, Any]]) -> dict[str, Any]:
    def total(key: str) -> float:
        return sum(record[key] or 0 for record in records)

    # Efficiency only from sessions where both amounts are known.
    both = [r for r in records if r["energy_provided"] and r["energy_useful"] is not None]
    summary = {
        "sessions": len(records),
        "energy_provided": total("energy_provided"),
        "energy_useful": total("energy_useful"),
        "charging_hours": total("charging_minutes") / 60,
        "efficiency": efficiency(
            sum(r["energy_provided"] for r in both), sum(r["energy_useful"] for r in both)
        ),
    }
    return shown(summary)


def _grouped(records: list[dict[str, Any]], key: str) -> dict[str, Any]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for record in records:
        groups.setdefault(record[key] or "unknown", []).append(record)
    return {name: _summary(items) for name, items in groups.items()}
