# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Energy and power from counters and from power readings."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from itertools import pairwise
from typing import ClassVar

from .const import MOST_POINTS, POINTS_APART, SAME_READING


@dataclass(kw_only=True)
class Energy:
    """Energy measured from a counter, with a power integral as a fallback."""

    counter: float = 0.0
    integral: float = 0.0
    last_value: float | None = None
    last_change: datetime | None = None
    previous_change: datetime | None = None
    last_power_at: datetime | None = None

    def add_counter(self, value: float | None, now: datetime) -> None:
        """Process a reading of a cumulative or per-session counter."""
        if value is None or value == self.last_value:
            return
        if self.last_value is not None and self.last_change is not None:
            # A big drop means that the counter was reset; a small one is only rounding.
            delta = value - self.last_value
            if delta < 0:
                delta = value if value < self.last_value / 2 else 0.0
            hours = max(0.0, (now - self.last_change).total_seconds() / 3600)
            # Ignore jumps no charger could deliver, e.g. a counter briefly reading zero.
            if delta <= 50 * hours + 1:
                self.counter += delta
        self.last_value = value
        self.previous_change, self.last_change = self.last_change, now

    def add_power(self, power: float | None, now: datetime) -> bool:
        """Integrate power; long gaps are skipped rather than guessed. Return whether time was covered."""
        covered = False
        if power is not None and self.last_power_at is not None:
            seconds = (now - self.last_power_at).total_seconds()
            if covered := 0 <= seconds <= 120:
                self.integral += abs(power) * seconds / 3600
        self.last_power_at = now if power is not None else None
        return covered

    @property
    def kwh(self) -> float | None:
        """Return the best available amount."""
        if self.by_counter:
            return self.counter
        if self.integral > 0:
            return self.integral
        return None

    @property
    def by_counter(self) -> bool:
        """Return whether the counter is used and not the power."""
        return self.last_value is not None and (self.integral < 0.5 or self.counter >= self.integral / 2)


@dataclass(kw_only=True)
class Point:
    """Energy known at one moment, and power when the energy is added up from it."""

    at: datetime
    energy: float
    power: float = 0.0


@dataclass(kw_only=True)
class Readings:
    """Readings of energy from one side, which allow to tell the energy at any moment between them."""

    points: list[Point] = field(default_factory=list)
    # A value from before the first change, which may have been reached any time before
    first_value: float | None = None
    # When the last reading came; its own time may be older
    arrived: datetime | None = None

    def add_value(self, at: datetime, energy: float, now: datetime) -> None:
        """Add energy from a counter or from the state of charge. Only its changes tell when it was reached."""
        if self.first_value is None:
            self.first_value = energy
        elif energy != (self.points[-1].energy if self.points else self.first_value):
            self._add(Point(at=at, energy=energy), now)

    def add_power(self, at: datetime, power: float, now: datetime) -> None:
        """Add power, which is taken as changing evenly between two readings."""
        if not self.points:
            self._add(Point(at=at, energy=0.0, power=power), now)
            return
        before = self.points[-1]
        if at == before.at and power != before.power and len(self.points) > 1:
            before = self.points[-2]
        if at > before.at:
            hours = (at - before.at).total_seconds() / 3600
            energy = before.energy + (before.power + power) / 2 * hours
            self._add(Point(at=at, energy=energy, power=power), now)

    def _add(self, point: Point, now: datetime) -> None:
        """Add a point, or correct the last one when entities of one device change one after another."""
        if self.points and point.at <= self.points[-1].at:
            if point.at == self.points[-1].at and self.arrived and now - self.arrived <= SAME_READING:
                self.points[-1] = point
            return
        self.arrived = now
        if len(self.points) > 1 and point.at - self.points[-2].at < POINTS_APART:
            self.points[-1] = point
        else:
            self.points.append(point)
        if len(self.points) > MOST_POINTS:
            del self.points[1:-1:2]

    def energy_at(self, moment: datetime) -> float:
        """Return energy at a moment between the first and the last point."""
        for before, after in pairwise(self.points):
            if before.at <= moment <= after.at:
                share = (moment - before.at) / (after.at - before.at)
                return before.energy + (after.energy - before.energy) * share
        return self.points[-1].energy

    def forget_before(self, moment: datetime) -> None:
        """Remove points that are not needed any more. One is left for a correction of the next one."""
        while len(self.points) > 2 and self.points[2].at <= moment:
            del self.points[0]


