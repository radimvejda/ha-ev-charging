# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Permission to charge and automatic charging."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import EVChargingConfigEntry
from .entity import EVEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: EVChargingConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Add a switch to chargers that can be both started and stopped, and to cars with modes."""
    manager = entry.runtime_data
    for car in manager.cars.values():
        if car.modes:
            async_add_entities(
                [AutomaticCharging(manager, car, "automatic_charging")], config_subentry_id=car.id
            )
    for charger in manager.chargers.values():
        if charger.can_start and charger.can_stop:
            async_add_entities(
                [ChargingAllowed(manager, charger, "charging_allowed")], config_subentry_id=charger.id
            )


class ChargingAllowed(EVEntity, SwitchEntity):
    """Off pauses charging but keeps the session; meant for external control."""

    @property
    def is_on(self) -> bool:
        """Return whether charging is allowed."""
        return self.device_id_key not in self.manager.store.paused

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Allow charging."""
        self.manager.actions.async_set_allowed(self.device_id_key, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Pause charging."""
        self.manager.actions.async_set_allowed(self.device_id_key, False)


class AutomaticCharging(EVEntity, SwitchEntity):
    """Off stops starting sessions by modes of the car; a running one goes on to its target."""

    @property
    def is_on(self) -> bool:
        """Return whether the modes are used."""
        return self.manager.automatic.enabled(self.device_id_key)

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Use the modes."""
        self.manager.automatic.async_enable(self.device_id_key, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Do not use the modes."""
        self.manager.automatic.async_enable(self.device_id_key, False)
