# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""The action starts charging of a car wherever it is connected."""

from homeassistant.exceptions import ServiceValidationError
import pytest

from .conftest import car, charger

NO_CABLE = ("switch", "power", "energy_total")


def _turned_on(world):
    return [entity for service, entity in world.calls if service == "turn_on"]


@pytest.mark.parametrize("name", ["a", "b"])
async def test_matched_charger(world, name):
    m = await world.setup(car(), charger(), charger("B"))
    await world.plug(name=name)
    assert m.car_charger(world.id("ONE")) == world.id(name.upper())
    await world.act("start_charging", car="ONE", target_soc=70)
    await world.charge(name=name)
    session = world.session(name.upper())
    assert _turned_on(world) == [f"switch.{name}"]
    assert session.car_id == world.id("ONE") and session.target_soc == 70


async def test_not_matched_car_at_the_only_connected_charger(world):
    """The other charger cannot tell whether a cable is connected."""
    m = await world.setup(car(drop=("plugged_in", "charging")), charger(), charger("B", only=NO_CABLE))
    await world.plug(car_name=None)
    m.store.assignments.clear()
    await world.act("start_charging", car="ONE", target_energy=5)
    session = world.session()
    assert _turned_on(world) == ["switch.a"]
    assert session.car_id == world.id("ONE") and session.target_energy == 5


async def _refused(world, key, **data):
    with pytest.raises(ServiceValidationError) as error:
        await world.act("start_charging", **data)
    assert error.value.translation_key == key
    assert not world.calls or not _turned_on(world)
    assert not world.manager.sessions


async def test_more_chargers(world):
    """A car with its own button is not started either, its target would be lost."""
    one = car(drop=("plugged_in", "charging"))
    one["data"]["entities"]["start_button"] = "button.one_start"
    m = await world.setup(one, charger(), charger("B"))
    await world.plug(car_name=None)
    await world.plug(car_name=None, name="b")
    m.store.assignments.clear()
    await _refused(world, "more_chargers", car="ONE", target_soc=70)
    assert ("press", "button.one_start") not in world.calls


async def test_cable_of_another_car(world):
    """The car says that it is not connected, so the connected charger is not its own."""
    m = await world.setup(car(), charger(), charger("B", only=NO_CABLE))
    await world.plug(car_name=None)
    m.store.assignments.clear()
    await _refused(world, "more_chargers", car="ONE")


async def test_no_charger_and_missing_data(world):
    await world.setup(car(), charger(), charger("B"), guests=True)
    await _refused(world, "no_charger", car="ONE")
    await _refused(world, "charger_or_car")
    await _refused(world, "charger_or_car", guest=True)
    await _refused(world, "car_or_guest", car="ONE", guest=True)


async def test_target_already_met(world):
    m = await world.setup(car(), charger(), charger("B"))
    m.targets.async_set_for_car(world.id("ONE"), 40)
    await world.plug(name="b")
    await _refused(world, "target_met", car="ONE")
    await _refused(world, "target_met", car="ONE", target_soc=50)
    await world.act("start_charging", car="ONE", target_soc=60)
    assert _turned_on(world) == ["switch.b"]
