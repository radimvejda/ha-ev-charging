# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Which car is at which charger: automatic matching and the choice of the user."""

from __future__ import annotations

from datetime import datetime, timedelta
import logging

from homeassistant.core import callback
from homeassistant.util import dt as dt_util

from .. import readings
from ..const import (
    CAR_LEFT_DELAY,
    IDENTIFY_LONG_WINDOW,
    IDENTIFY_WINDOW,
    TELEMETRY_SETTLE,
    AssignMode,
    EndReason,
    Origin,
    SessionState,
)
from ..errors import charger_error, user_error
from ..matching import CarEvidence, ChargerEvidence, match
from ..models import Car, Charger
from ..power import SETTLED_AFTER, PowerEvidence, match_power
from ..session import Session
from .part import Part

_LOGGER = logging.getLogger(__name__)


class Matcher(Part):
    """Assign cars to chargers."""

    def release(self, charger_id: str, now: datetime) -> None:
        """End the assignment, and the session with it, when the cable was disconnected."""
        disconnected = self.manager.observer.disconnected(charger_id, now)
        if not disconnected and not self._car_left(charger_id, now):
            return
        session = self.sessions.get(charger_id)
        if session and session.state is not SessionState.PREPARING:
            self.manager.lifecycle.end(
                session, EndReason.DISCONNECTED if disconnected else EndReason.CAR_CHANGED, now
            )
            if not disconnected:
                # The cable is in another car, which may already be charging.
                self.charger_rt[charger_id].stale_since = None
        if disconnected and charger_id in self.store.owned and charger_id not in self.store.stopping:
            self.manager.commands.stop_charger(charger_id, now)
        if disconnected:
            self.manager.guests.forget_refusal(charger_id)
        if assignment := self.store.assignments.pop(charger_id, None):
            if assignment.get("car"):
                self.manager.automatic.unplugged(assignment["car"])
            self.store.save()

    def _car_left(self, charger_id: str, now: datetime) -> bool:
        """Return whether the assigned car says it was unplugged from this charger."""
        car_id = self.manager.assigned_car(charger_id)
        if car_id is None:
            return False
        car_rt, rt = self.car_rt[car_id], self.charger_rt[charger_id]
        since = dt_util.parse_datetime(self.store.assignments[charger_id].get("since") or "")
        if car_rt.unplugged_at is None or (since and car_rt.unplugged_at < since):
            return False
        if readings.charger_connected(self.hass, self.chargers[charger_id]) is None and not rt.charging:
            return True
        return now - car_rt.unplugged_at >= CAR_LEFT_DELAY

    def identify(self, now: datetime) -> None:
        """Assign cars that clearly belong to chargers without one, by the time of events or by power."""
        for rt in self.charger_rt.values():
            rt.comparing = False
        chargers = [
            self._charger_evidence(charger)
            for charger in self.chargers.values()
            if charger.id not in self.store.assignments
        ]
        if not any(charger.occupied for charger in chargers):
            return
        cars = [self._car_evidence(self.cars[car_id]) for car_id in self.manager.unassigned_cars()]
        found = match(cars, chargers, only_car=len(self.cars) == 1, now=now)
        found |= self._identify_by_power(
            [car for car in cars if car.id not in found.values()],
            [charger for charger in chargers if charger.id not in found],
            now,
        )
        for charger_id, car_id in found.items():
            if self.manager.faults.preventing(charger_id, car_id):
                continue
            _LOGGER.debug("Matched %s to %s", self.cars[car_id].name, self.chargers[charger_id].name)
            self.assign(charger_id, car_id, AssignMode.AUTO)

    def _charger_evidence(self, charger: Charger) -> ChargerEvidence:
        """Return what is known about a charger without a car."""
        rt, in_session = self.charger_rt[charger.id], charger.id in self.sessions
        # Without a connection entity only a running session proves a car.
        connected = (
            readings.charger_connected(self.hass, charger) if charger.has("connection") else in_session
        )
        return ChargerEvidence(
            id=charger.id,
            connected=connected,
            charging=rt.charging if in_session else None,
            reported=readings.charger_charging(self.hass, charger),
            connected_at=rt.connected_at,
            charging_at=rt.charging_at,
            reported_since=rt.charging_since,
            response=charger.response,
            guest_allowed=charger.guest_allowed,
        )

    def _car_evidence(self, car: Car) -> CarEvidence:
        """Return what is known about a car that is not on any charger."""
        rt, chargers = self.car_rt[car.id], self.chargers.values()
        return CarEvidence(
            id=car.id,
            plugged=rt.plugged,
            charging=rt.charging,
            away_from=frozenset(c.id for c in chargers if readings.car_away(self.hass, car, c)),
            present_at=frozenset(c.id for c in chargers if readings.car_present(self.hass, car, c)),
            plugged_at=rt.plugged_at,
            charging_at=rt.charging_at,
            charging_since=rt.charging_since,
            telemetry_at=readings.telemetry_time(self.hass, car),
            has_signals=car.has("plugged_in", "charging"),
            response=car.response,
        )

    def _identify_by_power(
        self, cars: list[CarEvidence], chargers: list[ChargerEvidence], now: datetime
    ) -> dict[str, str]:
        """Compare power of cars and chargers that the time of events did not match."""
        if not cars or not any(charger.charging for charger in chargers):
            return {}
        power = {
            car.id: PowerEvidence(
                trace=self.car_rt[car.id].trace
                if self.cars[car.id].has("battery_power", "energy_total")
                else None
            )
            for car in cars
        }
        for charger in chargers:
            device, rt = self.chargers[charger.id], self.charger_rt[charger.id]
            limit = readings.state_of(self.hass, device.entities.get("current_limit"))
            phases = readings.state_of(self.hass, device.entities.get("phases"))
            changes = [
                at
                for at in (rt.charging_since, limit and limit.last_changed, phases and phases.last_changed)
                if at
            ]
            power[charger.id] = PowerEvidence(
                trace=rt.trace if device.measures_energy else None,
                settled_at=max(changes) + SETTLED_AFTER if changes else None,
            )
        shares = {
            (car.id, charger.id): share
            for car in cars
            for charger in chargers
            if (share := self.store.usual_share(car.id, charger.id)) is not None
        }
        found, waiting = match_power(cars, chargers, power, shares, now)
        for charger_id in waiting:
            self.charger_rt[charger_id].comparing = True
        return found

    def window(self, charger_id: str) -> timedelta:
        """Return how long to look for the car after something happened at the charger."""
        rt = self.charger_rt[charger_id]
        slowest = [device.response for device in (self.chargers[charger_id], *self.cars.values())]
        if rt.comparing or rt.awaiting:
            slowest.append(IDENTIFY_LONG_WINDOW)
        return max(IDENTIFY_WINDOW, *slowest)

    def await_data(self, session: Session, now: datetime) -> None:
        """Note whether a car that may be the one has sent nothing since charging started."""
        rt = self.charger_rt[session.charger_id]
        started = session.progress.charging_started
        if started is None or not self.recognizing(session):
            rt.awaiting, rt.awaited_at = False, None
            return
        charger = self.chargers[session.charger_id]
        if any(
            car.has("telemetry", "soc")
            and car.has("plugged_in", "charging", "battery_power", "energy_total")
            and not readings.car_away(self.hass, car, charger)
            and ((sent := readings.telemetry_time(self.hass, car)) is None or sent < started)
            for car in (self.cars[car_id] for car_id in self.manager.unassigned_cars())
        ):
            rt.awaited_at = now
        rt.awaiting = rt.awaited_at is not None and now - rt.awaited_at < TELEMETRY_SETTLE

    def _own_start(self, car_id: str, at: datetime) -> bool:
        """Return whether charging that began at a time was started by the button of the car from here."""
        requested = self.car_rt[car_id].start_requested
        window = max(IDENTIFY_WINDOW, self.cars[car_id].response)
        return requested is not None and requested <= at <= requested + window

    def own_start_expected(self, at: datetime) -> bool:
        """Return whether a car without a known charger was just asked to start."""
        return any(
            self.manager.car_charger(car_id) is None and self._own_start(car_id, at) for car_id in self.cars
        )

    def started_outside(self, session: Session, now: datetime) -> bool:
        """Return whether a session was started elsewhere, once it is certain."""
        if session.origin != Origin.EXTERNAL:
            return False
        return not (
            session.car_id is None
            and now - session.created < IDENTIFY_WINDOW
            and self.own_start_expected(session.created)
        )

    def recognizing(self, session: Session) -> bool:
        """Return whether charging is valid only once its car is recognized."""
        return (
            session.car_id is None
            and not session.guest
            and not self.chargers[session.charger_id].guest_allowed
        )

    def assign(self, charger_id: str, car_id: str | None, mode: AssignMode) -> None:
        """Put a car or a guest on a charger, also in its running session."""
        self.store.assignments[charger_id] = {
            "car": car_id,
            "mode": mode.value,
            "since": dt_util.utcnow().isoformat(),
        }
        self.manager.guests.forget_refusal(charger_id)
        if session := self.sessions.get(charger_id):
            self.set_session_car(session, car_id)
        self.store.save()

    def set_session_car(self, session: Session, car_id: str | None) -> None:
        """Give a session its car, with everything that was remembered about it since the start."""
        if session.car_id == car_id and car_id is not None:
            return
        session.car_id = car_id
        if session.sent.guest_refused:
            session.sent.guest_refused = session.sent.stop_announced = False
        session.guest = self.manager.assign_mode(session.charger_id) == AssignMode.GUEST
        session.battery.start_soc = session.battery.snapshots.get(car_id) if car_id else None
        session.battery.start_soc_verified = False
        session.battery.seen_soc = session.battery.seen_at = None
        session.energy.comparison = type(session.energy.comparison)()
        session.estimate = type(session.estimate)()
        session.energy.useful = type(session.energy.useful)()
        # The power of a car recognized later is not known until now.
        session.energy.unmeasured = session.energy.provided.kwh or 0.0
        self.charger_rt[session.charger_id].useful_meter.clear()
        if car_id:
            self.store.past_faults.pop(car_id, None)
            now = dt_util.utcnow()
            if self._own_start(car_id, session.created):
                session.origin = Origin.MANUAL
            # A car recognized later has been charging since the start of the session.
            session.energy.useful.add_counter(session.energy.snapshots.get(car_id), session.created)
            session.energy.useful.add_counter(self.manager.accounting.car_energy(car_id), now)
            self.manager.telemetry.poll(car_id, now)

    @callback
    def async_assign(self, charger_id: str, mode: AssignMode, car_id: str | None = None) -> None:
        """Assign a car on user's request, or return to automatic matching."""
        now = dt_util.utcnow()
        self._check_known(charger_id, mode, car_id)
        if mode is not AssignMode.AUTO:
            self.manager.faults.check(charger_id, car_id)
        if mode is AssignMode.GUEST:
            self.manager.guests.check(self.chargers[charger_id])
        if mode is AssignMode.AUTO:
            if self.sessions.get(charger_id) and self.manager.assigned_car(charger_id):
                self.store.assignments[charger_id]["mode"] = mode.value
            else:
                self.store.assignments.pop(charger_id, None)
                self.manager.telemetry.poll_candidates(charger_id, now)
        else:
            if car_id:
                self.free_car(charger_id, car_id)
            self.assign(charger_id, car_id, mode)
        self.store.save()
        self.manager.evaluate(now)

    def _check_known(self, charger_id: str, mode: AssignMode, car_id: str | None) -> None:
        """Refuse to change a car or a guest that a running session already has."""
        session = self.sessions.get(charger_id)
        if session is None or (session.car_id is None and not session.guest):
            return
        if mode is AssignMode.GUEST if session.guest else car_id == session.car_id:
            return
        if mode is AssignMode.AUTO and not session.guest:
            return  # the choice is cancelled, the car stays
        raise user_error(
            "car_known",
            charger=self.chargers[charger_id].name,
            car=self.manager.status.car_name(session) or "",
        )

    @callback
    def async_assign_charger(self, car_id: str, charger_id: str | None) -> None:
        """Choose the charger of a car, or return to automatic matching."""
        if charger_id is None:
            current = self.manager.car_charger(car_id)
            if current and self.manager.assign_mode(current) == AssignMode.MANUAL:
                self.async_assign(current, AssignMode.AUTO)
            return
        charger = self.chargers[charger_id]
        if readings.charger_connected(self.hass, charger) is False:
            raise charger_error("not_connected", charger)
        self.async_assign(charger_id, AssignMode.MANUAL, car_id)

    def free_car(self, charger_id: str, car_id: str) -> None:
        """Take a car from another charger; refused while it is charging there."""
        for other_id, assignment in list(self.store.assignments.items()):
            if other_id == charger_id or assignment.get("car") != car_id:
                continue
            if other_id in self.sessions:
                raise user_error(
                    "car_in_use",
                    car=self.cars[car_id].name,
                    charger=self.chargers[other_id].name,
                )
            self.store.assignments.pop(other_id)
