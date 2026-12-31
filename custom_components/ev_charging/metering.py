# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Energy and power from counters and from power readings."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from itertools import pairwise
from typing import ClassVar

from .const import EFFICIENCY_STEP_KWH


@dataclass(kw_only=True)
class Energy:
    """Energy measured from a counter, with a power integral as a fallback."""

    counter: float = 0.0
    integral: float = 0.0
    last_value: float | None = None
    last_change: datetime | None = None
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
        self.last_change = now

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
        if self.last_value is not None and (self.integral < 0.5 or self.counter >= self.integral / 2):
            return self.counter
        if self.integral > 0:
            return self.integral
        return None


@dataclass(kw_only=True)
class Comparison:
    """Share of energy that reaches the battery, measured between two steps of the counter of a charger.

    Both sides are read at the moment the counter moves. A delay of the charger is the same at both ends, so it
    does not matter, unlike in the ratio of the totals.
    """

    source: str | None = None
    # The first and the last step: energy from the charger, energy in the battery
    first_provided: float = 0.0
    first_stored: float = 0.0
    provided: float = 0.0
    # The last result in percent, kept until there is a new one
    percent: float | None = None

    def add(self, provided: float, stored: float, source: str, least: float) -> None:
        """Compare energies when enough has been provided since the last step."""
        if source != self.source or provided < self.provided:
            self.source = source
            self.first_provided = self.provided = provided
            self.first_stored = stored
            return
        if provided - self.provided < EFFICIENCY_STEP_KWH:
            return
        self.provided = provided
        span = provided - self.first_provided
        if span >= least and 0 < stored - self.first_stored <= span:
            self.percent = round((stored - self.first_stored) / span * 100, 1)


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
