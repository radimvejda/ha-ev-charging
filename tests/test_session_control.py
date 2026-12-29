# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Target and car changed at the running session."""

from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_component import DATA_INSTANCES
import pytest

from .conftest import car, charger


def _entity(hass, world, domain, key):
    entity_id = er.async_get(hass).async_get_entity_id(domain, "ev_charging", f"{world.id('A')}_{key}")
    return hass.data[DATA_INSTANCES][domain].get_entity(entity_id)


def _state(hass, world, domain, key):
    return hass.states.get(_entity(hass, world, domain, key).entity_id).state


async def _select(hass, world, option):
    await _entity(hass, world, "select", "car_selection").async_select_option(option)
    await world.settle()


async def test_target_of_session(hass, world):
    m = await world.setup(car(), car("Two"), charger())
    m.async_set_car_target(world.id("ONE"), 90)
    target = _entity(hass, world, "number", "session_target_soc")
    assert _state(hass, world, "number", "session_target_soc") == "unavailable"
    await world.plug()
    await world.act("start_charging", charger="A", car="ONE")
    await world.charge()
    assert float(_state(hass, world, "number", "session_target_soc")) == 90
    await target.async_set_native_value(70)
    await world.settle()
    assert m.session_target(world.session()) == 70 and m.store.targets[world.id("ONE")] == 90
    with pytest.raises(ServiceValidationError):
        await target.async_set_native_value(50)
    assert world.session() and m.session_target(world.session()) == 70
    world.set("sensor.one_soc", 70)
    world.fresh("one")
    await world.settle()
    assert not world.session()
    assert _state(hass, world, "number", "session_target_soc") == "unavailable"


async def test_car_changed_while_charging(hass, world):
    m = await world.setup(car(), car("Two", capacity=60), charger())
    world.set("sensor.two_soc", 30)
    m.async_set_car_target(world.id("Two"), 60)
    # The car can be chosen before the start.
    await world.plug(None)
    await _select(hass, world, "ONE")
    assert _state(hass, world, "sensor", "session_car") == "unknown"
    await world.act("start_charging", charger="A", target_soc=80)
    await world.charge(None)
    await world.wait(600)
    world.set("sensor.a_energy", 102, unit_of_measurement="kWh")
    world.set("sensor.two_soc", 33)
    world.fresh("two")
    await world.settle()
    await _select(hass, world, "Two")
    session = world.session()
    assert _state(hass, world, "sensor", "session_car") == "Two"
    assert session.car_id == world.id("Two") and session.start_soc == 30
    assert m.session_target(session) == 60
    assert m.useful_energy(session) == (pytest.approx(1.8), "soc")
    assert session.provided.kwh == 2
    # Automatic matching in between keeps the target of the same car.
    await world.act("set_target", charger="A", target_soc=75)
    await _select(hass, world, "auto")
    await _select(hass, world, "Two")
    assert m.session_target(world.session()) == 75
    await _select(hass, world, "guest")
    assert world.session().guest and _state(hass, world, "sensor", "session_car") == "Guest"
    assert _state(hass, world, "number", "session_target_soc") == "unavailable"
