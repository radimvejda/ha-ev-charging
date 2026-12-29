# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Data model of cars, chargers and charging sessions."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timedelta
from typing import Any, Self
from uuid import uuid4

from homeassistant.config_entries import ConfigSubentry
from homeassistant.util import dt as dt_util

from .const import (
    CONF_ENTITIES,
    CONF_SETTINGS,
    CONF_STATES,
    DEFAULT_RESPONSE_SECONDS,
    HOME_ZONE,
    SessionState,
)


@dataclass(frozen=True, kw_only=True)
class Device:
    """Common part of a configured car or charger."""

    id: str
    name: str
    entities: Mapping[str, str]
    states: Mapping[str, list[str]]
    settings: Mapping[str, Any]

    @classmethod
    def from_subentry(cls, subentry: ConfigSubentry) -> Self:
        """Build the device from its config subentry."""
        data = subentry.data
        return cls(
            id=subentry.subentry_id,
            name=subentry.title,
            entities=data.get(CONF_ENTITIES, {}),
            states=data.get(CONF_STATES, {}),
            settings=data.get(CONF_SETTINGS, {}),
        )

    @property
    def response(self) -> timedelta:
        """Return how late the device may report a change to Home Assistant."""
        return timedelta(seconds=float(self.settings.get("response_seconds") or DEFAULT_RESPONSE_SECONDS))

    def has(self, *keys: str) -> bool:
        """Return whether any of the entities is mapped."""
        return any(self.entities.get(key) for key in keys)


class Car(Device):
    """A configured car."""

    @property
    def capacity(self) -> float:
        """Return usable battery capacity in kWh, 0 when not known."""
        return float(self.settings.get("battery_capacity_kwh") or 0)

    @property
    def phases(self) -> int:
        """Return how many phases the on-board charger uses."""
        return int(self.settings.get("phases") or 3)

    @property
    def measures_energy(self) -> bool:
        """Return whether energy stored in the battery can be determined."""
        return self.has("energy_total", "battery_power") or (self.has("soc") and self.capacity > 0)


class Charger(Device):
    """A configured charger."""

    @property
    def phases(self) -> int:
        """Return number of phases the charger is wired to."""
        return int(self.settings.get("phases") or 3)

    @property
    def min_current(self) -> float:
        """Return the lowest current allowed by IEC 61851, used until the entity tells its own."""
        return 6.0

    @property
    def max_current(self) -> float:
        """Return the configured current, used when it cannot be read from an entity."""
        return float(self.settings.get("max_current") or 16)

    @property
    def zone(self) -> str:
        """Return the zone the charger is in."""
        return self.settings.get("zone") or HOME_ZONE

    @property
    def guest_allowed(self) -> bool:
        """Return whether a car that is not configured may charge here."""
        return bool(self.settings.get("allow_unknown", True))

    @property
    def can_start(self) -> bool:
        """Return whether Home Assistant can enable the charger."""
        return self.has("switch", "start_button")

    @property
    def can_stop(self) -> bool:
        """Return whether Home Assistant can disable the charger."""
        return self.has("switch", "stop_button")

    @property
    def measures_energy(self) -> bool:
        """Return whether provided energy can be determined."""
        return self.has("energy_total", "power")


@dataclass(kw_only=True)
class Energy:
    """Energy measured from a counter, with a power integral as a fallback."""

    counter: float = 0.0
    integral: float = 0.0
    last_value: float | None = None
    last_change: datetime | None = None
    last_power_at: datetime | None = None

    def add_counter(self, value: float | None, now: datetime) -> None:
        """Process a reading of a cumulative or per-session counter."""
        if value is None or value == self.last_value:
            return
        if self.last_value is not None and self.last_change is not None:
            # A big drop means that the counter was reset; a small one is only rounding.
            delta = value - self.last_value
            if delta < 0:
                delta = value if value < self.last_value / 2 else 0.0
            hours = max(0.0, (now - self.last_change).total_seconds() / 3600)
            # Ignore jumps no charger could deliver, e.g. a counter briefly reading zero.
            if delta <= 50 * hours + 1:
                self.counter += delta
        self.last_value = value
        self.last_change = now

    def add_power(self, power: float | None, now: datetime) -> None:
        """Integrate power; long gaps are skipped rather than guessed."""
        if power is not None and self.last_power_at is not None:
            seconds = (now - self.last_power_at).total_seconds()
            if 0 < seconds <= 120:
                self.integral += abs(power) * seconds / 3600
        self.last_power_at = now if power is not None else None

    @property
    def kwh(self) -> float | None:
        """Return the best available amount."""
        if self.last_value is not None and (self.integral < 0.5 or self.counter >= self.integral / 2):
            return self.counter
        if self.integral > 0:
            return self.integral
        return None


@dataclass(kw_only=True)
class Session:
    """One charging session of one charger."""

    charger_id: str
    origin: str
    created: datetime
    state: SessionState = SessionState.PREPARING
    id: str = field(default_factory=lambda: uuid4().hex)
    car_id: str | None = None
    guest: bool = False
    target_soc: float | None = None
    target_energy: float | None = None
    enabled_at: datetime | None = None
    enabled_seen: bool = False
    charging_started: datetime | None = None
    charging_seconds: float = 0.0
    idle_since: datetime | None = None
    accounted_at: datetime | None = None
    ended: datetime | None = None
    end_reason: str | None = None
    snapshots: dict[str, float] = field(default_factory=dict)
    start_soc: float | None = None
    start_soc_verified: bool = False
    end_soc: float | None = None
    end_soc_verified: bool = False
    provided: Energy = field(default_factory=Energy)
    useful: Energy = field(default_factory=Energy)
    original_limit: float | None = None
    car_start_sent: bool = False
    stop_announced: bool = False
    waiting_for: str | None = None

    def as_dict(self) -> dict[str, Any]:
        """Return a JSON serializable copy."""

        def convert(value: Any) -> Any:
            if isinstance(value, datetime):
                return value.isoformat()
            if isinstance(value, dict):
                return {key: convert(item) for key, item in value.items()}
            return value

        return convert(asdict(self))

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Self:
        """Restore a stored session."""
        return cls(**_restore(cls, data))


_DATETIMES = {
    "created",
    "enabled_at",
    "charging_started",
    "idle_since",
    "accounted_at",
    "ended",
    "last_change",
    "last_power_at",
}


def _restore(cls: type, data: dict[str, Any]) -> dict[str, Any]:
    names = {item.name for item in fields(cls)}
    result: dict[str, Any] = {}
    for key, value in data.items():
        if key not in names:
            continue
        if key in _DATETIMES:
            value = dt_util.parse_datetime(value) if value else None
        elif key in ("provided", "useful"):
            value = Energy(**_restore(Energy, value))
        elif key == "state":
            value = SessionState(value)
        result[key] = value
    return result
