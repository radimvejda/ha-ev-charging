# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Interpretation of vendor specific state texts."""

from __future__ import annotations

from collections.abc import Mapping
import re

DISCONNECTED = "disconnected"
CONNECTED = "connected"
CHARGING = "charging"
COMPLETE = "complete"
FAULT = "fault"
# None of the meanings above; how it is called depends on what the entity is for.
IGNORED = "ignored"
NOT_CHARGING = "not_charging"
NO_FAULT = "no_fault"
# What all states that are not listed mean
OTHER = "other"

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


def single_meanings(entities: Mapping[str, str], states: Mapping[str, list[str]]) -> dict[str, list[str]]:
    """Leave every state of an entity in one field only, also when the entity answers two questions.

    What remains is the meaning that applied so far. Charging and complete prove a cable by themselves.
    The same fault may be in both parts of a shared entity.
    """
    result = {field: list(values) for field, values in states.items()}
    used: dict[str, dict[str, list[str]]] = {}
    for field, values in result.items():
        key, _, meaning = field.rpartition("_")
        for value in values if key in entities else ():
            used.setdefault(entities[key], {}).setdefault(value, []).append(meaning)
    for field in result:
        key, _, meaning = field.rpartition("_")
        if key in entities:
            result[field] = [
                value for value in result[field] if meaning == _strongest(used[entities[key]][value])
            ]
    return result


def _strongest(meanings: list[str]) -> str:
    order = [FAULT, CHARGING, COMPLETE, CONNECTED, DISCONNECTED]
    if DISCONNECTED in meanings and CONNECTED not in meanings:
        order = [FAULT, CHARGING, DISCONNECTED, COMPLETE]
    return next((meaning for meaning in order if meaning in meanings), meanings[0])


_PHASE_WORDS = {
    1: {"single", "singlephase", "one", "mono", "jedna", "jednofázově", "jednofázový", "jednofázové"},
    2: {"two", "twophase", "dvě", "dvoufázově", "dvoufázový", "dvoufázové"},
    3: {"three", "threephase", "tri", "tři", "třífázově", "třífázový", "třífázové"},
}


def guess_phases(value: str) -> int | None:
    """Guess how many phases a state means."""
    try:
        number = float(value)
    except ValueError:
        pass
    else:
        return int(number) if number in (1, 2, 3) else None
    text = value.strip().lower()
    if lines := set(re.findall(r"l([123])", text)):
        return len(lines)
    if found := set(re.findall(r"(?<!\d)([123])[\s_-]*(?:p|f)", text)):
        return int(found.pop()) if len(found) == 1 else None
    words = {word for word in re.split(r"[\W_]+", text) if word}
    meant = [number for number, known in _PHASE_WORDS.items() if words & known]
    return meant[0] if len(meant) == 1 else None
