# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Reading of mapped entities with unit conversion."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
import math

from homeassistant.components.zone import in_zone
from homeassistant.const import ATTR_UNIT_OF_MEASUREMENT, PERCENTAGE, UnitOfEnergy, UnitOfPower, UnitOfTime
from homeassistant.core import HomeAssistant, State
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import DurationConverter, EnergyConverter, PowerConverter

from .const import (
    CHARGING_CURRENT_A,
    CHARGING_POWER_KW,
    HOME_ZONE,
    Situation,
)
from .models import Car, Charger, Device, Interval
from .states import CHARGING, COMPLETE, CONNECTED, DISCONNECTED, FAULT, IGNORED, OTHER, guess_phases


def state_of(hass: HomeAssistant, entity_id: str | None) -> State | None:
    """Return a usable state or None."""
    if not entity_id or (state := hass.states.get(entity_id)) is None:
        return None
    return None if state.state in ("unknown", "unavailable", "none", "None", "") else state


def number(hass: HomeAssistant, entity_id: str | None) -> float | None:
    """Return a finite numeric state."""
    if (state := state_of(hass, entity_id)) is None:
        return None
    try:
        value = float(state.state)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _converted(hass: HomeAssistant, entity_id: str | None, converter, target: str) -> float | None:
    state = hass.states.get(entity_id) if entity_id else None
    if state is None or (value := number(hass, entity_id)) is None:
        return None
    unit = state.attributes.get(ATTR_UNIT_OF_MEASUREMENT)
    if unit in converter.VALID_UNITS:
        return converter.convert(value, unit, target)
    return value


def power_kw(hass: HomeAssistant, entity_id: str | None) -> float | None:
    """Return power in kW; a missing unit is read as kW."""
    return _converted(hass, entity_id, PowerConverter, UnitOfPower.KILO_WATT)


def energy_kwh(hass: HomeAssistant, entity_id: str | None) -> float | None:
    """Return energy in kWh; a missing unit is read as kWh."""
    return _converted(hass, entity_id, EnergyConverter, UnitOfEnergy.KILO_WATT_HOUR)


def recorded_energy_kwh(state: State) -> float | None:
    """Return energy in kWh from a state in the history."""
    try:
        value = float(state.state)
    except ValueError:
        return None
    unit = state.attributes.get(ATTR_UNIT_OF_MEASUREMENT)
    if unit in EnergyConverter.VALID_UNITS:
        value = EnergyConverter.convert(value, unit, UnitOfEnergy.KILO_WATT_HOUR)
    return value if math.isfinite(value) else None


def capacity_kwh(hass: HomeAssistant, car: Car) -> float | None:
    """Return the present usable capacity of the battery reported by an entity.

    An entity in percent is the health of the battery, a share of the entered capacity.
    """
    entity_id = car.entities.get("battery_capacity")
    if (state := state_of(hass, entity_id)) is None:
        return None
    if state.attributes.get(ATTR_UNIT_OF_MEASUREMENT) == PERCENTAGE:
        health = number(hass, entity_id)
        value = None if health is None else car.entered_capacity * health / 100
    else:
        value = energy_kwh(hass, entity_id)
    return value if value and value > 0 else None


def _meaning(hass: HomeAssistant, device: Device, key: str) -> str | None:
    """Translate the state of an entity by the user's configuration."""
    if (state := state_of(hass, device.entities.get(key))) is None:
        return None
    for meaning in (CHARGING, COMPLETE, CONNECTED, DISCONNECTED):
        if state.state in device.states.get(f"{key}_{meaning}", []):
            return meaning
    return None


def phases(hass: HomeAssistant, charger: Charger) -> int | None:
    """Return the number of phases reported by an entity, None when it says nothing about it."""
    if (state := state_of(hass, charger.entities.get("phases"))) is None:
        return None
    for count in (1, 2, 3):
        if state.state in charger.states.get(f"phases_{count}", []):
            return count
    return guess_phases(state.state)


def charger_enabled(hass: HomeAssistant, charger: Charger) -> bool | None:
    """Return state of the charger switch."""
    state = state_of(hass, charger.entities.get("switch"))
    return None if state is None else state.state == "on"


