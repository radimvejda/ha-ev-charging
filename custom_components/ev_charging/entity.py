# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Base entities."""

from __future__ import annotations

from homeassistant.core import callback
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity

from .const import DOMAIN, GUEST_ID, SESSION_SUFFIX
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


class SessionEntity(EVEntity):
    """Entity about charging on a charger, whichever car it is and whoever started it.

    Home Assistant keeps entities permanently, so there is one device for all sessions of a charger.
    """

    def __init__(self, manager: ChargingManager, charger: Charger, key: str) -> None:
        """Set identity."""
        super().__init__(manager, charger, key)
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{charger.id}{SESSION_SUFFIX}")},
            translation_key="session",
            translation_placeholders={"charger": charger.name},
            entry_type=DeviceEntryType.SERVICE,
        )
        # Used only when the device is created: it belongs to the same place as the charger.
        device = dr.async_get(manager.hass).async_get_device_by_identifier(
            (DOMAIN, charger.id), manager.entry.entry_id
        )
        if device and device.area_id and (area := ar.async_get(manager.hass).async_get_area(device.area_id)):
            self._attr_device_info["suggested_area"] = area.name
