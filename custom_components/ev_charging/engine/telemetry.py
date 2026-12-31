# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Asking cars and chargers for fresh data."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
import logging

from .. import readings
from ..const import (
    CONF_POLL_MINUTES,
    DEFAULT_POLL_MINUTES,
    FOLLOW_AFTER,
    FOLLOW_POWER_INTERVAL,
    FOLLOW_POWER_KW,
    FOLLOW_POWER_SHARE,
    HOLD_REQUESTS,
    HOLD_VALUE,
    HOLD_VALUE_LEAST,
    IDENTIFY_POLL_INTERVAL,
)
from ..models import Car
from .part import Part

_LOGGER = logging.getLogger(__name__)


class Telemetry(Part):
    """Press the refresh buttons of cars and update entities of chargers, not too often."""

    def poll(self, car_id: str, now: datetime, force: bool = False) -> bool:
        """Ask one car for fresh data. Return whether it was asked. A failure never affects other cars."""
        car, rt = self.cars[car_id], self.car_rt[car_id]
        if not car.has("force_poll") or rt.polling:
            return False
        minimum = timedelta(seconds=10) if force else IDENTIFY_POLL_INTERVAL
        if rt.last_poll and now - rt.last_poll < minimum:
            return False
        rt.last_poll = now
        rt.polling = True

        async def poll() -> None:
            try:
                async with asyncio.timeout(60):
                    await self.manager.commands.press(car.entities["force_poll"])
            except TimeoutError:
                _LOGGER.warning("Polling of %s timed out", car.name)
            finally:
                rt.polling = False

        self.manager.commands.run(poll(), f"poll {car.name}")
        return True

    def follow_charger(self, charger_id: str, now: datetime) -> None:
        """Ask the car when its charger reports a start, an end or another power, so that both agree.

        A charger may send values every few seconds. Small changes are left out, the others have to last for
        a while, and one that comes too soon after the last request waits for its turn.
        """
        rt = self.charger_rt[charger_id]
        ended = self.manager.closing.finishing_at(charger_id)
        session = self.sessions.get(charger_id) or (ended[-1] if ended else None)
        if session is None or session.car_id is None:
            rt.followed_session = rt.changed_since = None
            return
        if rt.followed_session != session.id:
            rt.followed_session, rt.changed_since = session.id, None
            rt.followed_charging, rt.followed_power = False, 0.0
        if not rt.charging_reported:
            return  # the last fact is kept, nothing new is known
        charging = bool(rt.charging)
        measured = readings.power_kw(self.hass, self.chargers[charger_id].entities.get("power"))
        power = rt.followed_power if measured is None else measured
        started_or_ended = charging is not rt.followed_charging
        noticeable = max(FOLLOW_POWER_KW, rt.followed_power * FOLLOW_POWER_SHARE)
        last, set_at = self.car_rt[session.car_id].last_poll, rt.current_changed
        # Another current was set; the car may show its effect long before the charger.
        current_changed = set_at is not None and (last is None or last < set_at + FOLLOW_AFTER)
        if started_or_ended or abs(power - rt.followed_power) >= noticeable or current_changed:
            rt.changed_since = rt.changed_since or now
        else:
            rt.changed_since = None
        if rt.changed_since is None or now - rt.changed_since < FOLLOW_AFTER:
            return
        if not started_or_ended and (not self._interval() or (last and now - last < FOLLOW_POWER_INTERVAL)):
            return
        if self.poll(session.car_id, now):
            rt.followed_charging, rt.followed_power, rt.changed_since = charging, power, None

    def _interval(self) -> timedelta:
        """Return how often cars are asked while charging, zero when they are not."""
        return timedelta(minutes=float(self.options.get(CONF_POLL_MINUTES, DEFAULT_POLL_MINUTES)))

    def valid_for(self, car: Car) -> timedelta:
        """Return how long the last value from a car can be used, by how often the car is asked."""
        interval = self._interval()
        if not interval or not car.has("force_poll"):
            return HOLD_VALUE
        return max(HOLD_REQUESTS * interval, HOLD_VALUE_LEAST)

    def refresh_charger(self, charger_id: str, now: datetime, every: timedelta) -> None:
        """Ask the integration of a charger for fresh data. Those that only wait for them ignore it."""
        charger, rt = self.chargers[charger_id], self.charger_rt[charger_id]
        keys = ("switch", "connection", "state", "power", "current", "energy_total")
        entities = sorted({charger.entities[key] for key in keys if charger.has(key)})
        if not entities or (rt.refreshed_at and now - rt.refreshed_at < every):
            return
        if not self.hass.services.has_service("homeassistant", "update_entity"):
            return
        rt.refreshed_at = now
        self.manager.commands.run(
            self.hass.services.async_call(
                "homeassistant", "update_entity", {"entity_id": entities}, blocking=True
            ),
            f"refresh data of {charger.name}",
        )

    def poll_candidates(self, charger_id: str, now: datetime) -> None:
        """Ask the car of a charger, or every car that may be the one."""
        if charger_id in self.store.assignments:
            if car_id := self.manager.assigned_car(charger_id):
                self.poll(car_id, now)
            return
        for car_id in self.manager.unassigned_cars():
            self.poll(car_id, now)

    def poll_regularly(self, now: datetime) -> None:
        """Ask cars while they charge, and shortly after something happened at a charger without a car."""
        interval = self._interval()
        for charger_id, rt in self.charger_rt.items():
            session = self.sessions.get(charger_id)
            if session and session.car_id and interval:
                last = self.car_rt[session.car_id].last_poll
                if rt.charging and (last is None or now - last >= interval):
                    self.poll(session.car_id, now)
            elif charger_id not in self.store.assignments:
                # Look for the car only shortly after something happened at the charger.
                since = max((t for t in (rt.connected_at, rt.charging_at) if t), default=None)
                if since and now - since <= self.manager.matcher.window(charger_id):
                    self.poll_candidates(charger_id, now)
