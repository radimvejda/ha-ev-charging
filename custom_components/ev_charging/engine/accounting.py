# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Energy, time and state of charge added to a session."""

from __future__ import annotations

from datetime import datetime

from homeassistant.util import dt as dt_util

from .. import readings
from ..baseline import start_of_growth
from ..const import (
    CHARGING_POWER_KW,
    GROWTH_WINDOW,
    HIGHEST_POWER_KW,
    HISTORY_SEARCH,
    IDENTIFY_WINDOW,
    LATE_SOC,
    ORIGIN_EXTERNAL,
    RECENT_TELEMETRY,
    SETTLE_SHORTEST,
    SETTLE_TIMEOUT,
    SHORT_OUTAGE,
    TELEMETRY_STALE,
)
from ..models import Car, Session
from .part import Part


class Accounting(Part):
    """Measure sessions."""

    def charger_energy(self, charger_id: str) -> float | None:
        """Return the counter of a charger in kWh."""
        return readings.energy_kwh(self.hass, self.chargers[charger_id].entities.get("energy_total"))

    def car_energy(self, car_id: str) -> float | None:
        """Return the counter of energy to the battery in kWh."""
        return readings.energy_kwh(self.hass, self.cars[car_id].entities.get("energy_total"))

    def start_from_rest(self, session: Session, now: datetime) -> None:
        """Begin where the counter and the state of charge were before charging that was noticed late."""
        for car_id, soc in session.snapshots.items():
            idle_soc = self.store.known.get(car_id, {}).get("idle_soc")
            # A bigger difference is from a drive or from other charging.
            if idle_soc is not None and 0 <= soc - idle_soc <= LATE_SOC:
                session.snapshots[car_id] = idle_soc
        idle, value = self.store.idle.get(session.charger_id), self.charger_energy(session.charger_id)
        if idle is None or value is None:
            return
        if idle.grown:
            self._begin_earlier(session, idle.grown, idle.value - idle.base, now)
            session.provided.last_value, session.provided.last_change = idle.value, now
        elif self.charger_rt[session.charger_id].counter_new:
            self.manager.commands.run(self._find_start(session, value), "find the start of charging")

    @staticmethod
    def _begin_earlier(session: Session, began: datetime, energy: float, now: datetime) -> None:
        """Move the start of a session back and add what was delivered since then."""
        session.began = began
        session.provided.counter += energy
        session.charging_seconds += (now - began).total_seconds()

    async def _find_start(self, session: Session, value: float) -> None:
        """Look up the start of charging in the history of Home Assistant, when it is not known otherwise."""
        if "recorder" not in self.hass.config.components:
            return
        # The recorder is optional.
        from homeassistant.components.recorder import get_instance, history  # noqa: PLC0415

        charger_id, now = session.charger_id, session.created
        since = now - HISTORY_SEARCH
        if (last := self.store.last("charger_id", charger_id)) and (
            end := dt_util.parse_datetime(last["end"])
        ):
            since = max(since, end)
        entity_id = self.chargers[charger_id].entities["energy_total"]
        found = await get_instance(self.hass).async_add_executor_job(
            history.state_changes_during_period, self.hass, since, now, entity_id
        )
        points = [
            (max(state.last_changed, since), readings.recorded_energy_kwh(state))
            for state in found.get(entity_id, [])
        ]
        start = start_of_growth(points, now)
        if start is None or session.began or session not in (*self.sessions.values(), *self.store.settling):
            return
        began, base = start
        if 0 < value - base <= HIGHEST_POWER_KW * (now - began + GROWTH_WINDOW).total_seconds() / 3600:
            self._begin_earlier(session, began, value - base, now)
            self.store.save()
            self.manager.evaluate(dt_util.utcnow())

    def add(self, session: Session, now: datetime) -> None:
        """Add energy, time and state of charge to a session."""
        charger = self.chargers[session.charger_id]
        rt = self.charger_rt[session.charger_id]
        before = session.provided.kwh or 0.0
        session.provided.add_counter(self._counter_of(session, now), now)
        if session.ended is None:
            session.provided.add_power(
                readings.power_kw(self.hass, charger.entities.get("power")) if rt.charging else None, now
            )
            if rt.charging and session.accounted_at:
                seconds = (now - session.accounted_at).total_seconds()
                if 0 < seconds <= 120:
                    session.charging_seconds += seconds
            session.accounted_at = now
        if (car := self.cars.get(session.car_id or "")) is None:
            return
        session.useful.add_counter(self.car_energy(car.id), now)
        if session.ended is None:
            if rt.charging:
                rt.useful_meter.add(self.car_energy(car.id), now)
            covered = session.useful.add_power(self._charging_power(car, now) if rt.charging else None, now)
            if rt.charging and not covered:
                session.unmeasured += max(0.0, (session.provided.kwh or 0.0) - before)
        if not session.start_soc_verified and session.ended is None:
            soc = readings.number(self.hass, car.entities.get("soc"))
            updated = readings.telemetry_time(self.hass, car)
            # Accept a slightly late first reading: a few minutes change SOC by about 1 %.
            if (
                soc is not None
                and updated
                and updated >= session.created - RECENT_TELEMETRY
                and (session.start_soc is None or (session.provided.kwh or 0) < 0.5)
                and now - (session.charging_started or now) <= IDENTIFY_WINDOW
            ):
                before = session.start_soc
                if session.origin != ORIGIN_EXTERNAL or before is None or not 0 <= soc - before <= LATE_SOC:
                    session.start_soc = soc
                session.start_soc_verified = True
            elif session.start_soc is None:
                session.start_soc = session.snapshots.get(car.id, soc)

    def _counter_of(self, session: Session, now: datetime) -> float | None:
        """Return the counter of the charger to count, None while it is not known whether it can be counted.

        A charger can be unplugged, used elsewhere and returned. What it delivered meanwhile is counted only
        when it is still charging, or when the car confirms that it stayed connected.
        """
        value = self.charger_energy(session.charger_id)
        if value is None:
            if session.provided.last_value is not None:
                session.lost_at = session.lost_at or now
                session.returned_at = None
            return None
        if session.lost_at is None:
            return value
        session.returned_at = session.returned_at or now
        if session.returned_at - session.lost_at < SHORT_OUTAGE:
            counted: bool | None = True
        elif value == session.provided.last_value:
            # The first value after a return may still be old.
            counted = True if now - session.returned_at >= GROWTH_WINDOW else None
        else:
            counted = self._stayed(session, session.lost_at, session.returned_at, now)
        if counted is None:
            return None
        if not counted:
            session.provided.last_value, session.provided.last_change = value, now
            session.energy_doubtful = True
            if session.ended and session.end_reason in ("switched_off", "complete", "idle"):
                session.end_reason = "connection_lost"  # nobody saw the real end
        session.lost_at = session.returned_at = None
        return value

    def _stayed(self, session: Session, lost: datetime, returned: datetime, now: datetime) -> bool | None:
        """Return whether a charger that was not available has charged the same car, None until it is known."""
        charger, waited = self.chargers[session.charger_id], now - returned
        charging = readings.charger_charging(self.hass, charger)
        if charging is None and not charger.has("state", "power", "current"):
            charging = self.charger_rt[charger.id].charging
        if charging:
            return True
        if waited < SETTLE_SHORTEST:
            return None  # the entities do not return all at once
        if (car := self.cars.get(session.car_id or "")) is None or not car.has("plugged_in"):
            return False
        sent = readings.telemetry_time(self.hass, car)
        if sent is None or sent < returned:
            self.manager.telemetry.poll(car.id, now)
            return None if waited < SETTLE_TIMEOUT else False
        unplugged = self.car_rt[car.id].unplugged_at
        return (
            readings.car_plugged(self.hass, car) is True
            and (unplugged is None or unplugged < lost)
            and not readings.car_away(self.hass, car, charger)
        )

    def _charging_power(self, car: Car, now: datetime) -> float | None:
        """Return the power to the battery while the charger is charging, None when the car has not sent it.

        Cars often send data with a delay, so a value from before the start still says that nothing goes on.
        """
        power = readings.power_kw(self.hass, car.entities.get("battery_power"))
        if power is None or abs(power) < CHARGING_POWER_KW:
            return None
        updated = readings.power_time(self.hass, car)
        return None if updated and now - updated > TELEMETRY_STALE else power

    def energy_verified(self, session: Session) -> bool:
        """Return whether the charger reported its counter after the end."""
        if session.energy_doubtful or session.lost_at:
            return False
        charger = self.chargers.get(session.charger_id)
        if charger is None or not charger.has("energy_total"):
            return charger is not None
        state = readings.state_of(self.hass, charger.entities["energy_total"])
        return bool(state and session.quiet_since and state.last_reported > session.quiet_since)
