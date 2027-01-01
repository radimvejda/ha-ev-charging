# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Targets for automatic charging: a fixed value, or one that changes during the year."""

from __future__ import annotations

from homeassistant.core import callback
from homeassistant.util import dt as dt_util

from .. import readings
from ..const import GoalKind
from ..modes import Mode, value_on
from .part import Part


class Goals(Part):
    """Know the values of targets. None means that there is no target now."""

    def value(self, goal_id: str) -> float | None:
        """Return the present value: one set by hand or by an automation, otherwise the one from settings.

        A value set for a target that changes during the year lasts until midnight. New settings replace both.
        """
        goal = self.manager.goals_config[goal_id]
        today = dt_util.now().date()
        by_year = goal["kind"] == GoalKind.YEAR
        changed = self.store.goals.get(goal_id)
        if (
            changed
            and changed["saved"] == goal["saved"]
            and (not by_year or changed["day"] == today.isoformat())
        ):
            return changed["value"]
        return value_on(goal["points"], today.day, today.month) if by_year else goal.get("value")

    @callback
    def async_set(self, goal_id: str, value: float | None) -> None:
        """Change the value, or clear it."""
        self.store.goals[goal_id] = {
            "value": value,
            "saved": self.manager.goals_config[goal_id]["saved"],
            "day": dt_util.now().date().isoformat(),
        }
        self.store.save()
        self.manager.evaluate(dt_util.utcnow())

    def of_mode(self, mode: Mode) -> float | None:
        """Return the target of a mode, None when its entity has no usable value."""
        if mode.target_entity is None:
            return float(mode.target)
        value = readings.number(self.hass, mode.target_entity)
        return value if value is not None and 0 <= value <= 100 else None
