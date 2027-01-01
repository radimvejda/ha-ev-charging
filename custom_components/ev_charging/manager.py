# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""The manager: common data, the parts of the engine and the pass that runs them.

All decisions are made in ``evaluate``. It is synchronous and compares the stored
sessions with the current entity states, so a missed event, an unavailable entity or
a restart is corrected by the next pass instead of leaving a session stuck.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_state_change_event, async_track_time_interval
from homeassistant.util import dt as dt_util

from .const import (
    CONF_GOALS,
    CONF_LIMIT_ENTITY,
    SIGNAL_UPDATE,
    SUBENTRY_CAR,
    SUBENTRY_CHARGER,
    SUBENTRY_GOALS,
    TICK,
    AssignMode,
    SessionState,
)
from .engine.accounting import Accounting
from .engine.actions import Actions
from .engine.automatic import Automatic
from .engine.breaks import Breaks
from .engine.closing import Closing
from .engine.commands import Commands
from .engine.current import Current
from .engine.faults import Faults
from .engine.forecast import Forecast
from .engine.goals import Goals
from .engine.guests import Guests
from .engine.leftover import Leftover
from .engine.lifecycle import Lifecycle
from .engine.matcher import Matcher
from .engine.observer import Observer
from .engine.phases import Phases
from .engine.power_limit import PowerLimit
from .engine.results import Results
from .engine.status import Status
from .engine.targets import Targets
from .engine.telemetry import Telemetry
from .holders import Holder, session_holders
from .models import Car, Charger, guests_allowed
from .notifications import Notifier
from .runtime import CarRuntime, ChargerRuntime
from .session import Session
from .storage import SessionStore


