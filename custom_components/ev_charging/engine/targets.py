# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Targets of cars and sessions."""

from __future__ import annotations

from homeassistant.core import callback
from homeassistant.util import dt as dt_util

from .. import readings
from ..const import TELEMETRY_STALE
from ..errors import charger_error, user_error
from ..session import Session
from .part import Part


class Targets(Part):
    """Know the targets and change them."""

    def of_session(self, session: Session) -> float | None:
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
        rt = self.charger_rt.get(self.manager.car_charger(car_id) or "")
        return soc if rt and rt.connected and rt.connected_at and updated >= rt.connected_at else None

    def met(self, car_id: str | None, target_soc: float | None = None) -> tuple[float, float] | None:
        """Return the state of charge and the target when there is nothing to charge.

        None also when the state of charge cannot be verified. Without another target, the one of the car applies.
        """
        if car_id is None or (soc := self._verified_soc(car_id)) is None:
            return None
        target = target_soc or self.store.targets.get(car_id) or 100
        return (soc, target) if soc >= target else None

    def check(self, car_id: str, target_soc: float | None = None) -> None:
        """Refuse a start when the car has reached the target."""
        if met := self.met(car_id, target_soc):
            raise user_error(
                "target_met",
                car=self.cars[car_id].name,
                soc=f"{met[0]:g}",
                target=f"{met[1]:g}",
            )

    @callback
    def async_set(self, charger_id: str, target_soc: float | None, target_energy: float | None) -> None:
        """Change target of the running session."""
        if (session := self.sessions.get(charger_id)) is None:
            raise charger_error("no_session", self.chargers[charger_id])
        if target_soc is not None:
            session.target_soc = target_soc
        if target_energy is not None:
            session.target_energy = target_energy or None
        self.store.save()
        self.manager.evaluate(dt_util.utcnow())

    @callback
    def async_set_for_session(self, charger_id: str, target_soc: float) -> None:
        """Change target of the running session by a slider, where a slip must not end charging."""
        session = self.sessions.get(charger_id)
        soc = self.manager.results.soc(session) if session else None
        if soc is not None and target_soc <= soc:
            raise user_error("target_too_low", soc=f"{soc:g}")
        self.async_set(charger_id, target_soc, None)

    @callback
    def async_set_for_car(self, car_id: str, target_soc: float) -> None:
        """Change the default target of a car, including its running session."""
        self.store.targets[car_id] = target_soc
        for session in self.sessions.values():
            if session.car_id == car_id:
                session.target_soc = None
        self.store.save()
        self.manager.evaluate(dt_util.utcnow())
