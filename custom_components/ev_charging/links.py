# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Links between devices: to the running session and to devices of other integrations.

Home Assistant shows them on the pages of the devices, as connected and linked devices and as a button.
"""

from __future__ import annotations

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr

from .const import DOMAIN, GUEST_ID
from .holders import holder_of, session_of
from .manager import ChargingManager
from .models import Session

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
    def attach(self) -> None:
        """Connect devices with sessions to their owners; both pages then show the other device."""
        registry = dr.async_get(self._hass)
        for holder in self._manager.holders.values():
            owner, session = self._device(holder.id), self._device(holder.identifier[1])
            if owner and session and session.via_device_id != owner.id:
                registry.async_update_device(session.id, via_device_id=owner.id)

    @callback
    def update(self) -> None:
        """Write links that are not right."""
        registry = dr.async_get(self._hass)
        entry_id = self._manager.entry.entry_id
        self._link_sources()
        for identifier, session_id in self._sessions().items():
            if (device := self._device(identifier)) is None:
                continue
            url = f"{DEVICE}{session_id}" if session_id and session_id != SEVERAL else session_id
            if device.configuration_url != url:
                registry.async_update_device(device.id, configuration_url=url)
            # A device can be connected to only one other. The session already is to its owner, so the
            # other side is connected to the session. The integration itself belongs to neither.
            via = None if identifier == entry_id else session_id
            if device.via_device_id != via:
                registry.async_update_device(device.id, via_device_id=via)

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
            wanted = {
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

    def _sessions(self) -> dict[str, str | None]:
        """Return the device with the running session for every device that should lead to it."""
        manager = self._manager
        owners = [*manager.cars, *manager.chargers, *([GUEST_ID] if manager.guests else [])]
        sessions: dict[str, str | None] = {}
        for owner_id in owners:
            session = session_of(manager, owner_id)
            # A device with a session of its own is connected to it permanently.
            own = owner_id in manager.holders
            sessions[owner_id] = self._shown_at(session) if session and not own else None
        running = list(manager.sessions.values())
        sessions[manager.entry.entry_id] = SEVERAL if len(running) > 1 else self._shown_at(*running)
        return sessions

    def _shown_at(self, session: Session | None = None) -> str | None:
        if session is None or (holder := holder_of(self._manager, session)) is None:
            return None
        device = self._device(holder.identifier[1])
        return device.id if device else None
