# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Automatic charging: start sessions by the modes of a car, follow their targets and end them in time.

Old data of a car never prevent an attempt. The car is asked first, and when it does not answer, the charger
decides: charging starts when its cable may be connected, and ends by the data that come later.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import logging
from typing import Any

from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util

from .. import readings
from ..const import (
    AUTOMATIC_CHECK,
    AUTOMATIC_RETRY,
    AUTOMATIC_UNSEEN,
    AUTOMATIC_WAIT,
    TELEMETRY_STALE,
    AtEnd,
    AutomaticStatus,
    EndReason,
    SessionState,
)
from ..models import Car, Charger
from ..modes import Mode
from ..session import Session
from .part import Part

_LOGGER = logging.getLogger(__name__)

# Somebody did not want charging to go on.
BY_HAND = (EndReason.STOPPED, EndReason.SWITCHED_OFF)
# Another start would end in the same way.
BY_ITSELF = (EndReason.COMPLETE, EndReason.IDLE, EndReason.TIME_LIMIT, EndReason.TARGET_ESTIMATED)
# Nothing prevents another start once it is needed.
IN_ORDER = (
    EndReason.TARGET_REACHED,
    EndReason.TARGET_ENERGY,
    EndReason.DISCONNECTED,
    EndReason.CAR_CHANGED,
    EndReason.INTERVAL_END,
)


@dataclass(frozen=True)
class Place:
    """Where a car is. The cable is None when nothing tells about it, the charger when it is not clear."""

    cable: bool | None
    charger_id: str | None = None


