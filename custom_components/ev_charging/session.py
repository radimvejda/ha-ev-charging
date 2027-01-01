# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""One charging session: its data in groups by what they describe.

The groups are also the shape in which a running session is stored. A new field needs a default value.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from uuid import uuid4

from .const import EndReason, Origin, SessionState, Side, WaitReason
from .metering import Comparison, Energy


@dataclass(kw_only=True)
class Progress:
    """When charging started, how long it lasts and how it ended."""

    # Start of the growth of the counter, when it came before charging was noticed
    began: datetime | None = None
    enabled_at: datetime | None = None
    enabled_seen: bool = False
    charging_started: datetime | None = None
    charging_seconds: float = 0.0
    accounted_at: datetime | None = None
    idle_since: datetime | None = None
    # When charging was asked to stop
    stopping_at: datetime | None = None
    ended: datetime | None = None
    end_reason: EndReason | None = None
    # The last charging before the end; data sent since then are final.
    quiet_since: datetime | None = None


@dataclass(kw_only=True)
class SessionEnergy:
    """Energy from the charger and to the battery, and how much it can be trusted."""

    provided: Energy = field(default_factory=Energy)
    useful: Energy = field(default_factory=Energy)
    # Efficiency during charging
    comparison: Comparison = field(default_factory=Comparison)
    # Energy provided while the power to the battery was not known
    unmeasured: float = 0.0
    # The counter of the charger was not available, and it is back but its growth is not judged yet
    lost_at: datetime | None = None
    returned_at: datetime | None = None
    # The charger was away and what its counter shows may belong to charging elsewhere.
    doubtful: bool = False
    # Counters of cars at the start, for a car recognized later
    snapshots: dict[str, float] = field(default_factory=dict)


@dataclass(kw_only=True)
class Battery:
    """State of charge at the start and at the end."""

    start_soc: float | None = None
    start_soc_verified: bool = False
    end_soc: float | None = None
    end_soc_verified: bool = False
    # The last state of charge and when it was available last
    seen_soc: float | None = None
    seen_at: datetime | None = None
    # State of charge of all cars at the start, for a car recognized later
    snapshots: dict[str, float] = field(default_factory=dict)


@dataclass(kw_only=True)
class Estimate:
    """What has probably been provided since the last data, so that the expected end stays where it is."""

    # When it was counted last
    at: datetime | None = None
    # Since the state of charge changed, and since the energy from the charger did
    since_soc: float = 0.0
    since_energy: float = 0.0
    energy: float | None = None


@dataclass(kw_only=True)
class Interruption:
    """A break for a change of phases, and what has to be returned after the session."""

    # Side by which charging was interrupted, until it continues
    interrupted_by: Side | None = None
    restart_since: datetime | None = None
    restarts: int = 0
    restart_failed: bool = False
    # The requested current before the limiter changed it
    original_limit: float | None = None
    # Phases before they were lowered for the car, and the number they were lowered to
    original_phases: int | None = None
    fitted_phases: int | None = None


@dataclass(kw_only=True)
class Sent:
    """What the car, the charger and the user have already been told."""

    car_start_sent: bool = False
    charger_start_sent: bool = False
    # When the stop was repeated in the car
    stop_repeated: datetime | None = None
    stop_announced: bool = False
    # Guests are forbidden, but the charger cannot be turned off.
    guest_refused: bool = False


@dataclass(kw_only=True)
class Session:
    """One charging session of one charger."""

    charger_id: str
    origin: Origin
    created: datetime
    id: str = field(default_factory=lambda: uuid4().hex)
    state: SessionState = SessionState.PREPARING
    waiting_for: WaitReason | None = None
    car_id: str | None = None
    guest: bool = False
    target_soc: float | None = None
    target_energy: float | None = None
    # Modes of automatic charging for which the session runs, with their targets, and the one that was set
    automatic: dict[str, float] = field(default_factory=dict)
    automatic_target: float | None = None
    # Side that started charging, None when it cannot be told
    started_by: Side | None = None
    progress: Progress = field(default_factory=Progress)
    energy: SessionEnergy = field(default_factory=SessionEnergy)
    battery: Battery = field(default_factory=Battery)
    estimate: Estimate = field(default_factory=Estimate)
    interruption: Interruption = field(default_factory=Interruption)
    sent: Sent = field(default_factory=Sent)
