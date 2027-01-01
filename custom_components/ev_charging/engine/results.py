# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Values calculated from a session for entities, events and the history."""

from __future__ import annotations

from typing import Any

from homeassistant.util import dt as dt_util

from .. import readings
from ..const import (
    ASSUMED_EFFICIENCY,
    CREDIBLE_POWER_SHARE,
    GUEST_ID,
    HIGHEST_POWER_SHARE,
    HOLD_POWER,
    HOLD_POWER_SHORT,
    LATE_ENERGY_KWH,
    PLAUSIBLE_EFFICIENCY,
    SHORT_OUTAGE,
    VOLTAGE,
)
from ..holders import shown_session_of
from ..metering import CounterPower
from ..models import Car
from ..runtime import CarRuntime, ChargerRuntime
from ..session import Session
from .part import Part


class Results(Part):
    """Calculate power, energy and records of sessions."""

    def provided_power(self, charger_id: str) -> float | None:
        """Return power delivered by the charger in kW, measured or calculated from its counter."""
        charger, rt = self.chargers[charger_id], self.charger_rt[charger_id]
        if rt.stale_since and charger_id not in self.sessions:
            return 0.0
        power = self.reported_power(charger_id)
        if power is not None or rt.charging is None:
            return power
        if not rt.charging:
            return 0.0 if charger.has("energy_total") else None
        if rt.power_known_at and dt_util.utcnow() - rt.power_known_at <= HOLD_POWER_SHORT:
            return self._last_power(rt, rt)
        calculated = self._calculated(rt.provided_meter) if charger.has("energy_total") else None
        return self._last_power(rt, rt) if calculated is None else calculated

    def reported_power(self, charger_id: str) -> float | None:
        """Return power reported by the charger, without a short reading of more than it can give.

        When such power lasts, it is the settings that are wrong, so it is believed.
        """
        charger, rt = self.chargers[charger_id], self.charger_rt[charger_id]
        power = readings.power_kw(self.hass, charger.entities.get("power"))
        if power is None or not self.power_impossible(charger_id, power):
            return power
        lasts = rt.power_high_since and dt_util.utcnow() - rt.power_high_since >= HOLD_POWER_SHORT
        return power if lasts else rt.power_known

    def power_impossible(self, charger_id: str, power: float) -> bool:
        """Return whether power is above the highest current of the charger on three phases."""
        charger = self.chargers[charger_id]
        if not (charger.has("current_limit") or charger.settings.get("max_current")):
            return False
        highest = self.manager.current.entity_range(charger_id)[1]
        return power > highest * VOLTAGE * 3 / 1000 * HIGHEST_POWER_SHARE

    @staticmethod
    def _last_power(rt: ChargerRuntime, device: ChargerRuntime | CarRuntime) -> float | None:
        """Return the last measured power for a while after it disappeared, if the charger is available."""
        now = dt_util.utcnow()
        if device.power_known_at is None or now - device.power_known_at > HOLD_POWER:
            return None
        if rt.silent_since and now - rt.silent_since >= SHORT_OUTAGE:
            return None
        return device.power_known

    @staticmethod
    def _calculated(meter: CounterPower) -> float | None:
        """Return power from a counter, in tenths of kW."""
        power = meter.kw(dt_util.utcnow())
        return None if power is None else round(power, 1)

    def useful_power(self, charger_id: str) -> float | None:
        """Return power stored to the battery in kW."""
        session = shown_session_of(self.manager, charger_id)
        if session is None or (car := self.cars.get(session.car_id or "")) is None:
            return None
        power = readings.power_kw(self.hass, car.entities.get("battery_power"))
        if power is None and not car.has("energy_total", "battery_power"):
            return None
        if not (rt := self.charger_rt[charger_id]).charging:
            return 0.0
        if power is None and car.has("energy_total"):
            power = self._calculated(rt.useful_meter)
        if power is None:
            power = self._last_power(rt, self.car_rt[car.id])
        return None if power is None else abs(power)

    def power_source(self, charger_id: str, useful: bool) -> str:
        """Return whether power is measured or calculated from a counter."""
        session = shown_session_of(self.manager, charger_id)
        car = self.cars.get(session.car_id or "") if session else None
        device, key = (car, "battery_power") if useful else (self.chargers[charger_id], "power")
        if device is None or readings.power_kw(self.hass, device.entities.get(key)) is not None:
            return "power"
        if not device.has("energy_total"):
            return "power"
        rt = self.charger_rt[charger_id]
        if not useful and rt.power_known_at and dt_util.utcnow() - rt.power_known_at <= HOLD_POWER_SHORT:
            return "power"
        calculated = self._calculated(rt.useful_meter if useful else rt.provided_meter)
        return "power" if rt.charging and calculated is None and device.has(key) else "counter"

    def soc(self, session: Session) -> float | None:
        """Return state of charge of the session's car, for a while also when it is not available.

        For values and estimates only. What starts or stops charging reads the entity itself.
        """
        if (car := self.cars.get(session.car_id or "")) is None:
            return None
        value, seen_at = readings.number(self.hass, car.entities.get("soc")), session.battery.seen_at
        if value is None and seen_at and dt_util.utcnow() - seen_at <= self.manager.telemetry.valid_for(car):
            return session.battery.seen_soc
        return value

    def capacity(self, car: Car) -> float:
        """Return usable battery capacity in kWh, 0 when not known.

        While the entity is not available, its last value applies, then the entered number.
        """
        value = readings.capacity_kwh(self.hass, car) if car.has("battery_capacity") else None
        if value is None and not car.has("battery_capacity"):
            return car.entered_capacity
        return self.store.last_known(car.id, "capacity", value) or car.entered_capacity

    def useful_energy(self, session: Session) -> tuple[float | None, str | None]:
        """Return energy stored in the battery and the way it was determined."""
        if (car := self.cars.get(session.car_id or "")) is None:
            return None, None
        if session.energy.useful.last_value is not None:
            return session.energy.useful.counter, "counter"
        measured = self._measured_by_power(session)
        if measured is not None:
            return measured, "power"
        soc = session.battery.end_soc if session.battery.end_soc is not None else self.soc(session)
        if soc is not None and session.battery.start_soc is not None and (capacity := self.capacity(car)) > 0:
            return max(0.0, (soc - session.battery.start_soc) * capacity / 100), "soc"
        if session.energy.useful.integral > 0:
            return session.energy.useful.integral, "power"
        return None, None

    def _measured_by_power(self, session: Session) -> float | None:
        """Return energy from the power to the battery, None when too much of it is missing or it is wrong.

        A state of charge in whole percents is much less precise. What was provided while the power was not
        known is added with the share measured in the rest of the session.
        """
        stored, provided = session.energy.useful.integral, session.energy.provided.kwh
        if stored <= 0 or provided is None or session.energy.unmeasured > provided / 2:
            return None
        covered = provided - session.energy.unmeasured
        share = self.expected_share(session)
        if covered >= 1:
            low, high = CREDIBLE_POWER_SHARE
            # The counter moves in steps and comes late.
            late = LATE_ENERGY_KWH if session.progress.ended is None else 0.0
            if not covered * low - late <= stored <= covered * high + late:
                return None
            share = min(1.0, stored / covered)
        return stored + session.energy.unmeasured * share

    def expected_share(self, session: Session) -> float:
        """Return the share of energy expected to reach the battery, from history when there is enough of it."""
        share = self.store.usual_share(session.car_id, session.charger_id) if session.car_id else None
        low, high = PLAUSIBLE_EFFICIENCY
        return share if share is not None and low <= share <= high else ASSUMED_EFFICIENCY

    def describe(self, session: Session) -> dict[str, Any]:
        """Return a self-contained record for events and history."""
        car = self.cars.get(session.car_id or "")
        charger = self.chargers.get(session.charger_id)
        useful, source = self.useful_energy(session)
        provided = session.energy.provided.kwh
        return {
            "session_id": session.id,
            "charger_id": session.charger_id,
            "charger": charger.name if charger else None,
            "car_id": session.car_id,
            "car": car.name if car else None,
            "guest": session.guest or bool(charger and self.manager.guests.is_guest(session)),
            "origin": session.origin.value,
            # Names, because a mode may be changed or removed later
            "modes": [mode.name for mode in car.modes if mode.id in session.automatic] if car else [],
            "start": (
                session.progress.began or session.progress.charging_started or session.created
            ).isoformat(),
            "end": session.progress.ended.isoformat() if session.progress.ended else None,
            "end_reason": session.progress.end_reason and session.progress.end_reason.value,
            "charging_minutes": round(session.progress.charging_seconds / 60, 1),
            "start_soc": session.battery.start_soc,
            "start_soc_verified": session.battery.start_soc_verified,
            "end_soc": session.battery.end_soc,
            "end_soc_verified": session.battery.end_soc_verified,
            "target_soc": self.manager.targets.of_session(session),
            "energy_provided": None if provided is None else round(provided, 3),
            "energy_provided_verified": self.manager.accounting.energy_verified(session),
            "energy_useful": None if useful is None else round(useful, 3),
            "energy_useful_source": source,
            "efficiency": efficiency(provided, useful),
        }

    def open_energy(self, device_id: str) -> float:
        """Return energy from the charger in sessions that are not in the totals yet.

        A guest gets it at once only when chosen; a car that is not recognized may still be a known one.
        """
        return sum(
            round(session.energy.provided.kwh or 0, 3)
            for session in (*self.sessions.values(), *self.store.settling)
            if session.progress.charging_started
            and (
                device_id in (session.charger_id, session.car_id)
                or (device_id == GUEST_ID and session.guest and session.car_id is None)
            )
        )


def efficiency(provided: float | None, useful: float | None) -> float | None:
    """Return charging efficiency in percent once there is enough energy to tell."""
    if provided is None or useful is None or provided < 1:
        return None
    if useful > provided:
        # Impossible, so the energy to the battery is only a rough estimate.
        return None
    return round(useful / provided * 100, 1)
