# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Registered entities and devices kept in line with the settings.

Home Assistant keeps them permanently, so what no longer applies has to be removed or moved. This also
converts entities registered by older versions, always with their IDs and history.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.const import UnitOfPower
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from .const import DOMAIN, GUEST_ID, SUBENTRY_GUEST, SUBENTRY_SESSIONS
from .holders import SESSION_ENTITIES
from .manager import ChargingManager
from .preview import async_texts


async def async_prepare(hass: HomeAssistant, manager: ChargingManager) -> None:
    """Bring registered entities and devices in line with the settings, before the platforms are loaded."""
    _remove_unused(hass, manager)
    manager.guest_subentry_id = await _async_group_guest(hass, manager)
    _place_sessions(hass, manager)
    _show_watts(hass, manager.entry)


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
    for car in manager.cars.values():
        for platform, key in (("switch", "automatic_charging"), ("sensor", "automatic_status")):
            entity_id = entities.async_get_entity_id(platform, DOMAIN, f"{car.id}_{key}")
            if entity_id and not car.modes:
                entities.async_remove(entity_id)
    devices = dr.async_get(hass)
    for goal in er.async_entries_for_config_entry(entities, manager.entry.entry_id):
        if goal.unique_id.endswith("_goal") and goal.unique_id[:-5] not in manager.goals_config:
            entities.async_remove(goal.entity_id)
            if goal.device_id:
                devices.async_remove_device(goal.device_id)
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
        elif unused := devices.async_get_device_by_identifier(
            (DOMAIN, f"{owner_id}_session"), entry.entry_id
        ):
            devices.async_remove_device(unused.id)
    # The common group of 0.6.1
    for subentry in list(entry.subentries.values()):
        if subentry.subentry_type == SUBENTRY_SESSIONS:
            hass.config_entries.async_remove_subentry(entry, subentry.subentry_id)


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


def _show_watts(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Show power in W also at sensors registered before 0.9.0, when it was in kW.

    Home Assistant keeps the previous unit of a registered sensor as the one suggested by the integration.
    A unit chosen by the user is stored elsewhere and has priority.
    """
    entities = er.async_get(hass)
    for entity in er.async_entries_for_config_entry(entities, entry.entry_id):
        if entity.original_device_class != SensorDeviceClass.POWER:
            continue
        private: Mapping[str, Any] = entity.options.get("sensor.private", {})
        kept = private.get("suggested_unit_of_measurement")
        if UnitOfPower.KILO_WATT in (kept, entity.unit_of_measurement):
            entities.async_update_entity_options(
                entity.entity_id, "sensor.private", {"suggested_unit_of_measurement": UnitOfPower.WATT}
            )
