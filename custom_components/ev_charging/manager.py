# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Assignment of cars to chargers and lifecycle of charging sessions.

All decisions are made in ``_evaluate``. It is synchronous and compares the stored
sessions with the current entity states, so a missed event, an unavailable entity or
a restart is corrected by the next pass instead of leaving a session stuck.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
import logging
import math
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_state_change_event, async_track_time_interval
from homeassistant.util import dt as dt_util

from . import readings
from .baseline import IdleCounter, start_of_growth
from .const import (
    ASSUMED_EFFICIENCY,
    CAR_LEFT_DELAY,
    CAR_START_DELAY,
    CHARGING_POWER_KW,
    CLEAR_TIMEOUT,
    COMMAND_RETRY,
    CONF_GUEST_PAUSE_FOR_PHASES,
    CONF_LIMIT_ENTITY,
    CONF_LIMIT_INCLUDES_CHARGING,
    CONF_LIMIT_MAX_KW,
    CONF_LIMIT_MODE,
    CONF_LIMIT_RESERVE_KW,
    CONF_POLL_MINUTES,
    COUNTER_SETTLED,
    CREDIBLE_POWER_SHARE,
    CURRENT_CONFIRM,
    CURRENT_SETTLE,
    DEFAULT_IDLE_MINUTES,
    DEFAULT_POLL_MINUTES,
    DISCONNECT_DEBOUNCE,
    DOMAIN,
    EVENT_SESSION_FINISHED,
    EVENT_SESSION_STARTED,
    EVENT_STOP_REQUIRED,
    FAULT_DELAY,
    GROWTH_WINDOW,
    GUEST_ID,
    HIGHEST_POWER_KW,
    HISTORY_SEARCH,
    IDENTIFY_LONG_WINDOW,
    IDENTIFY_POLL_INTERVAL,
    IDENTIFY_WINDOW,
    LATE_SOC,
    LIMIT_ENTITY,
    LIMIT_ENTITY_GRACE,
    LIMIT_FIXED,
    LIMIT_LOWER_HOLDOFF,
    LIMIT_OFF,
    LIMIT_RAISE_AFTER,
    LIMIT_RESUME_AFTER,
    LIMIT_SUSPEND_AFTER,
    PHASE_CONFIRM,
    PHASE_PAUSE,
    PHASE_STOP_TIMEOUT,
    PLAUSIBLE_EFFICIENCY,
    POWER_TOLERANCE,
    RECENT_TELEMETRY,
    REFUSE_FOR,
    REFUSED_STARTS_REPORT,
    RESTART_ATTEMPTS,
    RESTART_REPORT_AFTER,
    RESTART_RETRY,
    RESTART_TIMEOUT,
    SETTLE_SHORTEST,
    SETTLE_TIMEOUT,
    SHORT_OUTAGE,
    SUBENTRY_CAR,
    SUBENTRY_CHARGER,
    SWITCH_CONFIRM,
    TELEMETRY_SETTLE,
    TELEMETRY_STALE,
    TELEMETRY_START_WAIT,
    TICK,
    VOLTAGE,
    AssignMode,
    SessionState,
)
from .holders import Holder, session_holders, session_of, shown_session_of
from .limiter import Load, allocate
from .matching import CarEvidence, ChargerEvidence, match
from .models import Car, Charger, CounterPower, Device, Session, guests_allowed
from .notifications import Notifier
from .power import SETTLED_AFTER, PowerEvidence, PowerTrace, match_power
from .storage import SessionStore

_LOGGER = logging.getLogger(__name__)

SIGNAL_UPDATE = f"{DOMAIN}_update"
RUNNING = (SessionState.STARTING, SessionState.CHARGING, SessionState.PAUSED)
ORIGIN_EXTERNAL = "external"
ORIGIN_MANUAL = "manual"


@dataclass(kw_only=True)
class ChargerRuntime:
    """Volatile facts about a charger."""

    connected: bool | None = None
    charging: bool | None = None
    enabled: bool | None = None
    # When the charger was turned on
    enabled_at: datetime | None = None
    # The counter of energy was read, it was not available since, it is back
    counter_seen: bool = False
    counter_lost: bool = False
    counter_back: datetime | None = None
    # The counter is watched only now, its earlier values are in the history of Home Assistant.
    counter_new: bool = False
    # False while the entities are not available and the last fact is kept
    charging_reported: bool = False
    connected_at: datetime | None = None
    charging_at: datetime | None = None
    charging_since: datetime | None = None
    disconnected_since: datetime | None = None
    # Start of the present fault; an unavailable entity keeps the last fact.
    fault_since: datetime | None = None
    # The entity with faults was available, and then it was not
    fault_seen: bool = False
    fault_lost: bool = False
    # After a session the charger may report charging for a while; do not start another one.
    clear_until: datetime | None = None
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
    polling: bool = False
    # The car was asked to start before its charger was known.
    start_sent: datetime | None = None
    # The same, kept to tell charging started by this integration from the one started elsewhere
    start_requested: datetime | None = None
    trace: PowerTrace = field(default_factory=PowerTrace)


