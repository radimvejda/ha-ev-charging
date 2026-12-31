# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""EV Charging: cars, chargers and charging sessions built on entities of other integrations."""

from __future__ import annotations

from collections.abc import Mapping
import logging
from types import MappingProxyType
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.const import UnitOfPower
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.typing import ConfigType

from .const import (
    CONF_CURRENT_CONTROL,
    CONF_ENTITIES,
    CONF_LEGACY_ID,
    CONF_SETTINGS,
    CONF_STATES,
    DOMAIN,
    GUEST_ID,
    PLATFORMS,
    SIGNAL_UPDATE,
    SUBENTRY_CAR,
    SUBENTRY_CHARGER,
    SUBENTRY_GUEST,
    SUBENTRY_SESSIONS,
)
from .holders import SESSION_ENTITIES
from .links import Links
from .manager import ChargingManager
from .preview import async_texts
from .services import async_setup_services
from .states import CHARGING, COMPLETE, CONNECTED, DISCONNECTED, single_meanings

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type EVChargingConfigEntry = ConfigEntry[ChargingManager]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register actions."""
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: EVChargingConfigEntry) -> bool:
    """Start the manager."""
    manager = ChargingManager(hass, entry)
    await manager.async_start()
    entry.runtime_data = manager
    _remove_unused(hass, manager)
    manager.guest_subentry_id = await _async_group_guest(hass, manager)
    _place_sessions(hass, manager)
    _show_watts(hass, entry)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    links = Links(hass, manager)
    entry.async_on_unload(async_dispatcher_connect(hass, SIGNAL_UPDATE, links.update))
    links.update()
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    return True


def _show_watts(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Show power in W also at sensors registered before 0.9.0, when it was in kW.

    Home Assistant keeps the previous unit of a registered sensor as the one suggested by the integration.
    A unit chosen by the user is stored elsewhere and has priority.
    """
    entities = er.async_get(hass)
    for entity in er.async_entries_for_config_entry(entities, entry.entry_id):
        if entity.original_device_class != SensorDeviceClass.POWER:
            continue
        kept = entity.options.get("sensor.private", {}).get("suggested_unit_of_measurement")
        if UnitOfPower.KILO_WATT in (kept, entity.unit_of_measurement):
            entities.async_update_entity_options(
                entity.entity_id, "sensor.private", {"suggested_unit_of_measurement": UnitOfPower.WATT}
            )


def _remove_unused(hass: HomeAssistant, manager: ChargingManager) -> None:
    """Remove controls that are not allowed and what belongs to guests elsewhere. Totals stay stored."""
    entities = er.async_get(hass)
    for charger in manager.chargers.values():
        for allowed, platform, key in (
            (charger.controls_current, "number", "requested_current"),
            (charger.controls_phases, "select", "phases"),
        ):
            if not allowed and (
                entity_id := entities.async_get_entity_id(platform, DOMAIN, f"{charger.id}_{key}")
            ):
                entities.async_remove(entity_id)
        if not charger.guest_allowed and (
            entity_id := entities.async_get_entity_id("button", DOMAIN, f"{charger.id}_start_guest")
        ):
            entities.async_remove(entity_id)
    devices = dr.async_get(hass)
    if not manager.guests_allowed and (
        device := devices.async_get_device_by_identifier((DOMAIN, GUEST_ID), manager.entry.entry_id)
    ):
        devices.async_remove_device(device.id)


async def _async_group_guest(hass: HomeAssistant, manager: ChargingManager) -> str | None:
    """Show the guest among cars. It is not a car subentry, so it is never matched, edited or counted as one."""
    entry = manager.entry
    group = next((s for s in entry.subentries.values() if s.subentry_type == SUBENTRY_GUEST), None)
    if not manager.guests_allowed:
        if group:
            hass.config_entries.async_remove_subentry(entry, group.subentry_id)
        return None
    if group is None:
        texts = await async_texts(hass, "common")
        group = ConfigSubentry(
            data=MappingProxyType({}),
            subentry_type=SUBENTRY_GUEST,
            title=texts["guest"],
            unique_id=SUBENTRY_GUEST,
        )
        hass.config_entries.async_add_subentry(entry, group)
    # Until 0.6.0 the guest belonged to no subentry.
    guest = [
        entity.entity_id
        for entity in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
        if entity.unique_id.startswith(f"{GUEST_ID}_") and entity.config_subentry_id is None
    ]
    _move(hass, entry, group.subentry_id, GUEST_ID, guest)
    return group.subentry_id


