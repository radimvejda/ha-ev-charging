# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Sharing of a limited total power between chargers. Pure functions."""

from __future__ import annotations

from dataclasses import dataclass
import math


@dataclass(kw_only=True)
class Load:
    """A charger asking for current, ordered by priority in the list."""

    id: str
    min_current: float
    max_current: float
    kw_per_amp: float
    adjustable: bool = True
    step: float = 1.0


def allocate(budget_kw: float, loads: list[Load]) -> dict[str, float | None]:
    """Return the allowed current per charger; None means it has to wait."""
    result: dict[str, float | None] = {}
    left = budget_kw
    accepted: list[Load] = []
    for load in loads:
        needed = (load.min_current if load.adjustable else load.max_current) * load.kw_per_amp
        if needed <= left + 1e-6:
            left -= needed
            accepted.append(load)
            result[load.id] = load.min_current if load.adjustable else load.max_current
        else:
            result[load.id] = None

    # Split the rest evenly; what one charger cannot use goes to the others.
    growing = [load for load in accepted if load.adjustable and load.max_current > load.min_current]
    while growing and left > 1e-6:
        share = left / len(growing)
        for load in list(growing):
            current = result[load.id] or 0.0
            extra = min(share / load.kw_per_amp, load.max_current - current)
            result[load.id] = current + extra
            left -= extra * load.kw_per_amp
            if current + extra >= load.max_current - 1e-6:
                growing.remove(load)
        if share < 0.01:
            break

    for load in accepted:
        if load.adjustable:
            current = result[load.id] or 0.0
            steps = math.floor((current - load.min_current) / load.step + 1e-6)
            result[load.id] = round(load.min_current + steps * load.step, 2)
    return result
