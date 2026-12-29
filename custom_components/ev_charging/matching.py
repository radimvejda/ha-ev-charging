# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Decide which car is connected to which charger. Pure functions, no guessing."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from .const import MATCH_WINDOW

CLOCK_TOLERANCE = timedelta(minutes=2)


@dataclass(kw_only=True)
class CarEvidence:
    """What is known about a car that is not assigned yet."""

    id: str
    plugged: bool | None = None
    charging: bool | None = None
    # Chargers the car is certainly not at according to its location.
    away_from: frozenset[str] = frozenset()
    # Chargers whose zone the car is known to be in.
    present_at: frozenset[str] = frozenset()
    plugged_at: datetime | None = None
    charging_at: datetime | None = None
    # When the present value of ``charging`` appeared.
    charging_since: datetime | None = None
    telemetry_at: datetime | None = None
    has_signals: bool = True
    response: timedelta = MATCH_WINDOW

    def possible(self, charger_id: str) -> bool:
        """Return whether the car can be at the charger."""
        return charger_id not in self.away_from and (self.plugged is not False or self.charging is True)

    def certain(self, charger_id: str) -> bool:
        """Return whether the car has a cable in and is not known to be elsewhere."""
        return charger_id not in self.away_from and (self.plugged is True or self.charging is True)

    def fresh(self, since: datetime | None) -> bool:
        """Return whether the state can already reflect a cable connected at ``since``."""
        if since is None or self.telemetry_at is None or self.telemetry_at >= since - CLOCK_TOLERANCE:
            return True
        return any(
            at is not None and at >= since - self.response for at in (self.plugged_at, self.charging_at)
        )


@dataclass(kw_only=True)
class ChargerEvidence:
    """What is known about a charger without a car."""

    id: str
    connected: bool | None = None
    charging: bool | None = None
    # What the charger says about charging, also without a session.
    reported: bool | None = None
    connected_at: datetime | None = None
    charging_at: datetime | None = None
    # When the present value of ``reported`` appeared.
    reported_since: datetime | None = None
    response: timedelta = MATCH_WINDOW
    guest_allowed: bool = False

    @property
    def occupied(self) -> bool:
        """Return whether a car is definitely connected."""
        return self.connected is True or self.charging is True


def _close(first: datetime | None, second: datetime | None, window: timedelta) -> bool:
    return first is not None and second is not None and abs(first - second) <= window


def _differ(car: CarEvidence, charger: ChargerEvidence, now: datetime | None) -> bool:
    """Return whether one side charges and the other does not for longer than a slow report explains."""
    if car.charging is None or charger.reported is None or car.charging is charger.reported:
        return False
    if now is None or car.charging_since is None or charger.reported_since is None:
        return False
    return now - max(car.charging_since, charger.reported_since) > max(car.response, charger.response)


def match(
    cars: list[CarEvidence],
    chargers: list[ChargerEvidence],
    *,
    only_car: bool = False,
    now: datetime | None = None,
) -> dict[str, str]:
    """Return unambiguous assignments as {charger_id: car_id}."""
    result: dict[str, str] = {}

    # 1. The same event seen by both sides at the same time.
    for car_field, charger_field in (("charging_at", "charging_at"), ("plugged_at", "connected_at")):
        free_cars = [c for c in cars if c.id not in result.values()]
        free_chargers = [c for c in chargers if c.occupied and c.id not in result]
        links = [
            (charger.id, car.id)
            for charger in free_chargers
            for car in free_cars
            # Both sides report the same event, each at most its own response time later.
            if car.certain(charger.id)
            and _close(
                getattr(car, car_field),
                getattr(charger, charger_field),
                max(car.response, charger.response),
            )
        ]
        for charger_id, car_id in links:
            if (
                sum(link[0] == charger_id for link in links) == 1
                and sum(link[1] == car_id for link in links) == 1
            ):
                result[charger_id] = car_id

    # 2. Elimination. Any car or charger in an unknown state makes it unsafe, and so does
    # an allowed guest: the connected car may be one that is not configured at all.
    left_chargers = [c for c in chargers if c.id not in result and (c.occupied or c.connected is None)]
    if len(left_chargers) != 1:
        return result
    charger = left_chargers[0]
    left_cars = [
        c
        for c in cars
        if c.possible(charger.id)
        and c.id not in result.values()
        # A car that charges while this charger does not is connected elsewhere.
        and not (c.charging and _differ(c, charger, now))
    ]
    if len(left_cars) == 1 and charger.occupied and not charger.guest_allowed:
        car = left_cars[0]
        known = car.certain(charger.id) and (
            only_car or (car.fresh(charger.connected_at) and not _differ(car, charger, now))
        )
        # A car without any signal can only be assumed when it is the only one.
        if known or (only_car and not car.has_signals):
            result[charger.id] = car.id
    return result
