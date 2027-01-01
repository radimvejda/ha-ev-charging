# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Sensors of chargers, cars and the whole integration."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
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
from .const import CONF_LIMIT_MODE, GUEST_ID, LIMIT_OFF, AutomaticStatus
from .display import rounded, shown
from .entity import EVEntity, SessionEntity
from .holders import Holder, guest_chargers
from .manager import ChargingManager
from .models import Car, Charger
from .session import Session

_COMMON_STATUSES = [
    "connected",
    "preparing",
    "starting",
    "charging",
    "paused",
    "limited",
    "stopping",
    "fault",
]
STATUSES = ["idle", *_COMMON_STATUSES]
CAR_STATUSES = ["disconnected", *_COMMON_STATUSES]


@dataclass(frozen=True, kw_only=True)
class SessionSensorDescription(SensorEntityDescription):
    """Sensor whose value comes from the running session."""

    value: Callable[[ChargingManager, Session], Any]


def _watts(kilowatts: float | None) -> int | None:
    return None if kilowatts is None else round(kilowatts * 1000)


def _needed_useful(manager: ChargingManager, session: Session) -> float | None:
    needed = manager.forecast.needed(session)
    if needed is None or session.car_id is None:
        return None
    return round(needed * manager.results.expected_share(session), 1)


def _charged_soc(manager: ChargingManager, session: Session) -> float | None:
    if (soc := manager.results.soc(session)) is None or session.battery.start_soc is None:
        return None
    return max(0.0, round(soc - session.battery.start_soc, 1))


def _remaining_soc(manager: ChargingManager, session: Session) -> float | None:
    if (soc := manager.results.soc(session)) is None:
        return None
    return max(0.0, round((manager.targets.of_session(session) or 100) - soc, 1))


def _any_useful(manager: ChargingManager, charger: Charger) -> bool:
    return any(car.measures_energy for car in manager.cars.values())


