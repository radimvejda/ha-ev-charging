# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Chargers that keep reporting charging after it has ended.

Some send their data many minutes late. Time alone therefore never proves new charging; the charger is not
trusted until it reports the end, its switch is turned on again, or something else shows new charging.
"""

from __future__ import annotations

from datetime import datetime

from .. import readings
from ..const import CHARGING_POWER_KW, CLEAR_TIMEOUT, GROWTH_WINDOW
from ..models import Car
from ..runtime import ChargerRuntime
from .part import Part

STORED = "stale_charging"


class Leftover(Part):
    """Tell reported charging that is left from the last session from a new one."""

    def expect(self, charger_id: str, now: datetime) -> None:
        """Do not trust charging reported by a charger from now on."""
        rt = self.charger_rt[charger_id]
        rt.stale_since, rt.stale_counter, rt.stale_growths = now, None, 0
        rt.stale_power = rt.stale_car_power = None

    def update(self, charger_id: str, now: datetime) -> None:
        """Trust the charger again once new charging is proved."""
        rt = self.charger_rt[charger_id]
        if rt.stale_since is None:
            return
        self.manager.telemetry.refresh_charger(charger_id, now, CLEAR_TIMEOUT)
        if self._charges_again(charger_id, rt.stale_since, now):
            rt.stale_since = None

    def _charges_again(self, charger_id: str, since: datetime, now: datetime) -> bool:
        """Return whether something proves new charging at a charger that never reported the end.

        The switch turned on again and a reported end are handled where the charger is observed.
        """
        charger, rt = self.chargers[charger_id], self.charger_rt[charger_id]
        # Power that changes is measured now. An old value stays the same, also after an outage.
        power = readings.power_kw(self.hass, charger.entities.get("power"))
        car = self.cars.get(self.manager.assigned_car(charger_id) or "")
        car_power = readings.power_kw(self.hass, car.entities.get("battery_power")) if car else None
        early = now - since < CLEAR_TIMEOUT
        if early or rt.stale_power is None:
            rt.stale_power = power
        if early or rt.stale_car_power is None:
            rt.stale_car_power = car_power
        if early:
            return False
        if car and (by_car := self._by_car(car, car_power, rt, since + CLEAR_TIMEOUT)) is not None:
            return by_car
        if power is not None and power != rt.stale_power and power >= CHARGING_POWER_KW:
            return True
        if (value := self.manager.accounting.charger_energy(charger_id)) is None:
            return False
        if now - since < GROWTH_WINDOW or rt.stale_counter is None or value < rt.stale_counter:
            rt.stale_counter, rt.stale_growths = value, 0
        elif value > rt.stale_counter:
            rt.stale_counter = value
            rt.stale_growths += 1  # one may still be a late report
        return rt.stale_growths >= 2

    def _by_car(self, car: Car, power: float | None, rt: ChargerRuntime, since: datetime) -> bool | None:
        """Return whether a car started after a time, False when it does not charge, None if it cannot tell."""
        if power is not None:
            if abs(power) < CHARGING_POWER_KW:
                rt.stale_car_power = power
                return False
            return True if power != rt.stale_car_power else None
        car_rt = self.car_rt[car.id]
        if car_rt.charging is False:
            return False
        return True if car_rt.charging and car_rt.charging_at and car_rt.charging_at >= since else None

    def remember(self, charger_id: str) -> None:
        """Keep over a restart that a charger is not trusted, and whether its switch was on."""
        rt, known = self.charger_rt[charger_id], self.store.known.get(charger_id, {})
        wanted = None if rt.stale_since is None else float(rt.enabled is not False)
        if known.get(STORED) == wanted:
            return
        if wanted is None:
            del known[STORED]
        else:
            self.store.known.setdefault(charger_id, {})[STORED] = wanted
        self.store.save()

    def restore(self, charger_id: str, now: datetime) -> None:
        """Continue after a restart, unless the charger reported the end or was turned on meanwhile."""
        rt = self.charger_rt[charger_id]
        enabled = self.store.known.get(charger_id, {}).get(STORED)
        if enabled is None or rt.charging is False or (rt.enabled and not enabled):
            return
        if rt.enabled is None and not enabled:
            rt.enabled = False
        self.expect(charger_id, now)
