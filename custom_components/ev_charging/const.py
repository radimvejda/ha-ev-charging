# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Constants for EV Charging."""

from __future__ import annotations

from datetime import timedelta
from enum import StrEnum
from typing import Final

from homeassistant.const import Platform

DOMAIN: Final = "ev_charging"
PLATFORMS: Final = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
]

STATE_KEY: Final = "ev_charging.state"
HISTORY_KEY: Final = "ev_charging.history"
STORAGE_VERSION: Final = 1
# The only file before 0.17.0
FORMER_STORAGE_KEY: Final = "ev_charging_runtime"
FORMER_STORAGE_VERSION: Final = 2

SUBENTRY_CAR: Final = "car"
SUBENTRY_CHARGER: Final = "charger"
# One group with all targets for automatic charging
SUBENTRY_GOALS: Final = "targets"

# Sent inside Home Assistant after every pass, so that entities show new values
SIGNAL_UPDATE: Final = "ev_charging_update"

EVENT_SESSION_STARTED: Final = "ev_charging_session_started"
EVENT_SESSION_FINISHED: Final = "ev_charging_session_finished"
EVENT_STOP_REQUIRED: Final = "ev_charging_stop_required"

# Subentry data keys
CONF_ENTITIES: Final = "entities"
CONF_CURRENT_CONTROL: Final = "current_control"
CONF_PHASES_CONTROL: Final = "phases_control"
CONF_PAUSE_FOR_PHASES: Final = "pause_for_phases"
# A fault stays until it is cleared by hand or the cable is disconnected.
CONF_FAULT_RETAIN: Final = "fault_retain"
CONF_GUEST_PAUSE_FOR_PHASES: Final = "guest_pause_for_phases"
CONF_STATES: Final = "states"
CONF_SETTINGS: Final = "settings"
CONF_LEGACY_ID: Final = "legacy_id"

# Guest: a car that is not configured
CONF_ALLOW_GUEST: Final = "allow_guest"
GUEST_ID: Final = "guest"
# Place of the guest on the page of the integration, created by the integration itself
SUBENTRY_GUEST: Final = "guest"

# Device of the integration that the car or charger comes from
CONF_SOURCE_DEVICE: Final = "source_device"

# Whose devices show the running session
CONF_SESSION_AT: Final = "session_at"
SESSION_AT_CAR: Final = "car"
SESSION_AT_CHARGER: Final = "charger"
SESSION_AT_BOTH: Final = "both"
# Group of the devices with sessions in 0.6.1
SUBENTRY_SESSIONS: Final = "sessions"

# Load limiter options
CONF_LIMIT_MODE: Final = "limit_mode"
CONF_LIMIT_MAX_KW: Final = "limit_max_kw"
CONF_LIMIT_ENTITY: Final = "limit_entity"
CONF_LIMIT_INCLUDES_CHARGING: Final = "limit_includes_charging"
CONF_LIMIT_RESERVE_KW: Final = "limit_reserve_kw"
CONF_ACTIVITY: Final = "activity"
CONF_INTERVALS: Final = "intervals"
# Modes of automatic charging of a car, and targets in their group
CONF_MODES: Final = "modes"
CONF_GOALS: Final = "targets"

# Notification options, stored as one group
CONF_NOTIFY: Final = "notify"
NOTIFY_ENABLED: Final = "notify_enabled"
NOTIFY_TARGETS: Final = "notify_targets"
NOTIFY_PANEL: Final = "notify_panel"
NOTIFY_EVENTS: Final = "notify_events"
NOTIFY_SESSION_INFO: Final = "notify_session_info"
NOTIFY_FAULT: Final = "fault"
NOTIFY_START: Final = "start"
# A session noticed from the entities of a car or charger, not started by this integration
NOTIFY_EXTERNAL: Final = "external_start"
NOTIFY_END: Final = "end"
NOTIFY_STOP_REQUIRED: Final = "stop_required"

LIMIT_OFF: Final = "off"
LIMIT_FIXED: Final = "fixed"
LIMIT_ENTITY: Final = "entity"