SESSION_SENSORS = (
    SessionSensorDescription(
        key="session_charger",
        value=lambda manager, session: manager.chargers[session.charger_id].name,
    ),
    SessionSensorDescription(
        key="session_car",
        value=lambda manager, session: manager.status.car_name(session),
    ),
    SessionSensorDescription(
        key="session_start",
        device_class=SensorDeviceClass.TIMESTAMP,
        value=lambda manager, session: (
            session.progress.charging_started
            and (session.progress.began or session.progress.charging_started)
        ),
    ),
    SessionSensorDescription(
        key="session_duration",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        suggested_display_precision=0,
        value=lambda manager, session: int(session.progress.charging_seconds // 60),
    ),
    SessionSensorDescription(
        key="start_soc",
        native_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=0,
        value=lambda manager, session: session.battery.start_soc,
    ),
    SessionSensorDescription(
        key="current_soc",
        device_class=SensorDeviceClass.BATTERY,
        native_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=0,
        value=lambda manager, session: manager.results.soc(session),
    ),
    SessionSensorDescription(
        key="energy_provided",
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=1,
        value=lambda manager, session: rounded(session.energy.provided.kwh, 2),
    ),
    SessionSensorDescription(
        key="energy_useful",
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=1,
        value=lambda manager, session: rounded(manager.results.useful_energy(session)[0], 2),
    ),
    SessionSensorDescription(
        key="efficiency",
        native_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=0,
        value=lambda manager, session: session.energy.comparison.percent,
    ),
    SessionSensorDescription(
        key="energy_needed",
        device_class=SensorDeviceClass.ENERGY_STORAGE,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=1,
        value=lambda manager, session: rounded(manager.forecast.needed(session), 1),
    ),
    SessionSensorDescription(
        key="energy_needed_useful",
        device_class=SensorDeviceClass.ENERGY_STORAGE,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=1,
        value=_needed_useful,
    ),
    SessionSensorDescription(
        key="charged_soc",
        native_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=0,
        value=_charged_soc,
    ),
    SessionSensorDescription(
        key="remaining_soc",
        native_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=0,
        value=_remaining_soc,
    ),
    SessionSensorDescription(
        key="remaining_time",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        suggested_display_precision=0,
        value=lambda manager, session: manager.forecast.shown_minutes(session),
    ),
    SessionSensorDescription(
        key="expected_end",
        device_class=SensorDeviceClass.TIMESTAMP,
        value=lambda manager, session: manager.forecast.shown_end(session),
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
        if charger.has("power", "energy_total"):
            entities.append(PowerSensor(manager, charger, "power_provided"))
        entities.extend(
            TotalSensor(manager, charger, description)
            for description in TOTAL_SENSORS
            if (description.key != "energy_provided" or charger.measures_energy)
            and (description.key != "energy_useful" or _any_useful(manager, charger))
        )
        async_add_entities(entities, config_subentry_id=charger.id)

    for car in manager.cars.values():
        entities = [
            CarStatusSensor(manager, car, "car_status"),
            CarChargerSensor(manager, car, "car_charger"),
            LastSessionSensor(manager, car, "last_session"),
        ]
        if car.modes:
            entities.append(AutomaticStatusSensor(manager, car, "automatic_status"))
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

    if manager.guests_allowed:
        guest: list[EVEntity] = [
            CarStatusSensor(manager, None, "car_status", guest=True),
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

    for holder in manager.holders.values():
        values: list[EVEntity] = [
            SessionSensor(manager, holder, description)
            for description in SESSION_SENSORS
            if holder.shows("sensor", description.key)
        ]
        values.extend(
            SessionPowerSensor(manager, holder, key)
            for key in ("session_power_provided", "power_useful")
            if holder.shows("sensor", key)
        )
        async_add_entities(values, config_subentry_id=manager.holder_subentry(holder))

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
        return self.manager.status.of_charger(self.device_id_key)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return electrical details and origin of the session."""
        charger = self.manager.chargers[self.device_id_key]
        session = self.session
        attributes: dict[str, Any] = {
            key: rounded(readings.number(self.hass, charger.entities[key]), digits)
            for key, digits in (("current", 1), ("voltage", 0), ("current_limit", 1))
            if charger.has(key)
        }
        if charger.has("phases"):
            attributes["phases"] = self.manager.phases.present(charger.id)
        attributes["origin"] = session.origin.value if session else None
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
        if self.device_id_key == GUEST_ID:
            return self.manager.status.of_guest()
        return self.manager.status.of_car(self.device_id_key)


class AutomaticStatusSensor(EVEntity, SensorEntity):
    """What automatic charging of a car does or waits for."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = [status.value for status in AutomaticStatus]

    @property
    def native_value(self) -> str | None:
        """Return the status."""
        return self.manager.car_rt[self.device_id_key].automatic_status

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return modes that apply now, with their targets, and when a start is repeated."""
        now = dt_util.utcnow()
        return {
            "modes": {
                mode.name: self.manager.goals.of_mode(mode)
                for mode in self.manager.cars[self.device_id_key].modes
                if mode.window(now)
            },
            "next_attempt": self.manager.automatic.next_attempt(self.device_id_key),
        }


class CarChargerSensor(EVEntity, SensorEntity):
    """Name of the charger a car is connected to."""

    @property
    def native_value(self) -> str | None:
        """Return the name."""
        if self.device_id_key == GUEST_ID:
            # More guests may charge at once.
            return ", ".join(self.manager.chargers[key].name for key in guest_chargers(self.manager)) or None
        charger_id = self.manager.car_charger(self.device_id_key)
        return self.manager.chargers[charger_id].name if charger_id else None


class PowerSensor(EVEntity, SensorEntity):
    """Power given by the charger."""

    _attr_device_class = SensorDeviceClass.POWER
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfPower.WATT
    _attr_suggested_display_precision = 0

    @property
    def native_value(self) -> int | None:
        """Return power."""
        return _watts(self.manager.results.provided_power(self.device_id_key))

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Tell whether the value is measured or calculated."""
        return {"source": self.manager.results.power_source(self.device_id_key, False)}


class SessionPowerSensor(SessionEntity, PowerSensor):
    """Power given by the charger or taken by the battery in the running session."""

    @property
    def native_value(self) -> int | None:
        """Return power, unknown when no session is running."""
        if (session := self.shown_session) is None:
            return None
        power = self.manager.results.useful_power if self._useful else self.manager.results.provided_power
        return _watts(power(session.charger_id))

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Tell whether the value is measured or calculated."""
        if (session := self.shown_session) is None:
            return None
        return {"source": self.manager.results.power_source(session.charger_id, self._useful)}

    @property
    def _useful(self) -> bool:
        return self.translation_key == "power_useful"


class SessionSensor(SessionEntity, SensorEntity):
    """Value of the running session; unknown when nothing runs."""

    entity_description: SessionSensorDescription

    def __init__(
        self, manager: ChargingManager, holder: Holder, description: SessionSensorDescription
    ) -> None:
        """Set description."""
        super().__init__(manager, holder, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> Any:
        """Return the value."""
        session = self.shown_session
        return self.entity_description.value(self.manager, session) if session else None

    @property
    def last_reset(self) -> datetime | None:
        """Return start of the session for energy sensors."""
        if self.entity_description.state_class is SensorStateClass.TOTAL and self.shown_session:
            return self.shown_session.created
        return None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Tell how reliable the value is."""
        if (session := self.shown_session) is None:
            return None
        if self.entity_description.key == "start_soc":
            return {"verified": session.battery.start_soc_verified}
        if self.entity_description.key == "energy_useful":
            return {"source": self.manager.results.useful_energy(session)[1]}
        return None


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
        if self.entity_description.key == "energy_provided":
            # Grows during a session; the same amount is stored once the session is closed.
            value += self.manager.results.open_energy(self.device_id_key)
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
        return shown(record) if (record := self._record) else None


class RecentSessionsSensor(EVEntity, SensorEntity):
    """Number of running sessions with a list of the last finished ones."""

    # The list is meant for dashboards; the full history is in the get_history action.
    _unrecorded_attributes = frozenset({"sessions"})

    @property
    def native_value(self) -> int:
        """Return number of running sessions."""
        return sum(self.manager.closing.active(charger_id) for charger_id in self.manager.chargers)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the last ten sessions."""
        return {"sessions": [shown(record) for record in self.manager.store.history[:-11:-1]]}


class BudgetSensor(EVEntity, SensorEntity):
    """Power currently available for charging."""

    _attr_device_class = SensorDeviceClass.POWER
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfPower.WATT
    _attr_suggested_display_precision = 0

    @property
    def native_value(self) -> int | None:
        """Return the budget."""
        return _watts(self.manager.power_limit.budget)