class Automatic(Part):
    """Charge cars by their modes."""

    def enabled(self, car_id: str) -> bool:
        """Return whether automatic charging of a car is turned on."""
        return car_id not in self.store.automatic_off

    @callback
    def async_enable(self, car_id: str, enabled: bool) -> None:
        """Turn automatic charging of a car on or off. Turning it on also forgets why modes were waiting."""
        if enabled:
            self.store.automatic_off.discard(car_id)
            self.store.automatic.pop(car_id, None)
        else:
            self.store.automatic_off.add(car_id)
            self.car_rt[car_id].asking_since = None
        self.store.save()
        self.manager.evaluate(dt_util.utcnow())

    def next_attempt(self, car_id: str) -> datetime | None:
        """Return when a start that did not work is repeated."""
        if self.car_rt[car_id].automatic_status is not AutomaticStatus.WAITING_RETRY:
            return None
        tried = self._time(car_id, "tried")
        return tried + AUTOMATIC_RETRY if tried else None

    def update(self, car_id: str, now: datetime) -> None:
        """Do what the modes of a car need now."""
        car = self.cars[car_id]
        if not car.modes:
            return
        place = self._place(car, now)
        self._release(car, place, now)
        self.car_rt[car_id].automatic_status = self._step(car, place, now)

    def _record(self, car_id: str) -> dict[str, Any]:
        """Return what is remembered about attempts and about modes that wait."""
        record = self.store.automatic.setdefault(car_id, {})
        record.setdefault("held", {})
        return record

    def _time(self, car_id: str, key: str) -> datetime | None:
        return dt_util.parse_datetime(self._record(car_id).get(key) or "")

    # Where the car is

    def _fresh(self, car: Car, now: datetime, since: datetime | None = None) -> bool:
        """Return whether data of a car are recent, or were sent after something happened."""
        sent = readings.telemetry_time(self.hass, car)
        return sent is not None and (now - sent < TELEMETRY_STALE or (since is not None and sent >= since))

    def _ruled_out(self, car: Car, charger: Charger, now: datetime) -> bool:
        """Return whether fresh data say that the car is not connected here. Old ones say nothing."""
        if not self._fresh(car, now, self.charger_rt[charger.id].connected_at):
            return False
        return self.car_rt[car.id].plugged is False or readings.car_away(self.hass, car, charger)

    def _place(self, car: Car, now: datetime) -> Place:
        """Return where a car is, also when it has not been matched with a charger."""
        if charger_id := self.manager.car_charger(car.id):
            if self.manager.observer.disconnected(charger_id, now):
                return Place(False)
            connected = readings.charger_connected(self.hass, self.chargers[charger_id])
            return Place(None if connected is False else connected, charger_id)
        free = [
            charger
            for charger in self.chargers.values()
            if charger.id not in self.store.assignments
            and charger.id not in self.sessions
            and (charger.can_start or car.has("start_button"))
        ]
        cables = {charger.id: readings.charger_connected(self.hass, charger) for charger in free}
        possible = [
            charger
            for charger in free
            if cables[charger.id] is not False and not self._ruled_out(car, charger, now)
        ]
        if not possible:
            return Place(False if free else None)
        if connected_here := [charger for charger in possible if cables[charger.id]]:
            possible = connected_here
        cable = True if connected_here else None
        others = [other for other in self.manager.unassigned_cars() if other != car.id]
        alone = len(self.cars) == 1 or (
            self.car_rt[car.id].plugged is True
            and self._fresh(car, now)
            and not any(self.car_rt[other].plugged for other in others)
        )
        return Place(cable, possible[0].id if alone and len(possible) == 1 else None)

    def _available(self, charger: Charger) -> bool:
        """Return whether the charger tells what it should, which it does not right after a start."""
        if charger.has("connection") and readings.charger_connected(self.hass, charger) is None:
            return False
        return not charger.has("switch") or readings.charger_enabled(self.hass, charger) is not None

    # Modes that wait

    def _hold(self, car_id: str, mode: Mode, why: AutomaticStatus, now: datetime) -> None:
        """Let a mode wait for its next interval, or for another connection of the cable."""
        window = mode.window(now) if mode.timed else None
        self._record(car_id)["held"][mode.id] = {
            "why": why.value,
            "since": now.isoformat(),
            "window": window.isoformat() if window else None,
        }
        self.store.save()

    def unplugged(self, car_id: str) -> None:
        """Start again with the next connection. Only an interval stopped by hand waits for the next one."""
        if (record := self.store.automatic.get(car_id)) is None:
            return
        held = {
            key: item
            for key, item in record.get("held", {}).items()
            if item["window"] and item["why"] == AutomaticStatus.STOPPED
        }
        if held:
            self.store.automatic[car_id] = {"held": held}
        else:
            del self.store.automatic[car_id]
        if held != record.get("held") or "tried" in record or "asked" in record:
            self.store.save()

    def _release(self, car: Car, place: Place, now: datetime) -> None:
        """Forget modes whose reason to wait is over."""
        if (record := self.store.automatic.get(car.id)) is None:
            return
        rt, held = self.car_rt[car.id], record.setdefault("held", {})
        modes = {mode.id: mode for mode in car.modes}
        for key, item in list(held.items()):
            since = dt_util.parse_datetime(item["since"]) or now
            mode = modes.get(key)
            window = mode.window(now) if mode else None
            if mode and mode.timed:
                over = window is None or window.isoformat() != item["window"]
            else:
                # Without any report of the cable, nothing tells that it was connected again.
                over = mode is None or (place.cable is None and now - since >= AUTOMATIC_UNSEEN)
            if over:
                del held[key]
                self.store.save()
        if self.manager.car_session(car.id):
            return
        known = [at for key in ("tried", "asked") if (at := self._time(car.id, key))]
        known += [at for item in held.values() if (at := dt_util.parse_datetime(item["since"]))]
        if place.cable is False or (rt.unplugged_at and known and rt.unplugged_at > max(known)):
            self.unplugged(car.id)

    def session_ended(self, session: Session, now: datetime) -> None:
        """Decide whether modes of the car may start charging again."""
        car = self.cars.get(session.car_id or "")
        if car is None or not car.modes:
            return
        reason, record = session.progress.end_reason, self._record(car.id)
        # The car may have been asleep or not reachable, so it is tried again.
        not_begun = session.progress.charging_started is None
        if reason in IN_ORDER:
            record.pop("tried", None)
        else:
            record["tried"] = (session.created if not_begun else now).isoformat()
        for mode in car.modes:
            if mode.window(now) is None:
                continue
            if reason in BY_HAND:
                self._hold(car.id, mode, AutomaticStatus.STOPPED, now)
            elif reason in BY_ITSELF and not not_begun:
                self._hold(car.id, mode, AutomaticStatus.ENDED, now)
            elif reason is EndReason.TARGET_REACHED and mode.timed and mode.id in session.automatic:
                self._hold(car.id, mode, AutomaticStatus.TARGET_MET, now)
        self.store.save()

    # Decisions

    def _step(self, car: Car, place: Place, now: datetime) -> AutomaticStatus:
        """Start charging when it is needed and possible. Return what the car waits for."""
        rt = self.car_rt[car.id]
        if session := self.manager.car_session(car.id):
            rt.asking_since = None
            return self._follow(session, car, now)
        if not self.enabled(car.id):
            return AutomaticStatus.OFF
        if rt.automatic_starting:
            return AutomaticStatus.ASKING
        active = [mode for mode in car.modes if mode.window(now)]
        held = self._record(car.id)["held"]
        targets = {
            mode: target
            for mode in active
            if mode.id not in held and (target := self.manager.goals.of_mode(mode)) is not None
        }
        if status := self._nothing_to_do(active, held, targets, place):
            rt.asking_since = None
            return status
        # An empty battery is good enough for such a target.
        targets = {mode: target for mode, target in targets.items() if target > mode.reserve}
        if not targets:
            return AutomaticStatus.TARGET_MET
        charger = self.chargers.get(place.charger_id or "")
        if charger and readings.charger_connected(self.hass, charger) is False:
            return AutomaticStatus.WAITING_CABLE  # not long enough to believe that it was disconnected
        if not self.hass.is_running or (charger and not self._available(charger)):
            return AutomaticStatus.CHARGER_UNAVAILABLE
        if charger and self.manager.closing.stopping_at(charger.id):
            return AutomaticStatus.CHARGING
        if charger and self.manager.faults.preventing(charger.id, car.id):
            self._record(car.id)["tried"] = now.isoformat()
            return AutomaticStatus.FAULT

        recent = self._recent(car, charger, any(mode.timed for mode in targets), now)
        if self._ask(car, recent and charger is not None, targets, now):
            return AutomaticStatus.ASKING
        if charger is None:
            return AutomaticStatus.CAR_UNKNOWN if place.cable else AutomaticStatus.WAITING_CABLE
        soc = self._soc(car, charger, now) if not recent else self._number(car)
        if soc is None and not rt.not_answered:
            return AutomaticStatus.WAITING_RETRY  # asked before a restart
        needed = {
            mode: target for mode, target in targets.items() if soc is None or soc < target - mode.reserve
        }
        if not needed:
            for mode in targets:
                if recent and mode.timed:
                    self._hold(car.id, mode, AutomaticStatus.TARGET_MET, now)
            return AutomaticStatus.TARGET_MET
        if not self._due(car.id, "tried", AUTOMATIC_RETRY, needed, now):
            return AutomaticStatus.WAITING_RETRY
        self._record(car.id)["tried"] = now.isoformat()
        self.store.save()
        rt.automatic_starting = True
        self.manager.commands.run(
            self._start(car, charger.id, {mode.id: target for mode, target in needed.items()}),
            f"charge {car.name} automatically",
        )
        return AutomaticStatus.ASKING

    @staticmethod
    def _nothing_to_do(
        active: list[Mode], held: dict[str, Any], targets: dict[Mode, float], place: Place
    ) -> AutomaticStatus | None:
        """Return why no mode can start charging now, None when one can."""
        if not active:
            return AutomaticStatus.WAITING_TIME
        if not targets:
            reasons = {held[mode.id]["why"] for mode in active if mode.id in held}
            return next(
                (
                    status
                    for status in (
                        AutomaticStatus.STOPPED,
                        AutomaticStatus.ENDED,
                        AutomaticStatus.TARGET_MET,
                    )
                    if status in reasons
                ),
                AutomaticStatus.NO_TARGET,
            )
        return AutomaticStatus.WAITING_CABLE if place.cable is False else None

    def _due(
        self, car_id: str, key: str, every: timedelta, targets: dict[Mode, float], now: datetime
    ) -> bool:
        """Return whether something can be repeated: after a while, or in an interval that began since then."""
        if (last := self._time(car_id, key)) is None or now - last >= every:
            return True
        return any(mode.timed and (window := mode.window(now)) and window > last for mode in targets)

    def _number(self, car: Car) -> float | None:
        return readings.number(self.hass, car.entities.get("soc"))

    def _connected_since(self, charger: Charger) -> datetime | None:
        """Return when the cable was connected, or when the car was matched if a restart came since then."""
        assignment = self.store.assignments.get(charger.id) or {}
        return self.charger_rt[charger.id].connected_at or dt_util.parse_datetime(
            assignment.get("since") or ""
        )

    def _recent(self, car: Car, charger: Charger | None, timed: bool, now: datetime) -> bool:
        """Return whether the state of charge is good enough to decide without asking the car.

        A continuous mode would ask all the time, so data of a connected car are enough for it for longer.
        """
        sent = readings.telemetry_time(self.hass, car)
        if sent is None or self._number(car) is None:
            return False
        if now - sent < TELEMETRY_STALE:
            return True
        since = self._connected_since(charger) if charger else None
        return not timed and since is not None and sent >= since and now - sent < AUTOMATIC_CHECK

    def _soc(self, car: Car, charger: Charger, now: datetime) -> float | None:
        """Return the state of charge when the car cannot have been driven since it was sent."""
        since = self._connected_since(charger)
        return self._number(car) if self._fresh(car, now, since) else None

    def _ask(self, car: Car, enough: bool, targets: dict[Mode, float], now: datetime) -> bool:
        """Ask the car when its data are old or its charger is not known. Return whether to wait for it."""
        rt = self.car_rt[car.id]
        if enough:
            rt.asking_since, rt.not_answered = None, False
            return False
        if rt.asking_since is None:
            every = AUTOMATIC_RETRY if any(mode.timed for mode in targets) else AUTOMATIC_CHECK
            if not self._due(car.id, "asked", every, targets, now):
                return False
            self._record(car.id)["asked"] = now.isoformat()
            self.store.save()
            rt.not_answered = not car.has("force_poll")
            if rt.not_answered:
                return False
            rt.asking_since = now
            self.manager.telemetry.poll(car.id, now, force=True)
            return True
        if now - rt.asking_since < min(car.response, AUTOMATIC_WAIT):
            return True
        rt.asking_since, rt.not_answered = None, True
        return False

    async def _start(self, car: Car, charger_id: str, targets: dict[str, float]) -> None:
        """Start a session for the highest of the targets."""
        assigned = self.manager.assigned_car(charger_id) == car.id
        try:
            await self.manager.actions.async_start(
                charger_id, None if assigned else car.id, max(targets.values()), automatic=targets
            )
        except HomeAssistantError as err:
            _LOGGER.info("Automatic charging of %s has not started: %s", car.name, err)
        finally:
            self.car_rt[car.id].automatic_starting = False
            self.manager.evaluate(dt_util.utcnow())

    def _follow(self, session: Session, car: Car, now: datetime) -> AutomaticStatus:
        """Keep the target of a session started here, and end it when its interval is over."""
        if session.automatic and session.target_soc != session.automatic_target:
            session.automatic = {}  # somebody has chosen another target
            self.store.save()
        if not session.automatic:
            return AutomaticStatus.OTHER_SESSION
        if session.state is SessionState.PREPARING or not self.enabled(car.id):
            return AutomaticStatus.CHARGING
        kept, held = dict(session.automatic), self._record(car.id)["held"]
        soc = self.manager.results.soc(session)
        for mode in car.modes:
            target = self.manager.goals.of_mode(mode)
            if mode.window(now) is None:
                # Charging that has not even begun does not go on after the interval.
                if mode.timed and (mode.at_end is AtEnd.STOP or session.progress.charging_started is None):
                    kept.pop(mode.id, None)
            elif target is not None and (
                mode.id in kept or (mode.id not in held and (soc is None or soc < target - mode.reserve))
            ):
                kept[mode.id] = target
        if not kept:
            if self.manager.lifecycle.request_stop(session, EndReason.INTERVAL_END, now):
                return AutomaticStatus.WAITING_TIME
            return AutomaticStatus.CHARGING
        if kept != session.automatic:
            session.automatic = kept
            session.target_soc = session.automatic_target = max(kept.values())
            self.store.save()
        return AutomaticStatus.CHARGING