class ChargingManager:
    """Runtime of the integration."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Read configured devices."""
        self.hass = hass
        self.entry = entry
        self.guests_allowed = guests_allowed(entry)
        # Place of the guest on the page of the integration
        self.guest_subentry_id: str | None = None
        self.cars: dict[str, Car] = {}
        self.chargers: dict[str, Charger] = {}
        # Targets for automatic charging, and the group they are in
        self.goals_config: dict[str, dict[str, Any]] = {}
        self.goals_subentry_id: str | None = None
        for subentry in entry.subentries.values():
            if subentry.subentry_type == SUBENTRY_CAR:
                self.cars[subentry.subentry_id] = Car.from_subentry(subentry)
            elif subentry.subentry_type == SUBENTRY_CHARGER:
                charger = Charger.from_subentry(subentry)
                if not self.guests_allowed:
                    charger = replace(charger, settings={**charger.settings, "allow_unknown": False})
                self.chargers[charger.id] = charger
            elif subentry.subentry_type == SUBENTRY_GOALS:
                self.goals_subentry_id = subentry.subentry_id
                self.goals_config = dict(subentry.data[CONF_GOALS])
        self.holders = session_holders(self)
        self.store = SessionStore(hass, entry)
        self.charger_rt = {charger_id: ChargerRuntime() for charger_id in self.chargers}
        self.car_rt = {car_id: CarRuntime() for car_id in self.cars}
        self._unsubs: list[Callable[[], None]] = []
        self.stopped = False
        self.changed = asyncio.Event()
        self._evaluating = False
        self._evaluate_again = False

        # Input: what the entities say
        self.observer = Observer(self)
        self.faults = Faults(self)
        self.telemetry = Telemetry(self)
        # Who is where
        self.matcher = Matcher(self)
        self.guests = Guests(self)
        # Sessions
        self.lifecycle = Lifecycle(self)
        self.closing = Closing(self)
        self.leftover = Leftover(self)
        self.forecast = Forecast(self)
        self.accounting = Accounting(self)
        self.targets = Targets(self)
        self.goals = Goals(self)
        self.automatic = Automatic(self)
        # Control of chargers and cars
        self.current = Current(self)
        self.phases = Phases(self)
        self.breaks = Breaks(self)
        self.power_limit = PowerLimit(self)
        self.commands = Commands(self)
        self.actions = Actions(self)
        # Output: entities, events, notifications
        self.results = Results(self)
        self.status = Status(self)
        self.notifier = Notifier(hass, self, self.commands.run)

    async def async_start(self) -> None:
        """Load stored data and start watching entities."""
        await self.store.async_load()
        await self.notifier.async_load()
        self.store.prune(set(self.cars), set(self.chargers))
        self.store.goals = {key: item for key, item in self.store.goals.items() if key in self.goals_config}
        for charger in self.chargers.values():
            if not charger.guest_allowed and self.assign_mode(charger.id) == AssignMode.GUEST:
                self.store.assignments.pop(charger.id)
            if charger.guest_allowed:
                self.store.refused.pop(charger.id, None)
        for charger_id, session in list(self.sessions.items()):
            if session.state is SessionState.PREPARING:
                self.sessions.pop(charger_id)

        now = dt_util.utcnow()
        for charger_id in self.chargers:
            self.observer.charger(charger_id, now, first=True)
            self.leftover.restore(charger_id, now)
        for car_id in self.cars:
            self.observer.car(car_id, now, first=True)

        watched = {
            entity_id
            for device in (*self.cars.values(), *self.chargers.values())
            for entity_id in device.entities.values()
        }
        watched |= {
            mode.target_entity for car in self.cars.values() for mode in car.modes if mode.target_entity
        }
        if entity_id := self.entry.options.get(CONF_LIMIT_ENTITY):
            watched.add(entity_id)
        if watched:
            self._unsubs.append(
                async_track_state_change_event(self.hass, sorted(watched), self._state_changed)
            )
        self._unsubs.append(self.notifier.follow_language())
        self._unsubs.append(async_track_time_interval(self.hass, self._tick, TICK))
        self.evaluate(now)

    async def async_stop(self) -> None:
        """Stop watching and store everything."""
        self.stopped = True
        self.changed.set()
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        await self.store.async_flush()

    @property
    def sessions(self) -> dict[str, Session]:
        """Return active sessions by charger."""
        return self.store.sessions

    @property
    def options(self) -> Any:
        """Return integration options."""
        return self.entry.options

    @callback
    def _state_changed(self, event: Event[EventStateChangedData]) -> None:
        self.evaluate(dt_util.utcnow())

    @callback
    def _tick(self, _now: datetime) -> None:
        self.evaluate(dt_util.utcnow(), tick=True)

    @callback
    def evaluate(self, now: datetime, tick: bool = False) -> None:
        """Bring stored state in line with reality."""
        if self.stopped:
            return
        # A command may change an entity immediately; finish this pass before the next one.
        if self._evaluating:
            self._evaluate_again = True
            return
        self._evaluating = True
        try:
            for _ in range(5):
                self._evaluate_again = False
                self._pass(now, tick)
                tick = False
                if not self._evaluate_again:
                    break
        finally:
            self._evaluating = False
        self.changed.set()
        async_dispatcher_send(self.hass, SIGNAL_UPDATE)

    def _pass(self, now: datetime, tick: bool) -> None:
        for car_id in self.cars:
            self.observer.car(car_id, now)
        for charger_id in self.chargers:
            was_connected = self.charger_rt[charger_id].connected
            self.observer.charger(charger_id, now)
            self.observer.counter(charger_id, now)
            if was_connected is False and self.charger_rt[charger_id].connected:
                self.telemetry.poll_candidates(charger_id, now)

        for charger_id in self.chargers:
            self.matcher.release(charger_id, now)
        self.matcher.identify(now)
        for charger_id in self.chargers:
            self.lifecycle.update(charger_id, now)
            self.commands.follow_car_stop(charger_id, now)
            self.commands.confirm_stop(charger_id, now)
        for car_id in self.cars:
            self.automatic.update(car_id, now)
        self.closing.update(now)
        for charger_id in self.chargers:
            self.leftover.remember(charger_id)
            if session := self.sessions.get(charger_id):
                self.forecast.observe(session, now)
            self.telemetry.follow_charger(charger_id, now)
            self.telemetry.poll_charger(charger_id, now)
            self.telemetry.turn_off_refresh(charger_id, now)
        self.power_limit.update_budget(now)
        for charger_id in self.chargers:
            self.current.sync(charger_id, now)
            self.phases.fit(charger_id, now)
            self.phases.apply_change(charger_id, now)
        self.power_limit.apply(now)
        self.notifier.update(now)
        if tick:
            self.telemetry.poll_regularly(now)
            if any(self.charger_rt[charger_id].charging for charger_id in self.sessions):
                self.store.save_progress(now)

    def assigned_car(self, charger_id: str) -> str | None:
        """Return the car on a charger."""
        assignment = self.store.assignments.get(charger_id)
        return assignment.get("car") if assignment else None

    def assign_mode(self, charger_id: str) -> str | None:
        """Return how the car was determined."""
        assignment = self.store.assignments.get(charger_id)
        return assignment.get("mode") if assignment else None

    def car_charger(self, car_id: str) -> str | None:
        """Return the charger a car is on."""
        return next((key for key in self.chargers if self.assigned_car(key) == car_id), None)

    def unassigned_cars(self) -> list[str]:
        """Return cars that are not on any charger."""
        taken = {assignment.get("car") for assignment in self.store.assignments.values()}
        return [car_id for car_id in self.cars if car_id not in taken]

    def car_session(self, car_id: str) -> Session | None:
        """Return the running session of a car."""
        return self.sessions.get(self.car_charger(car_id) or "")

    def holder_subentry(self, holder: Holder) -> str:
        """Return the subentry where the session of a holder belongs."""
        return self.guest_subentry_id if holder.name is None and self.guest_subentry_id else holder.id
