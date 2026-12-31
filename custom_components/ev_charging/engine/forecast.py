# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""How much energy is still needed and when charging ends."""

from __future__ import annotations

from datetime import datetime, timedelta

from homeassistant.util import dt as dt_util

from .. import readings
from ..const import (
    CHARGING_POWER_KW,
    CURRENT_EFFECT,
    FOLLOW_AFTER,
    FULL_USE_SHARE,
    HIDDEN_PERCENT,
    HOLD_VALUE,
    LEAST_NEEDED_KWH,
    MOST_USEFUL_SHARE,
    POWER_NOISE_SHARE,
    SHOWN_TIME_STEP,
    SHOWN_TIME_TOLERANCE,
    VOLTAGE,
    SessionState,
)
from ..session import Session
from .part import Part


class Forecast(Part):
    """Estimate the rest of a session from the newest data there are."""

    def observe(self, session: Session, now: datetime) -> None:
        """Take over new data and count what has been provided since the last ones."""
        self._compare_powers(session)
        battery, estimate = session.battery, session.estimate
        car = self.cars.get(session.car_id or "")
        soc = readings.number(self.hass, car.entities.get("soc")) if car else None
        power = self._power(session, now) if session.state is SessionState.CHARGING else None
        if power and estimate.at and timedelta(0) < now - estimate.at <= HOLD_VALUE:
            provided = power * (now - estimate.at).total_seconds() / 3600
            estimate.since_soc += provided
            estimate.since_energy += provided
        estimate.at = now
        if soc is not None:
            if soc != battery.seen_soc:
                estimate.since_soc = 0.0
            battery.seen_soc, battery.seen_at = soc, now
        if session.energy.provided.kwh != estimate.energy:
            estimate.energy, estimate.since_energy = session.energy.provided.kwh, 0.0
        self._observe_current(session, now)

    def _observe_current(self, session: Session, now: datetime) -> None:
        """Expect another power after the current was changed; the charger may report it much later."""
        charger_id, rt = session.charger_id, self.charger_rt[session.charger_id]
        if (present := self.manager.current.present(charger_id)) is None:
            return
        old, rt.current_set = rt.current_set, present
        if not rt.charging:
            rt.current_changed = None
        elif old and present != old:
            before = self._power(session, now)
            rt.current_changed = None
            if before is None or before < CHARGING_POWER_KW:
                return
            highest = self.manager.phases.kw_per_amp(charger_id)
            if before > old * highest * (1 + POWER_NOISE_SHARE):
                return  # measured with the new current already
            limit = self.manager.current.car_amps(charger_id)
            used, usable = min(old, limit or old), min(present, limit or present)
            if self._uses_all(charger_id, before, used):
                expected = before * usable / used
            else:
                # A car that did not use all it could will not use more.
                expected = min(before, present * highest)
            # Compared with what the charger reports, which may still be from before an earlier change
            reported = self.manager.results.provided_power(charger_id)
            rt.power_before = before if reported is None else reported
            rt.power_expected, rt.current_changed = expected, now

    def _uses_all(self, charger_id: str, power: float, amps: float) -> bool:
        """Return whether a car takes all the current it can. It may use one phase although more are set."""
        if self.manager.phases.present(charger_id) is None:
            return True
        if power >= amps * self.manager.phases.kw_per_amp(charger_id) * FULL_USE_SHARE:
            return True
        return FULL_USE_SHARE <= power / (amps * VOLTAGE / 1000) <= 1 + POWER_NOISE_SHARE

    def _compare_powers(self, session: Session) -> None:
        """Note whether the car stores more than the charger says it provides, which is not possible.

        They are compared only when the car sends a new value. Later the charger may already report another power
        that the car does not know about.
        """
        rt, car = self.charger_rt[session.charger_id], self.cars.get(session.car_id or "")
        power = readings.power_kw(self.hass, car.entities.get("battery_power")) if car else None
        if car is None or power is None or not rt.charging:
            return
        reading = (session.id, power, readings.power_time(self.hass, car))
        if reading != rt.power_compared:
            rt.power_compared = reading
            rt.power_wrong = self._too_much(
                abs(power), self.manager.results.provided_power(session.charger_id)
            )

    @staticmethod
    def _too_much(useful: float | None, provided: float | None) -> bool:
        """Return whether more power reaches the battery than what the charger provides."""
        return bool(
            useful
            and provided is not None
            and useful >= CHARGING_POWER_KW
            and useful > provided * MOST_USEFUL_SHARE
        )

    def _power(self, session: Session, now: datetime) -> float | None:
        """Return the power with which charging will go on."""
        rt, results = self.charger_rt[session.charger_id], self.manager.results
        measured, useful = (
            results.provided_power(session.charger_id),
            results.useful_power(session.charger_id),
        )
        by_car = useful / results.expected_share(session) if useful else None
        wrong = rt.power_wrong and self._too_much(useful, measured) and self._car_is_fresh(session, now)
        if measured is None or wrong:
            measured = by_car
        if rt.current_changed is None or now - rt.current_changed >= CURRENT_EFFECT:
            return measured
        # A wrong power of the charger cannot tell that the current has changed.
        if (
            measured is not None
            and not wrong
            and abs(measured - rt.power_expected) <= abs(measured - rt.power_before)
        ):
            return measured
        # The car may know sooner than the charger.
        car = self.cars.get(session.car_id or "")
        sent = readings.power_time(self.hass, car) if car else None
        if by_car and sent and sent >= rt.current_changed + FOLLOW_AFTER:
            return by_car
        return rt.power_expected

    def _car_is_fresh(self, session: Session, now: datetime) -> bool:
        """Return whether the power sent by the car can still be used."""
        car = self.cars[session.car_id or ""]
        sent = readings.power_time(self.hass, car)
        return sent is not None and now - sent <= self.manager.telemetry.valid_for(car)

    def needed(self, session: Session) -> float | None:
        """Return energy still needed from the charger in kWh.

        Between two readings it goes down by the power, so the expected end does not move with the clock. It is
        never zero before the target is really reached.
        """
        car, soc = self.cars.get(session.car_id or ""), self.manager.results.soc(session)
        needed: float | None = None
        if car and soc is not None and (capacity := self.manager.results.capacity(car)) > 0:
            percent = capacity / 100 / self.manager.results.expected_share(session)
            needed = max(0.0, (self.manager.targets.of_session(session) or 100) - soc) * percent
            if needed:
                needed = max(needed - self._since_soc(session, soc, percent), percent / 10)
        if session.target_energy:
            left = max(0.0, session.target_energy - (session.energy.provided.kwh or 0))
            if left:
                left = max(left - session.estimate.since_energy, min(left, LEAST_NEEDED_KWH))
            needed = left if needed is None else min(needed, left)
        return needed

    def _since_soc(self, session: Session, soc: float, percent: float) -> float:
        """Return energy provided since the state of charge changed, which it does not show."""
        if session.battery.seen_soc != soc:
            return 0.0
        since, now = session.estimate.since_soc, dt_util.utcnow()
        sent = readings.telemetry_time(self.hass, self.cars[session.car_id or ""])
        if sent is None or (power := self._power(session, now)) is None:
            return since
        # When the car sent the state of charge, not much more than one percent could be hidden.
        hours = max(0.0, (now - sent).total_seconds() / 3600)
        return min(since, HIDDEN_PERCENT * percent + power * hours)

    def end(self, session: Session) -> datetime | None:
        """Return the exact expected end, None when it is not known."""
        needed, now = self.needed(session), dt_util.utcnow()
        power = self._power(session, now)
        if needed is None or not power or power < CHARGING_POWER_KW:
            return None
        return now + timedelta(hours=needed / power)

    def shown_end(self, session: Session) -> datetime | None:
        """Return the expected end in steps, which changes only when the exact one has really moved."""
        rt = self.charger_rt[session.charger_id]
        end = self.end(session) if session.state is SessionState.CHARGING else None
        if end is None:
            rt.shown_end = None
            return None
        if rt.shown_end is None or abs(end - rt.shown_end) > SHOWN_TIME_TOLERANCE:
            step = SHOWN_TIME_STEP.total_seconds()
            rt.shown_end = dt_util.utc_from_timestamp(round(end.timestamp() / step) * step)
        return rt.shown_end

    def shown_minutes(self, session: Session) -> int | None:
        """Return the remaining minutes in steps. They have steps of their own, so that they never swing."""
        rt = self.charger_rt[session.charger_id]
        end = self.end(session) if session.state is SessionState.CHARGING else None
        if end is None:
            rt.shown_minutes = None
            return None
        if not self.needed(session):
            return 0
        step = SHOWN_TIME_STEP.total_seconds() / 60
        minutes = (end - dt_util.utcnow()).total_seconds() / 60
        tolerance = SHOWN_TIME_TOLERANCE.total_seconds() / 60
        if rt.shown_minutes is None or abs(minutes - rt.shown_minutes) > tolerance:
            rt.shown_minutes = max(1, round(minutes / step)) * step
        return int(rt.shown_minutes)
