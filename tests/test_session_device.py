# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Values of the running session have a device of their own."""

from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from .conftest import car, charger

MOVED = {
    "session_start",
    "session_duration",
    "start_soc",
    "current_soc",
    "session_target_soc",
    "energy_provided",
    "energy_useful",
    "efficiency",
    "power_useful",
    "energy_needed",
    "expected_end",
}


async def test_entities_move_and_keep_identity(hass, world):
    """Put everything on the charger as older versions did, then load again."""
    await world.setup(car(), charger())
    entities, devices = er.async_get(hass), dr.async_get(hass)
    entry_id, box = world.entry.entry_id, world.id("A")
    old = devices.async_get_device_by_identifier(("ev_charging", box), entry_id)
    new = devices.async_get_device_by_identifier(("ev_charging", f"{box}_session"), entry_id)
    assert new.name == "A charging"
    moved = er.async_entries_for_device(entities, new.id)
    assert {e.unique_id.removeprefix(f"{box}_") for e in moved} == MOVED

    garage = ar.async_get(hass).async_create("Garage")
    devices.async_update_device(old.id, area_id=garage.id)
    assert await hass.config_entries.async_unload(entry_id)
    count = len(entities.entities)
    ids = {}
    for key in MOVED:
        entity_id = entities.async_get_entity_id("sensor", "ev_charging", f"{box}_{key}")
        ids[key] = f"sensor.my_{key}"
        entities.async_update_entity(entity_id, device_id=old.id, new_entity_id=ids[key])
    devices.async_remove_device(new.id)
    # The registry would restore the removed device; older versions never had it.
    devices._deleted_devices.clear()
    assert len(entities.entities) == count
    assert await hass.config_entries.async_setup(entry_id)
    await world.settle()

    new = devices.async_get_device_by_identifier(("ev_charging", f"{box}_session"), entry_id)
    assert new.area_id == garage.id and len(entities.entities) == count
    for key, entity_id in ids.items():
        entry = entities.async_get(entity_id)
        assert entry.unique_id == f"{box}_{key}" and entry.device_id == new.id
        assert hass.states.get(entity_id)

    for service in world._services:
        hass.services.async_register(*service)
    # Either device can be chosen in an action.
    await world.plug()
    await world.act("start_charging", charger=new.id)
    assert world.session()
