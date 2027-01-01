# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Data model of cars, chargers and charging sessions."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from functools import cached_property
from typing import Any, Self

from homeassistant.config_entries import ConfigEntry, ConfigSubentry

from .const import (
    CONF_ACTIVITY,
    CONF_ALLOW_GUEST,
    CONF_CURRENT_CONTROL,
    CONF_ENTITIES,
    CONF_FAULT_RETAIN,
    CONF_INTERVALS,
    CONF_MODES,
    CONF_PAUSE_FOR_PHASES,
    CONF_PHASES_CONTROL,
    CONF_SETTINGS,
    CONF_SOURCE_DEVICE,
    CONF_STATES,
    DEFAULT_RESPONSE_SECONDS,
    HOME_ZONE,
    POWER_TOLERANCE,
    SUBENTRY_CHARGER,
    Situation,
)
from .modes import Mode


@dataclass(frozen=True)
class Interval:
    """How often a car is asked for data in a situation, zero when it is not. One of both values is set."""

    situation: Situation
    minutes: float | None
    # The entity that tells the interval, and the one that is on in the situation
    minutes_entity: str | None = None
    entity_id: str | None = None


def interval(situation: Situation, minutes: float) -> dict[str, Any]:
    """Return a row with an interval in the shape in which it is stored."""
    return {"situation": situation.value, "minutes": minutes}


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

    @property
    def activity(self) -> list[str]:
        """Return entities that tell when the car is in use."""
        return list(self.settings.get(CONF_ACTIVITY) or [])

    @property
    def intervals(self) -> list[Interval]:
        """Return how often the car is asked for data, the decisive row first."""
        return [
            Interval(
                Situation(row["situation"]), row.get("minutes"), row.get("minutes_entity"), row.get("entity")
            )
            for row in self.settings.get(CONF_INTERVALS) or []
        ]

    @cached_property
    def modes(self) -> list[Mode]:
        """Return modes of automatic charging; they need to know the state of charge."""
        rows = self.settings.get(CONF_MODES) or [] if self.has("soc") else []
        return [Mode.from_stored(row) for row in rows]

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
        if self.has("phases"):
            return None
        # Two phases could be entered before 0.20.0; no charger is wired that way.
        return 1 if int(self.settings.get("phases") or 3) == 1 else 3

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
