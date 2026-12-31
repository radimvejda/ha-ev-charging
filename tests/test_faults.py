# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Faults end charging, block a new one and have priority over other states."""

from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
import pytest

from .conftest import car, charger


async def test_charger_fault_ends_session(hass, world):
    await world.setup(car(), charger())
    await world.plug()
    await world.act("start_charging", charger="A")
    await world.charge()
    await world.pause(state="fault")
    assert world.session()  # a moment is tolerated
    await world.pause(state="pause")
    await world.wait(60)
    assert world.session()
    await world.pause(state="fault")
    await world.wait(20)
    m = world.manager
    assert not world.session() and world.calls[-1] == ("turn_off", "switch.a")
    assert m.status.of_charger(world.id("A")) == "fault"
    with pytest.raises(ServiceValidationError, match="A reports a fault"):
        await world.act("start_charging", charger="A")
    # Power flowing during the fault does not start a session either.
    world.set("sensor.a_power", 11000, unit_of_measurement="W")
    await world.wait(30)
    assert not world.session()
    world.set("sensor.a_power", 0, unit_of_measurement="W")
    await world.finish()
    assert m.store.history[-1]["end_reason"] == "fault"
    await world.pause(state="insert")
    await world.act("start_charging", charger="A")
    await world.charge()
    assert world.session()


async def test_fault_blocks_pairing(hass, world):
    await world.setup(car(), charger(allow_unknown=False))
    world.set("binary_sensor.one_plug", "on")
    world.set("sensor.a_state", "fault")
    await world.wait(30)
    assert not world.manager.assigned_car(world.id("A"))
    with pytest.raises(ServiceValidationError):
        await world.act("assign_car", charger="A", car="ONE", mode="manual")
    world.set("sensor.a_state", "insert")
    await world.wait(30)
    assert world.manager.assigned_car(world.id("A")) == world.id("ONE")


async def test_unavailable_entity_keeps_fault(hass, world):
    await world.setup(car(), charger())
    world.set("sensor.a_state", "fault")
    await world.settle()
    world.set("sensor.a_state", "unavailable")
    await world.wait(30)
    assert world.manager.status.of_charger(world.id("A")) == "fault"


async def test_car_fault(hass, world):
    await world.setup(car(), car("TWO"), charger())
    await world.plug()
    await world.act("start_charging", charger="A", car="ONE")
    await world.charge()
    # A fault of another car changes nothing.
    world.set("binary_sensor.two_fault", "on")
    await world.wait(20)
    assert world.session()
    world.set("binary_sensor.one_fault", "on")
    await world.wait(20)
    assert not world.session() and world.calls[-1] == ("turn_off", "switch.a")
    await world.pause()
    with pytest.raises(ServiceValidationError, match="ONE reports a fault"):
        await world.act("start_charging", charger="A")
    await world.finish()
    assert world.manager.store.history[-1]["end_reason"] == "car_fault"
    world.set("binary_sensor.one_fault", "off")
    await world.act("start_charging", charger="A")
    assert world.session()


async def test_fault_while_waiting_for_power(hass, world):
    world.set("sensor.left", 0, unit_of_measurement="kW")
    await world.setup(car(), charger(), limit_mode="entity", limit_entity="sensor.left", limit_reserve_kw=0)
    await world.plug()
    await world.act("start_charging", charger="A")
    assert world.session().state == "limited"
    world.set("sensor.a_state", "fault")
    world.set("sensor.left", 20, unit_of_measurement="kW")
    await world.settle()
    assert ("turn_on", "switch.a") not in world.calls
    await world.wait(20)
    assert not world.session()