def _reports_charging(hass: HomeAssistant, device: Device, key: str) -> bool | None:
    """Return the answer of a charging entity; every state not chosen as charging means it does not charge."""
    if not (charging := device.states.get(f"{key}_{CHARGING}")):
        return None
    if (state := state_of(hass, device.entities.get(key))) is None:
        return None
    return state.state in charging


def charger_charging(hass: HomeAssistant, charger: Charger) -> bool | None:
    """Return whether the charger itself reports charging."""
    votes: list[bool] = []
    if (reported := _reports_charging(hass, charger, "state")) is not None:
        votes.append(reported)
    if (power := power_kw(hass, charger.entities.get("power"))) is not None:
        votes.append(power >= CHARGING_POWER_KW)
    if not votes and (current := number(hass, charger.entities.get("current"))) is not None:
        votes.append(current >= CHARGING_CURRENT_A)
    return any(votes) if votes else None


def charger_complete(hass: HomeAssistant, charger: Charger) -> bool:
    """Return whether the charger reports a finished charge."""
    return _meaning(hass, charger, "state") == COMPLETE


def charger_connected(hass: HomeAssistant, charger: Charger) -> bool | None:
    """Return whether a car is connected, from the cable and the charging entity together.

    The cable entity decides. Reported charging proves a cable even when the cable entity lags behind.
    """
    if _reports_charging(hass, charger, "state"):
        return True
    if (cable := _cable(hass, charger, "connection")) is not None:
        return cable
    if _shared(charger, "connection", "state") and charger_complete(hass, charger):
        return True
    return True if charger_charging(hass, charger) else None


def _shared(device: Device, key: str, other: str) -> bool:
    """Return whether one entity answers both questions."""
    return device.has(key) and device.entities.get(key) == device.entities.get(other)


def _cable(hass: HomeAssistant, device: Device, key: str) -> bool | None:
    """Return whether the cable entity reports a connected cable.

    What the states that are not listed mean is a choice of its own. Until 0.15.0 they meant a disconnected
    cable when no state was chosen as disconnected.
    """
    if (state := state_of(hass, device.entities.get(key))) is None:
        return None
    if state.state in device.states.get(f"{key}_{CONNECTED}", []):
        return True
    disconnected = device.states.get(f"{key}_{DISCONNECTED}", [])
    if state.state in disconnected:
        return False
    if (others := device.states.get(f"{key}_{OTHER}")) is None:
        others = [] if disconnected else [DISCONNECTED]
    if DISCONNECTED not in others or not device.states.get(f"{key}_{CONNECTED}"):
        return None
    keys = [other for other, entity_id in device.entities.items() if entity_id == device.entities[key]]
    explained = {
        value
        for other in keys
        for meaning in (CHARGING, COMPLETE, FAULT, IGNORED)
        for value in device.states.get(f"{other}_{meaning}", [])
    }
    return None if state.state in explained else False


def fault_states(hass: HomeAssistant, device: Device) -> list[State] | None:
    """Return states by which a car or charger reports a fault, None when it is not known."""
    result, unknown = [], False
    for key, entity_id in device.entities.items():
        faults = device.states.get(f"{key}_{FAULT}", [])
        others = device.states.get(f"{key}_{OTHER}") == [FAULT]
        if not faults and not others:
            continue
        state = state_of(hass, entity_id)
        if key == FAULT and state is None and (raw := hass.states.get(entity_id)):
            # An entity with faults may say "none" when there is not any.
            state = raw if raw.state.lower() == "none" else None
        if state is None:
            unknown = True
        elif state.state in faults or (
            others and state.state not in device.states.get(f"{key}_{IGNORED}", [])
        ):
            result.append(state)
    return result or (None if unknown else [])


def car_plugged(hass: HomeAssistant, car: Car) -> bool | None:
    """Return whether the car reports a connected cable."""
    if _shared(car, "plugged_in", "charging") and car_charging(hass, car):
        return True
    return _cable(hass, car, "plugged_in")


