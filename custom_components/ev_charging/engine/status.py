# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""What chargers, cars and the guest are doing, in one word for the user."""

from __future__ import annotations

from ..const import GUEST_ID, SessionState
from ..holders import session_of, shown_session_of
from ..session import Session
from .part import Part


class Status(Part):
    """Tell the status."""

    def stopping(self, charger_id: str) -> bool:
        """Return whether charging has ended here and the car or the charger has not confirmed it yet."""
        return charger_id in self.store.stopping or charger_id in self.store.car_stop

    def of_charger(self, charger_id: str) -> str:
        """Return state of a charger for the user."""
        if session := self.sessions.get(charger_id):
            return session.state.value
        rt = self.charger_rt[charger_id]
        if self.stopping(charger_id):
            return "stopping"
        if rt.fault_since:
            return "fault"
        if self.manager.closing.stopping_at(charger_id) or (
            self.manager.closing.finishing_at(charger_id) and rt.connected is not False
        ):
            return "stopping"
        return "connected" if rt.connected else "idle"

    def of_car(self, car_id: str) -> str | None:
        """Return what a car is doing."""
        rt, charger_id = self.car_rt[car_id], self.manager.car_charger(car_id)
        if session := self.manager.car_session(car_id):
            return session.state.value
        if rt.fault_since:
            return "fault"
        finishing = shown_session_of(self.manager, car_id)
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

    def of_guest(self) -> str | None:
        """Return what the guest is doing."""
        if session := session_of(self.manager, GUEST_ID):
            return session.state.value
        finishing = shown_session_of(self.manager, GUEST_ID)
        connected = [key for key in self.chargers if self.manager.guests.connected_to(key)]
        if finishing and (
            finishing.state is SessionState.STOPPING
            or self.charger_rt[finishing.charger_id].connected is not False
        ):
            return "stopping"
        if not connected:
            return "disconnected"
        return "stopping" if self.store.stopping.intersection(connected) else "connected"

    def car_name(self, session: Session) -> str | None:
        """Return the car of a session, or the translated word for a guest."""
        if car := self.cars.get(session.car_id or ""):
            return car.name
        return self.manager.notifier.guest_name if self.manager.guests.is_guest(session) else None