HOME_ZONE: Final = "zone.home"
DEFAULT_POLL_MINUTES: Final = 5
DEFAULT_IDLE_MINUTES: Final = 30

VOLTAGE: Final = 230
# Car makers round: 11 kW means 16 A on three phases, which is 11.04 kW.
POWER_TOLERANCE: Final = 1.02
# Share of charger energy that normally reaches the battery. Used for forecasts only.
ASSUMED_EFFICIENCY: Final = 0.9
# A share from history outside this range comes from wrong data, e.g. a wrong capacity.
PLAUSIBLE_EFFICIENCY: Final = (0.7, 1.0)
# Energy added up from the power of the car is not used when its share is outside this range.
CREDIBLE_POWER_SHARE: Final = (0.5, 1.05)
CHARGING_POWER_KW: Final = 0.3
# No charger for alternating current delivers more.
HIGHEST_POWER_KW: Final = 50
# How much the state of charge can rise before charging is noticed
LATE_SOC: Final = 2
CHARGING_CURRENT_A: Final = 3.0

# A shorter fault neither ends charging nor is reported.
FAULT_DELAY: Final = timedelta(seconds=10)
TICK: Final = timedelta(seconds=10)
DISCONNECT_DEBOUNCE: Final = timedelta(seconds=10)
CAR_LEFT_DELAY: Final = timedelta(seconds=120)
DEFAULT_RESPONSE_SECONDS: Final = 180
MATCH_WINDOW: Final = timedelta(seconds=DEFAULT_RESPONSE_SECONDS)
IDENTIFY_WINDOW: Final = timedelta(minutes=5)
# With guests forbidden, wait longer when the power of a car is about to decide, or when a car
# that may be the one has sent nothing since the start.
IDENTIFY_LONG_WINDOW: Final = timedelta(minutes=10)
# The entities of a car do not change all at once.
TELEMETRY_SETTLE: Final = timedelta(seconds=30)
# After charging of a guest was stopped, another start from outside is stopped at once for this long.
REFUSE_FOR: Final = timedelta(hours=1)
REFUSED_STARTS_REPORT: Final = 3
# How often a charger with a refresh button is asked while its report of a start or an end is awaited. Some send
# live data for about two minutes after that, others only once.
CHARGER_POLL_INTERVAL: Final = timedelta(minutes=2)
# A refresh switch that has not turned off by itself by then is turned off.
REFRESH_OFF_AFTER: Final = timedelta(minutes=3)
REFRESH_OFF_TRIES: Final = 3
IDENTIFY_POLL_INTERVAL: Final = timedelta(seconds=60)
# After a change of the set current, how long the power reported by the charger may be the old one
CURRENT_EFFECT: Final = timedelta(minutes=15)
# Share of the set current above which a car uses all of it
FULL_USE_SHARE: Final = 0.85
POWER_NOISE_SHARE: Final = 0.1
# More than this share of the power of the charger cannot reach the battery, so the charger is wrong.
MOST_USEFUL_SHARE: Final = 1.05
# After a session, a charger is reported when the car stored this much more than it says it provided.
WRONG_ENERGY_SHARE: Final = 1.15
WRONG_ENERGY_KWH: Final = 0.3
# How many percent a fresh state of charge may be behind
HIDDEN_PERCENT: Final = 1.5
LEAST_NEEDED_KWH: Final = 0.05
# How long the last value of an entity that is not available is used in estimates and shown
HOLD_VALUE: Final = timedelta(minutes=30)
HOLD_POWER: Final = timedelta(minutes=15)
# A power that is missing this shortly is still better than the one from the counter.
HOLD_POWER_SHORT: Final = timedelta(minutes=2)
# More than the highest current on three phases, with a tolerance for voltage, is a wrong reading if it is short.
HIGHEST_POWER_SHARE: Final = 1.15
# The same after some requests for data from the car were not answered
HOLD_REQUESTS: Final = 3
HOLD_VALUE_LEAST: Final = timedelta(minutes=10)
# Efficiency is shown once there is enough energy to compare.
EFFICIENCY_LEAST_KWH: Final = 2.0
EFFICIENCY_LEAST_BY_SOC_KWH: Final = 10.0
# Entities of one device change one after another within this time.
SAME_READING: Final = timedelta(seconds=5)
# Readings kept until the other side sends its own
POINTS_APART: Final = timedelta(seconds=30)
MOST_POINTS: Final = 240
# During charging, energy of one side may be this much behind the other.
LATE_ENERGY_KWH: Final = 1.0
# The expected end and the remaining time are shown in steps, which keeps the recorder quiet.
SHOWN_TIME_STEP: Final = timedelta(minutes=5)
# A shown value stays until the exact one is this far, so that it does not swing at the edge of a step.
SHOWN_TIME_TOLERANCE: Final = timedelta(minutes=3)
# A car is asked for fresh data when its charger reports another power, after the change has settled.
FOLLOW_AFTER: Final = timedelta(seconds=20)
FOLLOW_POWER_INTERVAL: Final = timedelta(minutes=2)
FOLLOW_POWER_KW: Final = 0.5
FOLLOW_POWER_SHARE: Final = 0.1
# Fresh state of charge is welcome, but a slow car must not delay the start; it is accepted later too.
TELEMETRY_START_WAIT: Final = 5
RECENT_TELEMETRY: Final = timedelta(minutes=2)
TELEMETRY_STALE: Final = timedelta(minutes=30)
# After charging has ended, wait this long for the last data of the car and of the charger.
SETTLE_TIMEOUT: Final = timedelta(minutes=10)
SETTLE_SHORTEST: Final = timedelta(seconds=30)
# The counter of a charger is final when it moved after the end and then stayed for this long.
COUNTER_SETTLED: Final = timedelta(minutes=2)
# A counter that moves at least this often is live, so its value from right before the end is the last one.
COUNTER_LIVE: Final = timedelta(seconds=60)
# Growth of the counter belongs to charging that is noticed at most this much later.
GROWTH_WINDOW: Final = timedelta(minutes=10)
# In the history, a counter that did not move for this long was at rest.
QUIET_COUNTER: Final = timedelta(minutes=15)
HISTORY_SEARCH: Final = timedelta(hours=24)
# During a shorter outage a charger cannot be used elsewhere.
SHORT_OUTAGE: Final = timedelta(minutes=5)
SWITCH_CONFIRM: Final = timedelta(seconds=60)
COMMAND_RETRY: Final = timedelta(seconds=30)
CAR_START_DELAY: Final = timedelta(seconds=45)
CLEAR_TIMEOUT: Final = timedelta(minutes=5)
# How often a charger is asked for fresh data at the end of a session
REFRESH_EVERY: Final = timedelta(seconds=60)