class ChargingManager:
    """Runtime of the integration."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Read configured devices."""
        self.hass = hass
        self.entry = entry
        self.guests = guests_allowed(entry)
        # Place of the guest on the page of the integration
        self.guest_subentry_id: str | None = None
        self.cars: dict[str, Car] = {}
        self.chargers: dict[str, Charger] = {}
        for subentry in entry.subentries.values():
            if subentry.subentry_type == SUBENTRY_CAR:
                self.cars[subentry.subentry_id] = Car.from_subentry(subentry)
            elif subentry.subentry_type == SUBENTRY_CHARGER:
                charger = Charger.from_subentry(subentry)
                if not self.guests:
                    charger = replace(charger, settings={**charger.settings, "allow_unknown": False})
                self.chargers[charger.id] = charger
        self.holders = session_holders(self)
        self.store = SessionStore(hass, entry)
        self.charger_rt = {charger_id: ChargerRuntime() for charger_id in self.chargers}
        self.car_rt = {car_id: CarRuntime() for car_id in self.cars}
        self.limit_budget: float | None = None
        self._limit_lost: datetime | None = None
        self._ranges: dict[str, tuple[float, float, float]] = {}
        self._last_budget: float | None = None
        self._unsubs: list[Callable[[], None]] = []
        self._stopped = False
        self._changed = asyncio.Event()
        self._evaluating = False
        self._evaluate_again = False
        self.notifier = Notifier(hass, self, self._run)

    # ------------------------------------------------------------------ setup

    async def async_start(self) -> None:
        """Load stored data and start watching entities."""
        await self.store.async_load()
        await self.notifier.async_load()
        self.store.prune(set(self.cars), set(self.chargers))
        for charger in self.chargers.values():
            if not charger.guest_allowed and self.assign_mode(charger.id) == AssignMode.GUEST:
                self.store.assignments.pop(charger.id)
            if charger.guest_allowed:
                self.store.refused.pop(charger.id, None)
        for charger_id, session in list(self.sessions.items()):
            if session.state is SessionState.PREPARING:
                self.sessions.pop(charger_id)

        now = dt_util.utcnow()
        for charger_id in self.chargers:
            self._observe_charger(charger_id, now, first=True)
        for car_id in self.cars:
            self._observe_car(car_id, now, first=True)

        watched = {
            entity_id
            for device in (*self.cars.values(), *self.chargers.values())
            for entity_id in device.entities.values()
        }
        if entity_id := self.entry.options.get(CONF_LIMIT_ENTITY):
            watched.add(entity_id)
        if watched:
            self._unsubs.append(
                async_track_state_change_event(self.hass, sorted(watched), self._state_changed)
            )
        self._unsubs.append(self.notifier.follow_language())
        self._unsubs.append(async_track_time_interval(self.hass, self._tick, TICK))
        self._evaluate(now)

    async def async_stop(self) -> None:
        """Stop watching and store everything."""
        self._stopped = True
        self._changed.set()
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        await self.store.async_flush()

    @property
    def sessions(self) -> dict[str, Session]:
        """Return active sessions by charger."""
        return self.store.sessions

    @property
    def options(self) -> Any:
        """Return integration options."""
        return self.entry.options

    # ------------------------------------------------------------ observation

    @callback
    def _state_changed(self, event: Event[EventStateChangedData]) -> None:
        self._evaluate(dt_util.utcnow())

    @callback
    def _tick(self, _now: datetime) -> None:
        self._evaluate(dt_util.utcnow(), tick=True)

    def _observe_charger(self, charger_id: str, now: datetime, first: bool = False) -> None:
        charger, rt = self.chargers[charger_id], self.charger_rt[charger_id]
        enabled = readings.charger_enabled(self.hass, charger)
        charging = readings.charger_charging(self.hass, charger)
        connected = readings.charger_connected(self.hass, charger)

        if charging is None and not charger.has("state", "power", "current"):
            # Limited mode: only a switch is known, so rely on the car or on the switch.
            car = self.cars.get(self.assigned_car(charger_id) or "")
            charging = readings.car_charging(self.hass, car) if car else None
            if charging is None:
                charging = enabled if connected is not False else False
            elif enabled is False:
                charging = False

        rt.charging_reported = charging is not None
        # Only a change seen while running is an edge. Unavailable entities keep the last fact.
        if charging is True and rt.charging is False and not first:
            rt.charging_at = now
        if connected is True and rt.connected is False and not first:
            rt.connected_at = now
        if enabled is True and rt.enabled is False:
            rt.clear_until = None
            rt.enabled_at = now
        if charging is False:
            rt.clear_until = None
        if connected is False:
            rt.disconnected_since = rt.disconnected_since or now
        else:
            rt.disconnected_since = None
        if charging is not None:
            if charging is not rt.charging:
                rt.charging_since = now
            rt.charging = charging
        if rt.charging:
            rt.provided_meter.add(self._charger_energy(charger_id), now)
            rt.trace.add_power(readings.power_kw(self.hass, charger.entities.get("power")), now)
            rt.trace.add_energy(self._charger_energy(charger_id), now)
        else:
            rt.trace.clear()
            rt.provided_meter.clear()
            rt.useful_meter.clear()
        if connected is not None:
            rt.connected = connected
        unplugged = rt.disconnected_since if self._disconnected(charger_id, now) else None
        rt.fault_since = self._observe_fault(charger, rt.fault_since, unplugged, now)
        if enabled is not None:
            rt.enabled = enabled

    def _observe_counter(self, charger_id: str, now: datetime) -> None:
        """Remember the counter at rest; growth just before a session belongs to the session."""
        charger, rt = self.chargers[charger_id], self.charger_rt[charger_id]
        if not charger.has("energy_total"):
            self.store.idle.pop(charger_id, None)
            return
        if (value := self._charger_energy(charger_id)) is None:
            # Entities that are not loaded yet after a start of Home Assistant are not an outage.
            if rt.counter_seen and not rt.counter_lost:
                rt.counter_lost, rt.counter_back = True, None
                self.store.idle.pop(charger_id, None)
                self.store.save()
            return
        if rt.charging is None:
            return
        first, rt.counter_seen = not rt.counter_seen, True
        if rt.counter_lost:
            rt.counter_lost, rt.counter_back = False, now
        entity_id = charger.entities["energy_total"]
        idle = self.store.idle.get(charger_id)
        before = idle and idle.value
        if idle and not rt.charging:
            rt.counter_new = False
        if idle is None or idle.entity_id != entity_id:
            rt.counter_new = rt.counter_back is None
            self.store.idle[charger_id] = IdleCounter(entity_id, value, value, now)
        elif (
            charger_id in self.sessions
            or any(session.charger_id == charger_id for session in self.store.settling)
            # Used while Home Assistant was off, or away; the first value after a return may still be old.
            or (not rt.charging and (first or (rt.counter_back and now - rt.counter_back < GROWTH_WINDOW)))
        ):
            idle.rest(value, now)
            return
        else:
            highest = self._entity_range(charger_id)[1] * self._kw_per_amp(charger_id) * POWER_TOLERANCE
            idle.observe(value, now, highest)
        if value != before:
            self.store.save()

    def _observe_fault(
        self, device: Device, since: datetime | None, unplugged: datetime | None, now: datetime
    ) -> datetime | None:
        """Return since when a device has a fault, also one that its entity no longer reports."""
        if (faults := readings.fault_states(self.hass, device)) is not None:
            since = (since or now) if faults else None
        held = self.store.held_faults.get(device.id)
        returned = self._returned(device)
        if not device.retains_faults:
            if held:
                self._release_fault(device.id)
            return since
        if faults:
            names = sorted({state.state for state in faults} | set(held["names"] if held else []))
            if held is None or names != held["names"]:
                started = held["since"] if held else (since or now).isoformat()
                self.store.held_faults[device.id] = {"since": started, "names": names}
                self.store.save()
        elif held:
            began = dt_util.parse_datetime(held["since"])
            if returned and faults is not None:
                # The device was restarted; the notification stays, so that the fault is not overlooked.
                self.store.past_faults[device.id] = held["names"]
                self._release_fault(device.id)
                return since
            # Disconnecting the cable ends a fault that came before it.
            if faults is not None and unplugged and began and unplugged > began:
                self._release_fault(device.id)
                return since
        if held := self.store.held_faults.get(device.id):
            return dt_util.parse_datetime(held["since"]) or since
        return since

    def _returned(self, device: Device) -> bool:
        """Return whether the entity with faults was unavailable and is back.

        A start of Home Assistant looks similar, so the entity has to be seen before the outage.
        """
        state = self.hass.states.get(device.entities.get("fault") or "")
        rt = self.charger_rt.get(device.id) or self.car_rt[device.id]
        if state is None or state.state == STATE_UNAVAILABLE:
            rt.fault_lost = rt.fault_seen
            return False
        returned = rt.fault_lost
        if state.state != STATE_UNKNOWN:
            rt.fault_seen, rt.fault_lost = True, False
        return returned

    def _release_fault(self, device_id: str) -> None:
        if self.store.held_faults.pop(device_id, None):
            self.store.save()

    @callback
    def async_clear_fault(self, device_id: str) -> None:
        """Clear a retained fault on user's request; one that still lasts comes back at once."""
        self._release_fault(device_id)
        rt = self.charger_rt.get(device_id) or self.car_rt[device_id]
        rt.fault_since = None
        self._evaluate(dt_util.utcnow())

    def _observe_car(self, car_id: str, now: datetime, first: bool = False) -> None:
        car, rt = self.cars[car_id], self.car_rt[car_id]
        if rt.start_sent:
            if rt.charging or self.car_charger(car_id):
                rt.start_sent = None
            elif now - rt.start_sent >= max(IDENTIFY_WINDOW, car.response):
                rt.start_sent = None
                _LOGGER.warning("%s did not start charging after its start button was pressed", car.name)
        plugged = readings.car_plugged(self.hass, car)
        charging = readings.car_charging(self.hass, car)
        if plugged is True:
            if rt.plugged is False and not first:
                rt.plugged_at = now
            rt.unplugged_at = None
        elif plugged is False and rt.plugged is True:
            rt.unplugged_at = now
        if charging is True and rt.charging is False and not first:
            rt.charging_at = now
        rt.fault_since = self._observe_fault(car, rt.fault_since, rt.unplugged_at, now)
        if plugged is not None:
            rt.plugged = plugged
        if charging is not None:
            if charging is not rt.charging:
                rt.charging_since = now
            rt.charging = charging
        if rt.charging:
            if (power := readings.power_kw(self.hass, car.entities.get("battery_power"))) is not None:
                rt.trace.add_power(power, readings.power_time(self.hass, car))
            rt.trace.add_energy(self._car_energy(car_id), now)
        else:
            rt.trace.clear()
            if self.car_session(car_id) is None:
                self._known(car_id, "idle_soc", readings.number(self.hass, car.entities.get("soc")))

    # -------------------------------------------------------------- main pass

    @callback
    def _evaluate(self, now: datetime, tick: bool = False) -> None:
        """Bring stored state in line with reality."""
        if self._stopped:
            return
        # A command may change an entity immediately; finish this pass before the next one.
        if self._evaluating:
            self._evaluate_again = True
            return
        self._evaluating = True
        try:
            for _ in range(5):
                self._evaluate_again = False
                self._pass(now, tick)
                tick = False
                if not self._evaluate_again:
                    break
        finally:
            self._evaluating = False
        self._changed.set()
        async_dispatcher_send(self.hass, SIGNAL_UPDATE)

    def _pass(self, now: datetime, tick: bool) -> None:
        for car_id in self.cars:
            self._observe_car(car_id, now)
        for charger_id in self.chargers:
            was_connected = self.charger_rt[charger_id].connected
            self._observe_charger(charger_id, now)
            self._observe_counter(charger_id, now)
            if was_connected is False and self.charger_rt[charger_id].connected:
                self._poll_candidates(charger_id, now)

        for charger_id in self.chargers:
            self._release_assignment(charger_id, now)
        self._identify(now)
        for charger_id in self.chargers:
            self._update_session(charger_id, now)
            self._follow_car_stop(charger_id, now)
            self._confirm_stop(charger_id, now)
        self._settle(now)
        self.limit_budget = self._total_budget(now)
        for charger_id in self.chargers:
            self._sync_current(charger_id, now)
            self._fit_phases(charger_id, now)
            self._change_phases(charger_id, now)
        self._apply_limits(now)
        self.notifier.update(now)
        if tick:
            self._periodic_polls(now)

    def _disconnected(self, charger_id: str, now: datetime) -> bool:
        rt = self.charger_rt[charger_id]
        return rt.disconnected_since is not None and now - rt.disconnected_since >= DISCONNECT_DEBOUNCE

    def _car_left(self, charger_id: str, now: datetime) -> bool:
        """Return whether the assigned car says it was unplugged from this charger."""
        car_id = self.assigned_car(charger_id)
        if car_id is None:
            return False
        car_rt, rt = self.car_rt[car_id], self.charger_rt[charger_id]
        since = dt_util.parse_datetime(self.store.assignments[charger_id].get("since") or "")
        if car_rt.unplugged_at is None or (since and car_rt.unplugged_at < since):
            return False
        if readings.charger_connected(self.hass, self.chargers[charger_id]) is None and not rt.charging:
            return True
        return now - car_rt.unplugged_at >= CAR_LEFT_DELAY

    # ------------------------------------------------------------- assignment

    def assigned_car(self, charger_id: str) -> str | None:
        """Return the car on a charger."""
        assignment = self.store.assignments.get(charger_id)
        return assignment.get("car") if assignment else None

    def assign_mode(self, charger_id: str) -> str | None:
        """Return how the car was determined."""
        assignment = self.store.assignments.get(charger_id)
        return assignment.get("mode") if assignment else None

    def car_charger(self, car_id: str) -> str | None:
        """Return the charger a car is on."""
        return next((key for key in self.chargers if self.assigned_car(key) == car_id), None)

    def _release_assignment(self, charger_id: str, now: datetime) -> None:
        disconnected = self._disconnected(charger_id, now)
        if not disconnected and not self._car_left(charger_id, now):
            return
        session = self.sessions.get(charger_id)
        if session and session.state is not SessionState.PREPARING:
            self._end(session, "disconnected" if disconnected else "car_changed", now)
            if not disconnected:
                # The cable is in another car, which may already be charging.
                self.charger_rt[charger_id].clear_until = None
        if disconnected and charger_id in self.store.owned and charger_id not in self.store.stopping:
            self._stop_charger(charger_id, now)
        if disconnected:
            self._forget_refusal(charger_id)
        if self.store.assignments.pop(charger_id, None):
            self.store.save()

    def _identify(self, now: datetime) -> None:
        for rt in self.charger_rt.values():
            rt.comparing = False
        chargers = [
            ChargerEvidence(
                id=charger_id,
                connected=(
                    readings.charger_connected(self.hass, self.chargers[charger_id])
                    if self.chargers[charger_id].has("connection")
                    # Without a connection entity only a running session proves a car.
                    else charger_id in self.sessions
                ),
                charging=rt.charging if charger_id in self.sessions else None,
                reported=readings.charger_charging(self.hass, self.chargers[charger_id]),
                connected_at=rt.connected_at,
                charging_at=rt.charging_at,
                reported_since=rt.charging_since,
                response=self.chargers[charger_id].response,
                guest_allowed=self.chargers[charger_id].guest_allowed,
            )
            for charger_id, rt in self.charger_rt.items()
            if charger_id not in self.store.assignments
        ]
        if not any(charger.occupied for charger in chargers):
            return
        taken = {a["car"] for a in self.store.assignments.values() if a.get("car")}
        cars = [
            CarEvidence(
                id=car_id,
                plugged=rt.plugged,
                charging=rt.charging,
                away_from=frozenset(
                    charger.id
                    for charger in self.chargers.values()
                    if readings.car_away(self.hass, self.cars[car_id], charger)
                ),
                plugged_at=rt.plugged_at,
                charging_at=rt.charging_at,
                charging_since=rt.charging_since,
                telemetry_at=readings.telemetry_time(self.hass, self.cars[car_id]),
                has_signals=self.cars[car_id].has("plugged_in", "charging"),
                present_at=frozenset(
                    charger.id
                    for charger in self.chargers.values()
                    if readings.car_present(self.hass, self.cars[car_id], charger)
                ),
                response=self.cars[car_id].response,
            )
            for car_id, rt in self.car_rt.items()
            if car_id not in taken
        ]
        found = match(cars, chargers, only_car=len(self.cars) == 1, now=now)
        found |= self._identify_by_power(
            [car for car in cars if car.id not in found.values()],
            [charger for charger in chargers if charger.id not in found],
            now,
        )
        for charger_id, car_id in found.items():
            if self._fault(charger_id, car_id):
                continue
            _LOGGER.debug("Matched %s to %s", self.cars[car_id].name, self.chargers[charger_id].name)
            self._assign(charger_id, car_id, AssignMode.AUTO)

    def _identify_by_power(
        self, cars: list[CarEvidence], chargers: list[ChargerEvidence], now: datetime
    ) -> dict[str, str]:
        """Compare power of cars and chargers that the time of events did not match."""
        if not cars or not any(charger.charging for charger in chargers):
            return {}
        power = {
            car.id: PowerEvidence(
                trace=self.car_rt[car.id].trace
                if self.cars[car.id].has("battery_power", "energy_total")
                else None
            )
            for car in cars
        }
        for charger in chargers:
            device, rt = self.chargers[charger.id], self.charger_rt[charger.id]
            limit = readings.state_of(self.hass, device.entities.get("current_limit"))
            phases = readings.state_of(self.hass, device.entities.get("phases"))
            changes = [
                at
                for at in (rt.charging_since, limit and limit.last_changed, phases and phases.last_changed)
                if at
            ]
            power[charger.id] = PowerEvidence(
                trace=rt.trace if device.measures_energy else None,
                settled_at=max(changes) + SETTLED_AFTER if changes else None,
            )
        shares = {
            (car.id, charger.id): share
            for car in cars
            for charger in chargers
            if (share := self.store.usual_share(car.id, charger.id)) is not None
        }
        found, waiting = match_power(cars, chargers, power, shares, now)
        for charger_id in waiting:
            self.charger_rt[charger_id].comparing = True
        return found

    def _identify_window(self, charger_id: str) -> timedelta:
        """Return how long to look for the car after something happened at the charger."""
        rt = self.charger_rt[charger_id]
        slowest = [device.response for device in (self.chargers[charger_id], *self.cars.values())]
        if rt.comparing or rt.awaiting:
            slowest.append(IDENTIFY_LONG_WINDOW)
        return max(IDENTIFY_WINDOW, *slowest)

    def _await_data(self, session: Session, now: datetime) -> None:
        """Note whether a car that may be the one has sent nothing since charging started."""
        rt = self.charger_rt[session.charger_id]
        started = session.charging_started
        if started is None or not self.recognizing(session):
            rt.awaiting, rt.awaited_at = False, None
            return
        taken = {a["car"] for a in self.store.assignments.values() if a.get("car")}
        charger = self.chargers[session.charger_id]
        if any(
            car.has("telemetry", "soc")
            and car.has("plugged_in", "charging", "battery_power", "energy_total")
            and not readings.car_away(self.hass, car, charger)
            and ((sent := readings.telemetry_time(self.hass, car)) is None or sent < started)
            for car_id, car in self.cars.items()
            if car_id not in taken
        ):
            rt.awaited_at = now
        rt.awaiting = rt.awaited_at is not None and now - rt.awaited_at < TELEMETRY_SETTLE

    def _own_start(self, car_id: str, at: datetime) -> bool:
        """Return whether charging that began at a time was started by the button of the car from here."""
        requested = self.car_rt[car_id].start_requested
        window = max(IDENTIFY_WINDOW, self.cars[car_id].response)
        return requested is not None and requested <= at <= requested + window

    def _own_start_expected(self, at: datetime) -> bool:
        """Return whether a car without a known charger was just asked to start."""
        return any(self.car_charger(car_id) is None and self._own_start(car_id, at) for car_id in self.cars)

    def started_outside(self, session: Session, now: datetime) -> bool:
        """Return whether a session was started elsewhere, once it is certain."""
        if session.origin != ORIGIN_EXTERNAL:
            return False
        return not (
            session.car_id is None
            and now - session.created < IDENTIFY_WINDOW
            and self._own_start_expected(session.created)
        )

    def recognizing(self, session: Session) -> bool:
        """Return whether charging is valid only once its car is recognized."""
        return (
            session.car_id is None
            and not session.guest
            and not self.chargers[session.charger_id].guest_allowed
        )

    def is_guest(self, session: Session) -> bool:
        """Return whether a session belongs to a guest: a car that is not recognized, where guests are allowed."""
        return session.car_id is None and self.chargers[session.charger_id].guest_allowed

    def guest_connected(self, charger_id: str) -> bool:
        """Return whether a guest is connected to a charger."""
        return self.assign_mode(charger_id) == AssignMode.GUEST or (
            self.charger_rt[charger_id].connected is True
            and self.chargers[charger_id].guest_allowed
            and self.assigned_car(charger_id) is None
        )

    def _refuse_start(self, charger_id: str, now: datetime) -> bool:
        """Stop charging started again from outside soon after a guest was refused."""
        since = dt_util.parse_datetime(self.store.refused.get(charger_id, ""))
        if since is None or self.assigned_car(charger_id):
            return False
        if now - since >= REFUSE_FOR:
            self._forget_refusal(charger_id)
            return False
        rt = self.charger_rt[charger_id]
        if rt.command_at and now - rt.command_at < COMMAND_RETRY:
            return True  # do not switch the charger too often
        self._finish_previous(charger_id, now)
        rt.refused_starts += 1
        rt.refused_at = now
        _LOGGER.warning(
            "Charging at %s was started again without a known car", self.chargers[charger_id].name
        )
        if rt.refused_starts == REFUSED_STARTS_REPORT:
            self._report(charger_id, "guest_repeated")
        # Power may drop later than the switch; that is not another start.
        rt.clear_until = now + CLEAR_TIMEOUT
        self._stop_charger(charger_id, now)
        return True

    def _forget_refusal(self, charger_id: str) -> None:
        self.charger_rt[charger_id].refused_starts = 0
        self.charger_rt[charger_id].refused_at = None
        if self.store.refused.pop(charger_id, None):
            self.store.save()
        for key in ("guest_repeated", "guest_not_stopped"):
            ir.async_delete_issue(self.hass, DOMAIN, f"{key}_{charger_id}")

    def _report(self, charger_id: str, key: str) -> None:
        """Report a problem of a charger in repairs."""
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            f"{key}_{charger_id}",
            is_fixable=False,
            severity=ir.IssueSeverity.ERROR,
            translation_key=key,
            translation_placeholders={"charger": self.chargers[charger_id].name},
        )

    def _assign(self, charger_id: str, car_id: str | None, mode: AssignMode) -> None:
        self.store.assignments[charger_id] = {
            "car": car_id,
            "mode": mode.value,
            "since": dt_util.utcnow().isoformat(),
        }
        self._forget_refusal(charger_id)
        if session := self.sessions.get(charger_id):
            self._set_session_car(session, car_id)
        self.store.save()

    def _set_session_car(self, session: Session, car_id: str | None) -> None:
        if session.car_id == car_id and car_id is not None:
            return
        session.car_id = car_id
        if session.guest_refused:
            session.guest_refused = session.stop_announced = False
        session.guest = self.assign_mode(session.charger_id) == AssignMode.GUEST
        session.start_soc = session.snapshots.get(car_id) if car_id else None
        session.start_soc_verified = False
        session.useful = type(session.useful)()
        # The power of a car recognized later is not known until now.
        session.unmeasured = session.provided.kwh or 0.0
        self.charger_rt[session.charger_id].useful_meter.clear()
        if car_id:
            self.store.past_faults.pop(car_id, None)
            now = dt_util.utcnow()
            if self._own_start(car_id, session.created):
                session.origin = ORIGIN_MANUAL
            # A car recognized later has been charging since the start of the session.
            session.useful.add_counter(session.energy_snapshots.get(car_id), session.created)
            session.useful.add_counter(self._car_energy(car_id), now)
            self._poll(car_id, now)

    @callback
    def async_assign(self, charger_id: str, mode: AssignMode, car_id: str | None = None) -> None:
        """Assign a car on user's request, or return to automatic matching."""
        now = dt_util.utcnow()
        self._check_known(charger_id, mode, car_id)
        if mode is not AssignMode.AUTO:
            self._check_fault(charger_id, car_id)
        if mode is AssignMode.GUEST:
            self._check_guest(self.chargers[charger_id])
        if mode is AssignMode.AUTO:
            if self.sessions.get(charger_id) and self.assigned_car(charger_id):
                self.store.assignments[charger_id]["mode"] = mode.value
            else:
                self.store.assignments.pop(charger_id, None)
                self._poll_candidates(charger_id, now)
        else:
            if car_id:
                self._free_car(charger_id, car_id)
            self._assign(charger_id, car_id, mode)
        self.store.save()
        self._evaluate(now)

    def _check_known(self, charger_id: str, mode: AssignMode, car_id: str | None) -> None:
        """Refuse to change a car or a guest that a running session already has."""
        session = self.sessions.get(charger_id)
        if session is None or (session.car_id is None and not session.guest):
            return
        if mode is AssignMode.GUEST if session.guest else car_id == session.car_id:
            return
        if mode is AssignMode.AUTO and not session.guest:
            return  # the choice is cancelled, the car stays
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="car_known",
            translation_placeholders={
                "charger": self.chargers[charger_id].name,
                "car": self.session_car_name(session) or "",
            },
        )

    @callback
    def async_assign_charger(self, car_id: str, charger_id: str | None) -> None:
        """Choose the charger of a car, or return to automatic matching."""
        if charger_id is None:
            current = self.car_charger(car_id)
            if current and self.assign_mode(current) == AssignMode.MANUAL:
                self.async_assign(current, AssignMode.AUTO)
            return
        charger = self.chargers[charger_id]
        if readings.charger_connected(self.hass, charger) is False:
            raise self._error("not_connected", charger)
        self.async_assign(charger_id, AssignMode.MANUAL, car_id)

    def _fault(self, charger_id: str, car_id: str | None) -> tuple[str, datetime] | None:
        """Return a fault that prevents charging and since when it lasts."""
        if since := self.charger_rt[charger_id].fault_since:
            return "fault", since
        if car_id and (since := self.car_rt[car_id].fault_since):
            return "car_fault", since
        return None

    def fault_since(self, device_id: str) -> datetime | None:
        """Return since when a car or charger reports a fault."""
        rt = self.charger_rt.get(device_id) or self.car_rt[device_id]
        return rt.fault_since

    def _check_fault(self, charger_id: str, car_id: str | None) -> None:
        if fault := self._fault(charger_id, car_id):
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="device_fault",
                translation_placeholders={
                    "device": self.chargers[charger_id].name
                    if fault[0] == "fault"
                    else self.cars[car_id or ""].name
                },
            )

    def _check_guest(self, charger: Charger) -> None:
        if not charger.guest_allowed:
            raise self._error("guest_forbidden", charger)

    def _free_car(self, charger_id: str, car_id: str) -> None:
        for other_id, assignment in list(self.store.assignments.items()):
            if other_id == charger_id or assignment.get("car") != car_id:
                continue
            if other_id in self.sessions:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="car_in_use",
                    translation_placeholders={
                        "car": self.cars[car_id].name,
                        "charger": self.chargers[other_id].name,
                    },
                )
            self.store.assignments.pop(other_id)

    # --------------------------------------------------------------- sessions

    def _new_session(self, charger_id: str, origin: str, now: datetime) -> Session:
        session = Session(charger_id=charger_id, origin=origin, created=now)
        session.snapshots = {
            car_id: soc
            for car_id, car in self.cars.items()
            if (soc := readings.number(self.hass, car.entities.get("soc"))) is not None
        }
        session.energy_snapshots = {
            car_id: energy for car_id in self.cars if (energy := self._car_energy(car_id)) is not None
        }
        # A previous session on this charger must not count energy of the new one.
        self._finish_previous(charger_id, now)
        self.sessions[charger_id] = session
        if origin == ORIGIN_EXTERNAL:
            self._start_from_rest(session, now)
        session.provided.add_counter(self._charger_energy(charger_id), now)
        self.store.past_faults.pop(charger_id, None)
        self.charger_rt[charger_id].clear_until = None
        session.guest = self.assign_mode(charger_id) == AssignMode.GUEST
        if car_id := self.assigned_car(charger_id):
            self._set_session_car(session, car_id)
        self.store.save()
        return session

    def _start_from_rest(self, session: Session, now: datetime) -> None:
        """Begin where the counter and the state of charge were before charging that was noticed late."""
        for car_id, soc in session.snapshots.items():
            idle_soc = self.store.known.get(car_id, {}).get("idle_soc")
            # A bigger difference is from a drive or from other charging.
            if idle_soc is not None and 0 <= soc - idle_soc <= LATE_SOC:
                session.snapshots[car_id] = idle_soc
        idle, value = self.store.idle.get(session.charger_id), self._charger_energy(session.charger_id)
        if idle is None or value is None:
            return
        if idle.grown:
            self._begin_earlier(session, idle.grown, idle.value - idle.base, now)
            session.provided.last_value, session.provided.last_change = idle.value, now
        elif self.charger_rt[session.charger_id].counter_new:
            self._run(self._find_start(session, value), "find the start of charging")

    @staticmethod
    def _begin_earlier(session: Session, began: datetime, energy: float, now: datetime) -> None:
        session.began = began
        session.provided.counter += energy
        session.charging_seconds += (now - began).total_seconds()

    async def _find_start(self, session: Session, value: float) -> None:
        """Look up the start of charging in the history of Home Assistant, when it is not known otherwise."""
        if "recorder" not in self.hass.config.components:
            return
        # The recorder is optional.
        from homeassistant.components.recorder import get_instance, history  # noqa: PLC0415

        charger_id, now = session.charger_id, session.created
        since = now - HISTORY_SEARCH
        if (last := self.store.last("charger_id", charger_id)) and (
            end := dt_util.parse_datetime(last["end"])
        ):
            since = max(since, end)
        entity_id = self.chargers[charger_id].entities["energy_total"]
        found = await get_instance(self.hass).async_add_executor_job(
            history.state_changes_during_period, self.hass, since, now, entity_id
        )
        points = [
            (max(state.last_changed, since), readings.recorded_energy_kwh(state))
            for state in found.get(entity_id, [])
        ]
        start = start_of_growth(points, now)
        if start is None or session.began or session not in (*self.sessions.values(), *self.store.settling):
            return
        began, base = start
        if 0 < value - base <= HIGHEST_POWER_KW * (now - began + GROWTH_WINDOW).total_seconds() / 3600:
            self._begin_earlier(session, began, value - base, now)
            self.store.save()
            self._evaluate(dt_util.utcnow())

    def _charger_energy(self, charger_id: str) -> float | None:
        return readings.energy_kwh(self.hass, self.chargers[charger_id].entities.get("energy_total"))

    def _car_energy(self, car_id: str) -> float | None:
        return readings.energy_kwh(self.hass, self.cars[car_id].entities.get("energy_total"))

    def _update_session(self, charger_id: str, now: datetime) -> None:
        rt = self.charger_rt[charger_id]
        session = self.sessions.get(charger_id)
        if session is None:
            if self.stopping_at(charger_id):
                return  # the same charging, it has not stopped yet
            if rt.clear_until and now >= rt.clear_until:
                rt.clear_until = None
            if self._fault(charger_id, self.assigned_car(charger_id)):
                return
            if (
                rt.charging
                and rt.charging_reported
                and rt.clear_until is None
                and charger_id not in self.store.stopping
            ):
                if not self._own_start_expected(now) and self._refuse_start(charger_id, now):
                    return
                session = self._new_session(charger_id, ORIGIN_EXTERNAL, now)
                session.state = SessionState.STARTING
                session.enabled_at = now
                session.started_by = self._started_by(charger_id, now)
                if session.car_id is None:
                    self._poll_candidates(charger_id, now)
                self._identify(now)
            else:
                return
        if (fault := self._fault(charger_id, session.car_id)) and now - fault[1] >= FAULT_DELAY:
            owned = charger_id in self.store.owned
            self._end(session, fault[0], now, commanded=owned)
            if owned and charger_id not in self.store.stopping:
                # Charging must not resume without supervision once the fault is gone.
                self._stop_charger(charger_id, now)
            return
        if session.state is SessionState.PREPARING:
            return

        charger = self.chargers[charger_id]
        self._account(session, now)
        if rt.enabled and readings.charger_enabled(self.hass, charger):
            session.enabled_seen = True

        if session.state is SessionState.LIMITED:
            if (
                rt.charging
                and rt.enabled is not False
                and charger_id not in self.store.stopping
                and charger_id not in self.store.phase_change
            ):
                # Somebody enabled the charger although it was waiting.
                session.state = SessionState.CHARGING
        elif rt.charging:
            if session.charging_started is None:
                session.charging_started = now
                self.hass.bus.async_fire(EVENT_SESSION_STARTED, self.describe(session))
            session.state = SessionState.CHARGING
            session.idle_since = None
            self._forget_restart(session)
        else:
            if session.state is SessionState.CHARGING:
                session.state = SessionState.PAUSED
            session.idle_since = session.idle_since or now
            self._assist_start(session, now)
            self._help_car(session, now)
            self._retry_restart(session, now)

        self._await_data(session, now)
        if reason := self._end_reason(session, now):
            self._end(session, reason, now)
        elif reason := self._stop_reason(session, now):
            self._request_stop(session, reason, now)

    def _account(self, session: Session, now: datetime) -> None:
        """Add energy, time and state of charge to a session."""
        charger = self.chargers[session.charger_id]
        rt = self.charger_rt[session.charger_id]
        before = session.provided.kwh or 0.0
        session.provided.add_counter(self._counter_of(session, now), now)
        if session.ended is None:
            session.provided.add_power(
                readings.power_kw(self.hass, charger.entities.get("power")) if rt.charging else None, now
            )
            if rt.charging and session.accounted_at:
                seconds = (now - session.accounted_at).total_seconds()
                if 0 < seconds <= 120:
                    session.charging_seconds += seconds
            session.accounted_at = now
        if (car := self.cars.get(session.car_id or "")) is None:
            return
        session.useful.add_counter(self._car_energy(car.id), now)
        if session.ended is None:
            if rt.charging:
                rt.useful_meter.add(self._car_energy(car.id), now)
            covered = session.useful.add_power(self._charging_power(car, now) if rt.charging else None, now)
            if rt.charging and not covered:
                session.unmeasured += max(0.0, (session.provided.kwh or 0.0) - before)
        if not session.start_soc_verified and session.ended is None:
            soc = readings.number(self.hass, car.entities.get("soc"))
            updated = readings.telemetry_time(self.hass, car)
            # Accept a slightly late first reading: a few minutes change SOC by about 1 %.
            if (
                soc is not None
                and updated
                and updated >= session.created - RECENT_TELEMETRY
                and (session.start_soc is None or (session.provided.kwh or 0) < 0.5)
                and now - (session.charging_started or now) <= IDENTIFY_WINDOW
            ):
                before = session.start_soc
                if session.origin != ORIGIN_EXTERNAL or before is None or not 0 <= soc - before <= LATE_SOC:
                    session.start_soc = soc
                session.start_soc_verified = True
            elif session.start_soc is None:
                session.start_soc = session.snapshots.get(car.id, soc)

    def _counter_of(self, session: Session, now: datetime) -> float | None:
        """Return the counter of the charger to count, None while it is not known whether it can be counted.

        A charger can be unplugged, used elsewhere and returned. What it delivered meanwhile is counted only
        when it is still charging, or when the car confirms that it stayed connected.
        """
        value = self._charger_energy(session.charger_id)
        if value is None:
            if session.provided.last_value is not None:
                session.lost_at = session.lost_at or now
                session.returned_at = None
            return None
        if session.lost_at is None:
            return value
        session.returned_at = session.returned_at or now
        if session.returned_at - session.lost_at < SHORT_OUTAGE:
            counted: bool | None = True
        elif value == session.provided.last_value:
            # The first value after a return may still be old.
            counted = True if now - session.returned_at >= GROWTH_WINDOW else None
        else:
            counted = self._stayed(session, session.lost_at, session.returned_at, now)
        if counted is None:
            return None
        if not counted:
            session.provided.last_value, session.provided.last_change = value, now
            session.energy_doubtful = True
            if session.ended and session.end_reason in ("switched_off", "complete", "idle"):
                session.end_reason = "connection_lost"  # nobody saw the real end
        session.lost_at = session.returned_at = None
        return value

    def _stayed(self, session: Session, lost: datetime, returned: datetime, now: datetime) -> bool | None:
        """Return whether a charger that was not available has charged the same car, None until it is known."""
        charger, waited = self.chargers[session.charger_id], now - returned
        charging = readings.charger_charging(self.hass, charger)
        if charging is None and not charger.has("state", "power", "current"):
            charging = self.charger_rt[charger.id].charging
        if charging:
            return True
        if waited < SETTLE_SHORTEST:
            return None  # the entities do not return all at once
        if (car := self.cars.get(session.car_id or "")) is None or not car.has("plugged_in"):
            return False
        sent = readings.telemetry_time(self.hass, car)
        if sent is None or sent < returned:
            self._poll(car.id, now)
            return None if waited < SETTLE_TIMEOUT else False
        unplugged = self.car_rt[car.id].unplugged_at
        return (
            readings.car_plugged(self.hass, car) is True
            and (unplugged is None or unplugged < lost)
            and not readings.car_away(self.hass, car, charger)
        )

    def _charging_power(self, car: Car, now: datetime) -> float | None:
        """Return the power to the battery while the charger is charging, None when the car has not sent it.

        Cars often send data with a delay, so a value from before the start still says that nothing goes on.
        """
        power = readings.power_kw(self.hass, car.entities.get("battery_power"))
        if power is None or abs(power) < CHARGING_POWER_KW:
            return None
        updated = readings.power_time(self.hass, car)
        return None if updated and now - updated > TELEMETRY_STALE else power

    def _assist_start(self, session: Session, now: datetime) -> None:
        """Press the car's own start button.

        It comes first when charging was started at the car, otherwise when the charger was not enough.
        """
        car = self.cars.get(session.car_id or "")
        if (
            car
            and car.has("start_button")
            and not session.car_start_sent
            and session.origin != ORIGIN_EXTERNAL
            and session.charging_started is None
            and session.restart_since is None
            and session.enabled_at
            # A charger that cannot be controlled is started only by the car.
            and (
                not self.chargers[session.charger_id].can_start
                or now - session.enabled_at >= CAR_START_DELAY
                or (session.started_by == "car" and self._offers_power(session.charger_id))
            )
        ):
            session.car_start_sent = True
            session.started_by = "car"
            self._run(self._press(car.entities["start_button"]), f"start charging of {car.name}")

    def _offers_power(self, charger_id: str) -> bool:
        """Return whether the car can start charging, as far as it is known."""
        return readings.charger_enabled(self.hass, self.chargers[charger_id]) is not False

    def _help_car(self, session: Session, now: datetime) -> None:
        """Start the charger too, when the car alone was not enough."""
        if (
            session.started_by == "car"
            and session.origin != ORIGIN_EXTERNAL
            and session.car_start_sent
            and not session.charger_start_sent
            and session.charging_started is None
            and session.enabled_at
            and now - session.enabled_at >= CAR_START_DELAY
            and self.chargers[session.charger_id].can_start
            and session.charger_id not in self.store.stopping
        ):
            session.charger_start_sent = True
            self.store.owned.add(session.charger_id)
            self._run(self._set_enabled(session.charger_id, True), "enable charger")

    def _end_reason(self, session: Session, now: datetime) -> str | None:
        """Return a reason when charging already ended by itself."""
        charger = self.chargers[session.charger_id]
        rt = self.charger_rt[session.charger_id]
        if session.energy_doubtful:
            return "connection_lost"
        if session.state is SessionState.LIMITED:
            return None
        if readings.charger_enabled(self.hass, charger) is False and not rt.charging:
            if session.enabled_seen:
                return "switched_off"
            if (
                session.enabled_at
                and session.restart_since is None
                and now - session.enabled_at >= SWITCH_CONFIRM
            ):
                return "start_failed"
        if rt.charging or session.restart_since is not None:
            # After an interruption the charger may report the end until charging continues.
            return None
        if (
            not charger.can_start
            and session.car_start_sent
            and session.charging_started is None
            and session.enabled_at
            and now - session.enabled_at >= self._identify_window(charger.id)
        ):
            return "start_failed"
        if (
            session.charging_started
            and readings.charger_complete(self.hass, charger)
            and self._charged_since_enabled(session, now)
        ):
            return "complete"
        idle = float(charger.settings.get("idle_minutes", DEFAULT_IDLE_MINUTES))
        if idle > 0 and session.idle_since and now - session.idle_since >= timedelta(minutes=idle):
            return "idle"
        return None

    def _charged_since_enabled(self, session: Session, now: datetime) -> bool:
        """Return whether the end belongs to this charging, not to a break made by the integration.

        A charger may report the end during the break and for a while after it is turned on again.
        """
        if session.enabled_at is None:
            return True
        charger, since = self.chargers[session.charger_id], self.charger_rt[session.charger_id].charging_since
        return (since is not None and since >= session.enabled_at) or (
            now - session.enabled_at >= max(SWITCH_CONFIRM, charger.response)
        )

    def session_target(self, session: Session) -> float | None:
        """Return the target state of charge, None when not limited by the integration."""
        target = session.target_soc
        if target is None and session.car_id:
            target = self.store.targets.get(session.car_id)
        return target

    def _verified_soc(self, car_id: str) -> float | None:
        """Return the state of charge of a car when it can be trusted, None otherwise.

        Old data may come from before a drive. Data sent since the car was connected are good at any age,
        a parked car often sends nothing.
        """
        car = self.cars[car_id]
        soc = readings.number(self.hass, car.entities.get("soc"))
        updated = readings.telemetry_time(self.hass, car)
        if soc is None or updated is None:
            return None
        if dt_util.utcnow() - updated < TELEMETRY_STALE:
            return soc
        rt = self.charger_rt.get(self.car_charger(car_id) or "")
        return soc if rt and rt.connected and rt.connected_at and updated >= rt.connected_at else None

    def target_met(self, car_id: str | None, target_soc: float | None = None) -> tuple[float, float] | None:
        """Return the state of charge and the target when there is nothing to charge.

        None also when the state of charge cannot be verified. Without another target, the one of the car applies.
        """
        if car_id is None or (soc := self._verified_soc(car_id)) is None:
            return None
        target = target_soc or self.store.targets.get(car_id) or 100
        return (soc, target) if soc >= target else None

    def _check_target(self, car_id: str, target_soc: float | None = None) -> None:
        if met := self.target_met(car_id, target_soc):
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="target_met",
                translation_placeholders={
                    "car": self.cars[car_id].name,
                    "soc": f"{met[0]:g}",
                    "target": f"{met[1]:g}",
                },
            )

    def _stop_reason(self, session: Session, now: datetime) -> str | None:
        """Return a reason why charging has to be stopped."""
        charger = self.chargers[session.charger_id]
        provided = session.provided.kwh
        if session.target_energy and provided is not None and provided >= session.target_energy:
            return "target_energy"
        limit = float(charger.settings.get("max_minutes") or 0)
        if limit and session.charging_seconds >= limit * 60:
            return "time_limit"
        if (
            self.recognizing(session)
            and session.charging_started
            and now - session.charging_started >= self._identify_window(charger.id)
        ):
            return "unidentified"
        target = self.session_target(session)
        car = self.cars.get(session.car_id or "")
        if car is None or target is None or target >= 100:
            return None
        soc = readings.number(self.hass, car.entities.get("soc"))
        updated = readings.telemetry_time(self.hass, car)
        if soc is not None and updated and updated >= session.created and now - updated < TELEMETRY_STALE:
            return "target_reached" if soc >= target else None
        # The car went silent: estimate from delivered energy instead of charging forever.
        capacity = self.capacity(car)
        if session.start_soc is not None and capacity > 0 and provided is not None and provided >= 0.5:
            estimate = session.start_soc + provided * ASSUMED_EFFICIENCY / capacity * 100
            if estimate >= target:
                return "target_estimated"
        return None

    def _request_stop(self, session: Session, reason: str, now: datetime) -> bool:
        """Stop charging and end the session. Return False if nothing can be controlled."""
        charger = self.chargers[session.charger_id]
        car = self.cars.get(session.car_id or "")
        if charger.can_stop:
            # An entity may change at once, before this method ends the session.
            session.end_reason = reason
            self._stop_charger(charger.id, now)
        elif car and car.has("stop_button"):
            self._run(self._press(car.entities["stop_button"]), f"stop charging of {car.name}")
        else:
            if reason == "unidentified":
                session.guest_refused = True
                self._report(charger.id, "guest_not_stopped")
            if not session.stop_announced:
                session.stop_announced = True
                self.hass.bus.async_fire(EVENT_STOP_REQUIRED, self.describe(session) | {"reason": reason})
            return False
        self._end(session, reason, now, commanded=True)
        return True

    def _end(self, session: Session, reason: str, now: datetime, commanded: bool = False) -> None:
        """End a session. After a command to stop, charging goes on until somebody confirms the end."""
        charger_id = session.charger_id
        if self.sessions.get(charger_id) is not session:
            return  # the command that stops the charger already ended it
        self._account(session, now)
        self.sessions.pop(charger_id)
        self._forget_restart(session)
        rt = self.charger_rt[charger_id]
        paused = session.state is SessionState.PAUSED
        session.stopping_at = now
        session.end_reason = session.end_reason or reason
        if commanded and rt.charging:
            session.state = SessionState.STOPPING
            rt.clear_until = None
        else:
            self._charging_ended(session, now, session.idle_since if paused else None)
        # First of all, because commands below may be confirmed at once.
        self.store.settling.append(session)
        rt.blocked_since = rt.allowed_since = None
        self._forget_refusal(charger_id)
        # Only the cable tells whether another car has come.
        if (
            session.end_reason == "unidentified"
            and rt.connected
            and self.chargers[charger_id].has("connection")
        ):
            self.store.refused[charger_id] = now.isoformat()
        if reason == "start_failed":
            # Never leave a charger enabled that would later charge without supervision.
            self._stop_charger(charger_id, now)
        if session.original_limit is not None:
            self._restore_current(session, now)
        if session.original_phases and self.phases(charger_id) == session.fitted_phases:
            self._request_phases(charger_id, session.original_phases, restore=True)
        if session.car_id:
            self._poll(session.car_id, now, force=True)
        if self.assign_mode(charger_id) in (AssignMode.AUTO, AssignMode.GUEST) and not self.chargers[
            charger_id
        ].has("connection"):
            self.store.assignments.pop(charger_id, None)
        self.store.save()

    @property
    def finishing(self) -> list[Session]:
        """Return sessions that have ended and are not in the history yet."""
        return [
            session
            for session in self.store.settling
            if session.charging_started or session.state is SessionState.STOPPING
        ]

    def _finishing_at(self, charger_id: str) -> list[Session]:
        return [session for session in self.finishing if session.charger_id == charger_id]

    def stopping_at(self, charger_id: str) -> list[Session]:
        """Return sessions that were asked to stop and nobody has confirmed it."""
        return [old for old in self._finishing_at(charger_id) if old.state is SessionState.STOPPING]

    def active(self, charger_id: str) -> bool:
        """Return whether a session is running at a charger or its charging has not stopped yet."""
        return charger_id in self.sessions or bool(self.stopping_at(charger_id))

    def open_energy(self, device_id: str) -> float:
        """Return energy from the charger in sessions that are not in the totals yet.

        A guest gets it at once only when chosen; a car that is not recognized may still be a known one.
        """
        return sum(
            round(session.provided.kwh or 0, 3)
            for session in (*self.sessions.values(), *self.store.settling)
            if session.charging_started
            and (
                device_id in (session.charger_id, session.car_id)
                or (device_id == GUEST_ID and session.guest and session.car_id is None)
            )
        )

    def _charging_ended(self, session: Session, now: datetime, idle_since: datetime | None = None) -> None:
        """Note the end of charging; the last data are still on the way."""
        rt = self.charger_rt[session.charger_id]
        session.state = SessionState.SETTLING
        session.ended = now
        session.quiet_since = idle_since or now
        # The charger may report charging for a while; do not take it for another start.
        rt.clear_until = now + CLEAR_TIMEOUT if rt.charging else None

    def _stop_confirmed(self, session: Session, now: datetime) -> bool:
        """Return whether the charger or the car says that charging has stopped."""
        rt, asked = self.charger_rt[session.charger_id], session.stopping_at or now
        if not rt.charging or self._disconnected(session.charger_id, now):
            return True
        if rt.enabled_at and rt.enabled_at > asked:
            return True  # turned off and on again
        if rt.enabled is False and now - asked >= CLEAR_TIMEOUT:
            return True  # an entity that did not notice it
        if (car := self.cars.get(session.car_id or "")) is None or not car.has("charging"):
            return False
        car_rt, sent = self.car_rt[car.id], readings.telemetry_time(self.hass, car)
        # A slow car may not have noticed yet that charging started.
        return car_rt.charging is False and bool(
            (car_rt.charging_since and car_rt.charging_since > asked) or (sent and sent > asked)
        )

    def _repeat_car_stop(self, session: Session, now: datetime) -> None:
        """Ask the car again when only the car can stop charging, and tell the user."""
        car, last = self.cars.get(session.car_id or ""), session.stop_repeated or session.stopping_at or now
        if (
            car is None
            or not car.has("stop_button")
            or self.chargers[session.charger_id].can_stop
            or now - last < CLEAR_TIMEOUT
        ):
            return
        session.stop_repeated = now
        self._run(self._press(car.entities["stop_button"]), f"stop charging of {car.name}")
        if not session.stop_announced:
            session.stop_announced = True
            self.hass.bus.async_fire(
                EVENT_STOP_REQUIRED, self.describe(session) | {"reason": session.end_reason}
            )

    def _settle(self, now: datetime) -> None:
        """Wait for the end of charging and for final readings before a session goes to the history."""
        for session in list(self.store.settling):
            if session.charger_id not in self.chargers:
                self._finish(session, now)
                continue
            self._account(session, now)
            if session.state is SessionState.STOPPING:
                if not self._stop_confirmed(session, now):
                    self._repeat_car_stop(session, now)
                    continue
                restarted = (
                    at := self.charger_rt[session.charger_id].enabled_at
                ) and at > session.stopping_at
                self._charging_ended(session, now)
                if restarted:
                    self.charger_rt[session.charger_id].clear_until = None
                if session.car_id:
                    self._poll(session.car_id, now, force=True)
                self.store.save()
            if session.charging_started is None or self._data_complete(session, now):
                self._finish(session, now)
            elif session.car_id:
                self._poll(session.car_id, now)

    def _data_complete(self, session: Session, now: datetime) -> bool:
        """Return whether both the car and the charger sent data after the end, or it took too long."""
        ended = session.ended or now
        since = session.quiet_since or ended
        if now - ended < SETTLE_SHORTEST:
            return False
        if session.lost_at and session.returned_at:
            return False  # decided soon
        if now - since >= SETTLE_TIMEOUT:
            return True
        car, provided = self.cars.get(session.car_id or ""), session.provided
        if car and car.has("soc") and not ((at := readings.telemetry_time(self.hass, car)) and at > since):
            return False
        if not self.chargers[session.charger_id].has("energy_total"):
            return True
        # A repeated value may be only another entity of the device, so a change is needed.
        return bool(
            provided.last_change
            and provided.last_change > since
            and now - provided.last_change >= COUNTER_SETTLED
        )

    def _energy_verified(self, session: Session) -> bool:
        """Return whether the charger reported its counter after the end."""
        if session.energy_doubtful or session.lost_at:
            return False
        charger = self.chargers.get(session.charger_id)
        if charger is None or not charger.has("energy_total"):
            return charger is not None
        state = readings.state_of(self.hass, charger.entities["energy_total"])
        return bool(state and session.quiet_since and state.last_reported > session.quiet_since)

    def _finish_previous(self, charger_id: str, now: datetime) -> None:
        """Close ended sessions of a charger because it charges again."""
        for old in list(self.store.settling):
            if old.charger_id == charger_id:
                self._account(old, now)
                self._finish(old, now)

    def _finish(self, session: Session, now: datetime) -> None:
        self.store.settling.remove(session)
        session.ended = session.ended or now
        session.quiet_since = session.quiet_since or session.ended
        if car := self.cars.get(session.car_id or ""):
            session.end_soc = readings.number(self.hass, car.entities.get("soc"))
            updated = readings.telemetry_time(self.hass, car)
            session.end_soc_verified = bool(updated and updated > session.quiet_since)
        if session.charging_started is None:
            self.store.save()
            return
        record = self.describe(session)
        self.store.add_history(record)
        self.hass.bus.async_fire(EVENT_SESSION_FINISHED, record)
        self.notifier.finished(record)

    def _stop_charger(self, charger_id: str, now: datetime) -> None:
        """Turn the charger off and keep trying until it is confirmed."""
        rt = self.charger_rt[charger_id]
        if not self.chargers[charger_id].can_stop:
            return
        self.store.stopping.add(charger_id)
        rt.failed_stops = 0
        rt.command_at = now
        self.store.save()
        self._run(self._set_enabled(charger_id, False), "stop charger")

    def _confirm_stop(self, charger_id: str, now: datetime) -> None:
        if charger_id not in self.store.stopping:
            return
        charger, rt = self.chargers[charger_id], self.charger_rt[charger_id]
        enabled = readings.charger_enabled(self.hass, charger)
        issue_id = f"stop_failed_{charger_id}"
        if enabled is False or (not charger.has("switch") and rt.charging is not True):
            self.store.stopping.discard(charger_id)
            self.store.owned.discard(charger_id)
            self.store.save()
            ir.async_delete_issue(self.hass, DOMAIN, issue_id)
            return
        if rt.command_at is None or now - rt.command_at >= COMMAND_RETRY:
            rt.command_at = now
            rt.failed_stops += 1
            self._run(self._set_enabled(charger_id, False), "stop charger")
            if rt.failed_stops == 3:
                _LOGGER.error("Charger %s does not confirm that it is off", charger.name)
                self._report(charger_id, "stop_failed")

    # ---------------------------------------------------------- user commands

    async def async_start_charging(
        self,
        charger_id: str,
        car_id: str | None = None,
        target_soc: float | None = None,
        target_energy: float | None = None,
        guest: bool = False,
        by_car: bool = False,
    ) -> None:
        """Start charging on user's request, by the controls of the charger or of the car."""
        charger = self.chargers[charger_id]
        now = dt_util.utcnow()
        active = self.sessions.get(charger_id)
        if guest and active and active.car_id is None:
            # Already charging without a car: only confirm that it is a guest.
            self.async_assign(charger_id, AssignMode.GUEST)
            active.target_energy = target_energy or active.target_energy
            self.store.save()
            return
        if active:
            raise self._error("session_active", charger)
        starting = car_id or (None if guest else self.assigned_car(charger_id))
        if not charger.can_start and not (starting and self.cars[starting].has("start_button")):
            raise self._error("cannot_start", charger)
        self._check_fault(charger_id, starting)
        if readings.charger_connected(self.hass, charger) is False:
            raise self._error("not_connected", charger)
        if starting:
            # A requested amount of energy applies also above the target of the car.
            self._check_target(starting, target_soc or (100 if target_energy else None))
        if car_id:
            self._free_car(charger_id, car_id)
            self._assign(charger_id, car_id, AssignMode.MANUAL)
        elif guest:
            self._check_guest(charger)
            self._assign(charger_id, None, AssignMode.GUEST)

        self._forget_refusal(charger_id)
        # A pending stop is replaced by the new request.
        self.store.stopping.discard(charger_id)
        session = self._new_session(charger_id, ORIGIN_MANUAL, now)
        session.target_soc = target_soc
        session.target_energy = target_energy
        if by_car and session.car_id and self.cars[session.car_id].has("start_button"):
            session.started_by = "car"
        async_dispatcher_send(self.hass, SIGNAL_UPDATE)
        if session.car_id:
            await self._wait_for_telemetry(session)
        else:
            self._poll_candidates(charger_id, now)

        # Stop, unplugging or a reload may have come while waiting.
        if self._stopped or self.sessions.get(charger_id) is not session:
            return
        if session.car_id:
            if session.target_energy and session.target_soc is None and self.target_met(session.car_id):
                session.target_soc = 100
            try:
                self._check_target(session.car_id, session.target_soc)
            except ServiceValidationError:
                # Only the data that came after the request have shown it.
                self.async_stop_charging(charger_id, "target_reached")
                raise
        now = dt_util.utcnow()
        # The limiter releases the charger, now or once there is enough power.
        session.state = SessionState.LIMITED
        self.charger_rt[charger_id].allowed_since = None
        self._evaluate(now)
        self.store.save()

    def _possible_chargers(self, car_id: str) -> list[str]:
        """Return free chargers where a car that is not matched can be."""
        car = self.cars[car_id]
        free = [key for key in self.chargers if key not in self.store.assignments]
        if len(self.chargers) == 1:
            return free
        free = [
            key
            for key in free
            if key not in self.sessions
            and (self.chargers[key].can_start or car.has("start_button"))
            and readings.charger_connected(self.hass, self.chargers[key]) is not False
            and not readings.car_away(self.hass, car, self.chargers[key])
        ]
        if len(free) > 1 and self.car_rt[car_id].plugged is not False:
            # A reported cable is more than a charger that cannot tell.
            connected = [key for key in free if readings.charger_connected(self.hass, self.chargers[key])]
            if len(connected) == 1:
                return connected
        return free

    async def async_start_at_charger_of(
        self, car_id: str, target_soc: float | None = None, target_energy: float | None = None
    ) -> None:
        """Start charging of a car by its charger, wherever it is connected. Nothing starts when it is not clear."""
        if charger_id := self.car_charger(car_id):
            await self.async_start_charging(charger_id, None, target_soc, target_energy)
            return
        await self.async_start_charging(self._only_charger(car_id), car_id, target_soc, target_energy)

    def _only_charger(self, car_id: str) -> str:
        """Return the only charger where a car can be."""
        free = self._possible_chargers(car_id)
        if len(free) == 1:
            return free[0]
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="more_chargers" if free else "no_charger",
            translation_placeholders={
                "car": self.cars[car_id].name,
                "chargers": ", ".join(self.chargers[key].name for key in free),
            },
        )

    async def async_start_car(self, car_id: str) -> None:
        """Start charging of a car on its charger, or on the only one it can be at."""
        if charger_id := self.car_charger(car_id):
            await self.async_start_charging(charger_id, by_car=True)
            return
        car = self.cars[car_id]
        self._check_target(car_id)
        free = self._possible_chargers(car_id)
        if len(free) > 1 and car.has("start_button"):
            if self.car_rt[car_id].fault_since:
                self._check_fault(free[0], car_id)
            if any(
                not self.chargers[key].can_start
                or readings.charger_enabled(self.hass, self.chargers[key]) is True
                for key in free
            ):
                # One of them may already offer power: the car starts and its charger is found by that.
                self.car_rt[car_id].start_sent = self.car_rt[car_id].start_requested = dt_util.utcnow()
                self._run(self._press(car.entities["start_button"]), f"start charging of {car.name}")
                async_dispatcher_send(self.hass, SIGNAL_UPDATE)
                return
        await self.async_start_charging(self._only_charger(car_id), car_id, by_car=True)

    @callback
    def async_stop_car(self, car_id: str) -> None:
        """Stop charging of a car."""
        if (charger_id := self.car_charger(car_id)) is None:
            raise self._car_not_assigned(car_id)
        session, car, now = self.sessions.get(charger_id), self.cars[car_id], dt_util.utcnow()
        if session is None or session.state is SessionState.PREPARING or not car.has("stop_button"):
            self.async_stop_charging(charger_id)
            return
        if self.charger_rt[charger_id].charging:
            self._run(self._press(car.entities["stop_button"]), f"stop charging of {car.name}")
            self.store.car_stop[charger_id] = now.isoformat()
        elif self.chargers[charger_id].can_stop:
            self._stop_charger(charger_id, now)  # nothing to stop in the car, only to prevent a start
        self._end(session, "stopped", now, commanded=True)
        self._evaluate(now)

    def _follow_car_stop(self, charger_id: str, now: datetime) -> None:
        """Turn the charger off when the car does not stop, or when it was turned on from here."""
        since = dt_util.parse_datetime(self.store.car_stop.get(charger_id, ""))
        if since is None:
            return
        rt = self.charger_rt[charger_id]
        if charger_id in self.sessions or charger_id in self.store.stopping:
            del self.store.car_stop[charger_id]
        elif rt.charging is not True:
            del self.store.car_stop[charger_id]
            if charger_id in self.store.owned:
                self._stop_charger(charger_id, now)
        elif now - since >= CAR_START_DELAY:
            del self.store.car_stop[charger_id]
            self._stop_charger(charger_id, now)
        else:
            return
        self.store.save()

    def _car_not_assigned(self, car_id: str) -> ServiceValidationError:
        return ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="car_not_assigned",
            translation_placeholders={"car": self.cars[car_id].name},
        )

    async def _wait_for_telemetry(self, session: Session) -> None:
        car = self.cars[session.car_id or ""]
        if not car.has("force_poll", "soc"):
            return
        self._poll(car.id, dt_util.utcnow(), force=True)
        if not car.has("force_poll"):
            return

        def ready() -> bool:
            updated = readings.telemetry_time(self.hass, car)
            return (
                self._stopped
                or self.sessions.get(session.charger_id) is not session
                or (updated is not None and updated >= session.created - RECENT_TELEMETRY)
            )

        try:
            async with asyncio.timeout(TELEMETRY_START_WAIT):
                while not ready():
                    self._changed.clear()
                    await self._changed.wait()
        except TimeoutError:
            _LOGGER.debug("%s did not deliver fresh data before the start", car.name)

    @callback
    def async_stop_charging(self, charger_id: str, reason: str = "stopped") -> None:
        """Stop charging on user's request."""
        charger = self.chargers[charger_id]
        now = dt_util.utcnow()
        if session := self.sessions.get(charger_id):
            if session.state is SessionState.PREPARING:
                session.end_reason = reason
                self._stop_charger(charger_id, now)
                self._end(session, reason, now, commanded=charger.can_stop)
            elif not self._request_stop(session, reason, now):
                raise self._error("cannot_stop", charger)
        elif charger.can_stop:
            self._stop_charger(charger_id, now)
        self._evaluate(now)

    @callback
    def async_set_target(
        self, charger_id: str, target_soc: float | None, target_energy: float | None
    ) -> None:
        """Change target of the running session."""
        if (session := self.sessions.get(charger_id)) is None:
            raise self._error("no_session", self.chargers[charger_id])
        if target_soc is not None:
            session.target_soc = target_soc
        if target_energy is not None:
            session.target_energy = target_energy or None
        self.store.save()
        self._evaluate(dt_util.utcnow())

    @callback
    def async_set_session_target(self, charger_id: str, target_soc: float) -> None:
        """Change target of the running session by a slider, where a slip must not end charging."""
        session = self.sessions.get(charger_id)
        soc = self.soc(session) if session else None
        if soc is not None and target_soc <= soc:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="target_too_low",
                translation_placeholders={"soc": f"{soc:g}"},
            )
        self.async_set_target(charger_id, target_soc, None)

    @callback
    def async_set_car_target(self, car_id: str, target_soc: float) -> None:
        """Change the default target of a car, including its running session."""
        self.store.targets[car_id] = target_soc
        for session in self.sessions.values():
            if session.car_id == car_id:
                session.target_soc = None
        self.store.save()
        self._evaluate(dt_util.utcnow())

    @callback
    def async_set_allowed(self, charger_id: str, allowed: bool) -> None:
        """Pause or release charging from outside, e.g. by surplus power control."""
        if allowed:
            self.store.paused.discard(charger_id)
        else:
            self.store.paused.add(charger_id)
        self.store.save()
        self._evaluate(dt_util.utcnow())

    @callback
    def async_set_requested_current(self, charger_id: str, current: float) -> None:
        """Set the current of the charger; during charging the limiter may lower it."""
        if not self.chargers[charger_id].controls_current:
            return
        now = dt_util.utcnow()
        self.store.requested[charger_id] = current
        self.store.save()
        self.charger_rt[charger_id].restoring = None
        if not self._limiter_controls(charger_id):
            self._send_limit(charger_id, current, now)
        self._evaluate(now)

    @callback
    def async_set_phases(self, charger_id: str, count: int) -> None:
        """Change the number of phases; charging is suspended meanwhile when any side needs it."""
        if not self.chargers[charger_id].controls_phases:
            return
        if session := self.sessions.get(charger_id):
            session.original_phases = None  # a choice of the user stays after the session
        self._request_phases(charger_id, count)
        self._evaluate(dt_util.utcnow())

    def _request_phases(self, charger_id: str, count: int, restore: bool = False) -> None:
        self.store.phase_change[charger_id] = count
        if restore:
            self.store.phase_restore.add(charger_id)
        else:
            self.store.phase_restore.discard(charger_id)
        self._forget_phase_change(charger_id)
        self.store.save()

    @staticmethod
    def _error(key: str, charger: Charger) -> ServiceValidationError:
        return ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key=key,
            translation_placeholders={"charger": charger.name},
        )

    # ---------------------------------------------------------------- limiter

    def _known(self, device_id: str, key: str, value: float | None) -> float | None:
        """Return a value of an entity, or the last one while it is not available."""
        last = self.store.known.get(device_id, {}).get(key)
        if value is None or value == last:
            return last
        self.store.known.setdefault(device_id, {})[key] = value
        self.store.save()
        return value

    def phases(self, charger_id: str) -> int | None:
        """Return the number of phases of a charger, None until its entity tells it for the first time."""
        charger = self.chargers[charger_id]
        if charger.fixed_phases is not None:
            return charger.fixed_phases
        known = self._known(charger_id, "phases", readings.phases(self.hass, charger))
        return None if known is None else int(known)

    def _kw_per_amp(self, charger_id: str, unknown: int = 3) -> float:
        """Return power of one ampere. Unknown phases are counted so that the limit is not exceeded."""
        car = self.cars.get(self.assigned_car(charger_id) or "")
        phases = min(self.phases(charger_id) or unknown, car.phases if car else 3)
        return VOLTAGE * phases / 1000

    def phase_choices(self, charger_id: str) -> list[int]:
        """Return numbers of phases that can be set."""
        charger = self.chargers[charger_id]
        if not charger.controls_phases:
            return []
        if charger.entities["phases"].split(".", 1)[0] not in ("number", "input_number"):
            return [count for count in (1, 2, 3) if charger.states.get(f"phases_{count}")]
        state = readings.state_of(self.hass, charger.entities["phases"])
        if state is None:
            return [1, 2, 3]
        low, high = float(state.attributes.get("min", 1)), float(state.attributes.get("max", 3))
        step = float(state.attributes.get("step") or 1)
        return [n for n in (1, 2, 3) if low <= n <= high and abs((n - low) / step % 1) < 1e-6]

    def _car_amps(self, charger_id: str, phases: int | None = None) -> float | None:
        """Return the highest current for the car in the session, None when it is not limited."""
        session = self.sessions.get(charger_id)
        if (car := self.cars.get(session.car_id or "") if session else None) is None:
            return None
        if phases is None:
            return car.max_amps(self._kw_per_amp(charger_id))
        return car.max_amps(VOLTAGE * min(phases, car.phases) / 1000)

    def allowed_phases(self, charger_id: str) -> list[int]:
        """Return numbers of phases that can be set and suit the car in the session."""
        choices = self.phase_choices(charger_id)
        session = self.sessions.get(charger_id)
        if not choices or (car := self.cars.get(session.car_id or "") if session else None) is None:
            return choices
        suitable = [count for count in choices if count <= car.phases] or choices[:1]
        if not car.settings.get("max_power_kw"):
            return suitable
        # Fewer phases are needed when even the lowest current is too much.
        lowest = (
            self._entity_range(charger_id)[0]
            if self.chargers[charger_id].controls_current
            else self._present_current(charger_id)
        )
        power = float(car.settings["max_power_kw"]) * POWER_TOLERANCE
        return [n for n in suitable if lowest * VOLTAGE * n / 1000 <= power] or suitable[:1]

    def _fit_phases(self, charger_id: str, now: datetime) -> None:
        """Lower the phases of the charger to what the car in the session can take."""
        session = self.sessions.get(charger_id)
        if (
            session is None
            or session.state is SessionState.PREPARING
            or charger_id in self.store.phase_change
            or (present := self.phases(charger_id)) is None
            or not (allowed := self.allowed_phases(charger_id))
            or present <= max(allowed)
        ):
            return
        target = max(allowed)
        car = self.cars[session.car_id or ""]
        # A car with fewer phases takes no more anyway, so running charging is not interrupted for it.
        if session.fitted_phases == target or (
            present > car.phases and target == car.phases and session.state is not SessionState.LIMITED
        ):
            return
        session.fitted_phases = target
        session.original_phases = session.original_phases or present
        self._request_phases(charger_id, target)

    def chosen_phases(self, charger_id: str) -> int | None:
        """Return phases that are being set, otherwise the present ones."""
        return self.store.phase_change.get(charger_id) or self.phases(charger_id)

    def _forget_phase_change(self, charger_id: str) -> None:
        rt = self.charger_rt[charger_id]
        rt.phase_idle = rt.phase_first_sent = rt.phase_sent = None
        rt.phase_stop_first = rt.phase_stop = None

    def _pause_for_phases(self, charger_id: str) -> bool:
        """Return whether the charger, or the car or guest on it, needs charging to be suspended."""
        if self.chargers[charger_id].pause_for_phases:
            return True
        if car := self.cars.get(self.assigned_car(charger_id) or ""):
            return car.pause_for_phases
        if self.chargers[charger_id].guest_allowed:
            return bool(self.options.get(CONF_GUEST_PAUSE_FOR_PHASES, True))
        return True  # the car is still being recognized

    def _started_by(self, charger_id: str, now: datetime) -> str | None:
        """Guess which side started charging that was noticed from outside."""
        switch = readings.state_of(self.hass, self.chargers[charger_id].entities.get("switch"))
        if switch is None or switch.state != "on":
            return None
        if now - switch.last_changed <= SWITCH_CONFIRM:
            return "charger"
        connected = self.charger_rt[charger_id].connected_at
        # Power was offered to a connected car for some time, so the car has started by itself.
        return "car" if connected and now - connected > SWITCH_CONFIRM else None

    def _start_sides(self, session: Session) -> list[str]:
        """Return sides that can start charging, the one to begin with first."""
        charger, car = self.chargers[session.charger_id], self.cars.get(session.car_id or "")
        sides = []
        if charger.can_start:
            sides.append("charger")
        if car and car.has("start_button"):
            sides.append("car")
        # The car gets no power until a charger that was turned off is on again. A charger that stayed
        # on has nothing to start.
        if session.interrupted_by == "car" and readings.charger_enabled(self.hass, charger):
            first = "car"
        else:
            first = "charger" if session.interrupted_by == "charger" else session.started_by or "car"
        return sorted(sides, key=lambda side: side != first)

    def _stop_side(self, session: Session) -> str | None:
        """Return the side to interrupt charging: the one that asks for a pause, if it can also start again."""
        charger, car = self.chargers[session.charger_id], self.cars.get(session.car_id or "")
        if (
            car
            and car.pause_for_phases
            and not charger.pause_for_phases
            and car.has("stop_button")
            and car.has("start_button")
        ):
            return "car"
        if charger.can_stop and charger.can_start:
            return "charger"
        if car and car.has("stop_button"):
            return "car"
        return "charger" if charger.can_stop else None

    def _can_interrupt(self, session: Session) -> bool:
        return self._stop_side(session) is not None and bool(self._start_sides(session))

    def _interrupt(self, session: Session, now: datetime) -> None:
        """Stop charging for a change of phases; the session goes on."""
        rt = self.charger_rt[session.charger_id]
        session.state = SessionState.LIMITED
        session.waiting_for = "phases"
        self._forget_restart(session)
        session.interrupted_by = self._stop_side(session)
        rt.blocked_since = rt.allowed_since = None
        rt.phase_stop_first = rt.phase_stop = now
        self.store.save()
        if session.interrupted_by == "charger":
            self._stop_charger(session.charger_id, now)
        else:
            self._press_car(session, "stop_button")

    def _press_car(self, session: Session, key: str) -> None:
        if (car := self.cars.get(session.car_id or "")) and car.has(key):
            what = "start" if key == "start_button" else "stop"
            self._run(self._press(car.entities[key]), f"{what} charging of {car.name}")

    def _keep_stopping(self, session: Session, now: datetime) -> bool:
        """Repeat the stop of a car; return False when charging did not stop in time."""
        rt = self.charger_rt[session.charger_id]
        rt.phase_stop_first = rt.phase_stop_first or now
        car = self.cars.get(session.car_id or "")
        if now - rt.phase_stop_first >= max(PHASE_STOP_TIMEOUT, car.response if car else PHASE_STOP_TIMEOUT):
            return False
        if rt.phase_stop is None or now - rt.phase_stop >= RESTART_RETRY:
            rt.phase_stop = now
            self._press_car(session, "stop_button")
        return True

    def _restart(self, session: Session, now: datetime, current: float | None = None) -> None:
        """Start interrupted charging; every other attempt goes to the other side when there is one."""
        if not (sides := self._start_sides(session)):
            return
        side = sides[session.restarts % len(sides)]
        session.restarts += 1
        self.store.save()

        async def start() -> None:
            if current is not None:
                await self._set_current(session.charger_id, current)
            if self.sessions.get(session.charger_id) is not session or session.state not in RUNNING:
                return
            if side == "charger":
                await self._set_enabled(session.charger_id, True)
            else:
                await self._press(self.cars[session.car_id or ""].entities["start_button"])

        if side == "charger":
            self.store.owned.add(session.charger_id)
        self._run(start(), f"continue charging from the {side}")

    def _retry_restart(self, session: Session, now: datetime) -> None:
        """Try again when charging does not continue after a change of phases, and report it."""
        if session.restart_since is None:
            return
        charger = self.chargers[session.charger_id]
        elapsed = now - session.restart_since
        if not session.restart_failed and elapsed >= max(RESTART_REPORT_AFTER, charger.response):
            session.restart_failed = True
            _LOGGER.error("Charging at %s did not continue after the change of phases", charger.name)
            self._report(charger.id, "restart_failed")
        if elapsed >= max(RESTART_TIMEOUT, charger.response):
            # From now on it is an ordinary break.
            session.interrupted_by = session.restart_since = None
            session.idle_since = now
            return
        if session.restarts >= RESTART_ATTEMPTS or elapsed < session.restarts * RESTART_RETRY:
            return
        # The charger was turned off by somebody meanwhile.
        if session.enabled_seen and not readings.charger_enabled(self.hass, charger):
            return
        self._restart(session, now)

    def _forget_restart(self, session: Session) -> None:
        if session.restart_failed:
            ir.async_delete_issue(self.hass, DOMAIN, f"restart_failed_{session.charger_id}")
        session.interrupted_by = session.restart_since = None
        session.restarts = 0
        session.restart_failed = False

    def _phases_changing(self, charger_id: str, now: datetime) -> bool:
        """Return whether charging has to wait for a change of phases."""
        if not self._pause_for_phases(charger_id):
            return False
        session = self.sessions.get(charger_id)
        if session and session.state in RUNNING and not self._can_interrupt(session):
            return False
        done = self.charger_rt[charger_id].phase_done
        return charger_id in self.store.phase_change or (done is not None and now - done < PHASE_PAUSE)

    def _change_phases(self, charger_id: str, now: datetime) -> None:
        """Send a requested number of phases, once nothing is charging if required, and wait for it."""
        if (count := self.store.phase_change.get(charger_id)) is None:
            return
        charger, rt = self.chargers[charger_id], self.charger_rt[charger_id]
        session = self.sessions.get(charger_id)
        confirmed = readings.phases(self.hass, charger) == count
        refused = rt.phase_first_sent is not None and now - rt.phase_first_sent >= PHASE_CONFIRM
        running = session is not None and session.state in RUNNING
        pause = self._pause_for_phases(charger_id)
        waits = charger_id in self.store.stopping or (
            session is None and charger_id in self.store.phase_restore
        )
        if pause and not waits and (session is None or (running and not self._can_interrupt(session))):
            pause = False  # nothing can suspend it, so the phases change at once
        if pause and session and session.interrupted_by == "car" and rt.charging and not running:
            pause = self._keep_stopping(session, now)
            if not pause and charger.can_stop and charger.can_start:
                # The car did not obey, so the charger interrupts it.
                session.interrupted_by = "charger"
                self._stop_charger(charger_id, now)
                return
            if not pause:
                _LOGGER.warning("Charging at %s did not stop before the change of phases", charger.name)
        if confirmed or refused or not charger.controls_phases:
            if refused and not confirmed:
                _LOGGER.warning("%s did not change the number of phases", charger.name)
            if rt.phase_first_sent is not None:
                rt.phase_done = now
            del self.store.phase_change[charger_id]
            self.store.phase_restore.discard(charger_id)
            self._forget_phase_change(charger_id)
            self.store.save()
            return
        if pause:
            if rt.charging or running or charger_id in self.store.stopping:
                rt.phase_idle = None
                return
            rt.phase_idle = rt.phase_idle or now
            # Before the first start nothing has been charging yet.
            if session is not None and session.enabled_at and now - rt.phase_idle < PHASE_PAUSE:
                return
        if rt.phase_sent is None or now - rt.phase_sent >= COMMAND_RETRY:
            rt.phase_first_sent = rt.phase_first_sent or now
            rt.phase_sent = now
            self._run(self._set_phases(charger, count), "set the number of phases")

    async def _set_phases(self, charger: Charger, count: int) -> None:
        entity_id = charger.entities["phases"]
        domain = entity_id.split(".", 1)[0]
        states = charger.states.get(f"phases_{count}", [])
        data: dict[str, Any] = {"entity_id": entity_id}
        if domain in ("number", "input_number"):
            service = "set_value"
            data["value"] = count
        elif domain in ("select", "input_select"):
            service = "select_option"
            state = readings.state_of(self.hass, entity_id)
            offered = state.attributes.get("options", []) if state else []
            data["option"] = next((value for value in states if value in offered), states[0])
        else:
            service = "turn_on" if "on" in states else "turn_off"
        await self.hass.services.async_call(domain, service, data, blocking=True)

    def _session_power(self, session: Session) -> float:
        """Return measured or, without a meter, assumed charging power in kW."""
        charger, rt = self.chargers[session.charger_id], self.charger_rt[session.charger_id]
        if not rt.charging:
            return 0.0
        power = readings.power_kw(self.hass, charger.entities.get("power"))
        if power is not None:
            return max(0.0, power)
        amps = min(self._present_current(charger.id), self._car_amps(charger.id) or math.inf)
        return amps * self._kw_per_amp(charger.id, unknown=1)

    def _present_current(self, charger_id: str) -> float:
        """Return the current set in the charger, or the entered one."""
        charger = self.chargers[charger_id]
        if not charger.has("current_limit"):
            return charger.max_current
        current = self.charger_current(charger_id)
        if not charger.controls_current:
            current = self._known(charger_id, "current", current)
        return current or charger.max_current

    def current_range(self, charger_id: str) -> tuple[float, float, float]:
        """Return lowest and highest current and its step, lowered to what the car in the session can take."""
        low, high, step = self._entity_range(charger_id)
        cap = self._current_cap(charger_id)
        return low, high if cap is None else cap, step

    def _current_cap(self, charger_id: str) -> float | None:
        """Return the highest current for the car, None when the charger offers no more than that."""
        if (
            not self.chargers[charger_id].controls_current
            or (amps := self._car_amps(charger_id)) is None
            or amps >= (span := self._entity_range(charger_id))[1]
        ):
            return None
        low, _, step = span
        return round(low + max(0, math.floor((amps - low) / step + 1e-6)) * step, 2)

    def _entity_range(self, charger_id: str) -> tuple[float, float, float]:
        """Return lowest and highest current and its step as offered by the control entity."""
        charger = self.chargers[charger_id]
        state = readings.state_of(self.hass, charger.entities.get("current_limit"))
        if state is None:
            return self._ranges.get(charger_id, (charger.min_current, charger.max_current, 1.0))
        low = float(state.attributes.get("min") or charger.min_current)
        high = float(state.attributes.get("max") or charger.max_current)
        step = max(0.1, float(state.attributes.get("step") or 1))
        self._ranges[charger_id] = (low, max(low, high), step)
        return self._ranges[charger_id]

    def requested_current(self, charger_id: str) -> float | None:
        """Return the current asked for, None until the charger tells its own."""
        if (requested := self.store.requested.get(charger_id)) is None:
            return None
        low, high, _ = self.current_range(charger_id)
        return max(low, min(high, requested))

    def _load(self, charger_id: str) -> Load:
        charger = self.chargers[charger_id]
        adjustable = charger.controls_current
        if adjustable:
            low, high, step = self.current_range(charger_id)
        else:
            low = high = min(self._present_current(charger_id), self._car_amps(charger_id) or math.inf)
            step = 1.0
        if adjustable and (requested := self.store.requested.get(charger_id)) is not None:
            high = min(high, max(low, requested))
        session = self.sessions.get(charger_id)
        if (
            adjustable
            and self.limit_budget is not None
            and session
            and session.state is SessionState.PAUSED
            and session.charging_started
        ):
            # A car that takes nothing keeps only the minimum reserved.
            high = low
        return Load(
            id=charger_id,
            min_current=low,
            max_current=high,
            step=step,
            kw_per_amp=self._kw_per_amp(charger_id),
            adjustable=adjustable,
        )

    def _total_budget(self, now: datetime) -> float | None:
        """Return power allowed for all chargers in kW, None when not limited."""
        mode = self.options.get(CONF_LIMIT_MODE, LIMIT_OFF)
        fixed = float(self.options.get(CONF_LIMIT_MAX_KW) or 0)
        if mode == LIMIT_FIXED:
            return fixed if fixed > 0 else None
        if mode != LIMIT_ENTITY:
            return None
        value = readings.power_kw(self.hass, self.options.get(CONF_LIMIT_ENTITY))
        if value is None:
            self._limit_lost = self._limit_lost or now
            if now - self._limit_lost < LIMIT_ENTITY_GRACE and self._last_budget is not None:
                return self._last_budget
            # Unknown headroom: running chargers drop to the minimum, nothing new starts.
            return sum(
                load.min_current * load.kw_per_amp
                for charger_id, session in self.sessions.items()
                if session.state in RUNNING and (load := self._load(charger_id)).adjustable
            )
        self._limit_lost = None
        if self.options.get(CONF_LIMIT_INCLUDES_CHARGING, True):
            value += sum(self._session_power(session) for session in self.sessions.values())
        value -= float(self.options.get(CONF_LIMIT_RESERVE_KW) or 0)
        if fixed > 0:
            value = min(value, fixed)
        self._last_budget = value
        return value

    def _apply_limits(self, now: datetime) -> None:
        """Set current of running chargers, suspend and resume them."""
        active = [s for s in self.sessions.values() if s.state is not SessionState.PREPARING]
        # Chargers that cannot be stopped come first, their load is a given fact.
        active.sort(key=lambda s: (self.chargers[s.charger_id].can_stop, s.created))
        loads = {session.charger_id: self._load(session.charger_id) for session in active}
        # A charger paused from outside must not reserve a part of the total limit.
        # One that only changes its phases keeps its part.
        wanted = [load for charger_id, load in loads.items() if not self._paused(charger_id)]
        allowed: dict[str, float | None] = (
            {load.id: load.max_current for load in wanted}
            if self.limit_budget is None
            else allocate(self.limit_budget, wanted)
        )
        for session in active:
            self._apply_limit(session, allowed.get(session.charger_id), loads[session.charger_id], now)

    def _paused(self, charger_id: str) -> bool:
        charger = self.chargers[charger_id]
        return charger_id in self.store.paused and charger.can_start and charger.can_stop

    def _apply_limit(self, session: Session, limit: float | None, load: Load, now: datetime) -> None:
        charger, rt = self.chargers[session.charger_id], self.charger_rt[session.charger_id]
        paused = self._paused(charger.id)
        changing = self._phases_changing(charger.id, now)
        blocked_by = "permission" if paused else "phases" if changing else "limit" if limit is None else None
        controlled = load.adjustable and self._limiter_controls(charger.id)

        if session.state is SessionState.LIMITED:
            if self._fault(charger.id, session.car_id):
                return  # wait whether the fault lasts
            if blocked_by:
                session.waiting_for = blocked_by
                rt.allowed_since = None
                return
            rt.allowed_since = rt.allowed_since or now
            # Only power that was short needs time to prove that it is back.
            if (
                session.enabled_at is not None
                and session.waiting_for == "limit"
                and now - rt.allowed_since < LIMIT_RESUME_AFTER
            ):
                return
            session.waiting_for = None
            session.state = SessionState.STARTING
            session.enabled_at = now
            session.enabled_seen = False
            session.idle_since = None
            rt.blocked_since = rt.allowed_since = None
            self.store.stopping.discard(charger.id)
            # A charger that already offers power is left as it is when the car starts charging itself.
            by_car = (
                session.started_by == "car"
                and not session.car_start_sent
                and not session.interrupted_by
                and self._offers_power(charger.id)
            )
            if charger.can_start and not session.interrupted_by and not by_car:
                self.store.owned.add(charger.id)
            self.store.save()
            current = limit if controlled else None
            if current is not None:
                self._remember_limit(session)
                rt.restoring = None
                rt.limit_sent, rt.limit_changed, rt.limit_accepted = current, now, False
            if session.interrupted_by:
                session.restart_since = now
                self._restart(session, now, current)
                return
            session.started_by = session.started_by or ("charger" if charger.can_start else "car")
            if not by_car:
                session.charger_start_sent = True
                self._run(self._enable(session, current), "enable charger")
            elif current is not None:
                self._run(self._set_current(charger.id, current), "set charging current")
            if by_car or not charger.can_start:
                self._assist_start(session, now)
            return

        if blocked_by:
            rt.blocked_since = rt.blocked_since or now
            if changing and not paused and self._can_interrupt(session):
                self._interrupt(session, now)
                return
            if (paused or now - rt.blocked_since >= LIMIT_SUSPEND_AFTER) and (
                charger.can_stop and charger.can_start
            ):
                session.state = SessionState.LIMITED
                session.waiting_for = blocked_by
                rt.blocked_since = rt.allowed_since = None
                self._stop_charger(charger.id, now)
                return
            limit = load.min_current
        else:
            rt.blocked_since = None
        if not controlled or limit is None:
            return
        present = readings.number(self.hass, charger.entities.get("current_limit"))
        if present is None:
            present = rt.limit_sent
        if present is not None and abs(present - limit) < load.step / 2:
            return
        since = now - rt.limit_changed if rt.limit_changed else None
        lowering = present is None or limit < present
        if since is not None and since < (LIMIT_LOWER_HOLDOFF if lowering else LIMIT_RAISE_AFTER):
            return
        self._remember_limit(session)
        self._send_limit(charger.id, limit, now)

    def _remember_limit(self, session: Session) -> None:
        """Note that the limiter took over the current; the requested one returns after the session."""
        if session.original_limit is None:
            session.original_limit = self.store.requested.get(session.charger_id) or self.charger_current(
                session.charger_id
            )

    def charger_current(self, charger_id: str) -> float | None:
        """Return the current that is now set in the charger."""
        return readings.number(self.hass, self.chargers[charger_id].entities.get("current_limit"))

    def _limiter_controls(self, charger_id: str) -> bool:
        """Return whether the current is set by the integration, for the total limit or for the car."""
        return charger_id in self.sessions and (
            self.limit_budget is not None or self._current_cap(charger_id) is not None
        )

    def _sync_current(self, charger_id: str, now: datetime) -> None:
        """Keep the requested current equal to the charger's own, unless the limiter changed it.

        A change made in the charger's application or entity is taken over as the new request, also
        during charging with the limiter, which then treats it as the upper bound.
        """
        if not self.chargers[charger_id].controls_current:
            return
        rt, session = self.charger_rt[charger_id], self.sessions.get(charger_id)
        requested = self.store.requested.get(charger_id)
        if requested is None and session and session.original_limit is not None:
            requested = self.store.requested[charger_id] = session.original_limit
        present = self.charger_current(charger_id)
        if present is None:
            return
        step = self.current_range(charger_id)[2]
        if rt.limit_sent is not None and abs(present - rt.limit_sent) < step / 2:
            rt.limit_accepted = True
        if requested is not None and self._limiter_controls(charger_id):
            self._notice_change(charger_id, present, step, now)
            return
        rt.current_seen = present
        if session and session.original_limit is not None:
            # The limiter was turned off during charging.
            self._restore_current(session, now)
            return
        if requested is not None and abs(present - requested) < step / 2:
            rt.restoring = None
            return
        if rt.restoring:
            left, deadline = rt.restoring
            if now < deadline and abs(present - left) < step / 2:
                if rt.limit_changed is None or now - rt.limit_changed >= COMMAND_RETRY:
                    self._send_limit(charger_id, requested or left, now)
                return
            if now >= deadline:
                _LOGGER.warning("%s did not accept its original current", self.chargers[charger_id].name)
            rt.restoring = None
        if (
            requested is not None
            and not rt.limit_accepted
            and rt.limit_changed
            and now - rt.limit_changed < CURRENT_CONFIRM
        ):
            return
        self.store.requested[charger_id] = present
        self.store.save()

    def _notice_change(self, charger_id: str, present: float, step: float, now: datetime) -> None:
        """Tell a change made elsewhere from the work of the limiter."""
        rt = self.charger_rt[charger_id]
        if rt.current_seen is not None and abs(present - rt.current_seen) >= step / 2:
            if rt.limit_changed and now - rt.limit_changed < CURRENT_SETTLE and rt.limit_accepted:
                if abs(present - (rt.limit_sent or 0)) >= step / 2:
                    return
            elif rt.limit_sent is None or (rt.limit_accepted and abs(present - rt.limit_sent) >= step / 2):
                self.store.requested[charger_id] = present
                self.store.save()
        rt.current_seen = present

    def _restore_current(self, session: Session, now: datetime) -> None:
        """Return the current the limiter changed to the requested one."""
        charger_id, rt = session.charger_id, self.charger_rt[session.charger_id]
        wanted = self.store.requested.get(charger_id, session.original_limit)
        session.original_limit = None
        if wanted is None or not self.chargers[charger_id].controls_current:
            return
        left = rt.limit_sent if rt.limit_sent is not None else self.charger_current(charger_id)
        if left is not None:
            rt.restoring = (left, now + CLEAR_TIMEOUT)
        self._send_limit(charger_id, wanted, now)

    # --------------------------------------------------------------- commands

    def _run(self, coro: Coroutine[Any, Any, None], what: str) -> None:
        async def guarded() -> None:
            try:
                await coro
            except HomeAssistantError as err:
                _LOGGER.warning("Could not %s: %s", what, err)
            except Exception:
                _LOGGER.exception("Could not %s", what)

        self.entry.async_create_background_task(self.hass, guarded(), f"{DOMAIN} {what}")

    async def _press(self, entity_id: str) -> None:
        domain = entity_id.split(".", 1)[0]
        service = "turn_on" if domain == "script" else "press"
        await self.hass.services.async_call(domain, service, {"entity_id": entity_id}, blocking=True)

    async def _set_enabled(self, charger_id: str, enabled: bool) -> None:
        charger = self.chargers[charger_id]
        async with self.charger_rt[charger_id].command_lock:
            # Commands are queued; skip one that a later decision has already replaced.
            if enabled == (charger_id in self.store.stopping):
                return
            if switch := charger.entities.get("switch"):
                await self.hass.services.async_call(
                    switch.split(".", 1)[0],
                    "turn_on" if enabled else "turn_off",
                    {"entity_id": switch},
                    blocking=True,
                )
            elif button := charger.entities.get("start_button" if enabled else "stop_button"):
                await self._press(button)

    async def _enable(self, session: Session, current: float | None) -> None:
        if current is not None:
            await self._set_current(session.charger_id, current)
        if self.sessions.get(session.charger_id) is session and session.state in RUNNING:
            await self._set_enabled(session.charger_id, True)

    def _send_limit(self, charger_id: str, current: float, now: datetime) -> None:
        rt = self.charger_rt[charger_id]
        rt.limit_sent, rt.limit_changed, rt.limit_accepted = current, now, False
        self._run(self._set_current(charger_id, current), "set charging current")

    async def _set_current(self, charger_id: str, current: float) -> None:
        entity_id = self.chargers[charger_id].entities["current_limit"]
        await self.hass.services.async_call(
            entity_id.split(".", 1)[0],
            "set_value",
            {"entity_id": entity_id, "value": current},
            blocking=True,
        )

    # -------------------------------------------------------------- telemetry

    def _poll(self, car_id: str, now: datetime, force: bool = False) -> None:
        """Ask one car for fresh data. A failure never affects other cars."""
        car, rt = self.cars[car_id], self.car_rt[car_id]
        if not car.has("force_poll") or rt.polling:
            return
        minimum = timedelta(seconds=10) if force else IDENTIFY_POLL_INTERVAL
        if rt.last_poll and now - rt.last_poll < minimum:
            return
        rt.last_poll = now
        rt.polling = True

        async def poll() -> None:
            try:
                async with asyncio.timeout(60):
                    await self._press(car.entities["force_poll"])
            except TimeoutError:
                _LOGGER.warning("Polling of %s timed out", car.name)
            finally:
                rt.polling = False

        self._run(poll(), f"poll {car.name}")

    def _poll_candidates(self, charger_id: str, now: datetime) -> None:
        if charger_id in self.store.assignments:
            if car_id := self.assigned_car(charger_id):
                self._poll(car_id, now)
            return
        taken = {a["car"] for a in self.store.assignments.values() if a.get("car")}
        for car_id in self.cars:
            if car_id not in taken:
                self._poll(car_id, now)

    def _periodic_polls(self, now: datetime) -> None:
        interval = timedelta(minutes=float(self.options.get(CONF_POLL_MINUTES, DEFAULT_POLL_MINUTES)))
        for charger_id, rt in self.charger_rt.items():
            session = self.sessions.get(charger_id)
            if session and session.car_id and interval:
                last = self.car_rt[session.car_id].last_poll
                if rt.charging and (last is None or now - last >= interval):
                    self._poll(session.car_id, now)
            elif charger_id not in self.store.assignments:
                # Look for the car only shortly after something happened at the charger.
                since = max((t for t in (rt.connected_at, rt.charging_at) if t), default=None)
                if since and now - since <= self._identify_window(charger_id):
                    self._poll_candidates(charger_id, now)

    # ----------------------------------------------------------- presentation

    def stopping(self, charger_id: str) -> bool:
        """Return whether charging has ended here and the car or the charger has not confirmed it yet."""
        return charger_id in self.store.stopping or charger_id in self.store.car_stop

    def status(self, charger_id: str) -> str:
        """Return state of a charger for the user."""
        if session := self.sessions.get(charger_id):
            return session.state.value
        rt = self.charger_rt[charger_id]
        if self.stopping(charger_id):
            return "stopping"
        if rt.fault_since:
            return "fault"
        if self.stopping_at(charger_id) or (self._finishing_at(charger_id) and rt.connected is not False):
            return "stopping"
        return "connected" if rt.connected else "idle"

    def session_car_name(self, session: Session) -> str | None:
        """Return the car of a session, or the translated word for a guest."""
        if car := self.cars.get(session.car_id or ""):
            return car.name
        return self.notifier.guest_name if self.is_guest(session) else None

    def car_session(self, car_id: str) -> Session | None:
        """Return the running session of a car."""
        return self.sessions.get(self.car_charger(car_id) or "")

    def car_status(self, car_id: str) -> str | None:
        """Return what a car is doing."""
        rt, charger_id = self.car_rt[car_id], self.car_charger(car_id)
        if session := self.car_session(car_id):
            return session.state.value
        if rt.fault_since:
            return "fault"
        finishing = shown_session_of(self, car_id)
        if finishing and (finishing.state is SessionState.STOPPING or rt.plugged is not False):
            return "stopping"
        if charger_id:
            # The charger knows sooner than a slow car that charging has ended.
            return "stopping" if self.stopping(charger_id) else "connected"
        if rt.charging:
            return "charging"
        if rt.start_sent:
            return "starting"
        return None if rt.plugged is None else "connected" if rt.plugged else "disconnected"

    def holder_subentry(self, holder: Holder) -> str:
        """Return the subentry where the session of a holder belongs."""
        return self.guest_subentry_id if holder.name is None and self.guest_subentry_id else holder.id

    def guest_status(self) -> str | None:
        """Return what the guest is doing."""
        if session := session_of(self, GUEST_ID):
            return session.state.value
        finishing = shown_session_of(self, GUEST_ID)
        connected = [key for key in self.chargers if self.guest_connected(key)]
        if finishing and (
            finishing.state is SessionState.STOPPING
            or self.charger_rt[finishing.charger_id].connected is not False
        ):
            return "stopping"
        if not connected:
            return "disconnected"
        return "stopping" if self.store.stopping.intersection(connected) else "connected"

    def provided_power(self, charger_id: str) -> float | None:
        """Return power delivered by the charger in kW, measured or calculated from its counter."""
        charger, rt = self.chargers[charger_id], self.charger_rt[charger_id]
        power = readings.power_kw(self.hass, charger.entities.get("power"))
        if power is not None or not charger.has("energy_total") or rt.charging is None:
            return power
        return self._calculated(rt.provided_meter) if rt.charging else 0.0

    @staticmethod
    def _calculated(meter: CounterPower) -> float | None:
        power = meter.kw(dt_util.utcnow())
        return None if power is None else round(power, 1)

    def useful_power(self, charger_id: str) -> float | None:
        """Return power stored to the battery in kW."""
        session = shown_session_of(self, charger_id)
        if session is None or (car := self.cars.get(session.car_id or "")) is None:
            return None
        power = readings.power_kw(self.hass, car.entities.get("battery_power"))
        if power is None and not car.has("energy_total"):
            return None
        if not (rt := self.charger_rt[charger_id]).charging:
            return 0.0
        return self._calculated(rt.useful_meter) if power is None else abs(power)

    def power_source(self, charger_id: str, useful: bool) -> str:
        """Return whether power is measured or calculated from a counter."""
        session = shown_session_of(self, charger_id)
        car = self.cars.get(session.car_id or "") if session else None
        device, key = (car, "battery_power") if useful else (self.chargers[charger_id], "power")
        if device is None or readings.power_kw(self.hass, device.entities.get(key)) is not None:
            return "power"
        return "counter" if device.has("energy_total") else "power"

    def soc(self, session: Session) -> float | None:
        """Return state of charge of the session's car."""
        car = self.cars.get(session.car_id or "")
        return readings.number(self.hass, car.entities.get("soc")) if car else None

    def capacity(self, car: Car) -> float:
        """Return usable battery capacity in kWh, 0 when not known.

        While the entity is not available, its last value applies, then the entered number.
        """
        value = readings.capacity_kwh(self.hass, car) if car.has("battery_capacity") else None
        if value is None and not car.has("battery_capacity"):
            return car.entered_capacity
        return self._known(car.id, "capacity", value) or car.entered_capacity

    def useful_energy(self, session: Session) -> tuple[float | None, str | None]:
        """Return energy stored in the battery and the way it was determined."""
        if (car := self.cars.get(session.car_id or "")) is None:
            return None, None
        if session.useful.last_value is not None:
            return session.useful.counter, "counter"
        measured = self._measured_by_power(session)
        if measured is not None:
            return measured, "power"
        soc = session.end_soc if session.end_soc is not None else self.soc(session)
        if soc is not None and session.start_soc is not None and (capacity := self.capacity(car)) > 0:
            return max(0.0, (soc - session.start_soc) * capacity / 100), "soc"
        if session.useful.integral > 0:
            return session.useful.integral, "power"
        return None, None

    def _measured_by_power(self, session: Session) -> float | None:
        """Return energy from the power to the battery, None when too much of it is missing or it is wrong.

        A state of charge in whole percents is much less precise. What was provided while the power was not
        known is added with the share measured in the rest of the session.
        """
        stored, provided = session.useful.integral, session.provided.kwh
        if stored <= 0 or provided is None or session.unmeasured > provided / 2:
            return None
        covered = provided - session.unmeasured
        share = self.expected_share(session)
        if covered >= 1:
            low, high = CREDIBLE_POWER_SHARE
            if not low <= stored / covered <= high:
                return None
            share = min(1.0, stored / covered)
        return stored + session.unmeasured * share

    def expected_share(self, session: Session) -> float:
        """Return the share of energy expected to reach the battery, from history when there is enough of it."""
        share = self.store.usual_share(session.car_id, session.charger_id) if session.car_id else None
        low, high = PLAUSIBLE_EFFICIENCY
        return share if share is not None and low <= share <= high else ASSUMED_EFFICIENCY

    def forecast(self, session: Session) -> tuple[float | None, datetime | None]:
        """Return energy still needed from the charger and the expected end."""
        car, soc = self.cars.get(session.car_id or ""), self.soc(session)
        needed: float | None = None
        if car and soc is not None and (capacity := self.capacity(car)) > 0:
            target = self.session_target(session) or 100
            needed = max(0.0, target - soc) * capacity / 100 / self.expected_share(session)
        if session.target_energy:
            left = max(0.0, session.target_energy - (session.provided.kwh or 0))
            needed = left if needed is None else min(needed, left)
        if needed is None:
            return None, None
        power = self.provided_power(session.charger_id)
        if power is None and (useful := self.useful_power(session.charger_id)):
            power = useful / self.expected_share(session)
        if not power or power < CHARGING_POWER_KW:
            return needed, None
        return needed, dt_util.utcnow() + timedelta(hours=needed / power)

    def describe(self, session: Session) -> dict[str, Any]:
        """Return a self-contained record for events and history."""
        car = self.cars.get(session.car_id or "")
        charger = self.chargers.get(session.charger_id)
        useful, source = self.useful_energy(session)
        provided = session.provided.kwh
        return {
            "session_id": session.id,
            "charger_id": session.charger_id,
            "charger": charger.name if charger else None,
            "car_id": session.car_id,
            "car": car.name if car else None,
            "guest": session.guest or bool(charger and self.is_guest(session)),
            "origin": session.origin,
            "start": (session.began or session.charging_started or session.created).isoformat(),
            "end": session.ended.isoformat() if session.ended else None,
            "end_reason": session.end_reason,
            "charging_minutes": round(session.charging_seconds / 60, 1),
            "start_soc": session.start_soc,
            "start_soc_verified": session.start_soc_verified,
            "end_soc": session.end_soc,
            "end_soc_verified": session.end_soc_verified,
            "target_soc": self.session_target(session),
            "energy_provided": None if provided is None else round(provided, 3),
            "energy_provided_verified": self._energy_verified(session),
            "energy_useful": None if useful is None else round(useful, 3),
            "energy_useful_source": source,
            "efficiency": efficiency(provided, useful),
        }


def efficiency(provided: float | None, useful: float | None) -> float | None:
    """Return charging efficiency in percent once there is enough energy to tell."""
    if provided is None or useful is None or provided < 1:
        return None
    if useful > provided:
        # Impossible, so the energy to the battery is only a rough estimate.
        return None
    return round(useful / provided * 100, 1)
