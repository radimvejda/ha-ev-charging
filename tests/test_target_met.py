# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Charging is not started when the car has reached its target."""

from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
import pytest

from .conftest import car, charger


def _available(hass, world, name, key="start"):
    entity_id = er.async_get(hass).async_get_entity_id("button", "ev_charging", f"{world.id(name)}_{key}")
    return hass.states.get(entity_id).state != "unavailable"


async def _soc(world, soc):
    world.set("sensor.one_soc", soc, unit_of_measurement="%")
    world.fresh("one")
    await world.settle()


def _turned_on(world):
    return ("turn_on", "switch.a") in world.calls


async def test_buttons_follow_charge_target_and_car(hass, world):
    m = await world.setup(car(), charger(), guests=True)
    one = world.id("ONE")

    def both():
        return _available(hass, world, "ONE"), _available(hass, world, "A")

    await _soc(world, 80)
    m.targets.async_set_for_car(one, 80)
    await world.settle()
    # The charger does not know the car yet.
    assert both() == (False, True)
    await world.plug()
    assert both() == (False, False) and _available(hass, world, "A", "start_guest")
    await _soc(world, 79)
    assert both() == (True, True)
    m.targets.async_set_for_car(one, 70)
    await world.settle()
    assert both() == (False, False)
    m.targets.async_set_for_car(one, 100)
    await world.settle()
    assert both() == (True, True)
    await _soc(world, 100)
    assert both() == (False, False)
    world.set("sensor.one_soc", "unavailable")
    await world.settle()
    assert both() == (True, True)


async def test_old_data(hass, world):
    """Data from before the car was connected do not count when they are old, newer ones do."""
    m = await world.setup(car(), charger())
    await _soc(world, 80)
    m.targets.async_set_for_car(world.id("ONE"), 80)
    world.silent.add("button.one_poll")
    await world.wait(1900)
    await world.plug()
    world.set("sensor.one_time", "2020-01-01T00:00:00+00:00")
    await world.settle()
    assert _available(hass, world, "A") and _available(hass, world, "ONE")
    world.fresh("one")
    await world.wait(3600)
    assert not _available(hass, world, "A") and not _available(hass, world, "ONE")


async def test_action(hass, world):
    m = await world.setup(car(), charger())
    await _soc(world, 80)
    m.targets.async_set_for_car(world.id("ONE"), 80)
    await world.plug()
    for target in ({}, {"target_soc": 75}, {"target_soc": 80}):
        with pytest.raises(ServiceValidationError) as error:
            await world.act("start_charging", charger="A", **target)
        assert error.value.translation_key == "target_met"
    assert not world.session() and not _turned_on(world)
    await world.act("start_charging", charger="A", target_soc=90)
    await world.charge()
    await world.wait(60)
    assert world.session() and _turned_on(world)


async def test_amount_of_energy_above_the_target(world):
    m = await world.setup(car(), charger())
    await _soc(world, 80)
    m.targets.async_set_for_car(world.id("ONE"), 80)
    await world.plug()
    await world.act("start_charging", charger="A", target_energy=5)
    await world.charge()
    await _soc(world, 81)
    await world.wait(60)
    assert world.session() and world.session().target_energy == 5


async def test_fresh_data_after_the_request(hass, world):
    m = await world.setup(car(), charger())
    m.targets.async_set_for_car(world.id("ONE"), 80)
    await world.plug()
    await world.wait(20)
    world.set("sensor.one_time", "2020-01-01T00:00:00+00:00")
    world.set("sensor.one_soc", 80)
    await world.settle()
    assert _available(hass, world, "A")
    with pytest.raises(ServiceValidationError):
        await world.act("start_charging", charger="A")
    await world.settle()
    assert not world.session() and not _turned_on(world)


async def test_running_session_continues(world):
    """Its own higher target applies, also after a break."""
    m = await world.setup(car(), charger())
    m.targets.async_set_for_car(world.id("ONE"), 60)
    await world.plug()
    await world.act("start_charging", charger="A", target_soc=90)
    await world.charge()
    await _soc(world, 70)
    m.actions.async_set_allowed(world.id("A"), False)
    await world.pause()
    await world.wait(60)
    m.actions.async_set_allowed(world.id("A"), True)
    await world.wait(180)
    assert world.session() and world.calls[-1] == ("turn_on", "switch.a")
