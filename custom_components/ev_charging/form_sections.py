# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Collapsible sections of the forms. Stored settings are flat and know nothing about them."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import Any

from homeassistant.data_entry_flow import section
import probatio as vol

# A field must be in the same section as the one its visibility depends on.
CAR_SECTIONS = {
    "battery": ["soc", "battery_capacity", "battery_capacity_kwh", "battery_power", "energy_total"],
    "detection": ["plugged_in", "charging", "fault", "fault_retain"],
    "limits": ["phases", "max_power_kw", "max_current", "pause_for_phases"],
    "control": ["start_button", "stop_button"],
    "telemetry_data": ["telemetry", "response_seconds"],
    # In the order in which the situations are considered
    "refresh": [
        "force_poll",
        "poll_helper",
        "poll_helper_entity",
        "poll_charging",
        "poll_in_use",
        "activity",
        "poll_home",
        "poll_home_entity",
        "poll_home_zone",
        "poll_unused",
        "poll_other",
    ],
    "more": ["source_device", "tracker"],
}
CHARGER_SECTIONS = {
    "control": ["switch", "start_button", "stop_button"],
    "detection": ["connection", "state", "fault", "fault_retain"],
    "metering": ["power", "energy_total", "current", "voltage", "force_poll"],
    "supply": ["current_limit", "current_control", "phases", "phases_control", "pause_for_phases"],
    "session": ["allow_unknown", "idle_minutes", "max_minutes"],
    "more": ["source_device", "zone", "response_seconds"],
}
OPTION_SECTIONS = {
    "limit": [
        "limit_mode",
        "limit_entity",
        "limit_includes_charging",
        "limit_reserve_kw",
        "limit_max_kw",
    ],
    "sessions": ["session_at"],
    "guests": ["allow_guest", "guest_pause_for_phases"],
}


def section_of(sections: Mapping[str, list[str]], field: str) -> str | None:
    """Return the section a field is in."""
    return next((name for name, names in sections.items() if field in names), None)


def flatten(sections: Mapping[str, list[str]], values: Mapping[str, Any]) -> dict[str, Any]:
    """Return values of the form without its sections."""
    result = {key: value for key, value in values.items() if key not in sections}
    for name in sections:
        result |= values.get(name, {})
    return result


def section_errors(sections: Mapping[str, list[str]], errors: Mapping[str, str]) -> dict[str, str]:
    """Return errors at sections, because the form does not show errors of the fields inside."""
    return {section_of(sections, field) or field: error for field, error in errors.items()}


def arrange(
    sections: Mapping[str, list[str]], schema: Mapping[Any, Any], expanded: Collection[str]
) -> dict[Any, Any]:
    """Put fields into sections; those not in any stay above them."""
    fields = {str(key): (key, value) for key, value in schema.items()}
    result: dict[Any, Any] = {
        key: value for name, (key, value) in fields.items() if not section_of(sections, name)
    }
    for name, names in sections.items():
        part = dict(fields[field] for field in names if field in fields)
        result[vol.Required(name)] = section(vol.Schema(part), {"collapsed": name not in expanded})
    return result
