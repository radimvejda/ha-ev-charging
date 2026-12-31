# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Persistent sessions, assignments, history and statistics."""

from __future__ import annotations

from datetime import datetime
from itertools import islice
from statistics import median
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .baseline import IdleCounter
from .const import CONF_LEGACY_ID, GUEST_ID, HISTORY_LIMIT, STORAGE_KEY, STORAGE_VERSION
from .models import Session

EMPTY_TOTALS = {"sessions": 0, "energy_provided": 0.0, "energy_useful": 0.0, "charging_minutes": 0.0}


class _Store(Store[dict[str, Any]]):
    async def _async_migrate_func(
        self, old_major_version: int, old_minor_version: int, old_data: dict[str, Any]
    ) -> dict[str, Any]:
        """Keep data of 0.2.0; they are converted once the devices are known."""
        return {"legacy": old_data}


class SessionStore:
    """Data that survive a restart."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Prepare empty data."""
        self._store = _Store(hass, STORAGE_VERSION, STORAGE_KEY)
        self._entry = entry
        self.sessions: dict[str, Session] = {}
        self.settling: list[Session] = []
        self.assignments: dict[str, dict[str, Any]] = {}
        self.targets: dict[str, float] = {}
        self.requested: dict[str, float] = {}
        # Phases that wait for charging to stop, by charger
        self.phase_change: dict[str, int] = {}
        # Chargers where the change only returns phases after a session
        self.phase_restore: set[str] = set()
        # Last known values of entities that only inform, by car or charger
        self.known: dict[str, dict[str, float]] = {}
        # Counters of chargers without a session
        self.idle: dict[str, IdleCounter] = {}
        self.paused: set[str] = set()
        self.owned: set[str] = set()
        self.stopping: set[str] = set()
        # When the car was asked to stop, by charger
        self.car_stop: dict[str, str] = {}
        # Faults that stay until they are cleared, by car or charger
        self.held_faults: dict[str, dict[str, Any]] = {}
        # Retained faults ended by a restart of the device, until the next session
        self.past_faults: dict[str, list[str]] = {}
        # When charging of a guest was stopped because guests are forbidden, by charger
        self.refused: dict[str, str] = {}
        self.history: list[dict[str, Any]] = []
        self.totals: dict[str, dict[str, float]] = {}
        # Notifications that are now visible, by tag.
        self.notified: dict[str, dict[str, Any]] = {}

    async def async_load(self) -> None:
        """Load stored data."""
        data = await self._store.async_load() or {}
        if legacy := data.get("legacy"):
            self._import_legacy(legacy)
            self.save()
            return
        self.sessions = {key: Session.from_dict(value) for key, value in data.get("sessions", {}).items()}
        self.settling = [Session.from_dict(value) for value in data.get("settling", [])]
        self.assignments = data.get("assignments", {})
        self.targets = data.get("targets", {})
        self.requested = data.get("requested", {})
        self.phase_change = data.get("phase_change", {})
        self.phase_restore = set(data.get("phase_restore", []))
        self.known = data.get("known", {})
        self.idle = {key: IdleCounter.from_dict(value) for key, value in data.get("idle", {}).items()}
        self.paused = set(data.get("paused", []))
        self.owned = set(data.get("owned", []))
        self.stopping = set(data.get("stopping", []))
        self.refused = data.get("refused", {})
        self.car_stop = data.get("car_stop", {})
        self.held_faults = data.get("held_faults", {})
        self.past_faults = data.get("past_faults", {})
        self.history = data.get("history", [])
        self.totals = data.get("totals", {})
        if GUEST_ID not in self.totals:
            # Guests charged before they had totals of their own.
            self.totals[GUEST_ID] = dict(EMPTY_TOTALS)
            for record in self.history:
                if record.get("guest") and record["car_id"] is None:
                    self._add_totals(GUEST_ID, record)
        self.notified = data.get("notified", {})

    def _import_legacy(self, legacy: dict[str, Any]) -> None:
        by_id = {
            (sub.subentry_type, sub.data[CONF_LEGACY_ID]): sub
            for sub in self._entry.subentries.values()
            if sub.data.get(CONF_LEGACY_ID)
        }
        for old in legacy.get("history", []):
            start, end = old.get("started_at"), old.get("ended_at")
            if not start or not end:
                continue
            car = by_id.get(("car", old.get("car_id")))
            charger = by_id.get(("charger", old.get("charger_id")))
            minutes = (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds() / 60
            self.add_history(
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

    def prune(self, cars: set[str], chargers: set[str]) -> None:
        """Forget state of removed devices. History stays."""
        self.sessions = {k: v for k, v in self.sessions.items() if k in chargers}
        for session in (*self.sessions.values(), *self.settling):
            if session.car_id not in cars:
                session.car_id = None
        self.assignments = {
            key: value
            for key, value in self.assignments.items()
            if key in chargers and (value.get("car") is None or value["car"] in cars)
        }
        self.targets = {k: v for k, v in self.targets.items() if k in cars}
        self.requested = {k: v for k, v in self.requested.items() if k in chargers}
        self.phase_change = {k: v for k, v in self.phase_change.items() if k in chargers}
        self.phase_restore &= chargers
        self.known = {k: v for k, v in self.known.items() if k in chargers | cars}
        self.idle = {k: v for k, v in self.idle.items() if k in chargers}
        self.car_stop = {k: v for k, v in self.car_stop.items() if k in chargers}
        self.past_faults = {k: v for k, v in self.past_faults.items() if k in chargers | cars}
        self.held_faults = {k: v for k, v in self.held_faults.items() if k in chargers | cars}
        self.paused &= chargers
        self.owned &= chargers
        self.stopping &= chargers
        self.refused = {k: v for k, v in self.refused.items() if k in chargers}

    def last_known(self, device_id: str, key: str, value: float | None) -> float | None:
        """Remember a value of an entity; return it, or the last one while it is not available."""
        last = self.known.get(device_id, {}).get(key)
        if value is None or value == last:
            return last
        self.known.setdefault(device_id, {})[key] = value
        self.save()
        return value

    def add_history(self, record: dict[str, Any]) -> None:
        """Store a finished session and add it to lifetime totals."""
        self.history.append(record)
        del self.history[:-HISTORY_LIMIT]
        for key in (record["car_id"] or (GUEST_ID if record["guest"] else None), record["charger_id"]):
            if key is not None:
                self._add_totals(key, record)
        self.save()

    def _add_totals(self, key: str, record: dict[str, Any]) -> None:
        totals = self.totals.setdefault(key, dict(EMPTY_TOTALS))
        totals["sessions"] += 1
        for name in ("energy_provided", "energy_useful", "charging_minutes"):
            totals[name] += record.get(name) or 0

    def last_guest(self) -> dict[str, Any] | None:
        """Return the last session of a guest."""
        return next((r for r in reversed(self.history) if r["guest"] and r["car_id"] is None), None)

    def last(self, key: str, device_id: str) -> dict[str, Any] | None:
        """Return the last session of a car or charger."""
        return next((r for r in reversed(self.history) if r[key] == device_id), None)

    def usual_share(self, car_id: str, charger_id: str) -> float | None:
        """Return the usual share of energy that reached the battery, None without enough longer sessions.

        The state of charge in whole percents is precise enough only for more energy. More than was provided
        cannot be stored, such older records are left out.
        """
        shares = (
            record["efficiency"] / 100
            for record in reversed(self.history)
            if record["car_id"] == car_id
            and record["charger_id"] == charger_id
            and 0 < (record.get("efficiency") or 0) <= 100
            and (record.get("energy_provided") or 0)
            >= (20 if record.get("energy_useful_source") == "soc" else 10)
        )
        latest = list(islice(shares, 10))
        return median(latest) if len(latest) >= 3 else None

    def query(
        self,
        car_id: str | None = None,
        charger_id: str | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> list[dict[str, Any]]:
        """Return matching sessions, newest first."""

        def matches(record: dict[str, Any]) -> bool:
            began = dt_util.parse_datetime(record["start"])
            return (
                (car_id is None or record["car_id"] == car_id)
                and (charger_id is None or record["charger_id"] == charger_id)
                and (start is None or (began is not None and began >= start))
                and (end is None or (began is not None and began < end))
            )

        return [record for record in reversed(self.history) if matches(record)]

    def _as_dict(self) -> dict[str, Any]:
        return {
            "sessions": {key: value.as_dict() for key, value in self.sessions.items()},
            "settling": [value.as_dict() for value in self.settling],
            "assignments": self.assignments,
            "targets": self.targets,
            "requested": self.requested,
            "phase_change": self.phase_change,
            "phase_restore": sorted(self.phase_restore),
            "known": self.known,
            "idle": {key: value.as_dict() for key, value in self.idle.items()},
            "paused": sorted(self.paused),
            "owned": sorted(self.owned),
            "stopping": sorted(self.stopping),
            "refused": self.refused,
            "car_stop": self.car_stop,
            "held_faults": self.held_faults,
            "past_faults": self.past_faults,
            "history": self.history,
            "totals": self.totals,
            "notified": self.notified,
        }

    @callback
    def save(self) -> None:
        """Save soon; Home Assistant also writes pending data when it stops."""
        self._store.async_delay_save(self._as_dict, 2)

    async def async_flush(self) -> None:
        """Save immediately."""
        await self._store.async_save(self._as_dict())
