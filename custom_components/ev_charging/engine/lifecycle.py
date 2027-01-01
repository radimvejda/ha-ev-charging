# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""The course of a session from its creation to the moment it ends."""

from __future__ import annotations

from datetime import datetime, timedelta

from .. import readings
from ..const import (
    ASSUMED_EFFICIENCY,
    CAR_START_DELAY,
    DEFAULT_IDLE_MINUTES,
    EVENT_SESSION_STARTED,
    EVENT_STOP_REQUIRED,
    FAULT_DELAY,
    SWITCH_CONFIRM,
    TELEMETRY_STALE,
    AssignMode,
    EndReason,
    Origin,
    SessionState,
    Side,
)
from ..session import Session
from . import issues
from .part import Part


class Lifecycle(Part):
    """Create sessions, follow them and decide when they end."""

    def create(self, charger_id: str, origin: Origin, now: datetime) -> Session:
        """Create a session with the present values of all cars, for a car that is recognized later."""
        session = Session(charger_id=charger_id, origin=origin, created=now)
        session.battery.snapshots = {
            car_id: soc
            for car_id, car in self.cars.items()
            if (soc := readings.number(self.hass, car.entities.get("soc"))) is not None
        }
        session.energy.snapshots = {
            car_id: energy
            for car_id in self.cars
            if (energy := self.manager.accounting.car_energy(car_id)) is not None
        }
        # A previous session on this charger must not count energy of the new one.
        self.manager.closing.finish_previous(charger_id, now)
        self.sessions[charger_id] = session
        if origin == Origin.EXTERNAL:
            self.manager.accounting.start_from_rest(session, now)
        session.energy.provided.add_counter(self.manager.accounting.charger_energy(charger_id), now)
        self.store.past_faults.pop(charger_id, None)
        self.charger_rt[charger_id].stale_since = None
        session.guest = self.manager.assign_mode(charger_id) == AssignMode.GUEST
        if car_id := self.manager.assigned_car(charger_id):
            self.manager.matcher.set_session_car(session, car_id)
        self.store.save()
        return session

    def update(self, charger_id: str, now: datetime) -> None:
        """Bring the session of a charger in line with what the charger does now."""
        session = self.sessions.get(charger_id) or self._notice(charger_id, now)
        if session is None or self._end_by_fault(session, now) or session.state is SessionState.PREPARING:
            return

        rt = self.charger_rt[charger_id]
        charger = self.chargers[charger_id]
        self.manager.accounting.add(session, now)
        if rt.enabled and readings.charger_enabled(self.hass, charger):
            session.progress.enabled_seen = True

        if session.state is SessionState.LIMITED:
            if (
                rt.charging
                and rt.enabled is not False
                and charger_id not in self.store.stopping
                and charger_id not in self.store.phase_change
            ):
                # Somebody enabled the charger although it was waiting.
                session.state = SessionState.CHARGING
        elif rt.charging:
            if session.progress.charging_started is None:
                session.progress.charging_started = now
                self.hass.bus.async_fire(EVENT_SESSION_STARTED, self.manager.results.describe(session))
            session.state = SessionState.CHARGING
            session.progress.idle_since = None
            self.manager.breaks.forget(session)
        else:
            if session.state is SessionState.CHARGING:
                session.state = SessionState.PAUSED
            session.progress.idle_since = session.progress.idle_since or now
            self.assist_start(session, now)
            self._help_car(session, now)
            self.manager.breaks.retry(session, now)

        self.manager.matcher.await_data(session, now)
        if reason := self._end_reason(session, now):
            self.end(session, reason, now)
        elif reason := self._stop_reason(session, now):
            self.request_stop(session, reason, now)

    def _notice(self, charger_id: str, now: datetime) -> Session | None:
        """Return a new session when charging was started elsewhere."""
        rt = self.charger_rt[charger_id]
        if self.manager.closing.stopping_at(charger_id):
            return None  # the same charging, it has not stopped yet
        self.manager.leftover.update(charger_id, now)
        if self.manager.faults.preventing(charger_id, self.manager.assigned_car(charger_id)):
            return None
        if (
            not rt.charging
            or not rt.charging_reported
            or rt.stale_since is not None
            or charger_id in self.store.stopping
        ):
            return None
        expected = self.manager.matcher.own_start_expected(now)
        if not expected and self.manager.guests.refuse_start(charger_id, now):
            return None
        session = self.create(charger_id, Origin.EXTERNAL, now)
        session.state = SessionState.STARTING
        session.progress.enabled_at = now
        session.started_by = self.manager.breaks.started_by(charger_id, now)
        if session.car_id is None:
            self.manager.telemetry.poll_candidates(charger_id, now)
        self.manager.matcher.identify(now)
        return session

    def _end_by_fault(self, session: Session, now: datetime) -> bool:
        """End a session when a fault lasts. Return whether it ended."""
        charger_id = session.charger_id
        if (fault := self.manager.faults.preventing(charger_id, session.car_id)) is None:
            return False
        reason, since = fault
        if now - since < FAULT_DELAY:
            return False
        owned = charger_id in self.store.owned
        self.end(session, reason, now, commanded=owned)
        if owned and charger_id not in self.store.stopping:
            # Charging must not resume without supervision once the fault is gone.
            self.manager.commands.stop_charger(charger_id, now)
        return True

    def assist_start(self, session: Session, now: datetime) -> None:
        """Press the car's own start button.

        It comes first when charging was started at the car, otherwise when the charger was not enough.
        """
        car = self.cars.get(session.car_id or "")
        if (
            car
            and car.has("start_button")
            and not session.sent.car_start_sent
            and session.origin != Origin.EXTERNAL
            and session.progress.charging_started is None
            and session.interruption.restart_since is None
            and session.progress.enabled_at
            # A charger that cannot be controlled is started only by the car.
            and (
                not self.chargers[session.charger_id].can_start
                or now - session.progress.enabled_at >= CAR_START_DELAY
                or (session.started_by == Side.CAR and self.manager.commands.offers_power(session.charger_id))
            )
        ):
            session.sent.car_start_sent = True
            session.started_by = Side.CAR
            self.manager.commands.press_car(car, "start_button")

    def _help_car(self, session: Session, now: datetime) -> None:
        """Start the charger too, when the car alone was not enough."""
        if (
            session.started_by == Side.CAR
            and session.origin != Origin.EXTERNAL
            and session.sent.car_start_sent
            and not session.sent.charger_start_sent
            and session.progress.charging_started is None
            and session.progress.enabled_at
            and now - session.progress.enabled_at >= CAR_START_DELAY
            and self.chargers[session.charger_id].can_start
            and session.charger_id not in self.store.stopping
        ):
            session.sent.charger_start_sent = True
            self.store.owned.add(session.charger_id)
            self.manager.commands.run(
                self.manager.commands.set_enabled(session.charger_id, True), "enable charger"
            )

    def _end_reason(self, session: Session, now: datetime) -> EndReason | None:
        """Return a reason when charging already ended by itself."""
        charger = self.chargers[session.charger_id]
        rt = self.charger_rt[session.charger_id]
        if session.energy.doubtful:
            return EndReason.CONNECTION_LOST
        if session.state is SessionState.LIMITED:
            return None
        if readings.charger_enabled(self.hass, charger) is False and not rt.charging:
            if session.progress.enabled_seen:
                return EndReason.SWITCHED_OFF
            if (
                session.progress.enabled_at
                and session.interruption.restart_since is None
                and now - session.progress.enabled_at >= SWITCH_CONFIRM
            ):
                return EndReason.START_FAILED
        if rt.charging or session.interruption.restart_since is not None:
            # After an interruption the charger may report the end until charging continues.
            return None
        if (
            not charger.can_start
            and session.sent.car_start_sent
            and session.progress.charging_started is None
            and session.progress.enabled_at
            and now - session.progress.enabled_at >= self.manager.matcher.window(charger.id)
        ):
            return EndReason.START_FAILED
        if (
            session.progress.charging_started
            and readings.charger_complete(self.hass, charger)
            and self._charged_since_enabled(session, now)
        ):
            return EndReason.COMPLETE
        idle = float(charger.settings.get("idle_minutes", DEFAULT_IDLE_MINUTES))
        if (
            idle > 0
            and session.progress.idle_since
            and now - session.progress.idle_since >= timedelta(minutes=idle)
        ):
            return EndReason.IDLE
        return None

    def _charged_since_enabled(self, session: Session, now: datetime) -> bool:
        """Return whether the end belongs to this charging, not to a break made by the integration.

        A charger may report the end during the break and for a while after it is turned on again.
        """
        if session.progress.enabled_at is None:
            return True
        charger, since = self.chargers[session.charger_id], self.charger_rt[session.charger_id].charging_since
        return (since is not None and since >= session.progress.enabled_at) or (
            now - session.progress.enabled_at >= max(SWITCH_CONFIRM, charger.response)
        )

    def _stop_reason(self, session: Session, now: datetime) -> EndReason | None:
        """Return a reason why charging has to be stopped."""
        charger = self.chargers[session.charger_id]
        provided = session.energy.provided.kwh
        if session.target_energy and provided is not None and provided >= session.target_energy:
            return EndReason.TARGET_ENERGY
        limit = float(charger.settings.get("max_minutes") or 0)
        if limit and session.progress.charging_seconds >= limit * 60:
            return EndReason.TIME_LIMIT
        if (
            self.manager.matcher.recognizing(session)
            and session.progress.charging_started
            and now - session.progress.charging_started >= self.manager.matcher.window(charger.id)
        ):
            return EndReason.UNIDENTIFIED
        target = self.manager.targets.of_session(session)
        car = self.cars.get(session.car_id or "")
        if car is None or target is None or target >= 100:
            return None
        soc = readings.number(self.hass, car.entities.get("soc"))
        updated = readings.telemetry_time(self.hass, car)
        if soc is not None and updated and updated >= session.created and now - updated < TELEMETRY_STALE:
            return EndReason.TARGET_REACHED if soc >= target else None
        # The car went silent: estimate from delivered energy instead of charging forever.
        capacity = self.manager.results.capacity(car)
        if (
            session.battery.start_soc is not None
            and capacity > 0
            and provided is not None
            and provided >= 0.5
        ):
            estimate = session.battery.start_soc + provided * ASSUMED_EFFICIENCY / capacity * 100
            if estimate >= target:
                return EndReason.TARGET_ESTIMATED
        return None

    def request_stop(self, session: Session, reason: EndReason, now: datetime) -> bool:
        """Stop charging and end the session. Return False if nothing can be controlled."""
        charger = self.chargers[session.charger_id]
        car = self.cars.get(session.car_id or "")
        if charger.can_stop:
            # An entity may change at once, before this method ends the session.
            session.progress.end_reason = reason
            self.manager.commands.stop_charger(charger.id, now)
        elif car and car.has("stop_button"):
            self.manager.commands.press_car(car, "stop_button")
        else:
            if reason == EndReason.UNIDENTIFIED:
                session.sent.guest_refused = True
                issues.report(self.hass, charger, "guest_not_stopped")
            if not session.sent.stop_announced:
                session.sent.stop_announced = True
                self.hass.bus.async_fire(
                    EVENT_STOP_REQUIRED, self.manager.results.describe(session) | {"reason": reason}
                )
            return False
        self.end(session, reason, now, commanded=True)
        return True

    def end(self, session: Session, reason: EndReason, now: datetime, commanded: bool = False) -> None:
        """End a session. After a command to stop, charging goes on until somebody confirms the end."""
        charger_id = session.charger_id
        if self.sessions.get(charger_id) is not session:
            return  # the command that stops the charger already ended it
        self.manager.accounting.add(session, now)
        self.sessions.pop(charger_id)
        self.manager.breaks.forget(session)
        rt = self.charger_rt[charger_id]
        paused = session.state is SessionState.PAUSED
        session.progress.stopping_at = now
        session.progress.end_reason = session.progress.end_reason or reason
        if commanded and rt.charging:
            session.state = SessionState.STOPPING
            rt.stale_since = None
        else:
            self.manager.closing.charging_ended(session, now, session.progress.idle_since if paused else None)
        # First of all, because commands below may be confirmed at once.
        self.store.settling.append(session)
        rt.blocked_since = rt.allowed_since = None
        self.manager.automatic.session_ended(session, now)
        self.manager.guests.forget_refusal(charger_id)
        # Only the cable tells whether another car has come.
        if (
            session.progress.end_reason == EndReason.UNIDENTIFIED
            and rt.connected
            and self.chargers[charger_id].has("connection")
        ):
            self.store.refused[charger_id] = now.isoformat()
        if reason == EndReason.START_FAILED:
            # Never leave a charger enabled that would later charge without supervision.
            self.manager.commands.stop_charger(charger_id, now)
        if session.interruption.original_limit is not None:
            self.manager.current.restore(session, now)
        if (
            session.interruption.original_phases
            and self.manager.phases.present(charger_id) == session.interruption.fitted_phases
        ):
            self.manager.phases.request(charger_id, session.interruption.original_phases, restore=True)
        if session.car_id:
            self.manager.telemetry.poll(session.car_id, now, force=True)
        if self.manager.assign_mode(charger_id) in (AssignMode.AUTO, AssignMode.GUEST) and not self.chargers[
            charger_id
        ].has("connection"):
            self.store.assignments.pop(charger_id, None)
        self.store.save()
