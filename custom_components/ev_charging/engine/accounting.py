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
    COUNTER_LIVE,
    EFFICIENCY_LEAST_BY_SOC_KWH,
    EFFICIENCY_LEAST_KWH,
    GROWTH_WINDOW,
    HIGHEST_POWER_KW,
    HISTORY_SEARCH,
    IDENTIFY_WINDOW,
    LATE_SOC,
    RECENT_TELEMETRY,
    SAME_READING,
    SETTLE_SHORTEST,
    SETTLE_TIMEOUT,
    SHORT_OUTAGE,
    TELEMETRY_STALE,
    EndReason,
    Origin,
)
from ..metering import Comparison
from ..models import Car
from ..session import Session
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
        for car_id, soc in session.battery.snapshots.items():
            idle_soc = self.store.known.get(car_id, {}).get("idle_soc")
            # A bigger difference is from a drive or from other charging.
            if idle_soc is not None and 0 <= soc - idle_soc <= LATE_SOC:
                session.battery.snapshots[car_id] = idle_soc
        idle, value = self.store.idle.get(session.charger_id), self.charger_energy(session.charger_id)
        if idle is None or value is None:
            return
        if idle.grown:
            self._begin_earlier(session, idle.grown, idle.value - idle.base, now)
            session.energy.provided.last_value, session.energy.provided.last_change = idle.value, now
        elif self.charger_rt[session.charger_id].counter_new:
            self.manager.commands.run(self._find_start(session, value), "find the start of charging")

    @staticmethod
    def _begin_earlier(session: Session, began: datetime, energy: float, now: datetime) -> None:
        """Move the start of a session back and add what was delivered since then."""
        session.progress.began = began
        session.energy.provided.counter += energy
        session.energy.comparison = Comparison()
        session.progress.charging_seconds += (now - began).total_seconds()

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
        if (
            start is None
            or session.progress.began
            or session not in (*self.sessions.values(), *self.store.settling)
        ):
            return
        began, base = start
        if 0 < value - base <= HIGHEST_POWER_KW * (now - began + GROWTH_WINDOW).total_seconds() / 3600:
            self._begin_earlier(session, began, value - base, now)
            self.store.save()
            self.manager.evaluate(dt_util.utcnow())

    def add(self, session: Session, now: datetime) -> None:
        """Add energy, time and state of charge to a session."""
        rt = self.charger_rt[session.charger_id]
        before = session.energy.provided.kwh or 0.0
        session.energy.provided.add_counter(self._counter_of(session, now), now)
        charging = rt.charging and not self.manager.closing.outdated(session)
        if session.progress.ended is None:
            session.energy.provided.add_power(
                self.manager.results.reported_power(session.charger_id) if charging else None, now
            )
            if charging and session.progress.accounted_at:
                seconds = (now - session.progress.accounted_at).total_seconds()
                if 0 < seconds <= 120:
                    session.progress.charging_seconds += seconds
            session.progress.accounted_at = now
        if (car := self.cars.get(session.car_id or "")) is None:
            return
        session.energy.useful.add_counter(self.car_energy(car.id), now)
        if session.progress.ended is None:
            if rt.charging:
                rt.useful_meter.add(self.car_energy(car.id), now)
            covered = session.energy.useful.add_power(
                self._charging_power(car, now) if charging else None, now
            )
            if charging and not covered:
                session.energy.unmeasured += max(0.0, (session.energy.provided.kwh or 0.0) - before)
        self._compare(session, car, now)
        if not session.battery.start_soc_verified and session.progress.ended is None:
            soc = readings.number(self.hass, car.entities.get("soc"))
            updated = readings.telemetry_time(self.hass, car)
            # Accept a slightly late first reading: a few minutes change SOC by about 1 %.
            if (
                soc is not None
                and updated
                and updated >= session.created - RECENT_TELEMETRY
                and (session.battery.start_soc is None or (session.energy.provided.kwh or 0) < 0.5)
                and now - (session.progress.charging_started or now) <= IDENTIFY_WINDOW
            ):
                first = session.battery.start_soc
                if session.origin != Origin.EXTERNAL or first is None or not 0 <= soc - first <= LATE_SOC:
                    session.battery.start_soc = soc
                session.battery.start_soc_verified = True
            elif session.battery.start_soc is None:
                session.battery.start_soc = session.battery.snapshots.get(car.id, soc)

    def _compare(self, session: Session, car: Car, now: datetime) -> None:
        """Measure the efficiency while charging."""
        energy, comparison = session.energy.provided, session.energy.comparison
        if session.progress.stopping_at or session.progress.ended:
            return
        if not self.charger_rt[session.charger_id].charging:
            comparison.interrupt()
            return
        source = self.manager.results.useful_energy(session)[1]
        provided_at = energy.last_change if energy.by_counter else energy.last_power_at
        if source is None or energy.kwh is None or provided_at is None:
            return
        comparison.use(f"{source}, {'counter' if energy.by_counter else 'power'}")
        self._add_stored(session, car, source, now)
        comparison.provided.add_value(provided_at, energy.kwh, now)
        comparison.update(EFFICIENCY_LEAST_BY_SOC_KWH if source == "soc" else EFFICIENCY_LEAST_KWH)

    def _add_stored(self, session: Session, car: Car, source: str, now: datetime) -> None:
        """Add a reading of the car to the comparison, with the time when the car measured it."""
        comparison, stored = session.energy.comparison, session.energy.comparison.stored
        if source == "power":
            power = readings.power_kw(self.hass, car.entities.get("battery_power"))
            at = readings.power_time(self.hass, car)
            # Until charging runs, the last power says nothing about it.
            if power is None or at is None or (not stored.points and abs(power) < CHARGING_POWER_KW):
                return
            if stored.points and at - stored.points[-1].at > self.manager.telemetry.valid_for(car):
                comparison.interrupt()
            comparison.stored.add_power(at, abs(power), now)
            return
        at = readings.telemetry_time(self.hass, car) if car.has("telemetry") else now
        if source == "counter":
            value: float | None = session.energy.useful.counter
        else:
            soc = readings.number(self.hass, car.entities.get("soc"))
            value = None if soc is None else soc * self.manager.results.capacity(car) / 100
        if at is not None and value is not None:
            stored.add_value(at, value, now)

    def _counter_of(self, session: Session, now: datetime) -> float | None:
        """Return the counter of the charger to count, None while it is not known whether it can be counted.

        A charger can be unplugged, used elsewhere and returned. What it delivered meanwhile is counted only
        when it is still charging, or when the car confirms that it stayed connected.
        """
        value = self.charger_energy(session.charger_id)
        if value is None:
            if session.energy.provided.last_value is not None:
                session.energy.lost_at = session.energy.lost_at or now
                session.energy.returned_at = None
            return None
        if session.energy.lost_at is None:
            return value
        session.energy.returned_at = session.energy.returned_at or now
        if session.energy.returned_at - session.energy.lost_at < SHORT_OUTAGE:
            counted: bool | None = True
        elif value == session.energy.provided.last_value:
            # The first value after a return may still be old.
            counted = True if now - session.energy.returned_at >= GROWTH_WINDOW else None
        else:
            counted = self._stayed(session, session.energy.lost_at, session.energy.returned_at, now)
        if counted is None:
            return None
        if not counted:
            session.energy.provided.last_value, session.energy.provided.last_change = value, now
            session.energy.doubtful = True
            if session.progress.ended and session.progress.end_reason in (
                EndReason.SWITCHED_OFF,
                EndReason.COMPLETE,
                EndReason.IDLE,
            ):
                session.progress.end_reason = EndReason.CONNECTION_LOST  # nobody saw the real end
        session.energy.lost_at = session.energy.returned_at = None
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

    def counted_to_the_end(self, session: Session) -> bool:
        """Return whether the last value of the counter came right before the end, so that no other will come.

        The charger itself has to report that it does not charge. Its counter came together with that, or it was
        moving live until then. A counter that comes once in several minutes proves nothing.
        """
        provided, since = session.energy.provided, session.progress.quiet_since
        if (last := provided.last_change) is None or since is None or last > since:
            return False
        if readings.charger_charging(self.hass, self.chargers[session.charger_id]) is not False:
            return False
        if since - last <= SAME_READING:
            return True
        previous = provided.previous_change
        return previous is not None and since - last <= COUNTER_LIVE and last - previous <= COUNTER_LIVE

    def energy_verified(self, session: Session) -> bool:
        """Return whether the charger reported its counter after the end."""
        if session.energy.doubtful or session.energy.lost_at:
            return False
        charger = self.chargers.get(session.charger_id)
        if charger is None or not charger.has("energy_total"):
            return charger is not None
        state = readings.state_of(self.hass, charger.entities["energy_total"])
        since = session.progress.quiet_since
        if state is None or since is None:
            return False
        if self.counted_to_the_end(session):
            return True
        refreshed = self.charger_rt[charger.id].refreshed_at
        if refreshed and refreshed > since:
            # Our own request may have only written the old value again.
            return state.last_changed > since
        return state.last_reported > since
