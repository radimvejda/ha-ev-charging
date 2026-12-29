# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Charging controlled from the device of a car."""

from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_component import DATA_INSTANCES
import pytest

from .conftest import car, charger


def _id(hass, world, name, domain, key):
    return er.async_get(hass).async_get_entity_id(domain, "ev_charging", f"{world.id(name)}_{key}")


async def _press(hass, world, name, key):
    # The world replaces the action button.press, so the entity is pressed directly.
    entity_id = _id(hass, world, name, "button", key)
    await hass.data[DATA_INSTANCES]["button"].get_entity(entity_id).async_press()
    await world.settle()


async def _select(hass, world, name, option):
    data = {"entity_id": _id(hass, world, name, "select", "charger_selection"), "option": option}
    await hass.services.async_call("select", "select_option", data, blocking=True)
    await world.settle()


def _selected(hass, world, name="ONE"):
    return hass.states.get(_id(hass, world, name, "select", "charger_selection")).state


async def test_paired_car(hass, world):
    m = await world.setup(car(), charger())
    assert _selected(hass, world) == "auto"
    await world.plug()
    assert _selected(hass, world) == "A"
    await _press(hass, world, "ONE", "start")
    assert world.session() and m.assign_mode(world.id("A")) == "auto"
    await world.charge()
    await _press(hass, world, "ONE", "stop")
    assert not world.session() and world.calls[-1] == ("turn_off", "switch.a")


async def test_choice_between_chargers(hass, world):
    world.add_charger("b")
    m = await world.setup(car(), charger(), charger("B"))
    with pytest.raises(ServiceValidationError, match="not assigned"):
        await _press(hass, world, "ONE", "start")
    with pytest.raises(ServiceValidationError, match="not assigned"):
        await _press(hass, world, "ONE", "stop")
    with pytest.raises(ServiceValidationError):
        await _select(hass, world, "ONE", "B")  # nothing is connected there
    world.set("sensor.a_state", "insert")
    world.set("sensor.b_state", "insert")
    await world.settle()
    with pytest.raises(ServiceValidationError, match="not assigned"):
        await _press(hass, world, "ONE", "start")
    await _select(hass, world, "ONE", "B")
    assert _selected(hass, world) == "B" and m.assign_mode(world.id("B")) == "manual"
    await _select(hass, world, "ONE", "A")
    assert m.assigned_car(world.id("B")) is None
    await _select(hass, world, "ONE", "auto")
    assert m.car_charger(world.id("ONE")) is None and _selected(hass, world) == "auto"
    await _select(hass, world, "ONE", "B")
    await _press(hass, world, "ONE", "start")
    assert world.session("B").car_id == world.id("ONE") and not world.session("A")
    with pytest.raises(ServiceValidationError):
        await _select(hass, world, "ONE", "A")  # it is charging elsewhere


async def test_only_possible_charger(hass, world):
    world.add_charger("b")
    await world.setup(car(), charger(), charger("B"))
    world.set("sensor.b_state", "insert")
    await world.settle()
    await _press(hass, world, "ONE", "start")
    assert world.session("B").car_id == world.id("ONE")


async def test_charger_of_another_car_is_not_taken(hass, world):
    world.add_car("two")
    m = await world.setup(car(), car("TWO"), charger())
    await world.plug()
    assert m.assigned_car(world.id("A")) == world.id("ONE")
    with pytest.raises(ServiceValidationError, match="TWO is not assigned"):
        await _press(hass, world, "TWO", "start")
    assert not world.session()


async def test_nothing_to_control(hass, world):
    await world.setup(car(), charger(only=["connection", "state", "power"]))
    assert _id(hass, world, "ONE", "button", "start") is None
    assert _id(hass, world, "ONE", "select", "charger_selection")
