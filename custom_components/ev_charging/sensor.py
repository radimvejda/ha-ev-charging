# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Sensors of chargers, cars and the whole integration."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, UnitOfEnergy, UnitOfPower, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from . import EVChargingConfigEntry, readings
from .const import CONF_LIMIT_MODE, GUEST_ID, LIMIT_OFF, AssignMode, SessionState
from .entity import EVEntity, SessionEntity
from .manager import ChargingManager, efficiency
from .models import Car, Charger, Session

STATUSES = [
    "idle",
    "connected",
    "preparing",
    "starting",
    "charging",
    "paused",
    "limited",
    "stopping",
    "fault",
]


CAR_STATUSES = [
    "disconnected",
    "connected",
    "preparing",
    "starting",
    "charging",
    "paused",
    "limited",
    "stopping",
    "fault",
]
# Values of the session shown at the car too, whichever charger it is on.
CAR_SESSION_KEYS = ("start_soc", "session_start", "expected_end")


@dataclass(frozen=True, kw_only=True)
class SessionSensorDescription(SensorEntityDescription):
    """Sensor whose value comes from the running session."""

    value: Callable[[ChargingManager, Session], Any]
    needs: Callable[[ChargingManager, Charger], bool] = lambda manager, charger: True


def _rounded(value: float | None, digits: int = 2) -> float | None:
    return None if value is None else round(value, digits)


def _expected_end(manager: ChargingManager, session: Session) -> datetime | None:
    end = manager.forecast(session)[1]
    if end is None or session.state is not SessionState.CHARGING:
        return None
    # Five minute steps keep the recorder quiet.
    return end.replace(second=0, microsecond=0) - timedelta(minutes=end.minute % 5)


def _needed_useful(manager: ChargingManager, session: Session) -> float | None:
    needed = manager.forecast(session)[0]
    if needed is None or session.car_id is None:
        return None
    return round(needed * manager.expected_share(session), 1)


def _charged_soc(manager: ChargingManager, session: Session) -> float | None:
    if (soc := manager.soc(session)) is None or session.start_soc is None:
        return None
    return max(0.0, round(soc - session.start_soc, 1))


def _remaining_soc(manager: ChargingManager, session: Session) -> float | None:
    if (soc := manager.soc(session)) is None:
        return None
    return max(0.0, round((manager.session_target(session) or 100) - soc, 1))


def _remaining_time(manager: ChargingManager, session: Session) -> int | None:
    """Return minutes to the expected end shown, in the same five minute steps."""
    if (end := _expected_end(manager, session)) is None:
        return None
    if not manager.forecast(session)[0]:
        return 0
    minutes = (end - dt_util.utcnow()).total_seconds() / 60
    return max(5, round(minutes / 5) * 5)


def _any_soc(manager: ChargingManager, charger: Charger) -> bool:
    return any(car.has("soc") for car in manager.cars.values())


def _any_useful(manager: ChargingManager, charger: Charger) -> bool:
    return any(car.measures_energy for car in manager.cars.values())


