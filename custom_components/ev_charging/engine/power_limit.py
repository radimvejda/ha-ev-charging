# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""The limit of total power: current of running chargers, suspending and resuming."""

from __future__ import annotations

from datetime import datetime
import math
from typing import TYPE_CHECKING

from .. import readings
from ..const import (
    CONF_LIMIT_ENTITY,
    CONF_LIMIT_INCLUDES_CHARGING,
    CONF_LIMIT_MAX_KW,
    CONF_LIMIT_MODE,
    CONF_LIMIT_RESERVE_KW,
    LIMIT_ENTITY,
    LIMIT_ENTITY_GRACE,
    LIMIT_FIXED,
    LIMIT_LOWER_HOLDOFF,
    LIMIT_OFF,
    LIMIT_RAISE_AFTER,
    LIMIT_RESUME_AFTER,
    LIMIT_SUSPEND_AFTER,
    RUNNING,
    SessionState,
)
from ..limiter import Load, allocate
from ..models import Session
from .part import Part

if TYPE_CHECKING:
    from ..manager import ChargingManager


class PowerLimit(Part):
    """Share the allowed power between sessions."""

    def __init__(self, manager: ChargingManager) -> None:
        """Start without a limit."""
        super().__init__(manager)
        self.budget: float | None = None
        self._lost: datetime | None = None
        self._last: float | None = None

    def _session_power(self, session: Session) -> float:
        """Return measured or, without a meter, assumed charging power in kW."""
        charger, rt = self.chargers[session.charger_id], self.charger_rt[session.charger_id]
        if not rt.charging:
            return 0.0
        power = readings.power_kw(self.hass, charger.entities.get("power"))
        if power is not None:
            return max(0.0, power)
        amps = min(
            self.manager.current.present_or_entered(charger.id),
            self.manager.current.car_amps(charger.id) or math.inf,
        )
        return amps * self.manager.phases.kw_per_amp(charger.id, unknown=1)

    def _load(self, charger_id: str) -> Load:
        charger = self.chargers[charger_id]
        adjustable = charger.controls_current
        if adjustable:
            low, high, step = self.manager.current.allowed_range(charger_id)
        else:
            low = high = min(
                self.manager.current.present_or_entered(charger_id),
                self.manager.current.car_amps(charger_id) or math.inf,
            )
            step = 1.0
        if adjustable and (requested := self.store.requested.get(charger_id)) is not None:
            high = min(high, max(low, requested))
        session = self.sessions.get(charger_id)
        if (
            adjustable
            and self.budget is not None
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
            kw_per_amp=self.manager.phases.kw_per_amp(charger_id),
            adjustable=adjustable,
        )

    def update_budget(self, now: datetime) -> None:
        """Find out how much power is allowed now."""
        self.budget = self._total(now)

    def _total(self, now: datetime) -> float | None:
        """Return power allowed for all chargers in kW, None when not limited."""
        mode = self.options.get(CONF_LIMIT_MODE, LIMIT_OFF)
        fixed = float(self.options.get(CONF_LIMIT_MAX_KW) or 0)
        if mode == LIMIT_FIXED:
            return fixed if fixed > 0 else None
        if mode != LIMIT_ENTITY:
            return None
        value = readings.power_kw(self.hass, self.options.get(CONF_LIMIT_ENTITY))
        if value is None:
            self._lost = self._lost or now
            if now - self._lost < LIMIT_ENTITY_GRACE and self._last is not None:
                return self._last
            # Unknown headroom: running chargers drop to the minimum, nothing new starts.
            return sum(
                load.min_current * load.kw_per_amp
                for charger_id, session in self.sessions.items()
                if session.state in RUNNING and (load := self._load(charger_id)).adjustable
            )
        self._lost = None
        if self.options.get(CONF_LIMIT_INCLUDES_CHARGING, True):
            value += sum(self._session_power(session) for session in self.sessions.values())
        value -= float(self.options.get(CONF_LIMIT_RESERVE_KW) or 0)
        if fixed > 0:
            value = min(value, fixed)
        self._last = value
        return value

    def apply(self, now: datetime) -> None:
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
            if self.budget is None
            else allocate(self.budget, wanted)
        )
        for session in active:
            self._apply_to(session, allowed.get(session.charger_id), loads[session.charger_id], now)

    def _paused(self, charger_id: str) -> bool:
        charger = self.chargers[charger_id]
        return charger_id in self.store.paused and charger.can_start and charger.can_stop

    def _apply_to(self, session: Session, limit: float | None, load: Load, now: datetime) -> None:
        charger, rt = self.chargers[session.charger_id], self.charger_rt[session.charger_id]
        paused = self._paused(charger.id)
        changing = self.manager.phases.changing(charger.id, now)
        blocked_by = "permission" if paused else "phases" if changing else "limit" if limit is None else None
        controlled = load.adjustable and self.manager.current.controlled(charger.id)

        if session.state is SessionState.LIMITED:
            if self.manager.faults.preventing(charger.id, session.car_id):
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
                and self.manager.commands.offers_power(charger.id)
            )
            if charger.can_start and not session.interrupted_by and not by_car:
                self.store.owned.add(charger.id)
            self.store.save()
            current = limit if controlled else None
            if current is not None:
                self.manager.current.remember_original(session)
                rt.restoring = None
                rt.limit_sent, rt.limit_changed, rt.limit_accepted = current, now, False
            if session.interrupted_by:
                session.restart_since = now
                self.manager.breaks.end(session, now, current)
                return
            session.started_by = session.started_by or ("charger" if charger.can_start else "car")
            if not by_car:
                session.charger_start_sent = True
                self.manager.commands.run(self.manager.commands.enable(session, current), "enable charger")
            elif current is not None:
                self.manager.commands.run(
                    self.manager.commands.set_current(charger.id, current), "set charging current"
                )
            if by_car or not charger.can_start:
                self.manager.lifecycle.assist_start(session, now)
            return

        if blocked_by:
            rt.blocked_since = rt.blocked_since or now
            if changing and not paused and self.manager.breaks.possible(session):
                self.manager.breaks.begin(session, now)
                return
            if (paused or now - rt.blocked_since >= LIMIT_SUSPEND_AFTER) and (
                charger.can_stop and charger.can_start
            ):
                session.state = SessionState.LIMITED
                session.waiting_for = blocked_by
                rt.blocked_since = rt.allowed_since = None
                self.manager.commands.stop_charger(charger.id, now)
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
        self.manager.current.remember_original(session)
        self.manager.current.send(charger.id, limit, now)
