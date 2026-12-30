# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Data model of cars, chargers and charging sessions."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timedelta
from itertools import pairwise
from typing import Any, ClassVar, Self
from uuid import uuid4

from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.util import dt as dt_util

from .const import (
    CONF_ALLOW_GUEST,
    CONF_CURRENT_CONTROL,
    CONF_ENTITIES,
    CONF_FAULT_RETAIN,
    CONF_PAUSE_FOR_PHASES,
    CONF_PHASES_CONTROL,
    CONF_SETTINGS,
    CONF_SOURCE_DEVICE,
    CONF_STATES,
    DEFAULT_RESPONSE_SECONDS,
    HOME_ZONE,
    POWER_TOLERANCE,
    SUBENTRY_CHARGER,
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
    def source_device(self) -> str | None:
        """Return ID of the device in the integration that the entities come from."""
        return self.settings.get(CONF_SOURCE_DEVICE) or None

    @property
    def pause_for_phases(self) -> bool:
        """Return whether charging has to be suspended before the number of phases changes."""
        return bool(self.settings.get(CONF_PAUSE_FOR_PHASES, True))

    @property
    def response(self) -> timedelta:
        """Return how late the device may report a change to Home Assistant."""
        return timedelta(seconds=float(self.settings.get("response_seconds") or DEFAULT_RESPONSE_SECONDS))

    @property
    def reports_faults(self) -> bool:
        """Return whether any state means a fault."""
        return any(values for key, values in self.states.items() if key.endswith("_fault")) or (
            self.states.get("fault_other") == ["fault"]
        )

    @property
    def retains_faults(self) -> bool:
        """Return whether a fault stays although its entity no longer reports it."""
        return self.has("fault") and bool(self.settings.get(CONF_FAULT_RETAIN))

    def has(self, *keys: str) -> bool:
        """Return whether any of the entities is mapped."""
        return any(self.entities.get(key) for key in keys)


class Car(Device):
    """A configured car."""

    @property
    def entered_capacity(self) -> float:
        """Return the entered usable battery capacity in kWh, 0 when there is none."""
        return float(self.settings.get("battery_capacity_kwh") or 0)

    @property
    def phases(self) -> int:
        """Return how many phases the on-board charger uses."""
        return int(self.settings.get("phases") or 3)

    def max_amps(self, kw_per_amp: float) -> float | None:
        """Return the highest current the car can take, None when it is not limited."""
        limits = []
        if current := float(self.settings.get("max_current") or 0):
            limits.append(current)
        if power := float(self.settings.get("max_power_kw") or 0):
            limits.append(power * POWER_TOLERANCE / kw_per_amp)
        return min(limits, default=None)

    @property
    def measures_energy(self) -> bool:
        """Return whether energy stored in the battery can be determined."""
        return self.has("energy_total", "battery_power") or (
            self.has("soc") and (self.has("battery_capacity") or self.entered_capacity > 0)
        )


class Charger(Device):
    """A configured charger."""

    @property
    def fixed_phases(self) -> int | None:
        """Return the entered number of phases, None when an entity reports it."""
        return None if self.has("phases") else int(self.settings.get("phases") or 3)

    @property
    def controls_current(self) -> bool:
        """Return whether the user allowed the current to be changed."""
        return self.has("current_limit") and bool(self.settings.get(CONF_CURRENT_CONTROL))

    @property
    def controls_phases(self) -> bool:
        """Return whether the user allowed the number of phases to be changed."""
        return self.has("phases") and bool(self.settings.get(CONF_PHASES_CONTROL))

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


def guests_allowed(entry: ConfigEntry) -> bool:
    """Return the common setting; until it is saved, any charger that accepts guests turns it on."""
    if (allowed := entry.options.get(CONF_ALLOW_GUEST)) is not None:
        return bool(allowed)
    settings = [
        sub.data.get(CONF_SETTINGS, {})
        for sub in entry.subentries.values()
        if sub.subentry_type == SUBENTRY_CHARGER
    ]
    return not settings or any(item.get("allow_unknown", True) for item in settings)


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

    def add_power(self, power: float | None, now: datetime) -> bool:
        """Integrate power; long gaps are skipped rather than guessed. Return whether time was covered."""
        covered = False
        if power is not None and self.last_power_at is not None:
            seconds = (now - self.last_power_at).total_seconds()
            if covered := 0 <= seconds <= 120:
                self.integral += abs(power) * seconds / 3600
        self.last_power_at = now if power is not None else None
        return covered

    @property
    def kwh(self) -> float | None:
        """Return the best available amount."""
        if self.last_value is not None and (self.integral < 0.5 or self.counter >= self.integral / 2):
            return self.counter
        if self.integral > 0:
            return self.integral
        return None


@dataclass
class CounterPower:
    """Average power derived from a counter of energy, total or per session."""

    WINDOW: ClassVar[timedelta] = timedelta(minutes=5)
    SHORTEST: ClassVar[timedelta] = timedelta(seconds=60)

    last_value: float | None = None
    # Moments when the counter moved and its value since then.
    steps: list[tuple[datetime, float]] = field(default_factory=list)

    def clear(self) -> None:
        """Forget everything, charging stopped."""
        self.last_value = None
        self.steps.clear()

    def add(self, value: float | None, now: datetime) -> None:
        """Process a reading. The first one only sets the base, its age is not known."""
        if value is None or value == self.last_value:
            return
        if self.last_value is not None:
            if value < self.last_value:
                if value >= self.last_value / 2:
                    return  # only rounding
                self.steps.clear()
            self.steps.append((now, value))
            del self.steps[:-60]
        self.last_value = value

    def kw(self, now: datetime) -> float | None:
        """Return power in kW, None until the counter moved twice in a reasonable time."""
        if len(self.steps) < 2:
            return None
        end, value = self.steps[-1]
        older = [step for step in self.steps[:-1] if end - step[0] >= self.SHORTEST]
        if not older:
            return None
        recent = [step for step in older if end - step[0] <= self.WINDOW]
        start, base = recent[0] if recent else older[-1]
        power = (value - base) / ((end - start).total_seconds() / 3600)
        # A counter that stopped moving means that power has dropped.
        used = [step[1] for step in self.steps if step[0] >= start]
        largest = max(after - before for before, after in pairwise(used))
        if (quiet := (now - end).total_seconds() / 3600) > 0:
            power = min(power, largest / quiet)
        return power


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
    # Start of the growth of the counter, when it came before charging was noticed
    began: datetime | None = None
    # When charging was asked to stop, and when it was repeated in the car
    stopping_at: datetime | None = None
    stop_repeated: datetime | None = None
    ended: datetime | None = None
    # The last charging before the end; data sent since then are final.
    quiet_since: datetime | None = None
    # The counter of the charger was not available, and it is back but its growth is not judged yet
    lost_at: datetime | None = None
    returned_at: datetime | None = None
    # The charger was away and what its counter shows may belong to charging elsewhere.
    energy_doubtful: bool = False
    end_reason: str | None = None
    snapshots: dict[str, float] = field(default_factory=dict)
    # Energy counters of cars, for a car recognized later.
    energy_snapshots: dict[str, float] = field(default_factory=dict)
    start_soc: float | None = None
    start_soc_verified: bool = False
    end_soc: float | None = None
    end_soc_verified: bool = False
    provided: Energy = field(default_factory=Energy)
    useful: Energy = field(default_factory=Energy)
    # Energy provided while the power to the battery was not known
    unmeasured: float = 0.0
    original_limit: float | None = None
    car_start_sent: bool = False
    charger_start_sent: bool = False
    stop_announced: bool = False
    # Guests are forbidden, but the charger cannot be turned off.
    guest_refused: bool = False
    waiting_for: str | None = None
    # Side that started charging, "charger" or "car", None when it cannot be told
    started_by: str | None = None
    # Side by which charging was interrupted for a change of phases, until it continues
    interrupted_by: str | None = None
    restart_since: datetime | None = None
    restarts: int = 0
    restart_failed: bool = False
    # Phases before they were lowered for the car, and the number they were lowered to
    original_phases: int | None = None
    fitted_phases: int | None = None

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
    "began",
    "stopping_at",
    "stop_repeated",
    "quiet_since",
    "lost_at",
    "returned_at",
    "restart_since",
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
