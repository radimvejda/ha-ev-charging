# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Choice of the car connected to a charger."""

from __future__ import annotations

from collections import Counter

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import EVChargingConfigEntry
from .const import AssignMode
from .entity import EVEntity
from .manager import ChargingManager
from .models import Charger


async def async_setup_entry(
    hass: HomeAssistant, entry: EVChargingConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Add a selector to every charger."""
    manager = entry.runtime_data
    for charger in manager.chargers.values():
        async_add_entities([CarSelect(manager, charger)], config_subentry_id=charger.id)


class CarSelect(EVEntity, SelectEntity):
    """Automatic matching, a particular car, or a guest."""

    def __init__(self, manager: ChargingManager, charger: Charger) -> None:
        """Prepare options."""
        super().__init__(manager, charger, "car_selection")
        names = Counter(car.name for car in manager.cars.values())
        self._cars = {
            car.name if names[car.name] == 1 else f"{car.name} ({car.id[-4:]})": car.id
            for car in manager.cars.values()
        }
        self._attr_options = [AssignMode.AUTO.value, *self._cars]
        if charger.guest_allowed:
            self._attr_options.append(AssignMode.GUEST.value)

    @property
    def current_option(self) -> str:
        """Return the user's choice."""
        mode = self.manager.assign_mode(self.device_id_key)
        if mode == AssignMode.MANUAL:
            car_id = self.manager.assigned_car(self.device_id_key)
            for name, option_id in self._cars.items():
                if option_id == car_id:
                    return name
        return AssignMode.GUEST.value if mode == AssignMode.GUEST else AssignMode.AUTO.value

    async def async_select_option(self, option: str) -> None:
        """Assign the car."""
        if car_id := self._cars.get(option):
            self.manager.async_assign(self.device_id_key, AssignMode.MANUAL, car_id)
        else:
            self.manager.async_assign(self.device_id_key, AssignMode(option))
