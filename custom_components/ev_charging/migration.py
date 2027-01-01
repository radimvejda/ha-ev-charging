# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Settings of older versions converted to the present shape.

A step must stay here as long as somebody may update from the version before it.
"""

from __future__ import annotations

from collections.abc import Mapping
import logging
from types import MappingProxyType
from typing import Any

from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .const import (
    CONF_CURRENT_CONTROL,
    CONF_ENTITIES,
    CONF_INTERVALS,
    CONF_LEGACY_ID,
    CONF_SETTINGS,
    CONF_STATES,
    DEFAULT_POLL_MINUTES,
    SUBENTRY_CAR,
    SUBENTRY_CHARGER,
    Situation,
)
from .models import interval
from .states import CHARGING, COMPLETE, CONNECTED, DISCONNECTED, single_meanings

_LOGGER = logging.getLogger(__name__)


async def async_migrate(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Convert devices of 0.1 and 0.2 stored in options to subentries."""
    if entry.version > 2:
        return False
    if entry.version == 1:
        for old_id, old in entry.options.get("cars", {}).items():
            hass.config_entries.async_add_subentry(entry, _legacy_car(old_id, old))
        for old_id, old in entry.options.get("chargers", {}).items():
            hass.config_entries.async_add_subentry(entry, _legacy_charger(old_id, old))
        registry = er.async_get(hass)
        for entity in er.async_entries_for_config_entry(registry, entry.entry_id):
            if entity.unique_id in ("ev_pairs", "ev_sessions", "ev_statistics"):
                registry.async_remove(entity.entity_id)
        hass.config_entries.async_update_entry(entry, options={}, version=2, minor_version=1)
        _LOGGER.info("Configuration was converted to version 2")
    if entry.minor_version < 2:
        for subentry in list(entry.subentries.values()):
            if subentry.subentry_type == SUBENTRY_CHARGER:
                hass.config_entries.async_update_subentry(
                    entry, subentry, data=_separate_cable_and_charging(subentry.data)
                )
        hass.config_entries.async_update_entry(entry, minor_version=2)
    if entry.minor_version < 3:
        # A state could have more meanings at once until 0.13.0.
        for subentry in list(entry.subentries.values()):
            if states := subentry.data.get(CONF_STATES):
                states = single_meanings(subentry.data.get(CONF_ENTITIES, {}), states)
                hass.config_entries.async_update_subentry(
                    entry, subentry, data={**subentry.data, CONF_STATES: states}
                )
        hass.config_entries.async_update_entry(entry, minor_version=3)
    if entry.minor_version < 4:
        # Until 0.13.1 a selected entity with the current was always used to control it.
        for subentry in list(entry.subentries.values()):
            if subentry.data.get(CONF_ENTITIES, {}).get("current_limit"):
                settings = {**subentry.data.get(CONF_SETTINGS, {}), CONF_CURRENT_CONTROL: True}
                hass.config_entries.async_update_subentry(
                    entry, subentry, data={**subentry.data, CONF_SETTINGS: settings}
                )
        hass.config_entries.async_update_entry(entry, minor_version=4)
    if entry.minor_version < 5:
        # Until 0.21.0 all cars were asked for data equally often, and only while charging.
        options = dict(entry.options)
        minutes = options.pop("poll_minutes", DEFAULT_POLL_MINUTES)
        for subentry in list(entry.subentries.values()):
            if subentry.subentry_type == SUBENTRY_CAR:
                settings = {
                    **subentry.data.get(CONF_SETTINGS, {}),
                    CONF_INTERVALS: [interval(Situation.CHARGING, minutes)],
                }
                hass.config_entries.async_update_subentry(
                    entry, subentry, data={**subentry.data, CONF_SETTINGS: settings}
                )
        hass.config_entries.async_update_entry(entry, options=options, minor_version=5)
    return True