@dataclass(kw_only=True)
class Comparison:
    """Share of energy that reaches the battery, with both energies from the same moment.

    A charger and a car never send data together. Energy is therefore compared at the last moment up to which
    both are known: one side was read then, the other is calculated from its readings before and after. Only
    growth since the first such moment counts, so a steady delay of one side does not matter.
    """

    source: str | None = None
    provided: Readings = field(default_factory=Readings)
    stored: Readings = field(default_factory=Readings)
    # Energies at the first moment
    since: datetime | None = None
    first_provided: float = 0.0
    first_stored: float = 0.0
    # Growth since then, and before the last interruption
    grown_provided: float = 0.0
    grown_stored: float = 0.0
    earlier_provided: float = 0.0
    earlier_stored: float = 0.0
    # The last result, kept until there is a new one
    percent: float | None = None

    def use(self, source: str) -> None:
        """Start again when energies are determined another way."""
        if source != self.source:
            self.interrupt()
            self.source, self.earlier_provided, self.earlier_stored = source, 0.0, 0.0

    def interrupt(self) -> None:
        """Do not calculate anything between the readings before and after a break."""
        self.earlier_provided += self.grown_provided
        self.earlier_stored += self.grown_stored
        self.grown_provided = self.grown_stored = 0.0
        self.provided, self.stored, self.since = Readings(), Readings(), None

    def update(self, least: float) -> None:
        """Compare the energies once at least this much has been provided."""
        provided, stored = self.provided, self.stored
        if not provided.points or not stored.points:
            return
        moment = min(provided.points[-1].at, stored.points[-1].at)
        if self.since is None:
            first = max(provided.points[0].at, stored.points[0].at)
            if moment < first:
                return
            self.since = first
            self.first_provided, self.first_stored = provided.energy_at(first), stored.energy_at(first)
        self.grown_provided = provided.energy_at(moment) - self.first_provided
        self.grown_stored = stored.energy_at(moment) - self.first_stored
        provided.forget_before(moment)
        stored.forget_before(moment)
        all_provided = self.earlier_provided + self.grown_provided
        all_stored = self.earlier_stored + self.grown_stored
        if all_provided >= least and 0 < all_stored <= all_provided:
            self.percent = round(all_stored / all_provided * 100, 1)


@dataclass
class CounterPower:
    """Average power derived from a counter of energy, total or per session."""

    WINDOW: ClassVar[timedelta] = timedelta(minutes=5)
    SHORTEST: ClassVar[timedelta] = timedelta(seconds=60)

    last_value: float | None = None
    # Moments when the counter moved and its value since then.
    steps: list[tuple[datetime, float]] = field(default_factory=list)

    def clear(self) -> None:
        """Forget everything, charging stopped."""
        self.last_value = None
        self.steps.clear()

    def add(self, value: float | None, now: datetime) -> None:
        """Process a reading. The first one only sets the base, its age is not known."""
        if value is None or value == self.last_value:
            return
        if self.last_value is not None:
            if value < self.last_value:
                if value >= self.last_value / 2:
                    return  # only rounding
                self.steps.clear()
            self.steps.append((now, value))
            del self.steps[:-60]
        self.last_value = value

    def kw(self, now: datetime) -> float | None:
        """Return power in kW, None until the counter moved twice in a reasonable time."""
        if len(self.steps) < 2:
            return None
        end, value = self.steps[-1]
        older = [step for step in self.steps[:-1] if end - step[0] >= self.SHORTEST]
        if not older:
            return None
        recent = [step for step in older if end - step[0] <= self.WINDOW]
        start, base = recent[0] if recent else older[-1]
        power = (value - base) / ((end - start).total_seconds() / 3600)
        # A counter that stopped moving means that power has dropped.
        used = [step[1] for step in self.steps if step[0] >= start]
        largest = max(after - before for before, after in pairwise(used))
        if (quiet := (now - end).total_seconds() / 3600) > 0:
            power = min(power, largest / quiet)
        return power
