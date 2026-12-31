# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Sessions that have ended and wait for the last data before they go to the history."""

from __future__ import annotations

from datetime import datetime

from .. import readings
from ..const import (
    CLEAR_TIMEOUT,
    COUNTER_SETTLED,
    EVENT_SESSION_FINISHED,
    EVENT_STOP_REQUIRED,
    SETTLE_SHORTEST,
    SETTLE_TIMEOUT,
    SessionState,
)
from ..session import Session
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
        # The charger may report charging for a while; do not take it for another start.
        rt.clear_until = now + CLEAR_TIMEOUT if rt.charging else None

    def _stop_confirmed(self, session: Session, now: datetime) -> bool:
        """Return whether the charger or the car says that charging has stopped."""
        rt, asked = self.charger_rt[session.charger_id], session.progress.stopping_at or now
        if not rt.charging or self.manager.observer.disconnected(session.charger_id, now):
            return True
        if rt.enabled_at and rt.enabled_at > asked:
            return True  # turned off and on again
        if rt.enabled is False and now - asked >= CLEAR_TIMEOUT:
            return True  # an entity that did not notice it
        if (car := self.cars.get(session.car_id or "")) is None or not car.has("charging"):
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
                if not self._stop_confirmed(session, now):
                    self._repeat_car_stop(session, now)
                    continue
                at, asked = self.charger_rt[session.charger_id].enabled_at, session.progress.stopping_at
                restarted = at and asked and at > asked
                self.charging_ended(session, now)
                if restarted:
                    self.charger_rt[session.charger_id].clear_until = None
                if session.car_id:
                    self.manager.telemetry.poll(session.car_id, now, force=True)
                self.store.save()
            if session.progress.charging_started is None or self._data_complete(session, now):
                self._finish(session, now)
            elif session.car_id:
                self.manager.telemetry.poll(session.car_id, now)

    def _data_complete(self, session: Session, now: datetime) -> bool:
        """Return whether both the car and the charger sent data after the end, or it took too long."""
        ended = session.progress.ended or now
        since = session.progress.quiet_since or ended
        if now - ended < SETTLE_SHORTEST:
            return False
        if session.energy.lost_at and session.energy.returned_at:
            return False  # decided soon
        if now - since >= SETTLE_TIMEOUT:
            return True
        car, provided = self.cars.get(session.car_id or ""), session.energy.provided
        if car and car.has("soc") and not ((at := readings.telemetry_time(self.hass, car)) and at > since):
            return False
        if not self.chargers[session.charger_id].has("energy_total"):
            return True
        # A repeated value may be only another entity of the device, so a change is needed.
        return bool(
            provided.last_change
            and provided.last_change > since
            and now - provided.last_change >= COUNTER_SETTLED
        )

    def finish_previous(self, charger_id: str, now: datetime) -> None:
        """Close ended sessions of a charger because it charges again."""
        for old in list(self.store.settling):
            if old.charger_id == charger_id:
                self.manager.accounting.add(old, now)
                self._finish(old, now)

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
        record = self.manager.results.describe(session)
        self.store.add_history(record)
        self.hass.bus.async_fire(EVENT_SESSION_FINISHED, record)
        self.manager.notifier.finished(record)
