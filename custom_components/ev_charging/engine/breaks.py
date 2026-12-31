# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Breaks in charging made for a change of phases: which side stops it and which one starts it again."""

from __future__ import annotations

from datetime import datetime
import logging

from .. import readings
from ..const import (
    PHASE_STOP_TIMEOUT,
    RESTART_ATTEMPTS,
    RESTART_REPORT_AFTER,
    RESTART_RETRY,
    RESTART_TIMEOUT,
    RUNNING,
    SWITCH_CONFIRM,
    SessionState,
    Side,
    WaitReason,
)
from ..session import Session
from . import issues
from .part import Part

_LOGGER = logging.getLogger(__name__)


class Breaks(Part):
    """Interrupt charging and make sure that it continues."""

    def started_by(self, charger_id: str, now: datetime) -> Side | None:
        """Guess which side started charging that was noticed from outside."""
        switch = readings.state_of(self.hass, self.chargers[charger_id].entities.get("switch"))
        if switch is None or switch.state != "on":
            return None
        if now - switch.last_changed <= SWITCH_CONFIRM:
            return Side.CHARGER
        connected = self.charger_rt[charger_id].connected_at
        # Power was offered to a connected car for some time, so the car has started by itself.
        return Side.CAR if connected and now - connected > SWITCH_CONFIRM else None

    def _start_sides(self, session: Session) -> list[Side]:
        """Return sides that can start charging, the one to begin with first."""
        charger, car = self.chargers[session.charger_id], self.cars.get(session.car_id or "")
        sides: list[Side] = []
        if charger.can_start:
            sides.append(Side.CHARGER)
        if car and car.has("start_button"):
            sides.append(Side.CAR)
        # The car gets no power until a charger that was turned off is on again. A charger that stayed
        # on has nothing to start.
        if session.interruption.interrupted_by == Side.CAR and readings.charger_enabled(self.hass, charger):
            first = Side.CAR
        else:
            first = (
                Side.CHARGER
                if session.interruption.interrupted_by == Side.CHARGER
                else session.started_by or Side.CAR
            )
        return sorted(sides, key=lambda side: side != first)

    def _stop_side(self, session: Session) -> Side | None:
        """Return the side to interrupt charging: the one that asks for a pause, if it can also start again."""
        charger, car = self.chargers[session.charger_id], self.cars.get(session.car_id or "")
        if (
            car
            and car.pause_for_phases
            and not charger.pause_for_phases
            and car.has("stop_button")
            and car.has("start_button")
        ):
            return Side.CAR
        if charger.can_stop and charger.can_start:
            return Side.CHARGER
        if car and car.has("stop_button"):
            return Side.CAR
        return Side.CHARGER if charger.can_stop else None

    def possible(self, session: Session) -> bool:
        """Return whether charging can be stopped and started again."""
        return self._stop_side(session) is not None and bool(self._start_sides(session))

    def begin(self, session: Session, now: datetime) -> None:
        """Stop charging for a change of phases; the session goes on."""
        rt = self.charger_rt[session.charger_id]
        session.state = SessionState.LIMITED
        session.waiting_for = WaitReason.PHASES
        self.forget(session)
        session.interruption.interrupted_by = self._stop_side(session)
        rt.blocked_since = rt.allowed_since = None
        rt.phase_stop_first = rt.phase_stop = now
        self.store.save()
        if session.interruption.interrupted_by == Side.CHARGER:
            self.manager.commands.stop_charger(session.charger_id, now)
        else:
            self.manager.commands.press_car(self.cars.get(session.car_id or ""), "stop_button")

    def keep_stopping(self, session: Session, now: datetime) -> bool:
        """Repeat the stop of a car; return False when charging did not stop in time."""
        rt = self.charger_rt[session.charger_id]
        rt.phase_stop_first = rt.phase_stop_first or now
        car = self.cars.get(session.car_id or "")
        if now - rt.phase_stop_first >= max(PHASE_STOP_TIMEOUT, car.response if car else PHASE_STOP_TIMEOUT):
            return False
        if rt.phase_stop is None or now - rt.phase_stop >= RESTART_RETRY:
            rt.phase_stop = now
            self.manager.commands.press_car(self.cars.get(session.car_id or ""), "stop_button")
        return True

    def resume(self, session: Session, now: datetime, current: float | None = None) -> None:
        """Start interrupted charging; every other attempt goes to the other side when there is one."""
        if not (sides := self._start_sides(session)):
            return
        side = sides[session.interruption.restarts % len(sides)]
        session.interruption.restarts += 1
        self.store.save()

        async def start() -> None:
            if current is not None:
                await self.manager.commands.set_current(session.charger_id, current)
            if self.sessions.get(session.charger_id) is not session or session.state not in RUNNING:
                return
            if side == Side.CHARGER:
                await self.manager.commands.set_enabled(session.charger_id, True)
            else:
                await self.manager.commands.press(self.cars[session.car_id or ""].entities["start_button"])

        if side == Side.CHARGER:
            self.store.owned.add(session.charger_id)
        self.manager.commands.run(start(), f"continue charging from the {side}")

    def retry(self, session: Session, now: datetime) -> None:
        """Try again when charging does not continue after a change of phases, and report it."""
        if session.interruption.restart_since is None:
            return
        charger = self.chargers[session.charger_id]
        elapsed = now - session.interruption.restart_since
        if not session.interruption.restart_failed and elapsed >= max(RESTART_REPORT_AFTER, charger.response):
            session.interruption.restart_failed = True
            _LOGGER.error("Charging at %s did not continue after the change of phases", charger.name)
            issues.report(self.hass, charger, "restart_failed")
        if elapsed >= max(RESTART_TIMEOUT, charger.response):
            # From now on it is an ordinary break.
            session.interruption.interrupted_by = session.interruption.restart_since = None
            session.progress.idle_since = now
            return
        if (
            session.interruption.restarts >= RESTART_ATTEMPTS
            or elapsed < session.interruption.restarts * RESTART_RETRY
        ):
            return
        # The charger was turned off by somebody meanwhile.
        if session.progress.enabled_seen and not readings.charger_enabled(self.hass, charger):
            return
        self.resume(session, now)

    def forget(self, session: Session) -> None:
        """Note that charging continues, or that the session is over."""
        if session.interruption.restart_failed:
            issues.clear(self.hass, session.charger_id, "restart_failed")
        session.interruption.interrupted_by = session.interruption.restart_since = None
        session.interruption.restarts = 0
        session.interruption.restart_failed = False