LIMIT_SUSPEND_AFTER: Final = timedelta(seconds=30)
LIMIT_RESUME_AFTER: Final = timedelta(seconds=120)
LIMIT_RAISE_AFTER: Final = timedelta(seconds=60)
LIMIT_LOWER_HOLDOFF: Final = timedelta(seconds=15)
# A charger may show its old current for a moment after it accepted a new one.
CURRENT_SETTLE: Final = timedelta(seconds=15)
# The charger has this long to accept a new current; then its own value counts.
CURRENT_CONFIRM: Final = timedelta(seconds=60)
# Phases are switched only without load: a pause before the change, and another one before charging continues.
PHASE_PAUSE: Final = timedelta(seconds=10)
PHASE_CONFIRM: Final = timedelta(seconds=60)
# How long to wait until charging stops, or longer for a slow car
PHASE_STOP_TIMEOUT: Final = timedelta(minutes=3)
# Charging that does not continue is started again, each time from the other side when there is one.
RESTART_RETRY: Final = timedelta(seconds=45)
RESTART_ATTEMPTS: Final = 6
RESTART_REPORT_AFTER: Final = timedelta(minutes=2)
RESTART_TIMEOUT: Final = timedelta(minutes=10)
LIMIT_ENTITY_GRACE: Final = timedelta(seconds=60)

