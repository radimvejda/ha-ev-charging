# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Asking cars and chargers for fresh data."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
import logging

from ..const import CONF_POLL_MINUTES, DEFAULT_POLL_MINUTES, IDENTIFY_POLL_INTERVAL
from .part import Part

_LOGGER = logging.getLogger(__name__)


class Telemetry(Part):
    """Press the refresh buttons of cars and update entities of chargers, not too often."""

    def poll(self, car_id: str, now: datetime, force: bool = False) -> None:
        """Ask one car for fresh data. A failure never affects other cars."""
        car, rt = self.cars[car_id], self.car_rt[car_id]
        if not car.has("force_poll") or rt.polling:
            return
        minimum = timedelta(seconds=10) if force else IDENTIFY_POLL_INTERVAL
        if rt.last_poll and now - rt.last_poll < minimum:
            return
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
        interval = timedelta(minutes=float(self.options.get(CONF_POLL_MINUTES, DEFAULT_POLL_MINUTES)))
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
