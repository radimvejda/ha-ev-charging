# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Recognize a car by its power. Pure functions, used only when the time of events does not decide."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import Enum
from statistics import median

from .matching import CarEvidence, ChargerEvidence, _differ

# Power fluctuates when charging starts and after a change of the current.
SETTLED_AFTER = timedelta(seconds=60)
KEEP = timedelta(minutes=10)
MIN_READINGS = 3
MIN_SPAN = timedelta(seconds=60)
MIN_COUNTER_SPAN = timedelta(minutes=2)
STEADY = 0.1
MIN_KW = 1.0

# Usual share of the charger's power that reaches the battery, and the tolerance of a share known from history.
USUAL_SHARE = (0.78, 1.02)
KNOWN_TOLERANCE = 0.05
# A share this far outside the range rules the car out; between the two nothing is decided.
MARGIN = 0.07


@dataclass(frozen=True)
class Level:
    """Steady power in kW with its inaccuracy."""

    low: float
    high: float


@dataclass
class PowerTrace:
    """Recent readings of power, or of an energy counter where there is no power."""

    powers: list[tuple[datetime, float]] = field(default_factory=list)
    energies: list[tuple[datetime, float]] = field(default_factory=list)
    last_energy: float | None = None
    decimals: int = 0

    def clear(self) -> None:
        """Forget everything, charging stopped."""
        self.powers.clear()
        self.energies.clear()
        self.last_energy = None

    def add_power(self, kw: float | None, at: datetime | None) -> None:
        """Add a reading; ``at`` is when it was delivered, so the same one is not counted twice."""
        if kw is None or at is None or (self.powers and at < self.powers[-1][0]):
            return
        if self.powers and at == self.powers[-1][0]:
            self.powers.pop()  # entities of one delivery change one after another
        self.powers.append((at, abs(kw)))
        self.powers = [item for item in self.powers if at - item[0] <= KEEP]

    def add_energy(self, kwh: float | None, at: datetime) -> None:
        """Add a change of the counter. The age of the first value is not known."""
        if kwh is None or kwh == self.last_energy:
            return
        text = f"{kwh:.3f}".rstrip("0")
        self.decimals = max(self.decimals, len(text.partition(".")[2]))
        if self.last_energy is not None:
            if kwh < self.last_energy:
                self.energies.clear()
            self.energies.append((at, kwh))
            self.energies = [item for item in self.energies if at - item[0] <= KEEP]
        self.last_energy = kwh

    def level(self, since: datetime) -> Level | None:
        """Return steady power after ``since``, None until it is known well enough."""
        if self.powers:
            recent: list[tuple[datetime, float]] = []
            for item in reversed(self.powers):
                values = [value for _, value in (*recent, item)]
                if item[0] < since or max(values) - min(values) > STEADY * max(values):
                    break
                recent.append(item)
            if len(recent) < MIN_READINGS or recent[0][0] - recent[-1][0] < MIN_SPAN:
                return None
            middle = median(value for _, value in recent)
            return Level(middle, middle) if middle >= MIN_KW else None
        steps = [item for item in self.energies if item[0] >= since]
        if len(steps) < 2 or steps[-1][0] - steps[0][0] < MIN_COUNTER_SPAN:
            return None
        hours = (steps[-1][0] - steps[0][0]).total_seconds() / 3600
        energy, rounding = steps[-1][1] - steps[0][1], 10**-self.decimals
        if energy / hours < MIN_KW:
            return None
        return Level(max(0.0, energy - rounding) / hours, (energy + rounding) / hours)


class Fit(Enum):
    """Result of comparing one car with one charger."""

    YES = "yes"
    NO = "no"
    # Not enough data yet, more may come.
    WAIT = "wait"
    # Not possible to tell.
    UNKNOWN = "unknown"


def compare(charger: Level, car: Level, known_share: float | None = None) -> Fit:
    """Compare steady power of a charger with the power stored in a battery."""
    low, high = USUAL_SHARE
    if known_share is not None and low <= known_share <= high:
        low, high = max(low, known_share - KNOWN_TOLERANCE), min(high, known_share + KNOWN_TOLERANCE)
    least, most = car.low / charger.high, car.high / max(charger.low, 0.001)
    if low <= least and most <= high:
        return Fit.YES
    if most < low - MARGIN or least > high + MARGIN:
        return Fit.NO
    return Fit.WAIT


@dataclass(kw_only=True)
class PowerEvidence:
    """Measurements of one device."""

    trace: PowerTrace | None
    # When the power had settled after the start or a change of the current; for chargers only.
    settled_at: datetime | None = None


def _fit(
    car: CarEvidence,
    charger: ChargerEvidence,
    power: dict[str, PowerEvidence],
    shares: dict[tuple[str, str], float],
    now: datetime,
) -> Fit:
    if not car.possible(charger.id) or _differ(car, charger, now):
        return Fit.NO
    if not charger.occupied and charger.connected is False:
        return Fit.NO
    car_trace, charger_trace = power[car.id].trace, power[charger.id].trace
    settled_at = power[charger.id].settled_at
    if car_trace is None or charger_trace is None:
        return Fit.UNKNOWN
    if not charger.charging or not car.charging or settled_at is None:
        return Fit.WAIT
    car_level, charger_level = car_trace.level(settled_at), charger_trace.level(settled_at)
    if car_level is None or charger_level is None:
        return Fit.WAIT
    result = compare(charger_level, car_level, shares.get((car.id, charger.id)))
    if result is Fit.NO:
        return result
    window = max(car.response, charger.response)
    if car.charging_at and charger.charging_at and car.charging_at < charger.charging_at - window:
        return Fit.UNKNOWN  # it had been charging before this charger started
    if charger.guest_allowed and charger.id not in car.present_at:
        return Fit.UNKNOWN  # a guest may take the same power while this car charges elsewhere
    return result


def match_power(
    cars: list[CarEvidence],
    chargers: list[ChargerEvidence],
    power: dict[str, PowerEvidence],
    shares: dict[tuple[str, str], float],
    now: datetime,
) -> tuple[dict[str, str], set[str]]:
    """Return certain assignments {charger_id: car_id} and chargers where more data may decide.

    A pair is certain only when every other car is ruled out at that charger and every
    other charger is ruled out for that car. Cars with similar power are never guessed.
    """
    fits = {
        (charger.id, car.id): _fit(car, charger, power, shares, now) for charger in chargers for car in cars
    }
    result: dict[str, str] = {}
    waiting: set[str] = set()
    for (charger_id, car_id), fit in fits.items():
        rivals = [
            other
            for pair, other in fits.items()
            if pair != (charger_id, car_id) and (pair[0] == charger_id or pair[1] == car_id)
        ]
        if fit is Fit.YES and all(rival is Fit.NO for rival in rivals):
            result[charger_id] = car_id
        elif fit in (Fit.YES, Fit.WAIT) and not any(rival in (Fit.YES, Fit.UNKNOWN) for rival in rivals):
            car = next(item for item in cars if item.id == car_id)
            if car.charging:
                waiting.add(charger_id)
    return result, waiting
