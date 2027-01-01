# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Guest as a device of its own and the common setting."""

from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
import pytest

from .conftest import car, charger, fields_of, filled, open_form, send


def _guest(hass, key, domain="sensor"):
    entity_id = er.async_get(hass).async_get_entity_id(domain, "ev_charging", f"guest_{key}")
    return hass.states.get(entity_id) if entity_id else None


async def _charge_guest(world):
    await world.plug(None)
    await world.act("start_charging", charger="A", guest=True)
    await world.charge(None)
    await world.wait(600)
    world.set("sensor.a_energy", 101.5, unit_of_measurement="kWh")
    await world.settle()


async def test_guest_device(hass, world):
    m = await world.setup(car(), charger())
    device = dr.async_get(hass).async_get_device_by_identifier(("ev_charging", "guest"), world.entry.entry_id)
    assert device.name == "Guest"
    group = world.entry.subentries[device.config_subentry_id]
    assert (group.subentry_type, group.title) == ("guest", "Guest") and list(m.cars) == [world.id("ONE")]
    assert _guest(hass, "car_status").state == "disconnected"
    await _charge_guest(world)
    assert _guest(hass, "car_charger").state == "A"
    assert _guest(hass, "car_status").state == "charging"
    await world.act("stop_charging", charger="A")
    await world.pause(None)
    await world.finish()
    assert _guest(hass, "car_status").state == "connected"
    assert _guest(hass, "total_sessions").state == "1"
    assert float(_guest(hass, "total_energy_provided").state) == 1.5
    assert _guest(hass, "last_session").attributes["charger"] == "A"
    assert world.id("ONE") not in m.store.totals
    assert _guest(hass, "total_energy_useful") is None

    # Turned off: the device goes, the totals stay for later.
    entry_id = world.entry.entry_id
    hass.config_entries.async_update_entry(world.entry, options={"allow_guest": False})
    await world.settle()
    assert (
        dr.async_get(hass).async_get_device_by_identifier(("ev_charging", "guest"), world.entry.entry_id)
        is None
    )
    assert not [s for s in world.entry.subentries.values() if s.subentry_type == "guest"]
    button = f"{world.id('A')}_start_guest"
    assert er.async_get(hass).async_get_entity_id("button", "ev_charging", button) is None
    assert not world.manager.chargers[world.id("A")].guest_allowed
    hass.config_entries.async_update_entry(world.entry, options={"allow_guest": True})
    await world.settle()
    assert hass.config_entries.async_get_entry(entry_id) and _guest(hass, "total_sessions").state == "1"


async def test_guest_moves_among_cars(hass, world, caplog):
    """Until 0.6.0 the guest belonged to no subentry."""
    caplog.set_level("WARNING")
    await world.setup(car(), charger())
    entities, devices = er.async_get(hass), dr.async_get(hass)
    entry_id = world.entry.entry_id
    device = devices.async_get_device_by_identifier(("ev_charging", "guest"), entry_id)
    group = device.config_subentry_id
    assert await hass.config_entries.async_unload(entry_id)
    ids = {}
    for entity in er.async_entries_for_device(entities, device.id):
        ids[entity.unique_id] = f"{entity.domain}.my_{entity.unique_id}"
        entities.async_update_entity(
            entity.entity_id, device_id=None, config_subentry_id=None, new_entity_id=ids[entity.unique_id]
        )
    devices.async_update_device(device.id, new_config_subentry_id=None, name_by_user="Visitor")
    for entity_id in ids.values():
        entities.async_update_entity(entity_id, device_id=device.id)
    hass.config_entries.async_remove_subentry(world.entry, group)
    assert len(ids) == len(er.async_entries_for_device(entities, device.id)) == 7

    async def check():
        found = devices.async_get_device_by_identifier(("ev_charging", "guest"), entry_id)
        assert found.id == device.id and found.name_by_user == "Visitor"
        assert world.entry.subentries[found.config_subentry_id].subentry_type == "guest"
        for unique_id, entity_id in ids.items():
            entity = entities.async_get(entity_id)
            assert entity.unique_id == unique_id and entity.device_id == found.id
            assert entity.config_subentry_id == found.config_subentry_id and hass.states.get(entity_id)

    assert await hass.config_entries.async_setup(entry_id)
    await world.settle()
    await check()
    # Forbidden and allowed again, then deleted by hand.
    for allowed in (False, True):
        hass.config_entries.async_update_entry(world.entry, options={"allow_guest": allowed})
        await world.settle()
    await check()
    found = devices.async_get_device_by_identifier(("ev_charging", "guest"), entry_id)
    hass.config_entries.async_remove_subentry(world.entry, found.config_subentry_id)
    await world.settle()
    await check()
    assert "different config subentry" not in caplog.text


