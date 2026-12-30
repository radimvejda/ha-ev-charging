# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""The same number of decimals everywhere; stored values and calculations stay precise."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

# Energy is in kWh, state of charge and efficiency in percent.
DIGITS = {
    "charging_minutes": 0,
    "charging_hours": 1,
    "start_soc": 0,
    "end_soc": 0,
    "target_soc": 0,
    "efficiency": 0,
    "energy_provided": 1,
    "energy_useful": 1,
}


def rounded(value: float | None, digits: int) -> float | None:
    """Return a value with the given number of decimals, a whole number without any."""
    return None if value is None else round(value, digits or None)


def shown(record: Mapping[str, Any]) -> dict[str, Any]:
    """Return a copy of a session or a summary with values rounded for people."""
    return {key: rounded(value, DIGITS[key]) if key in DIGITS else value for key, value in record.items()}
