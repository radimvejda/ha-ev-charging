# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""The car is asked for fresh data when its charger reports a change."""

import pytest

from .conftest import car, charger


async def _charging(world, **options):
    """Charge for a while, so that the requests at the start are over."""
    m = await world.setup(car(), charger(), **options)
    await world.plug()
    await world.act("start_charging", charger="A")
    await world.charge()
    await world.wait(150)
    return m


async def _polls(world, seconds):
    before = world.polls
    await world.wait(seconds)
    return world.polls - before


def _power(world, watts):
    world.set("sensor.a_power", watts, unit_of_measurement="W")


@pytest.mark.parametrize(("poll_minutes", "asked"), [(60, 1), (0, 0)])
async def test_change_of_power(world, poll_minutes, asked):
    await _charging(world, poll_minutes=poll_minutes)
    assert await _polls(world, 600) == 0
    _power(world, 5500)
    assert await _polls(world, 10) == 0
    assert await _polls(world, 20) == asked
    assert await _polls(world, 600) == 0


async def test_small_and_short_changes_are_left_out(world):
    await _charging(world, poll_minutes=60)
    before = world.polls
    for watts in (10700, 11300, 10200, 11000) * 10:
        _power(world, watts)
        await world.wait(10)
    _power(world, 5500)
    await world.wait(10)
    _power(world, 11000)
    await world.wait(300)
    assert world.polls == before


async def test_changing_power_does_not_ask_too_often(world):
    await _charging(world, poll_minutes=60)
    before = world.polls
    for step in range(60):
        _power(world, 4000 if step // 3 % 2 else 9000)
        await world.wait(10)
    assert 2 <= world.polls - before <= 5


async def test_start_and_pause(world):
    """A break of the charger is followed even with the regular requests turned off."""
    await world.setup(car(), charger(), poll_minutes=0)
    await world.plug()
    world.set("switch.a", "on")
    await world.wait(900)
    await world.charge()
    assert world.session().car_id == world.id("ONE")
    assert await _polls(world, 100) == 1
    await world.pause()
    assert await _polls(world, 300) == 1
    assert world.session().state == "paused"


async def test_unavailable_charger_is_not_a_change(world):
    await _charging(world, poll_minutes=60)
    world.set("sensor.a_state", "unavailable")
    world.set("sensor.a_power", "unavailable")
    assert await _polls(world, 200) == 0
