# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Target state of charge and requested current."""

from __future__ import annotations

from typing import Any

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.const import PERCENTAGE, UnitOfElectricCurrent
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import EVChargingConfigEntry
from .const import DOMAIN
from .entity import EVEntity, SessionEntity
from .manager import ChargingManager


async def async_setup_entry(
    hass: HomeAssistant, entry: EVChargingConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Add a target for cars that report their state of charge."""
    manager = entry.runtime_data
    for car in manager.cars.values():
        if car.has("soc"):
            async_add_entities([TargetSoc(manager, car, "target_soc")], config_subentry_id=car.id)
    async_add_entities(
        [Goal(manager, goal_id, config) for goal_id, config in manager.goals_config.items()],
        config_subentry_id=manager.goals_subentry_id,
    )
    for charger in manager.chargers.values():
        if charger.controls_current:
            async_add_entities(
                [RequestedCurrent(manager, charger, "requested_current")], config_subentry_id=charger.id
            )
    for holder in manager.holders.values():
        if holder.shows("number", "session_target_soc"):
            async_add_entities(
                [SessionTargetSoc(manager, holder, "session_target_soc")],
                config_subentry_id=manager.holder_subentry(holder),
            )
        if holder.shows("number", "session_current"):
            async_add_entities(
                [SessionCurrent(manager, holder, "session_current")],
                config_subentry_id=manager.holder_subentry(holder),
            )


class RequestedCurrent(EVEntity, NumberEntity):
    """Current of the charger; during charging the total limit may lower it."""

    _attr_device_class = NumberDeviceClass.CURRENT
    _attr_native_unit_of_measurement = UnitOfElectricCurrent.AMPERE

    @property
    def native_min_value(self) -> float:
        """Return the minimum of the control entity."""
        return self.manager.current.allowed_range(self.device_id_key)[0]

    @property
    def native_max_value(self) -> float:
        """Return the maximum of the control entity."""
        return self.manager.current.allowed_range(self.device_id_key)[1]

    @property
    def native_step(self) -> float:
        """Return the step of the control entity."""
        return self.manager.current.allowed_range(self.device_id_key)[2]

    @property
    def native_value(self) -> float | None:
        """Return the requested current, None until the charger tells its own."""
        return self.manager.current.requested(self.device_id_key)

    @property
    def extra_state_attributes(self) -> dict[str, float | None]:
        """Return the current now set in the charger, lower when the total limit applies."""
        return {"charger_current": self.manager.current.present(self.device_id_key)}

    async def async_set_native_value(self, value: float) -> None:
        """Set the current."""
        self.manager.current.async_request(self.device_id_key, value)


class TargetSoc(EVEntity, NumberEntity):
    """State of charge at which charging stops; 100 leaves it to the car."""

    _attr_native_min_value = 5
    _attr_native_max_value = 100
    _attr_native_step = 1
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_mode = NumberMode.SLIDER

    @property
    def native_value(self) -> float:
        """Return the target that applies now: of the running session, otherwise of the car."""
        if session := self.manager.car_session(self.device_id_key):
            return self.manager.targets.of_session(session) or 100
        return self._stored

    @property
    def _stored(self) -> float:
        return self.manager.store.targets.get(self.device_id_key, 100)

    @property
    def extra_state_attributes(self) -> dict[str, float]:
        """Return the target of the car, which differs when the session has its own."""
        return {"car_target": self._stored}

    async def async_set_native_value(self, value: float) -> None:
        """Store the target."""
        self.manager.targets.async_set_for_car(self.device_id_key, value)


class Goal(EVEntity, NumberEntity):
    """Target for automatic charging. Without a value, modes that use it do not charge."""

    _attr_native_min_value = 5
    _attr_native_max_value = 100
    _attr_native_step = 1
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_mode = NumberMode.SLIDER

    def __init__(self, manager: ChargingManager, goal_id: str, config: dict[str, Any]) -> None:
        """Set identity; every target is a device in their common group."""
        super().__init__(manager, None, "goal")
        self.device_id_key = goal_id
        self._attr_unique_id = f"{goal_id}_goal"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, goal_id)}, name=config["name"], entry_type=DeviceEntryType.SERVICE
        )

    @property
    def native_value(self) -> float | None:
        """Return the present value."""
        return self.manager.goals.value(self.device_id_key)

    async def async_set_native_value(self, value: float) -> None:
        """Change the value."""
        self.manager.goals.async_set(self.device_id_key, value)

    async def async_clear(self) -> None:
        """Leave the target without a value."""
        self.manager.goals.async_set(self.device_id_key, None)


class SessionTargetSoc(SessionEntity, NumberEntity):
    """Target of the running session only; the target of the car stays."""

    _attr_native_min_value = 5
    _attr_native_max_value = 100
    _attr_native_step = 1
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_mode = NumberMode.SLIDER

    @property
    def available(self) -> bool:
        """Return whether a car with a known state of charge is being charged."""
        return (session := self.session) is not None and self.manager.results.soc(session) is not None

    @property
    def native_value(self) -> float | None:
        """Return the target that applies."""
        return (self.manager.targets.of_session(session) or 100) if (session := self.session) else None

    async def async_set_native_value(self, value: float) -> None:
        """Change the target."""
        if session := self.session:
            self.manager.targets.async_set_for_session(session.charger_id, value)


class SessionCurrent(SessionEntity, NumberEntity):
    """Current of the charger with the running session; the same value as at the charger."""

    _attr_device_class = NumberDeviceClass.CURRENT
    _attr_native_unit_of_measurement = UnitOfElectricCurrent.AMPERE

    @property
    def _charger_id(self) -> str | None:
        """Return the charger with the session when its current can be changed."""
        session = self.session
        if session is None or not self.manager.chargers[session.charger_id].controls_current:
            return None
        return session.charger_id

    @property
    def available(self) -> bool:
        """Return whether a session is running at a charger whose current can be changed."""
        return self._charger_id is not None

    @property
    def _range(self) -> tuple[float, float, float]:
        """Return lowest and highest current and its step."""
        charger_id = self._charger_id
        return self.manager.current.allowed_range(charger_id) if charger_id else (6, 32, 1)

    @property
    def native_min_value(self) -> float:
        """Return the minimum of the control entity."""
        return self._range[0]

    @property
    def native_max_value(self) -> float:
        """Return the maximum of the control entity."""
        return self._range[1]

    @property
    def native_step(self) -> float:
        """Return the step of the control entity."""
        return self._range[2]

    @property
    def native_value(self) -> float | None:
        """Return the requested current."""
        return self.manager.current.requested(charger_id) if (charger_id := self._charger_id) else None

    async def async_set_native_value(self, value: float) -> None:
        """Set the current."""
        if charger_id := self._charger_id:
            self.manager.current.async_request(charger_id, value)
