# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Diagnostics without identifying data."""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant

from . import EVChargingConfigEntry
from .const import CONF_HOME_ENTITY
from .stored import to_stored


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: EVChargingConfigEntry
) -> dict[str, Any]:
    """Return configuration, mapped states and runtime data."""
    manager = entry.runtime_data

    def device(item: Any) -> dict[str, Any]:
        return {
            "id": item.id,
            "settings": {key: value for key, value in item.settings.items() if key != CONF_HOME_ENTITY},
            "meaning": dict(item.states),
            "entities": {
                key: state.state if (state := hass.states.get(entity_id)) else None
                for key, entity_id in item.entities.items()
                if key != "tracker"
            },
        }

    return {
        "options": dict(entry.options),
        "cars": [device(car) for car in manager.cars.values()],
        "chargers": [
            device(charger) | {"status": manager.status.of_charger(charger.id)}
            for charger in manager.chargers.values()
        ],
        "assignments": manager.store.assignments,
        "sessions": [to_stored(session) for session in manager.sessions.values()],
        "finishing": [to_stored(session) for session in manager.closing.finishing],
        "idle_counters": {key: to_stored(idle) for key, idle in manager.store.idle.items()},
        "requested_current": manager.store.requested,
        "phase_change": manager.store.phase_change,
        "last_known": manager.store.known,
        "paused": sorted(manager.store.paused),
        "limit_budget": manager.power_limit.budget,
        "history_count": len(manager.store.history),
    }
