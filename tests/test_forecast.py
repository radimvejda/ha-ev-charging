# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""The remaining time and the expected end."""

from homeassistant.util import dt as dt_util
import pytest

from .conftest import car, charger


def _watts(world, provided=None, stored=None):
    if provided is not None:
        world.set("sensor.a_power", provided, unit_of_measurement="W")
    if stored is not None:
        world.set("sensor.one_power", -stored, unit_of_measurement="W")


async def _charging(world, *subentries, amps=8, soc=50):
    """Charge from 8 A with 5.5 kW, of which 90 % reach the battery."""
    world.set("number.a_limit", amps, min=6, max=16, step=1)
    world.set("sensor.one_soc", soc)
    m = await world.setup(*(subentries or (car(), charger())))
    m.targets.async_set_for_car(world.id("ONE"), 80)
    await world.plug()
    await world.act("start_charging", charger="A")
    _watts(world, stored=4950)
    await world.charge(watts=5500)
    await world.wait(120)
    return m


def _minutes(m, world):
    return (m.forecast.end(world.session()) - dt_util.utcnow()).total_seconds() / 60


def _set_current(world, amps):
    world.set("number.a_limit", amps, min=6, max=16, step=1)


async def test_higher_current_shortens_the_time(world):
    """Real case: the charger reported the higher power 12 minutes later, and the time went up."""
    m = await _charging(world)
    world.silent.add("button.one_poll")
    before = _minutes(m, world)
    shown = [m.forecast.shown_minutes(world.session())]
    _set_current(world, 10)
    await world.settle()
    assert _minutes(m, world) == pytest.approx(before * 0.8, rel=0.01)
    for step in range(120):
        if step == 72:
            _watts(world, 6900)
        await world.wait(10)
        shown.append(m.forecast.shown_minutes(world.session()))
    assert shown == sorted(shown, reverse=True) and shown[0] - shown[1] >= 20


async def test_car_that_does_not_use_more(world):
    m = await _charging(world)
    before = _minutes(m, world)
    _set_current(world, 16)
    await world.settle()
    assert _minutes(m, world) == pytest.approx(before / 2, rel=0.01)
    await world.wait(30)
    # The car was asked and still takes the same.
    world.fresh("one")
    await world.settle()
    assert _minutes(m, world) == pytest.approx(before, rel=0.02)


async def test_car_below_the_set_current_is_not_expected_to_take_more(world):
    m = await _charging(world, amps=12)
    before = _minutes(m, world)
    _set_current(world, 16)
    await world.settle()
    assert _minutes(m, world) == pytest.approx(before, rel=0.01)


async def test_limit_of_the_car_and_lower_current(world):
    m = await _charging(world, car(max_current=10), charger())
    before = _minutes(m, world)
    _set_current(world, 16)
    await world.settle()
    assert _minutes(m, world) == pytest.approx(before * 0.8, rel=0.01)
    _set_current(world, 6)
    await world.settle()
    assert _minutes(m, world) == pytest.approx(before * 5.5 / 4.14, rel=0.01)


async def test_old_power_is_not_expected_forever(world):
    m = await _charging(world, car(drop=("battery_power",)), charger())
    _set_current(world, 10)
    await world.wait(870)
    assert m.forecast._power(world.session(), dt_util.utcnow()) > 6
    await world.wait(60)
    assert m.forecast._power(world.session(), dt_util.utcnow()) == 5.5


async def test_time_goes_on_between_percents(world):
    """The state of charge in whole percents does not hold the end back, and nothing swings."""
    m = await _charging(world)
    ends, shown = [m.forecast.end(world.session())], []
    # 4.95 kW is one percent of 40 kWh in 291 seconds.
    elapsed, soc = 120, 50
    for _ in range(180):
        await world.wait(10)
        elapsed += 10
        if int(50 + elapsed / 291) != soc:
            soc = int(50 + elapsed / 291)
            world.set("sensor.one_soc", soc)
        world.fresh("one")
        await world.settle()
        ends.append(m.forecast.end(world.session()))
        shown.append(m.forecast.shown_minutes(world.session()))
    assert (max(ends) - min(ends)).total_seconds() < 90
    assert shown == sorted(shown, reverse=True) and len(set(shown)) >= 6


async def test_silent_car_and_stale_percent(world):
    """Fresh data limit what the state of charge may hide; a car that went silent does not."""
    m = await _charging(world)
    needed = m.forecast.needed(world.session())
    for _ in range(12):
        await world.wait(60)
        world.fresh("one")
    await world.settle()
    assert m.forecast.needed(world.session()) == pytest.approx(30 * 0.4 / 0.9 - 0.4 / 0.9, abs=0.02)
    assert m.forecast.needed(world.session()) < needed


async def test_nothing_left(world):
    m = await _charging(world, soc=79)
    await world.wait(900)
    assert world.session() and m.forecast.shown_minutes(world.session()) == 5
