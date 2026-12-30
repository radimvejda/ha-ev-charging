# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Devices of other integrations linked with the car and the charger."""

from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from .conftest import car, charger, fields_of, filled


@pytest.fixture
def source(hass, world):
    """Create an integration whose car has two devices."""
    entry = MockConfigEntry(domain="other")
    entry.add_to_hass(hass)
    devices, entities = dr.async_get(hass), er.async_get(hass)
    ids = {}
    for name, keys in {"gps": ("soc",), "main": ("time", "power")}.items():
        device = devices.async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers={("other", name)},
            name=name,
            manufacturer="Maker",
            model=name,
        )
        ids[name] = device.id
        for key in keys:
            # The ID has to be free when the entity is registered.
            state = hass.states.get(f"sensor.one_{key}")
            hass.states.async_remove(state.entity_id)
            entities.async_get_or_create(
                "sensor",
                "other",
                key,
                suggested_object_id=f"one_{key}",
                device_id=device.id,
                config_entry=entry,
            )
    return ids


def _own(hass, world, identifier):
    return dr.async_get(hass).async_get_device_by_identifier(
        ("ev_charging", identifier), world.entry.entry_id
    )


async def _form(hass, world):
    """Open the form of the car and return its flow with the device it offers."""
    flow = await world.entry.start_subentry_reconfigure_flow(hass, world.id("ONE"))
    offered = {
        name: (key.description or {}).get("suggested_value")
        for name, (key, _) in fields_of(flow["data_schema"]).items()
    }
    return flow["flow_id"], offered


async def _save(hass, world, flow_id, offered, device_id):
    data = {key: value for key, value in offered.items() if value is not None and key != "source_device"}
    if device_id:
        data["source_device"] = device_id
    configure = hass.config_entries.subentries.async_configure
    result = await configure(flow_id, filled("car", **data))
    if result.get("errors"):
        return result["errors"]
    states = {
        str(key): {
            str(field): field.description["suggested_value"]
            for field in part.schema.schema
            if field.description
        }
        for key, part in result["data_schema"].schema.items()
    }
    assert (await configure(flow_id, states))["reason"] == "reconfigure_successful"
    await world.settle()
    return None


async def _linked(hass, hass_ws_client, device_id):
    """Return devices that Home Assistant shows as linked."""
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": "config/device_registry/list_linked_devices", "device_id": device_id}
    )
    return (await client.receive_json())["result"]["linked_devices"]


async def test_choice(hass, world, source, hass_ws_client):
    assert await async_setup_component(hass, "config", {})
    await world.setup(car(), charger())
    before = {key: dr.async_get(hass).async_get(key) for key in source.values()}
    one = _own(hass, world, world.id("ONE"))
    # The device of most entities is offered, nothing is linked until it is saved.
    flow_id, offered = await _form(hass, world)
    assert offered["source_device"] == source["main"]
    assert await _linked(hass, hass_ws_client, one.id) == [] and one.model is None
    own = _own(hass, world, world.id("A")).id
    assert await _save(hass, world, flow_id, offered, own) == {"more": "own_device"}
    assert await _save(hass, world, flow_id, offered, source["gps"]) is None
    assert await _linked(hass, hass_ws_client, one.id) == [source["gps"]]
    assert await _linked(hass, hass_ws_client, source["gps"]) == [one.id]
    now = _own(hass, world, world.id("ONE"))
    assert (now.id, now.manufacturer, now.model) == (one.id, "Maker", "gps")
    # Another choice
    flow_id, offered = await _form(hass, world)
    assert offered["source_device"] == source["gps"]
    assert await _save(hass, world, flow_id, offered, source["main"]) is None
    assert await _linked(hass, hass_ws_client, one.id) == [source["main"]]
    assert await _linked(hass, hass_ws_client, source["gps"]) == []
    # Once cleared, it stays empty.
    flow_id, offered = await _form(hass, world)
    assert await _save(hass, world, flow_id, offered, None) is None
    assert await _linked(hass, hass_ws_client, one.id) == []
    now = _own(hass, world, world.id("ONE"))
    assert now.identifiers == one.identifiers and now.manufacturer is now.model is None
    assert (await _form(hass, world))[1].get("source_device") is None
    # Nothing was written to the other integration.
    assert before == {key: dr.async_get(hass).async_get(key) for key in source.values()}


async def test_used_device(hass, world, source):
    await world.setup(car(), charger(source_device=source["main"]))
    flow_id, offered = await _form(hass, world)
    result = await _save(hass, world, flow_id, offered, source["main"])
    assert result == {"more": "device_used"}


async def test_link_with_session(hass, world, source):
    """The link to the running session and the link to the other integration do not collide."""
    await world.setup(car(source_device=source["main"]), charger(), session_at="charger")
    one = world.id("ONE")
    shared = {("ev_charging", one), ("other", "main")}
    await world.plug()
    await world.act("start_charging", charger="A", car="ONE")
    await world.charge()
    session = _own(hass, world, f"{world.id('A')}_session").id
    assert _own(hass, world, one).via_device_id == session
    assert _own(hass, world, one).identifiers == shared
    # A device given to an action is still found.
    await world.act("stop_charging", charger=_own(hass, world, world.id("A")).id)
    # The other integration finds and updates its own device.
    devices = dr.async_get(hass)
    entry_id = devices.async_get(source["main"]).config_entry_id
    again = devices.async_get_or_create(config_entry_id=entry_id, identifiers={("other", "main")}, model="X")
    assert again.id == source["main"]
    assert await hass.config_entries.async_reload(world.entry.entry_id)
    await world.settle()
    assert _own(hass, world, one).identifiers == shared and _own(hass, world, one).model == "X"
    # Without the device everything works on and its other device is offered.
    devices.async_remove_device(source["main"])
    await world.wait(10)
    assert _own(hass, world, one).identifiers == {("ev_charging", one)}
    assert (await _form(hass, world))[1]["source_device"] == source["gps"]


async def test_same_device_twice(hass, world, source):
    """The form does not allow it, but the integration must load."""
    await world.setup(car(source_device=source["main"]), charger(source_device=source["main"]))
    assert ("other", "main") in _own(hass, world, world.id("ONE")).identifiers
    assert ("other", "main") not in _own(hass, world, world.id("A")).identifiers


async def test_removal(hass, world, source):
    await world.setup(car(source_device=source["main"]), charger())
    hass.config_entries.async_remove_subentry(world.entry, world.id("ONE"))
    await world.settle()
    assert len(dr.async_get(hass).async_get_devices(identifiers={("other", "main")})) == 1
    assert dr.async_get(hass).async_get(source["main"])
