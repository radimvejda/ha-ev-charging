# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Start, stop and permission to charge on request of the user."""

from __future__ import annotations

import asyncio
import logging

from homeassistant.core import callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.util import dt as dt_util

from .. import readings
from ..const import (
    RECENT_TELEMETRY,
    SIGNAL_UPDATE,
    TELEMETRY_START_WAIT,
    AssignMode,
    EndReason,
    Origin,
    SessionState,
    Side,
)
from ..errors import charger_error, user_error
from ..models import Charger
from ..session import Session
from .part import Part

_LOGGER = logging.getLogger(__name__)


class Actions(Part):
    """Carry out requests of the user."""

    async def async_start(
        self,
        charger_id: str,
        car_id: str | None = None,
        target_soc: float | None = None,
        target_energy: float | None = None,
        guest: bool = False,
        by_car: bool = False,
        automatic: dict[str, float] | None = None,
    ) -> None:
        """Start charging by the controls of the charger or of the car, on user's request or by modes."""
        charger = self.chargers[charger_id]
        now = dt_util.utcnow()
        active = self.sessions.get(charger_id)
        if guest and active and active.car_id is None:
            # Already charging without a car: only confirm that it is a guest.
            self.manager.matcher.async_assign(charger_id, AssignMode.GUEST)
            active.target_energy = target_energy or active.target_energy
            self.store.save()
            return
        starting = car_id or (None if guest else self.manager.assigned_car(charger_id))
        self._check_start(charger, starting)
        if starting:
            # A requested amount of energy applies also above the target of the car.
            self.manager.targets.check(starting, target_soc or (100 if target_energy else None))
        if car_id:
            self.manager.matcher.free_car(charger_id, car_id)
            self.manager.matcher.assign(
                charger_id, car_id, AssignMode.AUTO if automatic else AssignMode.MANUAL
            )
        elif guest:
            self.manager.guests.check(charger)
            self.manager.matcher.assign(charger_id, None, AssignMode.GUEST)

        self.manager.guests.forget_refusal(charger_id)
        # A pending stop is replaced by the new request.
        self.store.stopping.discard(charger_id)
        session = self.manager.lifecycle.create(charger_id, Origin.MANUAL, now)
        session.target_soc = target_soc
        session.target_energy = target_energy
        if automatic:
            session.automatic, session.automatic_target = automatic, target_soc
        if by_car and session.car_id and self.cars[session.car_id].has("start_button"):
            session.started_by = Side.CAR
        async_dispatcher_send(self.hass, SIGNAL_UPDATE)
        # A start by modes has already waited for the car, and longer.
        if session.car_id and not automatic:
            await self._wait_for_telemetry(session)
        else:
            self.manager.telemetry.poll_candidates(charger_id, now)

        # Stop, unplugging or a reload may have come while waiting.
        if self.manager.stopped or self.sessions.get(charger_id) is not session:
            return
        if session.car_id:
            self._check_fresh_target(session, session.car_id)
        now = dt_util.utcnow()
        # The limiter releases the charger, now or once there is enough power.
        session.state = SessionState.LIMITED
        self.charger_rt[charger_id].allowed_since = None
        self.manager.evaluate(now)
        self.store.save()

    def _check_start(self, charger: Charger, car_id: str | None) -> None:
        """Refuse a start that cannot work."""
        if charger.id in self.sessions:
            raise charger_error("session_active", charger)
        if not charger.can_start and not (car_id and self.cars[car_id].has("start_button")):
            raise charger_error("cannot_start", charger)
        self.manager.faults.check(charger.id, car_id)
        if readings.charger_connected(self.hass, charger) is False:
            raise charger_error("not_connected", charger)

    def _check_fresh_target(self, session: Session, car_id: str) -> None:
        """Give up the start when data that came after the request show that the target is reached."""
        if session.target_energy and session.target_soc is None and self.manager.targets.met(car_id):
            session.target_soc = 100
        try:
            self.manager.targets.check(car_id, session.target_soc)
        except ServiceValidationError:
            self.async_stop(session.charger_id, EndReason.TARGET_REACHED)
            raise

    def _possible_chargers(self, car_id: str) -> list[str]:
        """Return free chargers where a car that is not matched can be."""
        car = self.cars[car_id]
        free = [key for key in self.chargers if key not in self.store.assignments]
        if len(self.chargers) == 1:
            return free
        free = [
            key
            for key in free
            if key not in self.sessions
            and (self.chargers[key].can_start or car.has("start_button"))
            and readings.charger_connected(self.hass, self.chargers[key]) is not False
            and not readings.car_away(self.hass, car, self.chargers[key])
        ]
        if len(free) > 1 and self.car_rt[car_id].plugged is not False:
            # A reported cable is more than a charger that cannot tell.
            connected = [key for key in free if readings.charger_connected(self.hass, self.chargers[key])]
            if len(connected) == 1:
                return connected
        return free

    async def async_start_at_charger_of(
        self, car_id: str, target_soc: float | None = None, target_energy: float | None = None
    ) -> None:
        """Start charging of a car by its charger, wherever it is connected. Nothing starts when it is not clear."""
        if charger_id := self.manager.car_charger(car_id):
            await self.async_start(charger_id, None, target_soc, target_energy)
            return
        await self.async_start(self._only_charger(car_id), car_id, target_soc, target_energy)

    def _only_charger(self, car_id: str) -> str:
        """Return the only charger where a car can be."""
        free = self._possible_chargers(car_id)
        if len(free) == 1:
            return free[0]
        raise user_error(
            "more_chargers" if free else "no_charger",
            car=self.cars[car_id].name,
            chargers=", ".join(self.chargers[key].name for key in free),
        )

    async def async_start_by_car(self, car_id: str) -> None:
        """Start charging of a car on its charger, or on the only one it can be at."""
        if charger_id := self.manager.car_charger(car_id):
            await self.async_start(charger_id, by_car=True)
            return
        car = self.cars[car_id]
        self.manager.targets.check(car_id)
        free = self._possible_chargers(car_id)
        if len(free) > 1 and car.has("start_button"):
            if self.car_rt[car_id].fault_since:
                self.manager.faults.check(free[0], car_id)
            if any(
                not self.chargers[key].can_start
                or readings.charger_enabled(self.hass, self.chargers[key]) is True
                for key in free
            ):
                # One of them may already offer power: the car starts and its charger is found by that.
                self.car_rt[car_id].start_sent = self.car_rt[car_id].start_requested = dt_util.utcnow()
                self.manager.commands.press_car(car, "start_button")
                async_dispatcher_send(self.hass, SIGNAL_UPDATE)
                return
        await self.async_start(self._only_charger(car_id), car_id, by_car=True)

    @callback
    def async_stop_by_car(self, car_id: str) -> None:
        """Stop charging of a car."""
        if (charger_id := self.manager.car_charger(car_id)) is None:
            raise user_error("car_not_assigned", car=self.cars[car_id].name)
        session, car, now = self.sessions.get(charger_id), self.cars[car_id], dt_util.utcnow()
        if session is None or session.state is SessionState.PREPARING or not car.has("stop_button"):
            self.async_stop(charger_id)
            return
        if self.charger_rt[charger_id].charging:
            self.manager.commands.press_car(car, "stop_button")
            self.store.car_stop[charger_id] = now.isoformat()
        elif self.chargers[charger_id].can_stop:
            self.manager.commands.stop_charger(
                charger_id, now
            )  # nothing to stop in the car, only to prevent a start
        self.manager.lifecycle.end(session, EndReason.STOPPED, now, commanded=True)
        self.manager.evaluate(now)

    async def _wait_for_telemetry(self, session: Session) -> None:
        """Ask the car for fresh data and wait for them, but not long."""
        car = self.cars[session.car_id or ""]
        if not car.has("force_poll", "soc"):
            return
        self.manager.telemetry.poll(car.id, dt_util.utcnow(), force=True)
        if not car.has("force_poll"):
            return

        def ready() -> bool:
            updated = readings.telemetry_time(self.hass, car)
            return (
                self.manager.stopped
                or self.sessions.get(session.charger_id) is not session
                or (updated is not None and updated >= session.created - RECENT_TELEMETRY)
            )

        try:
            async with asyncio.timeout(TELEMETRY_START_WAIT):
                while not ready():
                    self.manager.changed.clear()
                    await self.manager.changed.wait()
        except TimeoutError:
            _LOGGER.debug("%s did not deliver fresh data before the start", car.name)

    @callback
    def async_stop(self, charger_id: str, reason: EndReason = EndReason.STOPPED) -> None:
        """Stop charging on user's request."""
        charger = self.chargers[charger_id]
        now = dt_util.utcnow()
        if session := self.sessions.get(charger_id):
            if session.state is SessionState.PREPARING:
                session.progress.end_reason = reason
                self.manager.commands.stop_charger(charger_id, now)
                self.manager.lifecycle.end(session, reason, now, commanded=charger.can_stop)
            elif not self.manager.lifecycle.request_stop(session, reason, now):
                raise charger_error("cannot_stop", charger)
        elif charger.can_stop:
            self.manager.commands.stop_charger(charger_id, now)
        self.manager.evaluate(now)

    @callback
    def async_set_allowed(self, charger_id: str, allowed: bool) -> None:
        """Pause or release charging from outside, e.g. by surplus power control."""
        if allowed:
            self.store.paused.discard(charger_id)
        else:
            self.store.paused.add(charger_id)
        self.store.save()
        self.manager.evaluate(dt_util.utcnow())
