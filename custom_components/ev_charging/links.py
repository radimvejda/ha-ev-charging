# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Links from devices to the running session.

Home Assistant shows them as a button on the page of the device.
"""

from __future__ import annotations

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr

from .const import DOMAIN, GUEST_ID
from .holders import holder_of, session_of
from .manager import ChargingManager
from .models import Session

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
        """Connect devices with sessions to their owners; both pages then show the other device."""
        for holder in self._manager.holders.values():
            owner, session = self._device(holder.id), self._device(holder.identifier[1])
            if owner and session and session.via_device_id != owner.id:
                dr.async_get(self._hass).async_update_device(session.id, via_device_id=owner.id)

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
        owners = [*manager.cars, *manager.chargers, *([GUEST_ID] if manager.guests else [])]
        links: dict[str, str | None] = {}
        for owner_id in owners:
            session = session_of(manager, owner_id)
            # A device with a session of its own is connected to it permanently.
            links[owner_id] = self._link(session) if session and owner_id not in manager.holders else None
        running = list(manager.sessions.values())
        links[manager.entry.entry_id] = SEVERAL if len(running) > 1 else self._link(*running)
        return links

    def _link(self, session: Session | None = None) -> str | None:
        if session is None or (holder := holder_of(self._manager, session)) is None:
            return None
        device = self._device(holder.identifier[1])
        return f"homeassistant://config/devices/device/{device.id}" if device else None
