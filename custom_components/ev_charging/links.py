# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Links between devices: a car, its charger, the running session and devices of other integrations.

Home Assistant shows them on the pages of the devices, as connected and linked devices.
"""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr

from .const import DOMAIN, GUEST_ID
from .holders import guest_chargers, holder_of, shown_session_of
from .manager import ChargingManager

DEVICE = "homeassistant://config/devices/device/"
SEVERAL = f"homeassistant://config/integrations/integration/{DOMAIN}"


def main_device(hass: HomeAssistant, device_id: str | None) -> dr.DeviceEntry | None:
    """Return a device, or the one that it is a part of; only such can be linked with others."""
    registry = dr.async_get(hass)
    if not device_id or (device := registry.async_get(device_id, include_composite_devices=False)) is None:
        return None
    if isinstance(device, dr.ChildDeviceEntry):
        return registry.async_get(device.parent_device_id, include_child_devices=False)
    return device


def is_own(device: dr.DeviceEntry) -> bool:
    """Return whether a device belongs to this integration."""
    return any(identifier[0] == DOMAIN for identifier in device.identifiers)


class Links:
    """Keep the links up to date. The registry is written only when a link changes."""

    def __init__(self, hass: HomeAssistant, manager: ChargingManager) -> None:
        """Remember the manager."""
        self._hass = hass
        self._manager = manager

    @callback
    def update(self) -> None:
        """Write links that are not right."""
        self._link_sources()
        self._link_integration()
        for identifier, target in self._connections().items():
            if (device := self._device(identifier)) is None:
                continue
            via = self._device(target) if target else None
            # Older versions led to the session by a button here.
            wanted: dict[str, Any] = {"via_device_id": via.id if via else None, "configuration_url": None}
            changes = {key: value for key, value in wanted.items() if getattr(device, key) != value}
            if changes:
                dr.async_get(self._hass).async_update_device(device.id, **changes)

    def _connections(self) -> dict[str, str | None]:
        """Return what every device is connected to, so that a car, its charger and the session are all linked.

        A device can be connected to only one other, but its page shows links of both directions. Three
        devices in a circle therefore each show the other two. Only one step is ever followed.
        """
        manager = self._manager
        links: dict[str, str | None] = {}
        for holder in manager.holders.values():
            links[holder.identifier[1]] = holder.id
        at_charger = any(holder.charger for holder in manager.holders.values())
        at_car = any(holder.at_car for holder in manager.holders.values())
        pairs = self._pairs()
        for charger_id in manager.chargers:
            if at_charger and not at_car:
                links[charger_id] = next((car for car, charger in pairs if charger == charger_id), None)
            else:
                links[charger_id] = self._session_elsewhere(charger_id)
        for car_id in (*manager.cars, *([GUEST_ID] if manager.guests_allowed else [])):
            if at_charger and not at_car:
                links[car_id] = self._session_elsewhere(car_id)
            else:
                chargers = [charger for car, charger in pairs if car == car_id]
                running = shown_session_of(manager, car_id)
                if running and running.charger_id in chargers:
                    chargers = [running.charger_id]
                # Without a session it is not known which of more guests to choose.
                links[car_id] = chargers[0] if len(chargers) == 1 else None
        return links

    def _pairs(self) -> list[tuple[str, str]]:
        """Return cars and the guest with their chargers."""
        manager = self._manager
        guests = guest_chargers(manager)
        return [
            (car_id, charger_id)
            for charger_id in manager.chargers
            if (car_id := GUEST_ID if charger_id in guests else manager.assigned_car(charger_id))
        ]

    def _session_elsewhere(self, owner_id: str) -> str | None:
        """Return the device with the running session of an owner that has none of its own."""
        if (
            owner_id in self._manager.holders
            or (session := shown_session_of(self._manager, owner_id)) is None
        ):
            return None
        holder = holder_of(self._manager, session)
        return holder.identifier[1] if holder else None

    def _link_integration(self) -> None:
        """Lead from the device of the integration to the running session."""
        if (device := self._device(self._manager.entry.entry_id)) is None:
            return
        url = None
        running = list(self._manager.sessions.values()) or self._manager.closing.finishing
        if len(running) > 1:
            url = SEVERAL
        elif running and (holder := holder_of(self._manager, running[0])):
            session = self._device(holder.identifier[1])
            url = f"{DEVICE}{session.id}" if session else None
        if device.configuration_url != url:
            dr.async_get(self._hass).async_update_device(device.id, configuration_url=url)

    def _link_sources(self) -> None:
        """Link cars and chargers with the devices that their entities come from.

        Home Assistant links devices of different integrations that share an identifier. Nothing is
        written to the other device, and the link ends together with the shared identifiers.
        """
        registry = dr.async_get(self._hass)
        used: set[str] = set()
        for item in (*self._manager.cars.values(), *self._manager.chargers.values()):
            if (own := self._device(item.id)) is None:
                continue
            source = main_device(self._hass, item.source_device)
            if source and (is_own(source) or source.id in used):
                source = None
            identifiers, connections = {(DOMAIN, item.id)}, set()
            if source:
                used.add(source.id)
                identifiers |= source.identifiers
                # Addresses are shared only when there is nothing else to recognize the device by.
                connections |= set() if source.identifiers else source.connections
            wanted: dict[str, Any] = {
                "identifiers": identifiers,
                "connections": connections,
                "manufacturer": source.manufacturer if source else None,
                "model": source.model if source else None,
            }
            changes = {key: value for key, value in wanted.items() if getattr(own, key) != value}
            for key in ("identifiers", "connections"):
                if key in changes:
                    changes[f"new_{key}"] = changes.pop(key)
            if changes:
                registry.async_update_device(own.id, **changes)

    def _device(self, identifier: str) -> dr.DeviceEntry | None:
        return dr.async_get(self._hass).async_get_device_by_identifier(
            (DOMAIN, identifier), self._manager.entry.entry_id
        )