def _move(
    hass: HomeAssistant, entry: ConfigEntry, subentry_id: str, identifier: str, entity_ids: list[str]
) -> None:
    """Move a device and its entities to a subentry. They keep their IDs, settings and history."""
    devices, entities = dr.async_get(hass), er.async_get(hass)
    moved = [
        entity_id
        for entity_id in entity_ids
        if (entity := entities.async_get(entity_id)) and entity.config_subentry_id != subentry_id
    ]
    # An entity must not be in another subentry than its device, so it is without one meanwhile.
    for entity_id in moved:
        entities.async_update_entity(entity_id, device_id=None, config_subentry_id=subentry_id)
    device = devices.async_get_device_by_identifier((DOMAIN, identifier), entry.entry_id)
    if device and device.config_subentry_id != subentry_id:
        devices.async_update_device(device.id, new_config_subentry_id=subentry_id)
    if device:
        for entity_id in moved:
            entities.async_update_entity(entity_id, device_id=device.id)


def _place_sessions(hass: HomeAssistant, manager: ChargingManager) -> None:
    """Keep only sessions chosen in the main settings, each next to its car, charger or the guest.

    Entities that have nothing to show, for example after a counter was unset, are removed too.

    Home Assistant remembers removed entities, so they get the same IDs when the choice returns.
    """
    entry, entities, devices = manager.entry, er.async_get(hass), dr.async_get(hass)
    for car_id in manager.cars:
        # Numbers of the charger shown at the car in 0.6.1
        for old, new in (("car_power", "session_power_provided"), ("car_energy", "energy_provided")):
            if entity_id := entities.async_get_entity_id("sensor", DOMAIN, f"{car_id}_{old}"):
                if entities.async_get_entity_id("sensor", DOMAIN, f"{car_id}_{new}"):
                    entities.async_remove(entity_id)
                else:
                    entities.async_update_entity(entity_id, new_unique_id=f"{car_id}_{new}")
    for device in (*manager.cars.values(), *manager.chargers.values()):
        entity_id = entities.async_get_entity_id("button", DOMAIN, f"{device.id}_clear_fault")
        if entity_id and not device.retains_faults:
            entities.async_remove(entity_id)
    for owner_id in (*manager.cars, *manager.chargers, GUEST_ID):
        # Until 0.6.0 the target could not be changed; now it is a number.
        if entity_id := entities.async_get_entity_id("sensor", DOMAIN, f"{owner_id}_session_target_soc"):
            entities.async_remove(entity_id)
        holder = manager.holders.get(owner_id)
        kept: list[str] = []
        for platform, keys in SESSION_ENTITIES.items():
            for key in keys:
                if entity_id := entities.async_get_entity_id(platform, DOMAIN, f"{owner_id}_{key}"):
                    if holder and holder.shows(platform, key):
                        kept.append(entity_id)
                    else:
                        entities.async_remove(entity_id)
        if holder:
            _move(hass, entry, manager.holder_subentry(holder), holder.identifier[1], kept)
        elif device := devices.async_get_device_by_identifier(
            (DOMAIN, f"{owner_id}_session"), entry.entry_id
        ):
            devices.async_remove_device(device.id)
    # The common group of 0.6.1
    for subentry in list(entry.subentries.values()):
        if subentry.subentry_type == SUBENTRY_SESSIONS:
            hass.config_entries.async_remove_subentry(entry, subentry.subentry_id)


async def _async_reload(hass: HomeAssistant, entry: EVChargingConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: EVChargingConfigEntry) -> bool:
    """Stop the manager; running sessions stay stored and continue after a reload."""
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    await entry.runtime_data.async_stop()
    return True


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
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
