# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Sessions that have ended and wait for the last data before they go to the history."""

from __future__ import annotations

from datetime import datetime

from homeassistant.helpers.issue_registry import IssueSeverity

from .. import readings
from ..const import (
    CHARGING_POWER_KW,
    CLEAR_TIMEOUT,
    COUNTER_SETTLED,
    EVENT_SESSION_FINISHED,
    EVENT_STOP_REQUIRED,
    REFRESH_EVERY,
    SETTLE_SHORTEST,
    SETTLE_TIMEOUT,
    SHORT_OUTAGE,
    WRONG_ENERGY_KWH,
    WRONG_ENERGY_SHARE,
    SessionState,
)
from ..session import Session
from . import issues
from .part import Part


class Closing(Part):
    """Close ended sessions."""

    @property
    def finishing(self) -> list[Session]:
        """Return sessions that have ended and are not in the history yet."""
        return [
            session
            for session in self.store.settling
            if session.progress.charging_started or session.state is SessionState.STOPPING
        ]

    def finishing_at(self, charger_id: str) -> list[Session]:
        """Return ended sessions of a charger that are not in the history yet."""
        return [session for session in self.finishing if session.charger_id == charger_id]

    def stopping_at(self, charger_id: str) -> list[Session]:
        """Return sessions that were asked to stop and nobody has confirmed it."""
        return [old for old in self.finishing_at(charger_id) if old.state is SessionState.STOPPING]

    def active(self, charger_id: str) -> bool:
        """Return whether a session is running at a charger or its charging has not stopped yet."""
        return charger_id in self.sessions or bool(self.stopping_at(charger_id))

    def charging_ended(self, session: Session, now: datetime, idle_since: datetime | None = None) -> None:
        """Note the end of charging; the last data are still on the way."""
        rt = self.charger_rt[session.charger_id]
        session.state = SessionState.SETTLING
        session.progress.ended = now
        session.progress.quiet_since = idle_since or now
        # The charger may report charging for long after; do not take it for another start.
        if rt.charging:
            self.manager.leftover.expect(session.charger_id, now)
        else:
            rt.stale_since = None

    def _off_since(self, session: Session) -> datetime | None:
        """Return when the switch turned off after the command to stop."""
        rt, asked = self.charger_rt[session.charger_id], session.progress.stopping_at
        if asked is None or rt.enabled is not False:
            return None
        return max(asked, rt.disabled_at or asked)

    def outdated(self, session: Session) -> bool:
        """Return whether reported charging is older than the moment the switch turned off.

        An unchanged value may be written again without any news from the charger.
        """
        if session.state is not SessionState.STOPPING or (off := self._off_since(session)) is None:
            return False
        entities = self.chargers[session.charger_id].entities
        states = [readings.state_of(self.hass, entities.get(key)) for key in ("state", "power", "current")]
        return not any(state and state.last_changed > off for state in states)

    def _stop_confirmed(self, session: Session, now: datetime) -> bool:
        """Return whether the charger or the car says that charging has stopped."""
        rt, asked = self.charger_rt[session.charger_id], session.progress.stopping_at or now
        if not rt.charging or self.manager.observer.disconnected(session.charger_id, now):
            return True
        if rt.enabled_at and rt.enabled_at > asked:
            return True  # turned off and on again
        if self._car_stopped(session, asked):
            return True
        if rt.enabled is False and now - asked >= CLEAR_TIMEOUT:
            # An entity that did not notice it, unless energy still flows.
            changed = session.energy.provided.last_change
            return not (changed and changed > asked and now - changed < COUNTER_SETTLED)
        return False

    def _car_stopped(self, session: Session, asked: datetime) -> bool:
        """Return whether the car says that charging has stopped after a command."""
        if (car := self.cars.get(session.car_id or "")) is None:
            return False
        # The power may drop long before the car or the charger reports another state.
        power = readings.power_kw(self.hass, car.entities.get("battery_power"))
        if power is not None and abs(power) < CHARGING_POWER_KW:
            state = readings.state_of(self.hass, car.entities["battery_power"])
            if state and state.last_changed > asked:
                return True
        if not car.has("charging"):
            return False
        car_rt, sent = self.car_rt[car.id], readings.telemetry_time(self.hass, car)
        # A slow car may not have noticed yet that charging started.
        return car_rt.charging is False and bool(
            (car_rt.charging_since and car_rt.charging_since > asked) or (sent and sent > asked)
        )

    def _repeat_car_stop(self, session: Session, now: datetime) -> None:
        """Ask the car again when only the car can stop charging, and tell the user."""
        car, last = (
            self.cars.get(session.car_id or ""),
            session.sent.stop_repeated or session.progress.stopping_at or now,
        )
        if (
            car is None
            or not car.has("stop_button")
            or self.chargers[session.charger_id].can_stop
            or now - last < CLEAR_TIMEOUT
        ):
            return
        session.sent.stop_repeated = now
        self.manager.commands.press_car(car, "stop_button")
        if not session.sent.stop_announced:
            session.sent.stop_announced = True
            self.hass.bus.async_fire(
                EVENT_STOP_REQUIRED,
                self.manager.results.describe(session) | {"reason": session.progress.end_reason},
            )

    def update(self, now: datetime) -> None:
        """Wait for the end of charging and for final readings before a session goes to the history."""
        for session in list(self.store.settling):
            if session.charger_id not in self.chargers:
                self._finish(session, now)
                continue
            self.manager.accounting.add(session, now)
            if session.state is SessionState.STOPPING:
                self.manager.telemetry.refresh_charger(session.charger_id, now, REFRESH_EVERY)
                if not self._stop_confirmed(session, now):
                    if session.car_id:
                        self.manager.telemetry.poll(session.car_id, now)
                    self._repeat_car_stop(session, now)
                    continue
                at, asked = self.charger_rt[session.charger_id].enabled_at, session.progress.stopping_at
                restarted = at and asked and at > asked
                outdated = self.charger_rt[session.charger_id].charging and self.outdated(session)
                self.charging_ended(session, now)
                if outdated and (off := self._off_since(session)):
                    session.progress.ended = session.progress.quiet_since = off
                if restarted:
                    self.charger_rt[session.charger_id].stale_since = None
                if session.car_id:
                    self.manager.telemetry.poll(session.car_id, now, force=True)
                self.store.save()
            if session.progress.charging_started is None or self._data_complete(session, now):
                self._finish(session, now)
                continue
            if self.charger_rt[session.charger_id].stale_since:
                self.manager.telemetry.refresh_charger(session.charger_id, now, REFRESH_EVERY)
            if session.car_id:
                self.manager.telemetry.poll(session.car_id, now)

    def _data_complete(self, session: Session, now: datetime) -> bool:
        """Return whether both the car and the charger sent data after the end, or it took too long.

        A charger that still reports charging sends data from before the end. The final ones will come, so
        there is no limit for them unless the connection is lost.
        """
        ended = session.progress.ended or now
        since = session.progress.quiet_since or ended
        if now - ended < SETTLE_SHORTEST:
            return False
        if session.energy.lost_at and session.energy.returned_at:
            return False  # decided soon
        rt, counted = (
            self.charger_rt[session.charger_id],
            self.chargers[session.charger_id].has("energy_total"),
        )
        if counted and rt.stale_since:
            lost = (session.energy.lost_at, rt.silent_since)
            return any(at and now - at >= SHORT_OUTAGE for at in lost)
        reported = counter_since = since
        if counted and rt.charging is False and rt.charging_since and rt.charging_since > since:
            # The charger has reported the end only now. Its counter comes with it or a moment later.
            if now - rt.charging_since < COUNTER_SETTLED:
                return False
            reported = rt.charging_since
            counter_since = max(since, reported - COUNTER_SETTLED)
        if now - reported >= SETTLE_TIMEOUT:
            return True
        car, provided = self.cars.get(session.car_id or ""), session.energy.provided
        if car and car.has("soc") and not ((at := readings.telemetry_time(self.hass, car)) and at > since):
            return False
        if not counted:
            return True
        # A repeated value may be only another entity of the device, so a change is needed.
        return bool(
            provided.last_change
            and (provided.last_change > counter_since or self.manager.accounting.counted_to_the_end(session))
            and now - provided.last_change >= COUNTER_SETTLED
        )

    def finish_previous(self, charger_id: str, now: datetime) -> None:
        """Close ended sessions of a charger because it charges again."""
        for old in list(self.store.settling):
            if old.charger_id == charger_id:
                self.manager.accounting.add(old, now)
                self._finish(old, now)

    def _check_energy(self, session: Session) -> None:
        """Report a charger that says it provided less than the car stored, which is not possible."""
        useful, provided = session.energy.useful, session.energy.provided.kwh
        stored = useful.counter if useful.last_value is not None else useful.integral
        charger = self.chargers.get(session.charger_id)
        if charger is None or provided is None or not self.manager.accounting.energy_verified(session):
            return
        if stored > provided * WRONG_ENERGY_SHARE + WRONG_ENERGY_KWH:
            issues.report(
                self.hass,
                charger,
                "energy_too_low",
                IssueSeverity.WARNING,
                provided=f"{provided:.1f}",
                stored=f"{stored:.1f}",
            )
        elif stored > WRONG_ENERGY_KWH:
            issues.clear(self.hass, charger.id, "energy_too_low")

    def _finish(self, session: Session, now: datetime) -> None:
        """Write a session to the history. One in which nothing was charged is dropped."""
        self.store.settling.remove(session)
        session.progress.ended = session.progress.ended or now
        session.progress.quiet_since = session.progress.quiet_since or session.progress.ended
        if car := self.cars.get(session.car_id or ""):
            session.battery.end_soc = readings.number(self.hass, car.entities.get("soc"))
            updated = readings.telemetry_time(self.hass, car)
            session.battery.end_soc_verified = bool(updated and updated > session.progress.quiet_since)
        if session.progress.charging_started is None:
            self.store.save()
            return
        self._check_energy(session)
        record = self.manager.results.describe(session)
        self.store.add_history(record)
        self.hass.bus.async_fire(EVENT_SESSION_FINISHED, record)
        self.manager.notifier.finished(record)
