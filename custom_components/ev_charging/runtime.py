# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Facts about cars and chargers kept only in memory. After a restart they are found out again."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime

from .const import AutomaticStatus
from .metering import CounterPower
from .power import PowerTrace


@dataclass(kw_only=True)
class ChargerRuntime:
    """Volatile facts about a charger."""

    connected: bool | None = None
    charging: bool | None = None
    enabled: bool | None = None
    # When the charger was turned on and off
    enabled_at: datetime | None = None
    disabled_at: datetime | None = None
    # The counter of energy was read, it was not available since, it is back
    counter_seen: bool = False
    counter_lost: bool = False
    counter_back: datetime | None = None
    # The counter is watched only now, its earlier values are in the history of Home Assistant.
    counter_new: bool = False
    # False while the entities are not available and the last fact is kept
    charging_reported: bool = False
    # Since when nothing tells whether the charger is charging
    silent_since: datetime | None = None
    connected_at: datetime | None = None
    charging_at: datetime | None = None
    charging_since: datetime | None = None
    disconnected_since: datetime | None = None
    # Start of the present fault; an unavailable entity keeps the last fact.
    fault_since: datetime | None = None
    # The entity with faults was available, and then it was not
    fault_seen: bool = False
    fault_lost: bool = False
    # Since when reported charging is only left from the last session
    stale_since: datetime | None = None
    # The counter once late reports are over, and how many times it has grown since
    stale_counter: float | None = None
    stale_growths: int = 0
    # Old power of the charger and of the car; another one is measured now
    stale_power: float | None = None
    stale_car_power: float | None = None
    # What the charger reported when the car was last asked for fresh data, in which session, and since when
    # it reports something else
    followed_session: str | None = None
    followed_charging: bool = False
    followed_power: float = 0.0
    changed_since: datetime | None = None
    # The current that is set, when it changed, and the power before the change and expected after it
    current_set: float | None = None
    current_changed: datetime | None = None
    power_before: float = 0.0
    power_expected: float = 0.0
    # The last reading of the power of the car, and whether it was more than the charger can have provided
    power_compared: tuple[object, ...] | None = None
    power_wrong: bool = False
    # The last measured power and when it was available last
    power_known: float | None = None
    power_known_at: datetime | None = None
    # Since when it has been more than the charger can give
    power_high_since: datetime | None = None
    # The expected end and the remaining minutes as they are shown
    shown_end: datetime | None = None
    shown_minutes: float | None = None
    # When the refresh button of the charger was pressed, and since when it waits for that after a change
    last_poll: datetime | None = None
    polling: bool = False
    poll_facts: tuple[object, ...] | None = None
    poll_asked: datetime | None = None
    # How many times the switch that refreshes data was turned off in vain
    refresh_offs: int = 0
    # When its entities were asked to update
    refreshed_at: datetime | None = None
    command_at: datetime | None = None
    failed_stops: int = 0
    limit_sent: float | None = None
    limit_changed: datetime | None = None
    # The charger has shown the current that was sent last.
    limit_accepted: bool = False
    # Last known current of the charger; another one means that somebody changed it.
    current_seen: float | None = None
    # Change of phases: how long nothing is charging, when it was sent first and last, when it was done.
    phase_idle: datetime | None = None
    phase_first_sent: datetime | None = None
    phase_sent: datetime | None = None
    phase_done: datetime | None = None
    # When charging was asked to stop for it, first and last
    phase_stop_first: datetime | None = None
    phase_stop: datetime | None = None
    # Current left by the limiter after a session, until the requested one is back, and when to give up.
    restoring: tuple[float, datetime] | None = None
    blocked_since: datetime | None = None
    allowed_since: datetime | None = None
    command_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    # Power calculated from energy counters while charging.
    provided_meter: CounterPower = field(default_factory=CounterPower)
    useful_meter: CounterPower = field(default_factory=CounterPower)
    # For recognizing the car by power.
    trace: PowerTrace = field(default_factory=PowerTrace)
    comparing: bool = False
    # A car that may be the one has sent nothing since charging started.
    awaiting: bool = False
    awaited_at: datetime | None = None
    # Starts from outside stopped after a guest was refused
    refused_starts: int = 0
    refused_at: datetime | None = None


@dataclass(kw_only=True)
class CarRuntime:
    """Volatile facts about a car."""

    plugged: bool | None = None
    charging: bool | None = None
    plugged_at: datetime | None = None
    unplugged_at: datetime | None = None
    charging_at: datetime | None = None
    charging_since: datetime | None = None
    fault_since: datetime | None = None
    # The entity with faults was available, and then it was not
    fault_seen: bool = False
    fault_lost: bool = False
    last_poll: datetime | None = None
    # The car was in use, and has not been asked for data since then
    in_use: bool = False
    # The last measured power and when it was available last
    power_known: float | None = None
    power_known_at: datetime | None = None
    polling: bool = False
    # The car was asked to start before its charger was known.
    start_sent: datetime | None = None
    # The same, kept to tell charging started by this integration from the one started elsewhere
    start_requested: datetime | None = None
    trace: PowerTrace = field(default_factory=PowerTrace)
    # Automatic charging: what it does, since when it waits for an answer of the car, whether the car did not
    # answer the last time, and whether a session is just being started
    automatic_status: AutomaticStatus | None = None
    asking_since: datetime | None = None
    not_answered: bool = False
    automatic_starting: bool = False
