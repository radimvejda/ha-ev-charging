# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Links from devices to the running session.

Home Assistant shows them as a button on the page of the device.
"""

from __future__ import annotations

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr

from .const import DOMAIN, GUEST_ID, SESSION_SUFFIX
from .manager import ChargingManager

SEVERAL = f"homeassistant://config/integrations/integration/{DOMAIN}"


class SessionLinks:
    """Keep the links up to date. The registry is written only when a link changes."""

    def __init__(self, hass: HomeAssistant, manager: ChargingManager) -> None:
        """Remember the manager."""
        self._hass = hass
        self._manager = manager
        self._written: dict[str, str | None] = {}

    @callback
    def attach(self) -> None:
        """Connect devices with sessions to their chargers; both pages then show the other device."""
        for charger_id in self._manager.chargers:
            charger, session = self._device(charger_id), self._device(f"{charger_id}{SESSION_SUFFIX}")
            if charger and session and session.via_device_id != charger.id:
                dr.async_get(self._hass).async_update_device(session.id, via_device_id=charger.id)

    @callback
    def update(self) -> None:
        """Write links that differ from the last ones."""
        for identifier, url in self._links().items():
            if identifier in self._written and self._written[identifier] == url:
                continue
            registry = dr.async_get(self._hass)
            if device := self._device(identifier):
                if device.configuration_url != url:
                    registry.async_update_device(device.id, configuration_url=url)
                self._written[identifier] = url

    def _device(self, identifier: str) -> dr.DeviceEntry | None:
        return dr.async_get(self._hass).async_get_device_by_identifier(
            (DOMAIN, identifier), self._manager.entry.entry_id
        )

    def _links(self) -> dict[str, str | None]:
        manager = self._manager
        running = list(manager.sessions)
        links: dict[str, str | None] = {}
        for car_id in manager.cars:
            links[car_id] = self._link([key for key in running if manager.sessions[key].car_id == car_id])
        if manager.guests:
            links[GUEST_ID] = self._link([key for key in running if manager.sessions[key].guest])
        links[manager.entry.entry_id] = self._link(running)
        return links

    def _link(self, charger_ids: list[str]) -> str | None:
        if len(charger_ids) > 1:
            return SEVERAL
        if not charger_ids or not (device := self._device(f"{charger_ids[0]}{SESSION_SUFFIX}")):
            return None
        return f"homeassistant://config/devices/device/{device.id}"