# A start that did not work is repeated, and a car without a known state of charge is asked again.
AUTOMATIC_RETRY: Final = timedelta(hours=1)
# How often a connected car is asked only to check a continuous mode
AUTOMATIC_CHECK: Final = timedelta(hours=6)
# The longest time to wait for an answer of the car before the start
AUTOMATIC_WAIT: Final = timedelta(minutes=5)
# A continuous mode waits for another connection of the cable this long when nothing reports the cable.
AUTOMATIC_UNSEEN: Final = timedelta(hours=12)

HISTORY_LIMIT: Final = 2000
# A power cut loses at most this much of a running session.
SAVE_INTERVAL: Final = timedelta(minutes=5)


class Situation(StrEnum):
    """What decides how often a car is asked for data."""

    CHARGING = "charging"
    IN_USE = "in_use"
    HOME = "home"
    UNUSED = "unused"
    ENTITY = "entity"
    OTHER = "other"


class SessionState(StrEnum):
    """Lifecycle of one charging session."""

    PREPARING = "preparing"
    STARTING = "starting"
    CHARGING = "charging"
    PAUSED = "paused"
    LIMITED = "limited"
    # Charging was asked to stop and nobody has confirmed it yet.
    STOPPING = "stopping"
    # Charging has ended, the last data are on the way.
    SETTLING = "settling"


# Sessions in which the charger is turned on
RUNNING: Final = (SessionState.STARTING, SessionState.CHARGING, SessionState.PAUSED)


class Origin(StrEnum):
    """How a session began."""

    # Noticed from the entities
    EXTERNAL = "external"
    # Started by this integration
    MANUAL = "manual"


class EndReason(StrEnum):
    """Why a session ended. Records in the history and automations use these values."""

    TARGET_REACHED = "target_reached"
    # By the energy provided, because the car sent nothing
    TARGET_ESTIMATED = "target_estimated"
    TARGET_ENERGY = "target_energy"
    TIME_LIMIT = "time_limit"
    COMPLETE = "complete"
    IDLE = "idle"
    STOPPED = "stopped"
    SWITCHED_OFF = "switched_off"
    DISCONNECTED = "disconnected"
    CAR_CHANGED = "car_changed"
    CONNECTION_LOST = "connection_lost"
    UNIDENTIFIED = "unidentified"
    # The interval of automatic charging is over
    INTERVAL_END = "interval_end"
    START_FAILED = "start_failed"
    FAULT = "fault"
    CAR_FAULT = "car_fault"


class WaitReason(StrEnum):
    """What a session held back by the integration waits for."""

    LIMIT = "limit"
    PERMISSION = "permission"
    PHASES = "phases"


class ModeKind(StrEnum):
    """When a mode of automatic charging applies."""

    INTERVAL = "interval"
    CONTINUOUS = "continuous"


class AtEnd(StrEnum):
    """What happens to charging that still runs at the end of its interval."""

    FINISH = "finish"
    STOP = "stop"


class GoalKind(StrEnum):
    """How the value of a target for automatic charging is determined."""

    FIXED = "fixed"
    YEAR = "year"


class AutomaticStatus(StrEnum):
    """What automatic charging of a car does or waits for."""

    OFF = "off"
    CHARGING = "charging"
    OTHER_SESSION = "other_session"
    ASKING = "asking"
    TARGET_MET = "target_met"
    NO_TARGET = "no_target"
    WAITING_TIME = "waiting_time"
    WAITING_CABLE = "waiting_cable"
    WAITING_RETRY = "waiting_retry"
    STOPPED = "stopped"
    ENDED = "ended"
    CAR_UNKNOWN = "car_unknown"
    CHARGER_UNAVAILABLE = "charger_unavailable"
    FAULT = "fault"


class Side(StrEnum):
    """Side that starts or stops charging."""

    CHARGER = "charger"
    CAR = "car"


class AssignMode(StrEnum):
    """How the car on a charger was determined."""

    AUTO = "auto"
    MANUAL = "manual"
    GUEST = "guest"
