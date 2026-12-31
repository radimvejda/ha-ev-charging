# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Indicator of a running session."""

from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import EVChargingConfigEntry
from .const import GUEST_ID
from .entity import EVEntity
from .holders import guest_chargers, shown_session_of
from .models import Car, Charger


async def async_setup_entry(
    hass: HomeAssistant, entry: EVChargingConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Add an indicator to every car, charger and the guest."""
    manager = entry.runtime_data
    devices: list[Car | Charger] = [*manager.cars.values(), *manager.chargers.values()]
    for device in devices:
        async_add_entities([ActiveSession(manager, device, "active_session")], config_subentry_id=device.id)
    if manager.guests_allowed:
        async_add_entities(
            [ActiveSession(manager, None, "active_session", guest=True)],
            config_subentry_id=manager.guest_subentry_id,
        )


class ActiveSession(EVEntity, BinarySensorEntity):
    """On from the start of a session until the charger confirms that it is off."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def is_on(self) -> bool:
        """Return whether a session is running or being stopped."""
        manager = self.manager
        if self.device_id_key == GUEST_ID:
            chargers = guest_chargers(manager)
        elif self.device_id_key in manager.chargers:
            chargers = [self.device_id_key]
        else:
            session = shown_session_of(manager, self.device_id_key)
            charger_id = session.charger_id if session else manager.car_charger(self.device_id_key)
            chargers = [charger_id] if charger_id else []
        return any(manager.closing.active(key) or key in manager.store.stopping for key in chargers)
