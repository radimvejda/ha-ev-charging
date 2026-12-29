# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Interpretation of vendor specific state texts."""

from __future__ import annotations

import re

DISCONNECTED = "disconnected"
CONNECTED = "connected"
CHARGING = "charging"
COMPLETE = "complete"
FAULT = "fault"
# A fault of a car that prevents charging, unlike any other fault of the car.
CHARGING_FAULT = "charging_fault"

# Vocabulary of the standard Tuya EV charger category.
TUYA_WORK_STATE = {
    "charger_free": DISCONNECTED,
    "charger_insert": CONNECTED,
    "charger_free_fault": None,
    "charger_wait": CONNECTED,
    "charger_charging": CHARGING,
    "charger_pause": CONNECTED,
    "charger_end": COMPLETE,
    "charger_fault": None,
}
# Control pilot voltage (IEC 61851): 12 V no vehicle, 9 V vehicle present, 6 V vehicle ready.
TUYA_CONNECTION_STATE = {
    "controlpi_12v": DISCONNECTED,
    "controlpi_12v_pwm": DISCONNECTED,
    "controlpi_9v": CONNECTED,
    "controlpi_9v_pwm": CONNECTED,
    "controlpi_6v": CONNECTED,
    "controlpi_6v_pwm": CONNECTED,
    "controlpi_error": None,
}
KNOWN = (
    TUYA_WORK_STATE
    | TUYA_CONNECTION_STATE
    | {
        "a": DISCONNECTED,
        "b": CONNECTED,
        "c": CHARGING,
        "suspendedev": CONNECTED,
        "suspendedevse": CONNECTED,
    }
)

_NOT_CONNECTED = {
    "disconnected",
    "unplugged",
    "unconnected",
    "free",
    "available",
    "detached",
    "removed",
    "empty",
}
_AMBIGUOUS = {"fault", "faulted", "error", "unknown", "unavailable", "standby", "idle", "offline"}
_FAULT = {"fault", "faulted", "error", "failure", "alarm", "problem"}
_COMPLETE = {"charged", "complete", "completed", "finished", "finishing", "full", "done", "end"}
_CONNECTED = {
    "connected",
    "plugged",
    "pluggedin",
    "inserted",
    "insert",
    "waiting",
    "wait",
    "paused",
    "pause",
    "preparing",
    "ready",
    "attached",
    "suspended",
    "stopped",
    "scheduled",
}
_NEGATION = {"not", "no", "non"}


def _tokens(value: str) -> list[str]:
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", value)
    return [part for part in re.split(r"[^a-z0-9]+", spaced.lower()) if part]


def guess(value: str) -> str | None:
    """Guess the meaning of a state; None means it proves nothing."""
    key = value.strip().lower()
    if key in KNOWN:
        return KNOWN[key]
    tokens = _tokens(value)
    words = set(tokens)
    if words & _AMBIGUOUS:
        return None
    if words & _NOT_CONNECTED:
        return DISCONNECTED
    if words & _NEGATION:
        if words & {"charging"}:
            return CONNECTED
        if words & (_CONNECTED | {"vehicle", "car", "cable"}):
            return DISCONNECTED
        return None
    if words & _COMPLETE:
        return COMPLETE
    if words & _CONNECTED:
        return CONNECTED
    if "charging" in words:
        return CHARGING
    return None


def is_fault(value: str) -> bool:
    """Guess whether a state reports a fault."""
    words = set(_tokens(value))
    return bool(words & _FAULT) and not words & _NEGATION


def vocabulary(current: str | None, options: list[str]) -> list[str]:
    """Return the states worth offering for an entity."""
    values = set(options)
    if current:
        values.add(current)
    for family in (TUYA_WORK_STATE, TUYA_CONNECTION_STATE):
        if values & set(family):
            values |= set(family)
    return sorted(values - {"unknown", "unavailable", ""})
