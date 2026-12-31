# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""The current of a charger: the requested one, the one set now and the range that suits the car."""

from __future__ import annotations

from datetime import datetime
import logging
import math
from typing import TYPE_CHECKING

from homeassistant.core import callback
from homeassistant.util import dt as dt_util

from .. import readings
from ..const import CLEAR_TIMEOUT, COMMAND_RETRY, CURRENT_CONFIRM, CURRENT_SETTLE, VOLTAGE
from ..session import Session
from .part import Part

if TYPE_CHECKING:
    from ..manager import ChargingManager

_LOGGER = logging.getLogger(__name__)


class Current(Part):
    """Keep the requested current and the one set in the charger in line."""

    def __init__(self, manager: ChargingManager) -> None:
        """Remember the last known ranges of the control entities."""
        super().__init__(manager)
        self._ranges: dict[str, tuple[float, float, float]] = {}

    def car_amps(self, charger_id: str, phases: int | None = None) -> float | None:
        """Return the highest current for the car in the session, None when it is not limited."""
        session = self.sessions.get(charger_id)
        if (car := self.cars.get(session.car_id or "") if session else None) is None:
            return None
        if phases is None:
            return car.max_amps(self.manager.phases.kw_per_amp(charger_id))
        return car.max_amps(VOLTAGE * min(phases, car.phases) / 1000)

    def present_or_entered(self, charger_id: str) -> float:
        """Return the current set in the charger, or the entered one."""
        charger = self.chargers[charger_id]
        if not charger.has("current_limit"):
            return charger.max_current
        current = self.present(charger_id)
        if not charger.controls_current:
            current = self.store.last_known(charger_id, "current", current)
        return current or charger.max_current

    def allowed_range(self, charger_id: str) -> tuple[float, float, float]:
        """Return lowest and highest current and its step, lowered to what the car in the session can take."""
        low, high, step = self.entity_range(charger_id)
        cap = self._cap(charger_id)
        return low, high if cap is None else cap, step

    def _cap(self, charger_id: str) -> float | None:
        """Return the highest current for the car, None when the charger offers no more than that."""
        if (
            not self.chargers[charger_id].controls_current
            or (amps := self.car_amps(charger_id)) is None
            or amps >= (span := self.entity_range(charger_id))[1]
        ):
            return None
        low, _, step = span
        return round(low + max(0, math.floor((amps - low) / step + 1e-6)) * step, 2)

    def entity_range(self, charger_id: str) -> tuple[float, float, float]:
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

    def requested(self, charger_id: str) -> float | None:
        """Return the current asked for, None until the charger tells its own."""
        if (requested := self.store.requested.get(charger_id)) is None:
            return None
        low, high, _ = self.allowed_range(charger_id)
        return max(low, min(high, requested))

    def present(self, charger_id: str) -> float | None:
        """Return the current that is now set in the charger."""
        return readings.number(self.hass, self.chargers[charger_id].entities.get("current_limit"))

    def remember_original(self, session: Session) -> None:
        """Note that the limiter took over the current; the requested one returns after the session."""
        if session.interruption.original_limit is None:
            session.interruption.original_limit = self.store.requested.get(
                session.charger_id
            ) or self.present(session.charger_id)

    def take_over(self, session: Session, current: float, now: datetime) -> None:
        """Note the current that is sent together with the start of charging."""
        rt = self.charger_rt[session.charger_id]
        self.remember_original(session)
        rt.restoring = None
        rt.limit_sent, rt.limit_changed, rt.limit_accepted = current, now, False

    def controlled(self, charger_id: str) -> bool:
        """Return whether the current is set by the integration, for the total limit or for the car."""
        return charger_id in self.sessions and (
            self.manager.power_limit.budget is not None or self._cap(charger_id) is not None
        )

    def sync(self, charger_id: str, now: datetime) -> None:
        """Keep the requested current equal to the charger's own, unless the limiter changed it.

        A change made in the charger's application or entity is taken over as the new request, also
        during charging with the limiter, which then treats it as the upper bound.
        """
        if not self.chargers[charger_id].controls_current:
            return
        rt, session = self.charger_rt[charger_id], self.sessions.get(charger_id)
        requested = self.store.requested.get(charger_id)
        if requested is None and session and session.interruption.original_limit is not None:
            requested = self.store.requested[charger_id] = session.interruption.original_limit
        present = self.present(charger_id)
        if present is None:
            return
        step = self.allowed_range(charger_id)[2]
        if rt.limit_sent is not None and abs(present - rt.limit_sent) < step / 2:
            rt.limit_accepted = True
        if requested is not None and self.controlled(charger_id):
            self._notice_change(charger_id, present, step, now)
            return
        rt.current_seen = present
        if session and session.interruption.original_limit is not None:
            # The limiter was turned off during charging.
            self.restore(session, now)
            return
        if requested is not None and abs(present - requested) < step / 2:
            rt.restoring = None
            return
        if rt.restoring:
            left, deadline = rt.restoring
            if now < deadline and abs(present - left) < step / 2:
                if rt.limit_changed is None or now - rt.limit_changed >= COMMAND_RETRY:
                    self.send(charger_id, requested or left, now)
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

    def restore(self, session: Session, now: datetime) -> None:
        """Return the current the limiter changed to the requested one."""
        charger_id, rt = session.charger_id, self.charger_rt[session.charger_id]
        wanted = self.store.requested.get(charger_id, session.interruption.original_limit)
        session.interruption.original_limit = None
        if wanted is None or not self.chargers[charger_id].controls_current:
            return
        left = rt.limit_sent if rt.limit_sent is not None else self.present(charger_id)
        if left is not None:
            rt.restoring = (left, now + CLEAR_TIMEOUT)
        self.send(charger_id, wanted, now)

    def send(self, charger_id: str, current: float, now: datetime) -> None:
        """Set the current in the charger and expect it to be confirmed."""
        rt = self.charger_rt[charger_id]
        rt.limit_sent, rt.limit_changed, rt.limit_accepted = current, now, False
        self.manager.commands.run(
            self.manager.commands.set_current(charger_id, current), "set charging current"
        )

    @callback
    def async_request(self, charger_id: str, current: float) -> None:
        """Set the current of the charger; during charging the limiter may lower it."""
        if not self.chargers[charger_id].controls_current:
            return
        now = dt_util.utcnow()
        self.store.requested[charger_id] = current
        self.store.save()
        self.charger_rt[charger_id].restoring = None
        if not self.controlled(charger_id):
            self.send(charger_id, current, now)
        self.manager.evaluate(now)
