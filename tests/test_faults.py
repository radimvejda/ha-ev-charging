# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Faults end charging, block a new one and have priority over other states."""

from homeassistant.exceptions import ServiceValidationError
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
    assert m.status(world.id("A")) == "fault"
    with pytest.raises(ServiceValidationError, match="A reports a fault"):
        await world.act("start_charging", charger="A")
    # Power flowing during the fault does not start a session either.
    world.set("sensor.a_power", 11000, unit_of_measurement="W")
    await world.wait(30)
    assert not world.session()
    world.set("sensor.a_power", 0, unit_of_measurement="W")
    await world.wait(200)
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
    assert world.manager.status(world.id("A")) == "fault"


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
    await world.wait(200)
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
