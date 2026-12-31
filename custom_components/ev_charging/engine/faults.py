# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Faults of cars and chargers, including those retained until they are cleared."""

from __future__ import annotations

from datetime import datetime

from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import callback
from homeassistant.util import dt as dt_util

from .. import readings
from ..const import EndReason
from ..errors import user_error
from ..models import Device
from .part import Part


class Faults(Part):
    """Know which faults prevent charging."""

    def preventing(self, charger_id: str, car_id: str | None) -> tuple[EndReason, datetime] | None:
        """Return a fault that prevents charging and since when it lasts."""
        if since := self.charger_rt[charger_id].fault_since:
            return EndReason.FAULT, since
        if car_id and (since := self.car_rt[car_id].fault_since):
            return EndReason.CAR_FAULT, since
        return None

    def since(self, device_id: str) -> datetime | None:
        """Return since when a car or charger reports a fault."""
        rt = self.charger_rt.get(device_id) or self.car_rt[device_id]
        return rt.fault_since

    def check(self, charger_id: str, car_id: str | None) -> None:
        """Refuse a request while a fault prevents charging."""
        if fault := self.preventing(charger_id, car_id):
            raise user_error(
                "device_fault",
                device=self.chargers[charger_id].name
                if fault[0] is EndReason.FAULT
                else self.cars[car_id or ""].name,
            )

    def observe(
        self, device: Device, since: datetime | None, unplugged: datetime | None, now: datetime
    ) -> datetime | None:
        """Return since when a device has a fault, also one that its entity no longer reports."""
        if (faults := readings.fault_states(self.hass, device)) is not None:
            since = (since or now) if faults else None
        held = self.store.held_faults.get(device.id)
        returned = self._returned(device)
        if not device.retains_faults:
            if held:
                self._release(device.id)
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
                self._release(device.id)
                return since
            # Disconnecting the cable ends a fault that came before it.
            if faults is not None and unplugged and began and unplugged > began:
                self._release(device.id)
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

    def _release(self, device_id: str) -> None:
        """Forget a retained fault."""
        if self.store.held_faults.pop(device_id, None):
            self.store.save()

    @callback
    def async_clear(self, device_id: str) -> None:
        """Clear a retained fault on user's request; one that still lasts comes back at once."""
        self._release(device_id)
        rt = self.charger_rt.get(device_id) or self.car_rt[device_id]
        rt.fault_since = None
        self.manager.evaluate(dt_util.utcnow())