def car_charging(hass: HomeAssistant, car: Car) -> bool | None:
    """Return whether the car reports charging."""
    return _reports_charging(hass, car, "charging")


def _in_zone(hass: HomeAssistant, tracker: str | None, zone_id: str) -> bool | None:
    """Return whether a tracker is in a zone, None when it is not known."""
    if (state := state_of(hass, tracker)) is None:
        return None
    lat, lon = state.attributes.get("latitude"), state.attributes.get("longitude")
    if lat is None or lon is None:
        # A tracker without coordinates tells only about home.
        return {"home": True, "not_home": False}.get(state.state) if zone_id == HOME_ZONE else None
    zone = hass.states.get(zone_id)
    return None if zone is None else in_zone(zone, lat, lon)


def car_away(hass: HomeAssistant, car: Car, charger: Charger) -> bool:
    """Return True only when the car is known to be outside the charger's zone.

    A missing location or zone never excludes the car.
    """
    return _in_zone(hass, car.entities.get("tracker"), charger.zone) is False


def car_present(hass: HomeAssistant, car: Car, charger: Charger) -> bool:
    """Return True only when the car is known to be in the charger's zone."""
    return _in_zone(hass, car.entities.get("tracker"), charger.zone) is True


def power_time(hass: HomeAssistant, car: Car) -> datetime | None:
    """Return when the car delivered its present power."""
    if car.has("telemetry"):
        return telemetry_time(hass, car)
    state = state_of(hass, car.entities.get("battery_power"))
    return state.last_reported if state else None


def in_use(hass: HomeAssistant, car: Car) -> bool | None:
    """Return whether any of the selected entities says that the car is in use, None when it is not known."""
    states = [state_of(hass, entity_id) for entity_id in car.activity]
    if any(state is not None and state.state in ("on", "unlocked") for state in states):
        return True
    return False if states and None not in states else None


def duration_minutes(hass: HomeAssistant, entity_id: str) -> float | None:
    """Return a duration in minutes from a number, which is in minutes without a unit, or from a time."""
    if (state := state_of(hass, entity_id)) is None:
        return None
    if (value := number(hass, entity_id)) is not None:
        unit = state.attributes.get(ATTR_UNIT_OF_MEASUREMENT) or UnitOfTime.MINUTES
        if unit not in DurationConverter.VALID_UNITS or value < 0:
            return None
        return DurationConverter.convert(value, unit, UnitOfTime.MINUTES)
    if (time := dt_util.parse_time(state.state)) is None:
        return None
    return time.hour * 60 + time.minute + time.second / 60


def _at_home(hass: HomeAssistant, car: Car, chargers: Iterable[Charger]) -> bool:
    """Return whether the car is in the zone of any charger, or at home when there is no charger."""
    zones = {charger.zone for charger in chargers} or {HOME_ZONE}
    return any(_in_zone(hass, car.entities.get("tracker"), zone) for zone in zones)


def applies(
    hass: HomeAssistant, car: Car, row: Interval, chargers: Iterable[Charger], charging: bool
) -> bool:
    """Return whether a car is in the situation of a row with an interval."""
    match row.situation:
        case Situation.CHARGING:
            return charging
        case Situation.IN_USE:
            return in_use(hass, car) is True
        case Situation.UNUSED:
            return in_use(hass, car) is False
        case Situation.HOME:
            return _at_home(hass, car, chargers)
        case Situation.ENTITY:
            return (state := state_of(hass, row.entity_id)) is not None and state.state == "on"
        case Situation.OTHER:
            return True


def telemetry_time(hass: HomeAssistant, car: Car) -> datetime | None:
    """Return when the car last delivered its state of charge."""
    if car.has("telemetry"):
        state = state_of(hass, car.entities["telemetry"])
        if state is None:
            return None
        # The value itself is the best source; it survives a restart of Home Assistant.
        parsed = dt_util.parse_datetime(state.state)
        if parsed is not None and parsed.tzinfo is not None:
            return min(parsed, state.last_changed)
        return state.last_changed
    state = state_of(hass, car.entities.get("soc"))
    return state.last_reported if state else None
