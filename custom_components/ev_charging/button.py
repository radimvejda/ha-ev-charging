# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Start and stop buttons."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import EVChargingConfigEntry
from .entity import EVEntity, SessionEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: EVChargingConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Add buttons the devices can support."""
    manager = entry.runtime_data
    chargers = manager.chargers.values()
    for car in manager.cars.values():
        buttons: list[EVEntity] = []
        if any(charger.can_start or car.has("start_button") for charger in chargers):
            buttons.append(StartCarButton(manager, car, "start"))
        if any(charger.can_stop or car.has("stop_button") for charger in chargers):
            buttons.append(StopCarButton(manager, car, "stop"))
        if car.retains_faults:
            buttons.append(ClearFaultButton(manager, car, "clear_fault"))
        async_add_entities(buttons, config_subentry_id=car.id)
    for charger in chargers:
        entities: list[EVEntity] = []
        if charger.can_start:
            entities.append(StartButton(manager, charger, "start"))
            if charger.guest_allowed:
                entities.append(StartGuestButton(manager, charger, "start_guest"))
        if charger.can_stop:
            entities.append(StopButton(manager, charger, "stop"))
        if charger.retains_faults:
            entities.append(ClearFaultButton(manager, charger, "clear_fault"))
        async_add_entities(entities, config_subentry_id=charger.id)
    for holder in manager.holders.values():
        async_add_entities(
            [EndSessionButton(manager, holder, "end_session")],
            config_subentry_id=manager.holder_subentry(holder),
        )


class StartButton(EVEntity, ButtonEntity):
    """Start charging."""

    @property
    def available(self) -> bool:
        """Return whether there is something to charge; without a known car it cannot be told."""
        car_id = self.manager.assigned_car(self.device_id_key)
        return super().available and self.manager.targets.met(car_id) is None

    async def async_press(self) -> None:
        """Start a session."""
        await self.manager.actions.async_start(self.device_id_key)


class StartGuestButton(EVEntity, ButtonEntity):
    """Start charging of a car that is not configured."""

    async def async_press(self) -> None:
        """Start a session of a guest."""
        await self.manager.actions.async_start(self.device_id_key, guest=True)


class ClearFaultButton(EVEntity, ButtonEntity):
    """Clear a fault that is retained."""

    @property
    def available(self) -> bool:
        """Return whether there is a fault to clear."""
        return super().available and self.device_id_key in self.manager.store.held_faults

    async def async_press(self) -> None:
        """Clear the fault."""
        self.manager.faults.async_clear(self.device_id_key)


class StopButton(EVEntity, ButtonEntity):
    """Stop charging."""

    async def async_press(self) -> None:
        """Stop the session."""
        self.manager.actions.async_stop(self.device_id_key)


class EndSessionButton(SessionEntity, ButtonEntity):
    """End the running session: stop charging and write it to the history."""

    @property
    def available(self) -> bool:
        """Return whether a session is running."""
        return self.session is not None

    async def async_press(self) -> None:
        """Stop the session that is shown."""
        if session := self.session:
            self.manager.actions.async_stop(session.charger_id)


class StartCarButton(EVEntity, ButtonEntity):
    """Start charging of a car."""

    @property
    def available(self) -> bool:
        """Return whether the car is below its target."""
        return super().available and self.manager.targets.met(self.device_id_key) is None

    async def async_press(self) -> None:
        """Start a session on the charger of the car."""
        await self.manager.actions.async_start_by_car(self.device_id_key)


class StopCarButton(EVEntity, ButtonEntity):
    """Stop charging of a car."""

    async def async_press(self) -> None:
        """Stop the session of the car."""
        self.manager.actions.async_stop_by_car(self.device_id_key)
