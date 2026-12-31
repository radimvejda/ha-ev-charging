# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Stored data of versions before 0.17.0 converted to the present shape.

They were in one file. It is only read, so it stays as a backup from the time of the update.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .const import CONF_LEGACY_ID, FORMER_STORAGE_KEY, FORMER_STORAGE_VERSION

# Fields of a session that were side by side, by the group they are in now
_GROUPS = {
    "progress": (
        "began",
        "enabled_at",
        "enabled_seen",
        "charging_started",
        "charging_seconds",
        "accounted_at",
        "idle_since",
        "stopping_at",
        "ended",
        "end_reason",
        "quiet_since",
    ),
    "energy": ("provided", "useful", "unmeasured", "lost_at", "returned_at"),
    "battery": ("start_soc", "start_soc_verified", "end_soc", "end_soc_verified", "snapshots"),
    "interruption": (
        "interrupted_by",
        "restart_since",
        "restarts",
        "restart_failed",
        "original_limit",
        "original_phases",
        "fitted_phases",
    ),
    "sent": ("car_start_sent", "charger_start_sent", "stop_repeated", "stop_announced", "guest_refused"),
}
_RENAMED = {"energy_doubtful": "doubtful", "energy_snapshots": "snapshots"}


class _FormerStore(Store[dict[str, Any]]):
    async def _async_migrate_func(
        self, old_major_version: int, old_minor_version: int, old_data: dict[str, Any]
    ) -> dict[str, Any]:
        """Mark data of 0.2.0, which have a different shape."""
        return {"legacy": old_data}


async def async_load_former(hass: HomeAssistant, entry: ConfigEntry) -> dict[str, Any] | None:
    """Return data from the former file in the present shape, None when there is none."""
    store = _FormerStore(hass, FORMER_STORAGE_VERSION, FORMER_STORAGE_KEY, read_only=True)
    if not (data := await store.async_load()):
        return None
    if isinstance(legacy := data.get("legacy"), dict):
        return _legacy(legacy, entry)
    sessions, settling = data.get("sessions"), data.get("settling")
    if isinstance(sessions, dict):
        data["sessions"] = {key: _grouped(session) for key, session in sessions.items()}
    if isinstance(settling, list):
        data["settling"] = [_grouped(session) for session in settling]
    return data


def _grouped(session: Any) -> Any:
    """Return a stored session with its fields in groups."""
    if not isinstance(session, dict):
        return session
    result = dict(session)
    for group, names in _GROUPS.items():
        result[group] = {name: result.pop(name) for name in names if name in result}
    for old, new in _RENAMED.items():
        if old in result:
            result["energy"][new] = result.pop(old)
    return result


def _legacy(legacy: dict[str, Any], entry: ConfigEntry) -> dict[str, Any]:
    """Return the history of 0.2.0, once the devices are known."""
    history: list[dict[str, Any]] = []
    by_id = {
        (sub.subentry_type, sub.data[CONF_LEGACY_ID]): sub
        for sub in entry.subentries.values()
        if sub.data.get(CONF_LEGACY_ID)
    }
    for old in legacy.get("history", []):
        start, end = old.get("started_at"), old.get("ended_at")
        if not start or not end:
            continue
        car = by_id.get(("car", old.get("car_id")))
        charger = by_id.get(("charger", old.get("charger_id")))
        minutes = (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds() / 60
        history.append(
            {
                "session_id": old.get("session_id"),
                "charger_id": charger.subentry_id if charger else None,
                "charger": charger.title if charger else old.get("charger_id"),
                "car_id": car.subentry_id if car else None,
                "car": car.title if car else old.get("car_id"),
                "guest": False,
                "origin": "imported",
                "start": start,
                "end": end,
                "end_reason": old.get("end_reason"),
                "charging_minutes": round(minutes, 1),
                "start_soc": old.get("start_soc"),
                "start_soc_verified": bool(old.get("start_soc_valid")),
                "end_soc": old.get("final_soc"),
                "end_soc_verified": bool(old.get("final_telemetry_fresh")),
                "target_soc": old.get("target_soc"),
                "energy_provided": old.get("energy_charged_kwh"),
                "energy_useful": None,
                "energy_useful_source": None,
                "efficiency": None,
            }
        )
    return {"history": history}
