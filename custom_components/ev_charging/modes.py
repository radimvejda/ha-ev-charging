# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Modes of automatic charging and targets that change during the year. Pure functions and data."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from itertools import pairwise
from typing import Any, Self

from homeassistant.util import dt as dt_util

from .const import AtEnd, ModeKind

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
# Any year without 29 February, which counts as the day before
COMMON_YEAR = 2025
YEAR_DAYS = 365


@dataclass(frozen=True, kw_only=True)
class Mode:
    """When a car is charged automatically and how much."""

    id: str
    name: str
    kind: ModeKind
    target: float | str
    reserve: float = 0
    # Days when an interval begins, or when a continuous mode applies; empty means every day.
    days: tuple[str, ...] = ()
    start: time = time()
    end: time = time()
    at_end: AtEnd = AtEnd.FINISH

    @classmethod
    def from_stored(cls, data: Mapping[str, Any]) -> Self:
        """Build the mode from settings of a car."""
        return cls(
            id=data["id"],
            name=data["name"],
            kind=ModeKind(data["kind"]),
            target=data["target"],
            reserve=float(data.get("reserve") or 0),
            days=tuple(data.get("days") or ()),
            start=time.fromisoformat(data.get("start") or "00:00:00"),
            end=time.fromisoformat(data.get("end") or "00:00:00"),
            at_end=AtEnd(data.get("at_end") or AtEnd.FINISH),
        )

    @property
    def timed(self) -> bool:
        """Return whether the mode applies in an interval."""
        return self.kind is ModeKind.INTERVAL

    @property
    def target_entity(self) -> str | None:
        """Return the entity that tells the target."""
        return self.target if isinstance(self.target, str) else None

    def _on(self, day: date) -> bool:
        return not self.days or DAYS[day.weekday()] in self.days

    def window(self, now: datetime) -> datetime | None:
        """Return since when the mode applies, None when it does not. A continuous one applies since midnight."""
        local = dt_util.as_local(now)
        today = local.date()
        if not self.timed:
            return dt_util.start_of_local_day(today) if self._on(today) else None
        # An interval over midnight may have begun yesterday.
        for day in (today, today - timedelta(days=1)):
            end_day = day if self.end > self.start else day + timedelta(days=1)
            begins = datetime.combine(day, self.start, local.tzinfo)
            if self._on(day) and begins <= local < datetime.combine(end_day, self.end, local.tzinfo):
                return begins
        return None


def day_of_year(day: int, month: int) -> int:
    """Return the order of a day in a year of 365 days."""
    return date(COMMON_YEAR, month, 28 if (day, month) == (29, 2) else day).timetuple().tm_yday


def value_on(points: Iterable[Mapping[str, Any]], day: int, month: int) -> int:
    """Return the value for a day, on straight lines between entered days, also over the end of the year."""
    known = sorted((day_of_year(int(p["day"]), int(p["month"])), float(p["value"])) for p in points)
    x = day_of_year(day, month)
    ring = [
        (known[-1][0] - YEAR_DAYS, known[-1][1]),
        *known,
        (known[0][0] + YEAR_DAYS, known[0][1]),
    ]
    for (x0, y0), (x1, y1) in pairwise(ring):
        if x0 <= x <= x1:
            return round(y0 + (y1 - y0) * (x - x0) / (x1 - x0))
    raise AssertionError("the ring covers the whole year")
