# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""The number of phases of a charger and its change."""

from __future__ import annotations

from datetime import datetime
import logging

from homeassistant.core import callback
from homeassistant.util import dt as dt_util

from .. import readings
from ..const import (
    COMMAND_RETRY,
    CONF_GUEST_PAUSE_FOR_PHASES,
    PHASE_CONFIRM,
    PHASE_PAUSE,
    POWER_TOLERANCE,
    RUNNING,
    VOLTAGE,
    SessionState,
    Side,
)
from .part import Part

_LOGGER = logging.getLogger(__name__)

# What a charger can be switched to
CHARGER_PHASES = (1, 3)


class Phases(Part):
    """Know the phases, fit them to the car and change them."""

    def present(self, charger_id: str) -> int | None:
        """Return the number of phases of a charger, None until its entity tells it for the first time."""
        charger = self.chargers[charger_id]
        if charger.fixed_phases is not None:
            return charger.fixed_phases
        known = self.store.last_known(charger_id, "phases", readings.phases(self.hass, charger))
        return None if known is None else int(known)

    def kw_per_amp(self, charger_id: str, unknown: int = 3) -> float:
        """Return power of one ampere. Unknown phases are counted so that the limit is not exceeded."""
        car = self.cars.get(self.manager.assigned_car(charger_id) or "")
        phases = min(self.present(charger_id) or unknown, car.phases if car else 3)
        return VOLTAGE * phases / 1000

    def choices(self, charger_id: str) -> list[int]:
        """Return numbers of phases that can be set."""
        charger = self.chargers[charger_id]
        if not charger.controls_phases:
            return []
        if charger.entities["phases"].split(".", 1)[0] not in ("number", "input_number"):
            return [count for count in CHARGER_PHASES if charger.states.get(f"phases_{count}")]
        state = readings.state_of(self.hass, charger.entities["phases"])
        if state is None:
            return list(CHARGER_PHASES)
        low, high = float(state.attributes.get("min", 1)), float(state.attributes.get("max", 3))
        step = float(state.attributes.get("step") or 1)
        return [n for n in CHARGER_PHASES if low <= n <= high and abs((n - low) / step % 1) < 1e-6]

    def allowed(self, charger_id: str) -> list[int]:
        """Return numbers of phases that can be set and suit the car in the session."""
        choices = self.choices(charger_id)
        session = self.sessions.get(charger_id)
        if not choices or (car := self.cars.get(session.car_id or "") if session else None) is None:
            return choices
        # More phases than the car has are useful only when fewer would limit it: two need three.
        suitable = [count for count in choices if not any(car.phases <= fewer < count for fewer in choices)]
        if not car.settings.get("max_power_kw"):
            return suitable
        # Fewer phases are needed when even the lowest current is too much.
        lowest = (
            self.manager.current.entity_range(charger_id)[0]
            if self.chargers[charger_id].controls_current
            else self.manager.current.present_or_entered(charger_id)
        )
        power = float(car.settings["max_power_kw"]) * POWER_TOLERANCE
        return [n for n in suitable if lowest * VOLTAGE * min(n, car.phases) / 1000 <= power] or suitable[:1]

    def chosen(self, charger_id: str) -> int | None:
        """Return phases that are being set, otherwise the present ones."""
        return self.store.phase_change.get(charger_id) or self.present(charger_id)

    def fit(self, charger_id: str, now: datetime) -> None:
        """Lower the phases of the charger to what the car in the session can take."""
        session = self.sessions.get(charger_id)
        if (
            session is None
            or session.state is SessionState.PREPARING
            or charger_id in self.store.phase_change
            or (present := self.present(charger_id)) is None
            or not (allowed := self.allowed(charger_id))
            or present <= max(allowed)
        ):
            return
        target = max(allowed)
        car = self.cars[session.car_id or ""]
        # A car with fewer phases takes no more anyway, so running charging is not interrupted for it.
        if session.interruption.fitted_phases == target or (
            present > car.phases and target == car.phases and session.state is not SessionState.LIMITED
        ):
            return
        session.interruption.fitted_phases = target
        session.interruption.original_phases = session.interruption.original_phases or present
        self.request(charger_id, target)

    def _forget_change(self, charger_id: str) -> None:
        """Forget how far a change of phases has got."""
        rt = self.charger_rt[charger_id]
        rt.phase_idle = rt.phase_first_sent = rt.phase_sent = None
        rt.phase_stop_first = rt.phase_stop = None

    def _needs_pause(self, charger_id: str) -> bool:
        """Return whether the charger, or the car or guest on it, needs charging to be suspended."""
        if self.chargers[charger_id].pause_for_phases:
            return True
        if car := self.cars.get(self.manager.assigned_car(charger_id) or ""):
            return car.pause_for_phases
        if self.chargers[charger_id].guest_allowed:
            return bool(self.options.get(CONF_GUEST_PAUSE_FOR_PHASES, True))
        return True  # the car is still being recognized

    def changing(self, charger_id: str, now: datetime) -> bool:
        """Return whether charging has to wait for a change of phases."""
        if not self._needs_pause(charger_id):
            return False
        session = self.sessions.get(charger_id)
        if session and session.state in RUNNING and not self.manager.breaks.possible(session):
            return False
        done = self.charger_rt[charger_id].phase_done
        return charger_id in self.store.phase_change or (done is not None and now - done < PHASE_PAUSE)

    def apply_change(self, charger_id: str, now: datetime) -> None:
        """Send a requested number of phases, once nothing is charging if required, and wait for it."""
        if (count := self.store.phase_change.get(charger_id)) is None:
            return
        charger, rt = self.chargers[charger_id], self.charger_rt[charger_id]
        session = self.sessions.get(charger_id)
        confirmed = readings.phases(self.hass, charger) == count
        refused = rt.phase_first_sent is not None and now - rt.phase_first_sent >= PHASE_CONFIRM
        running = session is not None and session.state in RUNNING
        pause = self._needs_pause(charger_id)
        waits = charger_id in self.store.stopping or (
            session is None and charger_id in self.store.phase_restore
        )
        if (
            pause
            and not waits
            and (session is None or (running and not self.manager.breaks.possible(session)))
        ):
            pause = False  # nothing can suspend it, so the phases change at once
        if (
            pause
            and session
            and session.interruption.interrupted_by == Side.CAR
            and rt.charging
            and not running
        ):
            pause = self.manager.breaks.keep_stopping(session, now)
            if not pause and charger.can_stop and charger.can_start:
                # The car did not obey, so the charger interrupts it.
                session.interruption.interrupted_by = Side.CHARGER
                self.manager.commands.stop_charger(charger_id, now)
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
            self._forget_change(charger_id)
            self.store.save()
            return
        if pause:
            if rt.charging or running or charger_id in self.store.stopping:
                rt.phase_idle = None
                return
            rt.phase_idle = rt.phase_idle or now
            # Before the first start nothing has been charging yet.
            if session is not None and session.progress.enabled_at and now - rt.phase_idle < PHASE_PAUSE:
                return
        if rt.phase_sent is None or now - rt.phase_sent >= COMMAND_RETRY:
            rt.phase_first_sent = rt.phase_first_sent or now
            rt.phase_sent = now
            self.manager.commands.run(
                self.manager.commands.set_phases(charger, count), "set the number of phases"
            )

    def request(self, charger_id: str, count: int, restore: bool = False) -> None:
        """Remember a number of phases to be set; the pass carries it out."""
        self.store.phase_change[charger_id] = count
        if restore:
            self.store.phase_restore.add(charger_id)
        else:
            self.store.phase_restore.discard(charger_id)
        self._forget_change(charger_id)
        self.store.save()

    @callback
    def async_set(self, charger_id: str, count: int) -> None:
        """Change the number of phases; charging is suspended meanwhile when any side needs it."""
        if not self.chargers[charger_id].controls_phases:
            return
        if session := self.sessions.get(charger_id):
            session.interruption.original_phases = None  # a choice of the user stays after the session
        self.request(charger_id, count)
        self.manager.evaluate(dt_util.utcnow())
