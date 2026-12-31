# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Facts about cars and chargers taken from their entities.

Only a change seen while running is an event. An unavailable entity keeps the last fact.
"""

from __future__ import annotations

from datetime import datetime
import logging

from .. import readings
from ..baseline import IdleCounter
from ..const import COUNTER_SETTLED, DISCONNECT_DEBOUNCE, GROWTH_WINDOW, IDENTIFY_WINDOW, POWER_TOLERANCE
from .part import Part

_LOGGER = logging.getLogger(__name__)


class Observer(Part):
    """Keep the volatile facts up to date."""

    def charger(self, charger_id: str, now: datetime, first: bool = False) -> None:
        """Update facts about a charger."""
        charger, rt = self.chargers[charger_id], self.charger_rt[charger_id]
        enabled = readings.charger_enabled(self.hass, charger)
        charging = readings.charger_charging(self.hass, charger)
        connected = readings.charger_connected(self.hass, charger)

        if charging is None and not charger.has("state", "power", "current"):
            # Limited mode: only a switch is known, so rely on the car or on the switch.
            car = self.cars.get(self.manager.assigned_car(charger_id) or "")
            charging = readings.car_charging(self.hass, car) if car else None
            if charging is None:
                charging = enabled if connected is not False else False
            elif enabled is False:
                charging = False

        rt.charging_reported = charging is not None
        rt.silent_since = None if rt.charging_reported else rt.silent_since or now
        # Only a change seen while running is an edge. Unavailable entities keep the last fact.
        if charging is True and rt.charging is False and not first:
            rt.charging_at = now
        if connected is True and rt.connected is False and not first:
            rt.connected_at = now
        if enabled is True and rt.enabled is False:
            rt.stale_since = None
            rt.enabled_at = now
        if enabled is False and rt.enabled:
            rt.disabled_at = now
        if charging is False:
            rt.stale_since = None
        if connected is False:
            rt.disconnected_since = rt.disconnected_since or now
        else:
            rt.disconnected_since = None
        if charging is not None:
            if charging is not rt.charging:
                rt.charging_since = now
            rt.charging = charging
        power = readings.power_kw(self.hass, charger.entities.get("power"))
        high = power is not None and self.manager.results.power_impossible(charger_id, power)
        rt.power_high_since = (rt.power_high_since or now) if high else None
        if (power := self.manager.results.reported_power(charger_id)) is not None and not (
            high and power == rt.power_known
        ):
            rt.power_known, rt.power_known_at = power, now
        if rt.charging:
            rt.provided_meter.add(self.manager.accounting.charger_energy(charger_id), now)
            rt.trace.add_power(power, now)
            rt.trace.add_energy(self.manager.accounting.charger_energy(charger_id), now)
        else:
            rt.trace.clear()
            rt.provided_meter.clear()
            rt.useful_meter.clear()
        if connected is not None:
            rt.connected = connected
        unplugged = rt.disconnected_since if self.disconnected(charger_id, now) else None
        rt.fault_since = self.manager.faults.observe(charger, rt.fault_since, unplugged, now)
        if enabled is not None:
            rt.enabled = enabled

    def counter(self, charger_id: str, now: datetime) -> None:
        """Remember the counter at rest; growth just before a session belongs to the session."""
        charger, rt = self.chargers[charger_id], self.charger_rt[charger_id]
        if not charger.has("energy_total"):
            self.store.idle.pop(charger_id, None)
            return
        if (value := self.manager.accounting.charger_energy(charger_id)) is None:
            # Entities that are not loaded yet after a start of Home Assistant are not an outage.
            if rt.counter_seen and not rt.counter_lost:
                rt.counter_lost, rt.counter_back = True, None
                self.store.idle.pop(charger_id, None)
                self.store.save()
            return
        if rt.charging is None:
            return
        first, rt.counter_seen = not rt.counter_seen, True
        if rt.counter_lost:
            rt.counter_lost, rt.counter_back = False, now
        entity_id = charger.entities["energy_total"]
        idle = self.store.idle.get(charger_id)
        before = idle and idle.value
        if idle and not rt.charging:
            rt.counter_new = False
        if idle is None or idle.entity_id != entity_id:
            rt.counter_new = rt.counter_back is None
            self.store.idle[charger_id] = IdleCounter(entity_id, value, value, now)
        elif (
            charger_id in self.sessions
            or any(session.charger_id == charger_id for session in self.store.settling)
            # A late report of the charging that has ended does not belong to the next one.
            or (rt.stale_since and not rt.stale_growths)
            or (rt.charging is False and rt.charging_since and now - rt.charging_since < COUNTER_SETTLED)
            # Used while Home Assistant was off, or away; the first value after a return may still be old.
            or (not rt.charging and (first or (rt.counter_back and now - rt.counter_back < GROWTH_WINDOW)))
        ):
            idle.rest(value, now)
            return
        else:
            highest = (
                self.manager.current.entity_range(charger_id)[1]
                * self.manager.phases.kw_per_amp(charger_id)
                * POWER_TOLERANCE
            )
            idle.observe(value, now, highest)
        if value != before:
            self.store.save()

    def car(self, car_id: str, now: datetime, first: bool = False) -> None:
        """Update facts about a car."""
        car, rt = self.cars[car_id], self.car_rt[car_id]
        if rt.start_sent:
            if rt.charging or self.manager.car_charger(car_id):
                rt.start_sent = None
            elif now - rt.start_sent >= max(IDENTIFY_WINDOW, car.response):
                rt.start_sent = None
                _LOGGER.warning("%s did not start charging after its start button was pressed", car.name)
        plugged = readings.car_plugged(self.hass, car)
        charging = readings.car_charging(self.hass, car)
        if plugged is True:
            if rt.plugged is False and not first:
                rt.plugged_at = now
            rt.unplugged_at = None
        elif plugged is False and rt.plugged is True:
            rt.unplugged_at = now
        if charging is True and rt.charging is False and not first:
            rt.charging_at = now
        rt.fault_since = self.manager.faults.observe(car, rt.fault_since, rt.unplugged_at, now)
        if plugged is not None:
            rt.plugged = plugged
        if charging is not None:
            if charging is not rt.charging:
                rt.charging_since = now
            rt.charging = charging
        power = readings.power_kw(self.hass, car.entities.get("battery_power"))
        if power is not None:
            rt.power_known, rt.power_known_at = power, now
        if rt.charging:
            if power is not None:
                rt.trace.add_power(power, readings.power_time(self.hass, car))
            rt.trace.add_energy(self.manager.accounting.car_energy(car_id), now)
        else:
            rt.trace.clear()
            if self.manager.car_session(car_id) is None:
                self.store.last_known(car_id, "idle_soc", readings.number(self.hass, car.entities.get("soc")))

    def disconnected(self, charger_id: str, now: datetime) -> bool:
        """Return whether the cable has been disconnected for long enough to believe it."""
        rt = self.charger_rt[charger_id]
        return rt.disconnected_since is not None and now - rt.disconnected_since >= DISCONNECT_DEBOUNCE
