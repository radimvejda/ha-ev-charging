# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Base entities."""

from __future__ import annotations

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity

from .const import DOMAIN, GUEST_ID
from .manager import SIGNAL_UPDATE, ChargingManager
from .models import Car, Charger, Session


class EVEntity(Entity):
    """Entity of a car, a charger or of the whole integration."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(
        self, manager: ChargingManager, device: Car | Charger | None, key: str, guest: bool = False
    ) -> None:
        """Set identity."""
        self.manager = manager
        identifier = device.id if device else GUEST_ID if guest else manager.entry.entry_id
        self._attr_translation_key = key
        self._attr_unique_id = f"{identifier}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, identifier)},
            name=device.name if device else "EV Charging",
            entry_type=DeviceEntryType.SERVICE,
        )
        if guest:
            self._attr_device_info = DeviceInfo(
                identifiers={(DOMAIN, identifier)},
                translation_key="guest",
                entry_type=DeviceEntryType.SERVICE,
            )
        self.device_id_key = identifier

    async def async_added_to_hass(self) -> None:
        """Follow the manager."""
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL_UPDATE, self._handle_update))

    @callback
    def _handle_update(self) -> None:
        self.async_write_ha_state()

    @property
    def session(self) -> Session | None:
        """Return the running session of this charger."""
        return self.manager.sessions.get(self.device_id_key)
