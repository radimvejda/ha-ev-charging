# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Persistent sessions, assignments, history and statistics."""

from __future__ import annotations

from datetime import datetime
from itertools import islice
import logging
from statistics import median
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CoreState, HomeAssistant, callback
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .baseline import IdleCounter
from .const import GUEST_ID, HISTORY_KEY, HISTORY_LIMIT, SAVE_INTERVAL, STATE_KEY, STORAGE_VERSION
from .session import Session
from .storage_migration import async_load_former
from .stored import from_stored, to_stored

_LOGGER = logging.getLogger(__name__)

EMPTY_TOTALS = {"sessions": 0, "energy_provided": 0.0, "energy_useful": 0.0, "charging_minutes": 0.0}


class SessionStore:
    """Data that survive a restart.

    They are in two files by how often they change: the present state is small and saved often, the history
    with the totals is big and saved only when a session is finished. The files cannot be written at one
    moment, so a finished session stays in the state until the history with it is written. After a power cut
    it is therefore found in one of them at least, and by its ID it is counted only once.
    """

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Prepare empty data."""
        self._hass = hass
        self._entry = entry
        self._state_file: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, STATE_KEY)
        self._history_file: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, HISTORY_KEY)
        self.saved_at: datetime | None = None
        # Finished sessions that may be missing in the file with the history
        self._unwritten: list[dict[str, Any]] = []
        # Records that cannot be read; they stay in the file, nothing else uses them.
        self._unreadable: list[Any] = []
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
        # Automatic charging: attempts and waiting modes by car, cars that have it turned off
        self.automatic: dict[str, dict[str, Any]] = {}
        self.automatic_off: set[str] = set()
        # Values of targets that replace the ones from settings
        self.goals: dict[str, dict[str, Any]] = {}
        self.history: list[dict[str, Any]] = []
        self.totals: dict[str, dict[str, float]] = {}
        # Notifications that are now visible, by tag.
        self.notified: dict[str, dict[str, Any]] = {}

    async def async_load(self) -> None:
        """Load stored data, converted from the former single file after an update."""
        state = await self._state_file.async_load()
        history = await self._history_file.async_load()
        if history is not None:
            self._read_history(history)
            if state is not None:
                self._read_state(state)
            if self._unwritten:
                await self._write_history()
            return
        # The state is written first: without the history, the conversion is not complete and is repeated.
        former = await async_load_former(self._hass, self._entry)
        self._read_history(former or {})
        self._read_state(state if state is not None else former or {})
        if former:
            await self.async_flush()

    def _read_state(self, data: dict[str, Any]) -> None:
        """Take over the present state. What cannot be read is left out and the rest is used."""
        known = {record["session_id"] for record in self.history}
        for record in _part(data, "unwritten", list):
            if _is_record(record) and record["session_id"] not in known:
                self._append(record)
                self._unwritten.append(record)
        # A session that is already in the history was finished just before a power cut.
        known = {record["session_id"] for record in self.history}
        self.sessions = {
            key: session
            for key, value in _part(data, "sessions", dict).items()
            if (session := _restored(Session, value)) and session.id not in known
        }
        self.settling = [
            session
            for value in _part(data, "settling", list)
            if (session := _restored(Session, value)) and session.id not in known
        ]
        self.idle = {
            key: idle
            for key, value in _part(data, "idle", dict).items()
            if (idle := _restored(IdleCounter, value))
        }
        self.assignments = _items(data, "assignments", dict)
        self.targets = _items(data, "targets", float)
        self.requested = _items(data, "requested", float)
        self.phase_change = _items(data, "phase_change", int)
        self.known = {
            key: _items(values, key, float) for values in [_items(data, "known", dict)] for key in values
        }
        self.held_faults = _items(data, "held_faults", dict)
        self.past_faults = _items(data, "past_faults", list)
        self.refused = _items(data, "refused", str)
        self.car_stop = _items(data, "car_stop", str)
        self.notified = _items(data, "notified", dict)
        self.automatic = _items(data, "automatic", dict)
        self.goals = _items(data, "goals", dict)
        for name in ("phase_restore", "paused", "owned", "stopping", "automatic_off"):
            setattr(self, name, {key for key in _part(data, name, list) if isinstance(key, str)})

    def _read_history(self, data: dict[str, Any]) -> None:
        """Take over the history and totals."""
        self._unreadable = _part(data, "unreadable", list)
        for record in _part(data, "history", list):
            (self.history if _is_record(record) else self._unreadable).append(record)
        if self._unreadable:
            _LOGGER.warning("%s sessions in the history cannot be read", len(self._unreadable))
        self.totals = {
            key: EMPTY_TOTALS | _items(values, key, float)
            for values in [_items(data, "totals", dict)]
            for key in values
        }
        if "totals" not in data:
            for record in self.history:
                self._count(record)
            self.totals.setdefault(GUEST_ID, dict(EMPTY_TOTALS))
        elif GUEST_ID not in self.totals:
            # Guests charged before they had totals of their own.
            self.totals[GUEST_ID] = dict(EMPTY_TOTALS)
            for record in self.history:
                if record["guest"] and record["car_id"] is None:
                    self._add_totals(GUEST_ID, record)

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
        self.automatic = {k: v for k, v in self.automatic.items() if k in cars}
        self.automatic_off &= cars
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
        self._append(record)
        self._unwritten.append(record)
        self.save()
        self._hass.async_create_task(self._write_history(), "ev_charging history")

    def _append(self, record: dict[str, Any]) -> None:
        self.history.append(record)
        del self.history[:-HISTORY_LIMIT]
        self._count(record)

    def _count(self, record: dict[str, Any]) -> None:
        """Add a record to the totals of its car or guest and of its charger."""
        for key in (record["car_id"] or (GUEST_ID if record["guest"] else None), record["charger_id"]):
            if key is not None:
                self._add_totals(key, record)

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

    def _state(self) -> dict[str, Any]:
        return {
            "sessions": {key: to_stored(value) for key, value in self.sessions.items()},
            "settling": [to_stored(value) for value in self.settling],
            "unwritten": self._unwritten,
            "assignments": self.assignments,
            "targets": self.targets,
            "requested": self.requested,
            "phase_change": self.phase_change,
            "phase_restore": sorted(self.phase_restore),
            "known": self.known,
            "idle": {key: to_stored(value) for key, value in self.idle.items()},
            "paused": sorted(self.paused),
            "owned": sorted(self.owned),
            "stopping": sorted(self.stopping),
            "refused": self.refused,
            "car_stop": self.car_stop,
            "held_faults": self.held_faults,
            "past_faults": self.past_faults,
            "notified": self.notified,
            "automatic": self.automatic,
            "automatic_off": sorted(self.automatic_off),
            "goals": self.goals,
        }

    @callback
    def save(self) -> None:
        """Save the state soon; Home Assistant also writes pending data when it stops."""
        self.saved_at = dt_util.utcnow()
        self._state_file.async_delay_save(self._state, 2)

    @callback
    def save_progress(self, now: datetime) -> None:
        """Save running sessions from time to time, nothing else saves them during steady charging."""
        if self.saved_at is None or now - self.saved_at >= SAVE_INTERVAL:
            self.save()

    async def _write_history(self) -> None:
        written = list(self._unwritten)
        data = {"history": self.history, "totals": self.totals, "unreadable": self._unreadable}
        await self._history_file.async_save(data)
        # While Home Assistant is stopping, the file is written only at the very end.
        if self._hass.state is not CoreState.stopping:
            self._unwritten = [record for record in self._unwritten if record not in written]

    async def async_flush(self) -> None:
        """Save everything immediately."""
        await self._state_file.async_save(self._state())
        await self._write_history()


def _part[T](data: dict[str, Any], name: str, kind: type[T]) -> T:
    """Return a part of stored data, empty when it is missing or damaged."""
    value = data.get(name)
    if isinstance(value, kind):
        return value
    if value is not None:
        _LOGGER.warning("Stored data cannot be read and are left out: %s", name)
    return kind()


def _items(data: dict[str, Any], name: str, kind: type) -> dict[str, Any]:
    """Return a dictionary from stored data without damaged values."""
    kinds = (int, float) if kind is float else (kind,)
    items = _part(data, name, dict)
    good = {key: value for key, value in items.items() if isinstance(value, kinds)}
    if len(good) < len(items):
        _LOGGER.warning("Some stored values cannot be read and are left out: %s", name)
    return good


def _restored[T](cls: type[T], value: Any) -> T | None:
    """Return a restored object, None when it is damaged."""
    try:
        return from_stored(cls, value)
    except ValueError as err:
        _LOGGER.warning("Stored data cannot be read and are left out: %s", err)
        return None


def _is_record(record: Any) -> bool:
    """Return whether a record of the history has what the integration works with."""
    if not isinstance(record, dict) or not {"session_id", "guest", "car_id", "charger_id"} <= record.keys():
        return False
    if not all(isinstance(record[key], str | None) for key in ("session_id", "car_id", "charger_id")):
        return False
    numbers = (
        record.get(key) for key in ("energy_provided", "energy_useful", "charging_minutes", "efficiency")
    )
    return all(
        isinstance(record.get(key), str) and dt_util.parse_datetime(record[key]) for key in ("start", "end")
    ) and all(value is None or isinstance(value, int | float) for value in numbers)