SESSION_SENSORS = (
    SessionSensorDescription(
        key="session_car",
        value=lambda manager, session: manager.session_car_name(session),
    ),
    SessionSensorDescription(
        key="session_start",
        device_class=SensorDeviceClass.TIMESTAMP,
        value=lambda manager, session: session.charging_started,
    ),
    SessionSensorDescription(
        key="session_duration",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        value=lambda manager, session: int(session.charging_seconds // 60),
    ),
    SessionSensorDescription(
        key="start_soc",
        native_unit_of_measurement=PERCENTAGE,
        needs=_any_soc,
        value=lambda manager, session: session.start_soc,
    ),
    SessionSensorDescription(
        key="current_soc",
        device_class=SensorDeviceClass.BATTERY,
        native_unit_of_measurement=PERCENTAGE,
        needs=_any_soc,
        value=lambda manager, session: manager.soc(session),
    ),
    SessionSensorDescription(
        key="energy_provided",
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        needs=lambda manager, charger: charger.measures_energy,
        value=lambda manager, session: _rounded(session.provided.kwh),
    ),
    SessionSensorDescription(
        key="energy_useful",
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        needs=_any_useful,
        value=lambda manager, session: _rounded(manager.useful_energy(session)[0]),
    ),
    SessionSensorDescription(
        key="efficiency",
        native_unit_of_measurement=PERCENTAGE,
        needs=lambda manager, charger: charger.measures_energy and _any_useful(manager, charger),
        value=lambda manager, session: efficiency(session.provided.kwh, manager.useful_energy(session)[0]),
    ),
    SessionSensorDescription(
        key="energy_needed",
        device_class=SensorDeviceClass.ENERGY_STORAGE,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        value=lambda manager, session: _rounded(manager.forecast(session)[0], 1),
    ),
    SessionSensorDescription(
        key="energy_needed_useful",
        device_class=SensorDeviceClass.ENERGY_STORAGE,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        value=_needed_useful,
    ),
    SessionSensorDescription(
        key="charged_soc",
        native_unit_of_measurement=PERCENTAGE,
        needs=_any_soc,
        value=_charged_soc,
    ),
    SessionSensorDescription(
        key="remaining_soc",
        native_unit_of_measurement=PERCENTAGE,
        needs=_any_soc,
        value=_remaining_soc,
    ),
    SessionSensorDescription(
        key="remaining_time",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        value=_remaining_time,
    ),
    SessionSensorDescription(
        key="expected_end",
        device_class=SensorDeviceClass.TIMESTAMP,
        value=_expected_end,
    ),
)

TOTAL_SENSORS = (
    SensorEntityDescription(key="sessions", state_class=SensorStateClass.TOTAL_INCREASING),
    SensorEntityDescription(
        key="energy_provided",
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=1,
    ),
    SensorEntityDescription(
        key="energy_useful",
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=1,
    ),
    SensorEntityDescription(
        key="charging_minutes",
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        suggested_unit_of_measurement=UnitOfTime.HOURS,
        suggested_display_precision=1,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: EVChargingConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Create only sensors that can have a value with the mapped entities."""
    manager = entry.runtime_data
    for charger in manager.chargers.values():
        entities: list[EVEntity] = [
            StatusSensor(manager, charger, "status"),
            AssignedCarSensor(manager, charger, "assigned_car"),
            LastSessionSensor(manager, charger, "last_session"),
        ]
        session_entities: list[EVEntity] = []
        if charger.has("power", "energy_total"):
            entities.append(PowerSensor(manager, charger, "power_provided"))
            session_entities.append(SessionPowerSensor(manager, charger, "session_power_provided"))
        if any(car.has("battery_power", "energy_total") for car in manager.cars.values()):
            session_entities.append(UsefulPowerSensor(manager, charger, "power_useful"))
        session_entities.extend(
            SessionSensor(manager, charger, description)
            for description in SESSION_SENSORS
            if description.needs(manager, charger)
        )
        entities.extend(
            TotalSensor(manager, charger, description)
            for description in TOTAL_SENSORS
            if (description.key != "energy_provided" or charger.measures_energy)
            and (description.key != "energy_useful" or _any_useful(manager, charger))
        )
        async_add_entities(entities, config_subentry_id=charger.id)
        async_add_entities(session_entities, config_subentry_id=manager.sessions_subentry_id)

    for car in manager.cars.values():
        entities = [
            CarStatusSensor(manager, car, "car_status"),
            CarChargerSensor(manager, car, "car_charger"),
            LastSessionSensor(manager, car, "last_session"),
        ]
        entities.extend(
            CarSessionSensor(manager, car, description)
            for description in SESSION_SENSORS
            if description.key in CAR_SESSION_KEYS and (description.key != "start_soc" or car.has("soc"))
        )
        if any(charger.measures_energy for charger in manager.chargers.values()):
            entities.append(CarPowerSensor(manager, car, "car_power"))
            entities.extend(
                CarSessionSensor(manager, car, replace(description, key="car_energy"))
                for description in SESSION_SENSORS
                if description.key == "energy_provided"
            )
        entities.extend(
            TotalSensor(manager, car, description)
            for description in TOTAL_SENSORS
            if (
                description.key != "energy_provided"
                or any(charger.measures_energy for charger in manager.chargers.values())
            )
            and (description.key != "energy_useful" or car.measures_energy)
        )
        async_add_entities(entities, config_subentry_id=car.id)

    if manager.guests:
        guest: list[EVEntity] = [
            CarChargerSensor(manager, None, "car_charger", guest=True),
            LastSessionSensor(manager, None, "last_session", guest=True),
        ]
        guest.extend(
            TotalSensor(manager, None, description, guest=True)
            for description in TOTAL_SENSORS
            if description.key != "energy_useful"
            and (
                description.key != "energy_provided"
                or any(charger.measures_energy for charger in manager.chargers.values())
            )
        )
        async_add_entities(guest, config_subentry_id=manager.guest_subentry_id)

    common: list[EVEntity] = [RecentSessionsSensor(manager, None, "recent_sessions")]
    if entry.options.get(CONF_LIMIT_MODE, LIMIT_OFF) != LIMIT_OFF:
        common.append(BudgetSensor(manager, None, "limit_budget"))
    async_add_entities(common)


class StatusSensor(EVEntity, SensorEntity):
    """What the charger is doing."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = STATUSES

    @property
    def native_value(self) -> str:
        """Return the status."""
        return self.manager.status(self.device_id_key)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return electrical details and origin of the session."""
        charger = self.manager.chargers[self.device_id_key]
        session = self.session
        attributes = {
            key: readings.number(self.hass, charger.entities[key])
            for key in ("current", "voltage", "current_limit")
            if charger.has(key)
        }
        attributes["origin"] = session.origin if session else None
        attributes["waiting_for"] = session.waiting_for if session else None
        return attributes


class AssignedCarSensor(EVEntity, SensorEntity):
    """Name of the car on the charger."""

    @property
    def native_value(self) -> str | None:
        """Return the name."""
        car = self.manager.cars.get(self.manager.assigned_car(self.device_id_key) or "")
        return car.name if car else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return how it was determined."""
        return {"mode": self.manager.assign_mode(self.device_id_key)}


class CarStatusSensor(EVEntity, SensorEntity):
    """What the car is doing, from its session or from the car alone while its charger is not known."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = CAR_STATUSES

    @property
    def native_value(self) -> str | None:
        """Return the status."""
        return self.manager.car_status(self.device_id_key)


class CarChargerSensor(EVEntity, SensorEntity):
    """Name of the charger a car is connected to."""

    @property
    def native_value(self) -> str | None:
        """Return the name."""
        if self.device_id_key == GUEST_ID:
            # More guests may charge at once.
            names = [
                self.manager.chargers[charger_id].name
                for charger_id in self.manager.chargers
                if self.manager.assign_mode(charger_id) == AssignMode.GUEST
            ]
            return ", ".join(names) or None
        charger_id = self.manager.car_charger(self.device_id_key)
        return self.manager.chargers[charger_id].name if charger_id else None


class PowerSensor(EVEntity, SensorEntity):
    """Power given by the charger or taken by the battery."""

    _attr_device_class = SensorDeviceClass.POWER
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfPower.KILO_WATT
    _attr_suggested_display_precision = 2

    @property
    def native_value(self) -> float | None:
        """Return power."""
        if self.translation_key != "power_useful":
            return _rounded(self.manager.provided_power(self.device_id_key), 3)
        return _rounded(self.manager.useful_power(self.device_id_key), 3)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Tell whether the value is measured or calculated."""
        return {
            "source": self.manager.power_source(self.device_id_key, self.translation_key == "power_useful")
        }


class SessionPowerSensor(SessionEntity, PowerSensor):
    """Power given by the charger, next to the other values of its session."""


class UsefulPowerSensor(SessionEntity, PowerSensor):
    """Power taken by the battery of the car being charged."""


class CarPowerSensor(EVEntity, SensorEntity):
    """Power that the charger gives to the car, whichever charger it is."""

    _attr_device_class = SensorDeviceClass.POWER
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfPower.KILO_WATT
    _attr_suggested_display_precision = 2

    @property
    def native_value(self) -> float | None:
        """Return the power, 0 when the car does not charge."""
        return _rounded(self.manager.car_power(self.device_id_key), 3)


class SessionValue(EVEntity, SensorEntity):
    """Value of the running session; unknown when nothing runs."""

    entity_description: SessionSensorDescription

    @property
    def native_value(self) -> Any:
        """Return the value."""
        session = self.session
        return self.entity_description.value(self.manager, session) if session else None

    @property
    def last_reset(self) -> datetime | None:
        """Return start of the session for energy sensors."""
        if self.entity_description.state_class is SensorStateClass.TOTAL and self.session:
            return self.session.created
        return None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Tell how reliable the value is."""
        if (session := self.session) is None:
            return None
        if self.entity_description.key == "start_soc":
            return {"verified": session.start_soc_verified}
        if self.entity_description.key == "energy_useful":
            return {"source": self.manager.useful_energy(session)[1]}
        return None


class SessionSensor(SessionEntity, SessionValue):
    """Value on the device of the session."""

    def __init__(
        self, manager: ChargingManager, charger: Charger, description: SessionSensorDescription
    ) -> None:
        """Set description."""
        super().__init__(manager, charger, description.key)
        self.entity_description = description


class CarSessionSensor(SessionValue):
    """Value at the car, whichever charger it is on."""

    def __init__(self, manager: ChargingManager, car: Car, description: SessionSensorDescription) -> None:
        """Set description."""
        super().__init__(manager, car, description.key)
        self.entity_description = description

    @property
    def session(self) -> Session | None:
        """Return the running session of the car."""
        return self.manager.car_session(self.device_id_key)


class TotalSensor(EVEntity, SensorEntity):
    """Lifetime total of a car or charger."""

    def __init__(
        self,
        manager: ChargingManager,
        device: Car | Charger | None,
        description: SensorEntityDescription,
        guest: bool = False,
    ) -> None:
        """Set description."""
        super().__init__(manager, device, f"total_{description.key}", guest)
        self.entity_description = description

    @property
    def native_value(self) -> float:
        """Return the total."""
        value = self.manager.store.totals.get(self.device_id_key, {}).get(self.entity_description.key, 0)
        return round(value, 2)


class LastSessionSensor(EVEntity, SensorEntity):
    """End of the last session with all its results."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP

    @property
    def _record(self) -> dict[str, Any] | None:
        if self.device_id_key == GUEST_ID:
            return self.manager.store.last_guest()
        key = "charger_id" if self.device_id_key in self.manager.chargers else "car_id"
        return self.manager.store.last(key, self.device_id_key)

    @property
    def native_value(self) -> datetime | None:
        """Return the end."""
        record = self._record
        return dt_util.parse_datetime(record["end"]) if record else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return the whole record."""
        return self._record


class RecentSessionsSensor(EVEntity, SensorEntity):
    """Number of running sessions with a list of the last finished ones."""

    # The list is meant for dashboards; the full history is in the get_history action.
    _unrecorded_attributes = frozenset({"sessions"})

    @property
    def native_value(self) -> int:
        """Return number of running sessions."""
        return len(self.manager.sessions)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the last ten sessions."""
        return {"sessions": self.manager.store.history[:-11:-1]}


class BudgetSensor(EVEntity, SensorEntity):
    """Power currently available for charging."""

    _attr_device_class = SensorDeviceClass.POWER
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfPower.KILO_WATT
    _attr_suggested_display_precision = 1

    @property
    def native_value(self) -> float | None:
        """Return the budget."""
        return _rounded(self.manager.limit_budget, 1)
