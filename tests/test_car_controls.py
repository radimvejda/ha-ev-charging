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
    # The pair is in the sensor, the selection shows only what the user has chosen.
    assert _selected(hass, world) == "auto"
    assert hass.states.get(_id(hass, world, "ONE", "sensor", "car_charger")).state == "A"
    await _press(hass, world, "ONE", "start")
    assert world.session() and m.assign_mode(world.id("A")) == "auto"
    await world.charge()
    await _press(hass, world, "ONE", "stop")
    assert not world.session() and world.calls[-1] == ("turn_off", "switch.a")


async def test_choice_between_chargers(hass, world):
    world.add_charger("b")
    m = await world.setup(car(), charger(), charger("B"))
    with pytest.raises(ServiceValidationError, match="not at any free charger"):
        await _press(hass, world, "ONE", "start")
    with pytest.raises(ServiceValidationError, match="not assigned"):
        await _press(hass, world, "ONE", "stop")
    with pytest.raises(ServiceValidationError):
        await _select(hass, world, "ONE", "B")  # nothing is connected there
    world.set("sensor.a_state", "insert")
    world.set("sensor.b_state", "insert")
    await world.settle()
    with pytest.raises(ServiceValidationError, match="can be at more chargers: A, B"):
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
    with pytest.raises(ServiceValidationError, match="TWO is not at any free charger"):
        await _press(hass, world, "TWO", "start")
    assert not world.session()


async def test_nothing_to_control(hass, world):
    await world.setup(car(), charger(only=["connection", "state", "power"]))
    assert _id(hass, world, "ONE", "button", "start") is None
    assert _id(hass, world, "ONE", "select", "charger_selection")


WATCHED = ["connection", "state", "power", "energy_total"]


def _starting_car(name="ONE"):
    result = car(name)
    result["data"]["entities"] |= {
        "start_button": f"button.{name.lower()}_start",
        "stop_button": f"button.{name.lower()}_stop",
    }
    return result


async def test_car_starts_by_itself(world):
    """Nobody touched the integration; the charger is found by the same event."""
    world.add_charger("b")
    m = await world.setup(car(), charger(only=WATCHED), charger("B"))
    world.set("sensor.a_state", "insert")
    world.set("sensor.b_state", "insert")
    await world.settle()
    await world.charge("one", "b")
    session = world.session("B")
    assert session.car_id == world.id("ONE") and session.origin == "external"
    assert not world.session("A") and m.car_charger(world.id("ONE")) == world.id("B")


async def test_car_starts_charger_without_control(hass, world):
    await world.setup(_starting_car(), charger(only=WATCHED))
    await world.plug()
    await _press(hass, world, "ONE", "start")
    assert ("press", "button.one_start") in world.calls  # at once, nothing else can start it
    await world.charge()
    assert world.session().state == "charging" and world.session().car_id == world.id("ONE")
    await _press(hass, world, "ONE", "stop")
    assert not world.session() and ("press", "button.one_stop") in world.calls


async def test_dead_start_button(hass, world):
    """The button of the car does nothing: the attempt ends and nothing is recorded."""
    m = await world.setup(_starting_car(), charger(only=WATCHED))
    await world.plug()
    await _press(hass, world, "ONE", "start")
    await world.wait(240)
    assert world.session()
    await world.wait(120)
    assert not world.session()
    await world.wait(240)
    assert not m.store.history and world.calls.count(("press", "button.one_start")) == 1


async def test_dead_start_button_with_controlled_charger(hass, world):
    """A charger that is turned off is turned on first, so the car starts even if its button does nothing."""
    await world.setup(_starting_car(), charger())
    await world.plug()
    await _press(hass, world, "ONE", "start")
    assert world.calls[-2:] == [("turn_on", "switch.a"), ("press", "button.one_start")]
    await world.charge()
    assert world.session().state == "charging"


async def test_car_without_button_at_charger_without_control(hass, world):
    await world.setup(car(), charger(only=WATCHED))
    await world.plug()
    with pytest.raises(ServiceValidationError):
        await world.act("start_charging", charger="A")
    assert _id(hass, world, "ONE", "button", "start") is None


@pytest.mark.parametrize("works", [True, False])
async def test_charger_is_found_by_started_car(hass, world, caplog, works):
    caplog.set_level("WARNING")
    world.add_charger("b")
    m = await world.setup(_starting_car(), charger(only=WATCHED), charger("B", only=WATCHED))
    world.set("sensor.a_state", "insert")
    world.set("sensor.b_state", "insert")
    world.set("binary_sensor.one_plug", "on")
    await world.wait(600)
    m.store.assignments.clear()
    await _press(hass, world, "ONE", "start")
    assert ("press", "button.one_start") in world.calls and not m.sessions
    if works:
        await world.charge("one", "b")
        assert world.session("B").car_id == world.id("ONE")
        # The car was started from here, only its charger was not known.
        assert world.session("B").origin == "manual"
    await world.wait(400)
    assert ("did not start charging" in caplog.text) is not works


