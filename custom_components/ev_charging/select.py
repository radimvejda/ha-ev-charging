# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Choice of the car connected to a charger, from either side."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import EVChargingConfigEntry
from .const import AssignMode
from .entity import EVEntity, SessionEntity
from .manager import ChargingManager
from .models import Car, Charger, Device


async def async_setup_entry(
    hass: HomeAssistant, entry: EVChargingConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Add a selector to every charger and car."""
    manager = entry.runtime_data
    for charger in manager.chargers.values():
        async_add_entities([CarSelect(manager, charger)], config_subentry_id=charger.id)
        if charger.controls_phases:
            async_add_entities([PhaseSelect(manager, charger, "phases")], config_subentry_id=charger.id)
    for holder in manager.holders.values():
        if holder.shows("select", "session_phases"):
            async_add_entities(
                [SessionPhases(manager, holder, "session_phases")],
                config_subentry_id=manager.holder_subentry(holder),
            )
    if manager.chargers:
        for car in manager.cars.values():
            async_add_entities([ChargerSelect(manager, car)], config_subentry_id=car.id)


def _by_name(devices: Mapping[str, Device]) -> dict[str, str]:
    """Return IDs by names that are unique."""
    names = Counter(device.name for device in devices.values())
    return {
        device.name if names[device.name] == 1 else f"{device.name} ({device.id[-4:]})": device.id
        for device in devices.values()
    }


class CarSelect(EVEntity, SelectEntity):
    """Automatic matching, a particular car, or a guest."""

    def __init__(self, manager: ChargingManager, charger: Charger) -> None:
        """Prepare options."""
        super().__init__(manager, charger, "car_selection")
        self._cars = _by_name(manager.cars)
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
            self.manager.matcher.async_assign(self.device_id_key, AssignMode.MANUAL, car_id)
        else:
            self.manager.matcher.async_assign(self.device_id_key, AssignMode(option))


class ChargerSelect(EVEntity, SelectEntity):
    """Automatic matching or a particular charger; the present one is in a sensor."""

    def __init__(self, manager: ChargingManager, car: Car) -> None:
        """Prepare options."""
        super().__init__(manager, car, "charger_selection")
        self._chargers = _by_name(manager.chargers)
        self._attr_options = [AssignMode.AUTO.value, *self._chargers]

    @property
    def current_option(self) -> str:
        """Return the user's choice, made at the car or at the charger."""
        charger_id = self.manager.car_charger(self.device_id_key)
        if charger_id is None or self.manager.assign_mode(charger_id) != AssignMode.MANUAL:
            return AssignMode.AUTO.value
        for name, option_id in self._chargers.items():
            if option_id == charger_id:
                return name
        return AssignMode.AUTO.value

    async def async_select_option(self, option: str) -> None:
        """Assign the charger."""
        self.manager.matcher.async_assign_charger(self.device_id_key, self._chargers.get(option))


def _phase_options(manager: ChargingManager, chargers: Iterable[str]) -> list[str]:
    """Return phases that suit the car in the session, and those that are set now."""
    options: set[int] = set()
    for charger_id in chargers:
        if choices := manager.phases.choices(charger_id):
            options.update(manager.phases.allowed(charger_id))
            if (present := manager.phases.chosen(charger_id)) in choices:
                options.add(present)
    return [str(count) for count in sorted(options)]


class PhaseSelect(EVEntity, SelectEntity):
    """Number of phases the charger uses."""

    @property
    def options(self) -> list[str]:
        """Return numbers of phases that can be set."""
        return _phase_options(self.manager, [self.device_id_key])

    @property
    def current_option(self) -> str | None:
        """Return the number of phases."""
        chosen = str(self.manager.phases.chosen(self.device_id_key))
        return chosen if chosen in self.options else None

    async def async_select_option(self, option: str) -> None:
        """Change the number of phases."""
        self.manager.phases.async_set(self.device_id_key, int(option))


class SessionPhases(SessionEntity, SelectEntity):
    """Phases of the charger with the running session; the same value as at the charger."""

    @property
    def _charger_id(self) -> str | None:
        """Return the charger with the session when its phases can be changed."""
        session = self.session
        if session is None or not self.manager.chargers[session.charger_id].controls_phases:
            return None
        return session.charger_id

    @property
    def available(self) -> bool:
        """Return whether a session is running at a charger whose phases can be changed."""
        return self._charger_id is not None

    @property
    def options(self) -> list[str]:
        """Return numbers of phases that can be set."""
        charger_id = self._charger_id
        chargers = [charger_id] if charger_id else list(self.manager.chargers)
        return _phase_options(self.manager, chargers)

    @property
    def current_option(self) -> str | None:
        """Return the number of phases."""
        if (charger_id := self._charger_id) is None:
            return None
        chosen = str(self.manager.phases.chosen(charger_id))
        return chosen if chosen in self.options else None

    async def async_select_option(self, option: str) -> None:
        """Change the number of phases."""
        if charger_id := self._charger_id:
            self.manager.phases.async_set(charger_id, int(option))
