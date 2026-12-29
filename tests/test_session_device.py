# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Values of the running session have a device of their own."""

from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
import pytest

from custom_components.ev_charging.const import SESSION_KEYS

from .conftest import car, charger


def _device(hass, world, identifier):
    return dr.async_get(hass).async_get_device_by_identifier(
        ("ev_charging", identifier), world.entry.entry_id
    )


def _group(world):
    return next(s for s in world.entry.subentries.values() if s.subentry_type == "sessions")


@pytest.mark.parametrize("version", ["0.5", "0.6.0"])
async def test_entities_move_and_keep_identity(hass, world, caplog, version):
    """Put everything where older versions had it, then load again."""
    caplog.set_level("WARNING")
    await world.setup(car(), charger())
    entities, devices = er.async_get(hass), dr.async_get(hass)
    entry_id, box = world.entry.entry_id, world.id("A")
    count = len(entities.entities)
    old, new = _device(hass, world, box), _device(hass, world, f"{box}_session")
    assert new.name == "A charging session" and new.config_subentry_id == _group(world).subentry_id
    assert _group(world).title == "Charging sessions"
    moved = er.async_entries_for_device(entities, new.id)
    moved = [entity for entity in moved if entity.domain == "sensor"]
    assert {e.unique_id.removeprefix(f"{box}_") for e in moved} == set(SESSION_KEYS)

    garage = ar.async_get(hass).async_create("Garage")
    devices.async_update_device(old.id, area_id=garage.id)
    assert await hass.config_entries.async_unload(entry_id)
    ids = {}
    for entity in moved:
        key = entity.unique_id.removeprefix(f"{box}_")
        ids[key] = f"sensor.my_{key}"
        entities.async_update_entity(
            entity.entity_id,
            device_id=old.id,
            config_subentry_id=box,
            new_entity_id=ids[key],
            name=f"My {key}",
        )
    devices.async_remove_device(new.id)
    # The registry would restore the removed device; older versions never had it.
    devices._deleted_devices.clear()
    hass.config_entries.async_remove_subentry(world.entry, _group(world).subentry_id)
    if version == "0.6.0":
        new = devices.async_get_or_create(
            config_entry_id=entry_id,
            config_subentry_id=box,
            identifiers={("ev_charging", f"{box}_session")},
        )
        devices.async_update_device(new.id, area_id=garage.id, name_by_user="Mine")
        for entity_id in ids.values():
            entities.async_update_entity(entity_id, device_id=new.id)

    for _ in range(2):  # the second load changes nothing
        assert await hass.config_entries.async_setup(entry_id)
        await world.settle()
        device = _device(hass, world, f"{box}_session")
        assert device.config_subentry_id == _group(world).subentry_id
        assert device.area_id == garage.id and len(entities.entities) == count
        if version == "0.6.0":
            assert device.id == new.id and device.name_by_user == "Mine"
        for key, entity_id in ids.items():
            entry = entities.async_get(entity_id)
            assert entry.unique_id == f"{box}_{key}" and entry.name == f"My {key}"
            assert entry.device_id == device.id
            assert entry.config_subentry_id == _group(world).subentry_id
            assert hass.states.get(entity_id)
        assert await hass.config_entries.async_unload(entry_id)
    assert "different config subentry" not in caplog.text

    # Either device can be chosen in an action.
    assert await hass.config_entries.async_setup(entry_id)
    for service in world._services:
        hass.services.async_register(*service)
    await world.plug()
    await world.act("start_charging", charger=device.id)
    assert world.session()


async def test_group_follows_chargers(hass, world):
    world.add_charger("b")
    await world.setup(car(), charger(), charger("B"))
    first, second = world.id("A"), world.id("B")
    hass.config_entries.async_remove_subentry(world.entry, first)
    await world.settle()
    assert _device(hass, world, f"{first}_session") is None
    assert _device(hass, world, f"{second}_session")
    # A group deleted by hand comes back.
    hass.config_entries.async_remove_subentry(world.entry, _group(world).subentry_id)
    await world.settle()
    assert _device(hass, world, f"{second}_session").config_subentry_id == _group(world).subentry_id
    hass.config_entries.async_remove_subentry(world.entry, second)
    await world.settle()
    assert not [s for s in world.entry.subentries.values() if s.subentry_type == "sessions"]