async def test_shared_entity_implies_cable(hass, world):
    """States of charging need not be repeated among states of the cable."""
    one, wallbox = car(), charger(only=("switch", "connection", "state"))
    one["data"]["entities"]["plugged_in"] = one["data"]["entities"]["charging"] = "sensor.one_charge"
    one["data"]["states"] = {
        "plugged_in_connected": ["ready"],
        "plugged_in_disconnected": ["off"],
        "charging_charging": ["charging"],
    }
    wallbox["data"]["states"] = {
        "connection_connected": ["insert"],
        "connection_disconnected": ["free"],
        "state_charging": ["charging"],
        "state_complete": ["end"],
    }
    world.set("sensor.one_charge", "off")
    await world.setup(one, wallbox)
    m = world.manager
    world.set("sensor.one_charge", "charging")
    world.set("sensor.a_state", "charging")
    await world.settle()
    assert m.car_rt[world.id("ONE")].plugged and m.charger_rt[world.id("A")].connected
    assert m.assigned_car(world.id("A")) == world.id("ONE")
    world.set("sensor.a_state", "end")
    await world.settle()
    assert m.charger_rt[world.id("A")].connected


def _retaining(**settings):
    box = charger(**settings)
    box["data"]["entities"]["fault"] = "sensor.a_error"
    box["data"]["states"] = {
        **{key: value for key, value in box["data"]["states"].items() if key != "state_fault"},
        "fault_fault": ["overheat"],
    }
    box["data"]["settings"]["fault_retain"] = True
    return box


def _button(hass, world):
    entity = er.async_get(hass).async_get_entity_id("button", "ev_charging", f"{world.id('A')}_clear_fault")
    return entity and hass.states.get(entity).state


async def _pulse(world):
    """The entity reports a fault for a moment only."""
    world.set("sensor.a_error", "overheat")
    world.set("sensor.a_error", "ok")
    await world.settle()


async def test_short_fault_is_retained(hass, world):
    world.set("sensor.a_error", "ok")
    m = await world.setup(car(), _retaining())
    a = world.id("A")
    await world.plug()
    await world.act("start_charging", charger="A")
    await world.charge()
    assert _button(hass, world) == "unavailable"
    await _pulse(world)
    await world.wait(20)
    assert (
        not world.session()
        and m.status.of_charger(a) == "fault"
        and world.calls[-1] == ("turn_off", "switch.a")
    )
    assert _button(hass, world) == "unknown"
    await world.pause()
    with pytest.raises(ServiceValidationError, match="A reports a fault"):
        await world.act("start_charging", charger="A")
    # A restart of Home Assistant does not end it, although all entities are unavailable for a while.
    world.set("sensor.a_error", "unavailable")
    await hass.config_entries.async_reload(world.entry.entry_id)
    await world.settle()
    world.set("sensor.a_error", "ok")
    await world.wait(30)
    m = world.manager
    assert m.status.of_charger(a) == "fault"
    m.faults.async_clear(a)
    await world.finish()
    assert m.status.of_charger(a) == "connected"
    await world.act("start_charging", charger="A")
    assert world.session()


@pytest.mark.parametrize("back", ["ok", "overheat"])
async def test_restart_of_device_ends_retained_fault(world, back):
    world.set("sensor.a_error", "ok")
    m = await world.setup(car(), _retaining())
    await world.plug()
    await _pulse(world)
    for entity in ("sensor.a_error", "sensor.a_state", "switch.a"):
        world.set(entity, "unavailable")
    await world.wait(60)
    # An outage is not a disconnected cable.
    assert m.status.of_charger(world.id("A")) == "fault" and m.assigned_car(world.id("A"))
    world.set("sensor.a_state", "insert")
    world.set("switch.a", "off")
    world.set("sensor.a_error", back)
    await world.settle()
    assert m.status.of_charger(world.id("A")) == ("connected" if back == "ok" else "fault")


async def test_cable_ends_retained_fault(world):
    world.set("sensor.a_error", "ok")
    m = await world.setup(car(), _retaining())
    await world.plug()
    await _pulse(world)
    await world.wait(60)
    world.set("sensor.a_state", "free")
    await world.wait(30)
    assert m.status.of_charger(world.id("A")) == "idle"
    # One that comes without a cable stays.
    await world.wait(30)
    await _pulse(world)
    await world.wait(60)
    assert m.status.of_charger(world.id("A")) == "fault"


async def test_fault_that_lasts_is_not_cleared(world):
    world.set("sensor.a_error", "overheat")
    m = await world.setup(car(), _retaining())
    m.faults.async_clear(world.id("A"))
    assert m.status.of_charger(world.id("A")) == "fault"