async def test_totals_from_older_history(hass, hass_storage, world):
    record = {
        "session_id": "s",
        "start": "2026-12-01T11:30:00+00:00",
        "energy_provided": 5.0,
        "energy_useful": None,
        "charging_minutes": 30.0,
        "charger_id": "x",
    }
    hass_storage["ev_charging_runtime"] = {
        "version": 2,
        "minor_version": 1,
        "key": "ev_charging_runtime",
        "data": {
            "history": [
                record | {"car_id": None, "guest": True, "end": "2026-12-01T12:00:00+00:00"},
                record | {"car_id": "y", "guest": False, "end": "2026-12-02T12:00:00+00:00"},
            ]
        },
    }
    m = await world.setup(car(), charger())
    assert m.store.totals["guest"]["sessions"] == 1 and m.store.totals["guest"]["energy_provided"] == 5
    assert m.store.last_guest()["end"].startswith("2026-12-01")


@pytest.mark.parametrize(
    ("chargers", "options", "allowed"),
    [
        ([True, False], {}, True),
        ([False, False], {}, False),
        ([], {}, True),
        ([False], {"allow_guest": True}, True),
        ([True], {"allow_guest": False}, False),
    ],
)
async def test_common_setting(world, chargers, options, allowed):
    """Until it is saved, the setting follows the chargers."""
    boxes = [charger(name, allow_unknown=value) for name, value in zip(("A", "B"), chargers, strict=False)]
    m = await world.setup(car(), *boxes, **options)
    assert m.guests_allowed is allowed
    assert [c.guest_allowed for c in m.chargers.values()] == [allowed and value for value in chargers]


async def test_choice_of_charger_is_kept_while_hidden(hass, world):
    await world.setup(car(), charger(allow_unknown=False), allow_guest=False)
    sub = world.entry.subentries[world.id("A")]
    result = await open_form(
        hass.config_entries.subentries,
        (world.entry.entry_id, "charger"),
        context={"source": "reconfigure", "subentry_id": sub.subentry_id},
    )
    assert "allow_unknown" not in fields_of(result["data_schema"])
    result = await send(
        hass.config_entries.subentries,
        result["flow_id"],
        filled("charger", name="A", phases="3", switch="switch.a"),
    )
    assert result["reason"] == "reconfigure_successful"
    await world.settle()
    assert world.entry.subentries[sub.subentry_id].data["settings"]["allow_unknown"] is False


async def test_empty_disconnected(hass, world):
    """Every state that is not connected, charging, complete or a fault means a disconnected cable."""
    one, box = car(), charger()
    box["data"]["states"] = {
        "connection_connected": ["insert"],
        "connection_disconnected": [],
        "state_charging": ["charging"],
        "state_complete": ["end"],
        "state_fault": ["fault"],
    }
    one["data"]["states"] = {"plugged_in_connected": ["on"], "charging_charging": ["on"]}
    m = await world.setup(one, box)
    rt = m.charger_rt[world.id("A")]
    assert rt.connected is False and m.car_rt[world.id("ONE")].plugged is False
    await world.plug()
    assert m.assigned_car(world.id("A")) == world.id("ONE")
    for state in ("fault", "end", "unavailable"):
        world.set("sensor.a_state", state)
        await world.wait(30)
        assert rt.connected and m.assigned_car(world.id("A"))
    world.set("sensor.a_state", "anything")
    await world.wait(30)
    assert rt.connected is False and m.assigned_car(world.id("A")) is None


async def test_unrecognized_car_is_guest(hass, world):
    await world.setup(car(), charger())
    await world.plug(None)
    # Where guests are allowed, a car that is not recognized is a guest from the beginning.
    assert _guest(hass, "car_status").state == "connected"
    assert _guest(hass, "car_charger").state == "A"
    await world.charge(None)
    assert _guest(hass, "car_status").state == "charging" and _guest(hass, "car_charger").state == "A"
    world.set("binary_sensor.one_plug", "on")
    world.set("binary_sensor.one_charging", "on")
    await world.settle()
    assert world.session().car_id == world.id("ONE")
    assert _guest(hass, "car_status").state == "disconnected"
    assert _guest(hass, "car_charger").state == "unknown"
