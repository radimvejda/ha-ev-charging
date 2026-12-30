# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Where the counter of a charger was before charging started. Pure functions.

A charger may report charging later than its counter starts to grow. The last value at rest is
therefore the start of a session that was noticed from outside.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Self

from homeassistant.util import dt as dt_util

from .const import GROWTH_WINDOW, QUIET_COUNTER


@dataclass
class IdleCounter:
    """The counter of a charger without a session."""

    entity_id: str
    # The value at rest, and the last one
    base: float
    value: float
    seen: datetime
    # Since when it grows and no session has started
    grown: datetime | None = None

    def rest(self, value: float, now: datetime) -> None:
        """Start from the present value."""
        self.base = self.value = value
        self.seen, self.grown = now, None

    def observe(self, value: float, now: datetime, highest_kw: float) -> None:
        """Keep the value at rest while the counter grows, if the charger could deliver that much."""
        hours = (now - self.seen + GROWTH_WINDOW).total_seconds() / 3600
        if value == self.value:
            if self.grown and now - self.grown >= GROWTH_WINDOW:
                self.rest(value, now)
        elif self.base <= value <= self.base + highest_kw * hours:
            self.grown = self.grown or now
            self.value = value
        else:
            self.rest(value, now)
        self.seen = now

    def as_dict(self) -> dict[str, Any]:
        """Return a JSON serializable copy."""
        return {
            "entity_id": self.entity_id,
            "base": self.base,
            "value": self.value,
            "seen": self.seen.isoformat(),
            "grown": self.grown.isoformat() if self.grown else None,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Self:
        """Restore stored values."""
        times = {key: dt_util.parse_datetime(data[key]) if data[key] else None for key in ("seen", "grown")}
        return cls(**(data | times))


def start_of_growth(
    points: list[tuple[datetime, float | None]], now: datetime
) -> tuple[datetime, float] | None:
    """Return when the present growth of a counter began and the value before it, from its history.

    The search ends at a time when the counter was not available: it may have been used elsewhere.
    """
    if not points or points[-1][1] is None or now - points[-1][0] >= QUIET_COUNTER:
        return None
    later_at, later = points[-1]
    for at, value in reversed(points[:-1]):
        if value is None or value > later:
            return later_at, later
        if later_at - at >= QUIET_COUNTER:
            return later_at, value
        later_at, later = at, value
    return later_at, later