def _separate_cable_and_charging(data: Mapping[str, Any]) -> dict[str, Any]:
    """Keep only cable states of the cable entity and charging states of the charging entity.

    Until 0.3.5 both entities had all four meanings. An entity that alone answered both questions is used for both.
    """
    entities, old = dict(data.get(CONF_ENTITIES, {})), data.get(CONF_STATES, {})

    def source(preferred: str, other: str, *meanings: str) -> str | None:
        for key in (preferred, other):
            if entities.get(key) and any(old.get(f"{key}_{meaning}") for meaning in meanings):
                return key
        return None

    cable = source("connection", "state", CONNECTED, DISCONNECTED)
    charging = source("state", "connection", CHARGING)
    states: dict[str, list[str]] = {}
    chosen = {}
    if cable:
        chosen["connection"] = entities[cable]
        states["connection_connected"] = [
            value for m in (CONNECTED, CHARGING, COMPLETE) for value in old.get(f"{cable}_{m}", [])
        ]
        states["connection_disconnected"] = list(old.get(f"{cable}_disconnected", []))
    if charging:
        chosen["state"] = entities[charging]
        states["state_charging"] = list(old.get(f"{charging}_charging", []))
        states["state_complete"] = list(old.get(f"{charging}_complete", []))
    return {**data, CONF_ENTITIES: {**entities, **chosen}, CONF_STATES: states}


def _legacy_car(old_id: str, old: dict) -> ConfigSubentry:
    entities, rules = old.get("entities", {}), old.get("state_rules", {})
    names = {
        "soc": "soc",
        "charging": "charging",
        "plugged_in": "plugged_in",
        "battery_power": "battery_power",
        "telemetry_last_updated": "telemetry",
        "force_poll": "force_poll",
        "start_charging": "start_button",
        "tracker": "tracker",
        "usable_energy_total": "energy_total",
    }
    plugged = rules.get("plugged_values", ["on"])
    states = {
        "charging_charging": rules.get("charging_values", ["on"]),
        "plugged_in_connected": plugged,
    }
    if entities.get("plugged_in", "").startswith("binary_sensor."):
        states["plugged_in_disconnected"] = [v for v in ("on", "off") if v not in plugged]
    return ConfigSubentry(
        subentry_type=SUBENTRY_CAR,
        title=old.get("name", old_id),
        unique_id=None,
        data=MappingProxyType(
            {
                CONF_LEGACY_ID: old_id,
                CONF_ENTITIES: {new: entities[key] for key, new in names.items() if entities.get(key)},
                CONF_STATES: states,
                CONF_SETTINGS: {"battery_capacity_kwh": old.get("battery_capacity_kwh", 0), "phases": 3},
            }
        ),
    )


def _legacy_charger(old_id: str, old: dict) -> ConfigSubentry:
    entities, rules = old.get("entities", {}), old.get("state_rules", {})
    states: dict[str, list[str]] = {}
    for key in ("state", "connection"):
        if not entities.get(key):
            continue
        charging = rules.get(f"{key}_charging_values", [])
        complete = rules.get(f"{key}_charged_values", [])
        states[f"{key}_charging"] = charging
        states[f"{key}_complete"] = [v for v in complete if v not in charging]
        states[f"{key}_connected"] = [
            v for v in rules.get(f"{key}_connected_values", []) if v not in (*charging, *complete)
        ]
        # 0.2.0 had no list of disconnected states; it has to be confirmed by the user.
        states[f"{key}_disconnected"] = []
    return ConfigSubentry(
        subentry_type=SUBENTRY_CHARGER,
        title=old.get("name", old_id),
        unique_id=None,
        data=MappingProxyType(
            {
                CONF_LEGACY_ID: old_id,
                CONF_ENTITIES: {key: value for key, value in entities.items() if value},
                CONF_STATES: states,
                CONF_SETTINGS: {
                    "phases": 3,
                    "allow_unknown": old.get("allow_unknown_car", False),
                    "max_minutes": 0,
                },
            }
        ),
    )