async def test_selections_agree(hass, world):
    m = await world.setup(car(), charger(), allow_guest=False)

    def both():
        car_side = hass.states.get(_id(hass, world, "ONE", "select", "charger_selection")).state
        return car_side, hass.states.get(_id(hass, world, "A", "select", "car_selection")).state

    async def select(name, key, option):
        entity_id = _id(hass, world, name, "select", key)
        data = {"entity_id": entity_id, "option": option}
        await hass.services.async_call("select", "select_option", data, blocking=True)
        await world.settle()

    sides = (("ONE", "charger_selection", "A"), ("A", "car_selection", "ONE"))
    await world.plug()
    assert both() == ("auto", "auto") and m.assign_mode(world.id("A")) == "auto"
    for name, key, option in sides:
        await select(name, key, option)
        assert both() == ("A", "ONE")
        for other, other_key, _ in sides:
            await select(name, key, option)
            await select(other, other_key, "auto")
            # Matched again at once, but the choice stays automatic.
            assert both() == ("auto", "auto") and m.car_charger(world.id("ONE")) == world.id("A")
    await world.charge()
    session = world.session()
    for name, key, _ in sides:
        await select(name, key, "auto")
    assert world.session() is session and session.car_id == world.id("ONE") and both() == ("auto", "auto")
    await select("ONE", "charger_selection", "A")
    assert both() == ("A", "ONE")
    await select("A", "car_selection", "auto")
    assert both() == ("auto", "auto") and world.session().car_id == world.id("ONE")
    world.set("binary_sensor.one_plug", "off")
    world.set("sensor.a_state", "free")
    await world.wait(30)
    assert both() == ("auto", "auto") and m.car_charger(world.id("ONE")) is None


async def _start_at_charger(world):
    await world.act("start_charging", charger="A")


async def test_start_at_each_side(hass, world):
    """The car starts by its own button, the charger by its own; the other one only helps."""
    await world.setup(_starting_car(), charger())
    await world.plug()
    world.set("switch.a", "on")  # the charger already offers power
    await world.settle()
    world.calls.clear()
    await _press(hass, world, "ONE", "start")
    commands = [call for call in world.calls if call[1] != "button.one_poll"]
    assert commands == [("press", "button.one_start")] and world.session().started_by == "car"
    await world.charge()
    await world.wait(90)
    assert ("turn_on", "switch.a") not in world.calls
    # The car stops by its button and the charger stays as it was.
    world.calls.clear()
    await _press(hass, world, "ONE", "stop")
    assert ("press", "button.one_stop") in world.calls and not world.session()
    assert world.manager.status.of_charger(world.id("A")) == "stopping"
    await world.pause()
    await world.finish()
    assert ("turn_off", "switch.a") not in world.calls
    assert world.manager.status.of_charger(world.id("A")) == "connected"

    world.set("switch.a", "off")
    await world.settle()
    world.calls.clear()
    await _start_at_charger(world)
    assert ("turn_on", "switch.a") in world.calls and ("press", "button.one_start") not in world.calls
    await world.wait(50)
    assert ("press", "button.one_start") in world.calls


async def test_charger_helps_car_to_stop(hass, world):
    await world.setup(_starting_car(), charger())
    await world.plug()
    await _press(hass, world, "ONE", "start")
    await world.charge()
    world.calls.clear()
    await _press(hass, world, "ONE", "stop")
    await world.wait(30)
    assert ("turn_off", "switch.a") not in world.calls
    await world.wait(30)
    assert ("turn_off", "switch.a") in world.calls and not world.session()


async def test_charger_turned_on_for_car_is_turned_off(hass, world):
    await world.setup(_starting_car(), charger())
    await world.plug()
    await _press(hass, world, "ONE", "start")
    await world.charge()
    await _press(hass, world, "ONE", "stop")
    await world.pause()
    await world.wait(20)
    assert hass.states.get("switch.a").state == "off" and not world.manager.store.car_stop


async def test_start_button_of_charger_helps_car(hass, world):
    box = charger(only=WATCHED)
    box["data"]["entities"]["start_button"] = "button.a_start"
    await world.setup(_starting_car(), box)
    await world.plug()
    await _press(hass, world, "ONE", "start")
    assert ("press", "button.a_start") not in world.calls
    await world.wait(60)
    assert world.calls.count(("press", "button.a_start")) == 1
