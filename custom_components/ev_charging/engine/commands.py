# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Commands to the entities of cars and chargers."""

from __future__ import annotations

from collections.abc import Coroutine
from datetime import datetime
import logging
from typing import Any

from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util

from .. import readings
from ..const import CAR_START_DELAY, COMMAND_RETRY, DOMAIN, RUNNING
from ..models import Car, Charger
from ..session import Session
from . import issues
from .part import Part

_LOGGER = logging.getLogger(__name__)


class Commands(Part):
    """Call actions of Home Assistant and repeat turning off until it is confirmed."""

    def run(self, coro: Coroutine[Any, Any, object], what: str) -> None:
        """Run a command in the background. A failure is logged and the next pass sees that nothing changed."""

        async def guarded() -> None:
            try:
                await coro
            except HomeAssistantError as err:
                _LOGGER.warning("Could not %s: %s", what, err)
            except Exception:
                _LOGGER.exception("Could not %s", what)

        self.manager.entry.async_create_background_task(self.hass, guarded(), f"{DOMAIN} {what}")

    async def press(self, entity_id: str) -> None:
        """Press a button, or turn on a script or a switch used as one."""
        domain = entity_id.split(".", 1)[0]
        service = "turn_on" if domain in ("script", "switch") else "press"
        await self.hass.services.async_call(domain, service, {"entity_id": entity_id}, blocking=True)

    def press_car(self, car: Car | None, key: str) -> None:
        """Press the start or stop button of a car, if it has one."""
        if car and car.has(key):
            what = "start" if key == "start_button" else "stop"
            self.run(self.press(car.entities[key]), f"{what} charging of {car.name}")

    async def set_enabled(self, charger_id: str, enabled: bool) -> None:
        """Turn a charger on or off by its switch or buttons."""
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
                await self.press(button)

    async def enable(self, session: Session, current: float | None) -> None:
        """Turn on the charger of a session, with the current set first."""
        if current is not None:
            await self.set_current(session.charger_id, current)
        if self.sessions.get(session.charger_id) is session and session.state in RUNNING:
            await self.set_enabled(session.charger_id, True)

    async def set_current(self, charger_id: str, current: float) -> None:
        """Write the current to the control entity."""
        entity_id = self.chargers[charger_id].entities["current_limit"]
        await self.hass.services.async_call(
            entity_id.split(".", 1)[0],
            "set_value",
            {"entity_id": entity_id, "value": current},
            blocking=True,
        )

    async def set_phases(self, charger: Charger, count: int) -> None:
        """Write the number of phases to the control entity."""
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

    def offers_power(self, charger_id: str) -> bool:
        """Return whether the car can start charging, as far as it is known."""
        return readings.charger_enabled(self.hass, self.chargers[charger_id]) is not False

    def stop_charger(self, charger_id: str, now: datetime) -> None:
        """Turn the charger off and keep trying until it is confirmed."""
        rt = self.charger_rt[charger_id]
        if not self.chargers[charger_id].can_stop:
            return
        self.store.stopping.add(charger_id)
        rt.failed_stops = 0
        rt.command_at = now
        self.store.save()
        self.run(self.set_enabled(charger_id, False), "stop charger")

    def confirm_stop(self, charger_id: str, now: datetime) -> None:
        """Turn the charger off again until it confirms it, and report a repeated failure."""
        if charger_id not in self.store.stopping:
            return
        charger, rt = self.chargers[charger_id], self.charger_rt[charger_id]
        enabled = readings.charger_enabled(self.hass, charger)
        if enabled is False or (not charger.has("switch") and rt.charging is not True):
            self.store.stopping.discard(charger_id)
            self.store.owned.discard(charger_id)
            self.store.save()
            issues.clear(self.hass, charger_id, "stop_failed")
            return
        if rt.command_at is None or now - rt.command_at >= COMMAND_RETRY:
            rt.command_at = now
            rt.failed_stops += 1
            self.run(self.set_enabled(charger_id, False), "stop charger")
            if rt.failed_stops == 3:
                _LOGGER.error("Charger %s does not confirm that it is off", charger.name)
                issues.report(self.hass, self.chargers[charger_id], "stop_failed")

    def follow_car_stop(self, charger_id: str, now: datetime) -> None:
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
                self.stop_charger(charger_id, now)
        elif now - since >= CAR_START_DELAY:
            del self.store.car_stop[charger_id]
            self.stop_charger(charger_id, now)
        else:
            return
        self.store.save()
