# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Asking cars and chargers for fresh data."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
import logging

from .. import readings
from ..const import (
    CHARGER_POLL_INTERVAL,
    FOLLOW_AFTER,
    FOLLOW_POWER_INTERVAL,
    FOLLOW_POWER_KW,
    FOLLOW_POWER_SHARE,
    HOLD_REQUESTS,
    HOLD_VALUE,
    HOLD_VALUE_LEAST,
    IDENTIFY_POLL_INTERVAL,
    REFRESH_OFF_AFTER,
    REFRESH_OFF_TRIES,
    SessionState,
    Situation,
)
from ..models import Car, Charger, Interval
from ..runtime import CarRuntime, ChargerRuntime
from .part import Part

_LOGGER = logging.getLogger(__name__)

# Stored with the time and the ID of the switch
REFRESH_ON = "refresh_on:"
# The last interval told by an entity, stored with its ID
INTERVAL = "interval:"
LEAST_INTERVAL = timedelta(minutes=1)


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
        self._press(car, rt, now)
        return True

    def _press(self, device: Car | Charger, rt: CarRuntime | ChargerRuntime, now: datetime) -> None:
        """Press the refresh button of a car or charger in the background."""
        rt.last_poll = now
        rt.polling = True

        async def poll() -> None:
            try:
                async with asyncio.timeout(60):
                    await self.manager.commands.press(device.entities["force_poll"])
            except TimeoutError:
                _LOGGER.warning("Polling of %s timed out", device.name)
            finally:
                rt.polling = False

        self.manager.commands.run(poll(), f"poll {device.name}")

    def poll_charger(self, charger_id: str, now: datetime) -> None:
        """Press the refresh button of a charger at the start, after a change of current or phases, and at the end.

        One charger sends live data for a while after that, another one only once, so the button is pressed when
        a change has had time to show. It is repeated only while the charger has not reported the start, and
        until the session is closed. In between, what the charger sends by itself is enough.
        """
        charger, rt = self.chargers[charger_id], self.charger_rt[charger_id]
        if not charger.has("force_poll"):
            return
        running = self.sessions.get(charger_id)
        session = running or next(
            (item for item in reversed(self.store.settling) if item.charger_id == charger_id), None
        )
        if session is None:
            rt.poll_facts = rt.poll_asked = None
            return
        facts = (
            session.id,
            session.progress.charging_started is None,
            running is None,
            session.progress.ended is None,
            self.manager.current.present(charger_id),
            self.manager.phases.present(charger_id),
        )
        if facts != rt.poll_facts:
            rt.poll_facts, rt.poll_asked = facts, now
        waiting = running is None or session.state is SessionState.STARTING
        if rt.poll_asked:
            due = now - rt.poll_asked >= FOLLOW_AFTER
        else:
            due = waiting and (rt.last_poll is None or now - rt.last_poll >= CHARGER_POLL_INTERVAL)
        if due and not rt.polling:
            rt.poll_asked = None
            self._note_refresh(charger, now)
            self._press(charger, rt, now)

    def _note_refresh(self, charger: Charger, now: datetime) -> None:
        """Remember a switch that is about to be turned on, unless it is on already for another reason."""
        entity_id = charger.entities["force_poll"]
        if not entity_id.startswith("switch."):
            return
        known, key = self.store.known.setdefault(charger.id, {}), f"{REFRESH_ON}{entity_id}"
        state = self.hass.states.get(entity_id)
        if key in known or state is None or state.state != "on":
            known[key] = now.timestamp()
            self.charger_rt[charger.id].refresh_offs = 0
            self.store.save()

    def turn_off_refresh(self, charger_id: str, now: datetime) -> None:
        """Turn off a refresh switch that was turned on here and stayed on. Most return by themselves."""
        known, rt = self.store.known.get(charger_id, {}), self.charger_rt[charger_id]
        for key in [key for key in known if key.startswith(REFRESH_ON)]:
            entity_id = key.removeprefix(REFRESH_ON)
            if now.timestamp() - known[key] < REFRESH_OFF_AFTER.total_seconds() or any(
                session.charger_id == charger_id for session in self.store.settling
            ):
                continue
            state = self.hass.states.get(entity_id)
            if state and state.state == "unavailable":
                continue  # nothing can be done until it is back
            entities = self.chargers[charger_id].entities
            controls = any(entities.get(name) == entity_id for name in ("switch", "phases"))
            if state is None or state.state != "on" or controls or rt.refresh_offs >= REFRESH_OFF_TRIES:
                del known[key]
                rt.refresh_offs = 0
                self.store.save()
                continue
            known[key] = now.timestamp()
            rt.refresh_offs += 1
            self.store.save()
            self.manager.commands.run(
                self.hass.services.async_call("switch", "turn_off", {"entity_id": entity_id}, blocking=True),
                f"turn off refreshing of {self.chargers[charger_id].name}",
            )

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
        if not started_or_ended and (
            not self._interval(self.cars[session.car_id], True)
            or (last and now - last < FOLLOW_POWER_INTERVAL)
        ):
            return
        if self.poll(session.car_id, now):
            rt.followed_charging, rt.followed_power, rt.changed_since = charging, power, None

    def _every(self, car: Car, row: Interval) -> timedelta | None:
        """Return the interval of a row, at least a minute; None until its entity tells it for the first time."""
        minutes = row.minutes
        if entity_id := row.minutes_entity:
            value = readings.duration_minutes(self.hass, entity_id)
            minutes = self.store.last_known(car.id, f"{INTERVAL}{entity_id}", value)
        if minutes is None:
            return None
        return max(timedelta(minutes=minutes), LEAST_INTERVAL) if minutes else timedelta()

    def _interval(self, car: Car, charging: bool) -> timedelta | None:
        """Return how often a car is asked now, zero when never, None when nothing is set for its situation."""
        for row in car.intervals:
            if readings.applies(self.hass, car, row, self.chargers.values(), charging):
                if (every := self._every(car, row)) is not None:
                    return every
        return None

    def valid_for(self, car: Car) -> timedelta:
        """Return how long the last value from a car can be used, by how often the car is asked."""
        interval = self._interval(car, True)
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

    def _poll_by_situation(self, car: Car, charging: bool, now: datetime) -> None:
        """Ask a car as often as its situation requires, and once more after it was used.

        The interval is kept even when the car sends nothing new, or is used again and again.
        """
        interval, rt = self._interval(car, charging), self.car_rt[car.id]
        using = next(
            (self._every(car, row) for row in car.intervals if row.situation is Situation.IN_USE), None
        )
        if readings.in_use(self.hass, car):
            rt.in_use = True
        elif rt.in_use and using and interval != timedelta():
            interval = min(using, interval or using)
        else:
            rt.in_use = False
        if not interval:
            return
        # Data that the car has sent by itself count too.
        sent = readings.telemetry_time(self.hass, car)
        if any(at and timedelta() <= now - at < interval for at in (rt.last_poll, sent)):
            return
        if self.poll(car.id, now):
            rt.in_use = False  # it is set again while the car is used

    def poll_regularly(self, now: datetime) -> None:
        """Ask cars by their situation, and shortly after something happened at a charger without a car."""
        charging = {
            session.car_id
            for charger_id, session in self.sessions.items()
            if session.car_id and self.charger_rt[charger_id].charging
        }
        for car_id, car in self.cars.items():
            self._poll_by_situation(car, car_id in charging or bool(self.car_rt[car_id].charging), now)
        for charger_id, rt in self.charger_rt.items():
            session = self.sessions.get(charger_id)
            if session and session.car_id:
                continue
            if charger_id not in self.store.assignments:
                # Look for the car only shortly after something happened at the charger.
                since = max((t for t in (rt.connected_at, rt.charging_at) if t), default=None)
                if since and now - since <= self.manager.matcher.window(charger_id):
                    self.poll_candidates(charger_id, now)
