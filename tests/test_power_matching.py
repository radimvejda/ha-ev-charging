# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""A car recognized by its power when the time of events does not decide."""

from datetime import timedelta

from homeassistant.util import dt as dt_util
import pytest

from custom_components.ev_charging.power import Fit, Level, PowerTrace, compare

from .conftest import car, charger

NOW = dt_util.utcnow()


def at(seconds):
    """Return a moment."""
    return NOW + timedelta(seconds=seconds)


def test_compare():
    box = Level(11, 11)
    assert compare(box, Level(9.9, 9.9)) is Fit.YES
    assert compare(box, Level(6.6, 6.6)) is Fit.NO
    assert compare(box, Level(8.2, 8.2)) is Fit.WAIT
    assert compare(box, Level(13, 13)) is Fit.NO
    # An inaccurate counter has to wait.
    assert compare(Level(9, 13), Level(9.9, 9.9)) is Fit.WAIT
    # History makes the range narrower, an impossible value is ignored.
    assert compare(box, Level(8.6, 8.6), 0.92) is Fit.NO
    assert compare(box, Level(9.9, 9.9), 1.3) is Fit.YES


def test_level_of_power():
    trace = PowerTrace()
    for seconds, kw in ((0, 0), (30, 4), (60, 9.8), (60, 10), (120, 9.9)):
        trace.add_power(kw, at(seconds))
    assert trace.level(at(0)) is None
    trace.add_power(9.9, at(120))  # the same delivery
    assert trace.level(at(0)) is None
    trace.add_power(9.8, at(180))
    assert trace.level(at(0)) == Level(9.9, 9.9)
    assert trace.level(at(100)) is None


def test_level_of_counter():
    trace = PowerTrace()
    for minute in range(11):
        trace.add_energy(round(100 + minute * 0.2, 1), at(minute * 60))
    level = trace.level(at(60))
    assert level.low < 12 < level.high and level.high - level.low < 1.5
    assert trace.level(at(9 * 60)) is None


async def _two_cars(world, one_watts, two_watts, *, seconds=20, step=0):
    """Both cars and both chargers start at the same time."""
    for kind in ("plug", "charging"):
        # Both cars first, so that no pair is the only possible one for a moment.
        for name in ("one", "two"):
            world.set(f"binary_sensor.{name}_{kind}", "on")
        for name in ("a", "b"):
            world.set(f"sensor.{name}_state", "insert" if kind == "plug" else "charging")
    for name, watts in (("a", 11000), ("b", 7400)):
        world.set(f"sensor.{name}_power", watts, unit_of_measurement="W")
    await world.settle()
    await _report(world, one_watts, two_watts, seconds=seconds, step=step)


async def _report(world, one_watts, two_watts, *, seconds, step=0, energy=100.0):
    """Deliver values of the cars and the counter of the charger while charging goes on."""
    for _ in range(seconds // 20):
        await world.wait(20)
        energy += step
        world.set("sensor.a_energy", round(energy, 1), unit_of_measurement="kWh")
        for name, watts in (("one", one_watts), ("two", two_watts)):
            world.set(f"sensor.{name}_power", watts, unit_of_measurement="W")
            world.fresh(name)
        await world.settle()


@pytest.mark.parametrize("guests", [True, False])
async def test_two_cars_started_together(world, guests):
    m = await world.setup(car(), car("Two"), charger(), charger("B"), allow_guest=guests)
    if guests:
        for name in ("ONE", "Two"):
            entities = m.cars[world.id(name)].entities
            entities["tracker"] = f"device_tracker.{name.lower()}"
            world.set(entities["tracker"], "home")
    await _two_cars(world, 9900, 6700, seconds=60)
    assert not m.store.assignments
    await _report(world, 9900, 6700, seconds=140)
    assert m.assigned_car(world.id("A")) == world.id("ONE")
    assert m.assigned_car(world.id("B")) == world.id("Two")
    assert world.session().battery.start_soc == 50


async def test_guest_needs_location(world):
    m = await world.setup(car(), car("Two"), charger(), charger("B"), allow_guest=True)
    await _two_cars(world, 9900, 6700, seconds=500)
    assert not m.store.assignments


async def test_similar_power_is_not_guessed(world):
    m = await world.setup(car(), car("Two"), charger(), charger("B"), allow_guest=False)
    await _two_cars(world, 9900, 9800, seconds=240)
    assert not m.store.assignments and world.session()
    await world.wait(80)
    assert not world.session()


async def test_counter_of_charger_gets_more_time(world):
    box = charger()
    del box["data"]["entities"]["power"]
    m = await world.setup(car(), car("Two"), box, charger("B"), allow_guest=False)
    # 11 kW with steps of 0.1 kWh is not accurate enough soon.
    await _two_cars(world, 9900, 6700, seconds=240, step=0.061)
    assert m.assigned_car(world.id("A")) is None and world.session()
    await _report(world, 9900, 6700, seconds=340, step=0.061, energy=100 + 12 * 0.061)
    assert m.assigned_car(world.id("A")) == world.id("ONE") and world.session()


async def test_longer_wait_ends(world):
    """A car that charges but never delivers its power does not keep an unknown one charging."""
    m = await world.setup(car(), car("Two"), charger(), charger("B"), allow_guest=False)
    world.silent |= {"button.one_poll", "button.two_poll"}
    await _two_cars(world, 0, 0, seconds=20)
    await world.wait(400)
    assert not m.store.assignments and world.session()
    await world.wait(260)
    assert not world.session()


async def test_energy_before_recognition_counts(world):
    one = car()
    one["data"]["entities"]["energy_total"] = "sensor.one_energy"
    world.set("sensor.one_energy", 1000, unit_of_measurement="kWh")
    await world.setup(one, car("Two"), charger())
    await world.plug(None)
    await world.charge(None)
    await world.wait(600)
    world.set("sensor.one_energy", 1001.5, unit_of_measurement="kWh")
    await world.act("assign_car", charger="A", mode="manual", car="ONE")
    assert world.session().energy.useful.kwh == 1.5


async def test_usual_share(world):
    m = await world.setup(car(), charger())
    one, box = world.id("ONE"), world.id("A")
    record = {"car_id": one, "charger_id": box, "energy_provided": 12, "efficiency": 90}
    m.store.history += [
        record,
        record | {"efficiency": 92},
        record | {"energy_provided": 2, "efficiency": 60},
        record | {"efficiency": 120},
        record | {"efficiency": 99, "energy_useful_source": "soc"},
    ]
    assert m.store.usual_share(one, box) is None
    m.store.history.append(record | {"efficiency": 94})
    assert m.store.usual_share(one, box) == 0.92
    assert m.store.usual_share(one, "other") is None
