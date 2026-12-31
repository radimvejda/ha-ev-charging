# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""EV Charging: cars, chargers and charging sessions built on entities of other integrations."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.typing import ConfigType

from .const import DOMAIN, PLATFORMS, SIGNAL_UPDATE
from .links import Links
from .manager import ChargingManager
from .migration import async_migrate
from .registry import async_prepare
from .services import async_setup_services

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type EVChargingConfigEntry = ConfigEntry[ChargingManager]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register actions."""
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: EVChargingConfigEntry) -> bool:
    """Start the manager."""
    manager = ChargingManager(hass, entry)
    await manager.async_start()
    entry.runtime_data = manager
    await async_prepare(hass, manager)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    links = Links(hass, manager)
    entry.async_on_unload(async_dispatcher_connect(hass, SIGNAL_UPDATE, links.update))
    links.update()
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    return True


async def _async_reload(hass: HomeAssistant, entry: EVChargingConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: EVChargingConfigEntry) -> bool:
    """Stop the manager; running sessions stay stored and continue after a reload."""
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    await entry.runtime_data.async_stop()
    return True


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Convert settings of older versions."""
    return await async_migrate(hass, entry)
