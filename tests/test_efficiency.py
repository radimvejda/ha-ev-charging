# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Efficiency during charging, from readings that never come at the same time."""

from datetime import UTC, datetime, timedelta
import random

import pytest

from custom_components.ev_charging.metering import Comparison
from custom_components.ev_charging.stored import from_stored, to_stored

START = datetime(2026, 12, 31, 12, tzinfo=UTC)


def _at(minutes):
    return START + timedelta(minutes=minutes)


def _run(points, least=1):
    """Send (minute, side, energy) and return the efficiency after each of them."""
    comparison, shown = Comparison(), []
    comparison.provided.first_value = comparison.stored.first_value = -1
    for minute, side, energy in points:
        getattr(comparison, side).add_value(_at(minute), energy, _at(minute))
        comparison.update(least)
        shown.append(comparison.percent)
    return comparison, shown


@pytest.mark.parametrize("charger_first", [False, True])
def test_energy_between_two_readings(charger_first):
    """The other side is calculated by the position between its readings, whichever side comes first."""
    if charger_first:
        # The car at 8 is compared with the charger between 4 and 12: 4 + 8 * 0.5 = 8 kWh.
        points = [(0, "provided", 0), (0, "stored", 0), (4, "provided", 4), (8, "stored", 6)]
        points.append((12, "provided", 12))
    else:
        # The charger at 7 is compared with the car between 4 and 8: 3 + 4 * 0.75 = 6 kWh.
        points = [(0, "provided", 0), (0, "stored", 0), (4, "stored", 3), (7, "provided", 8)]
        points.append((8, "stored", 7))
    _, shown = _run(points)
    assert shown[-1] == 75


def _swing(delay, watts=6.0, car_every=5, charger_every=5, hours=2.0):
    """Charge with 90 % and return the efficiencies shown."""
    events = [
        (minute + 0.4, "stored", 0.9 * watts * minute / 60) for minute in range(0, int(hours * 60), car_every)
    ]
    last = -1.0
    for minute in range(0, int(hours * 60), charger_every):
        last = max(last + 0.1, minute + delay())
        events.append((last, "provided", watts * minute / 60))
    return [value for value in _run(sorted(events), least=2)[1] if value is not None]


def test_steady_delay_does_not_matter():
    for delay in (0, 2, 13):
        for every in (3, 5, 12):
            shown = _swing(lambda delay=delay: delay, charger_every=every)
            assert min(shown) >= 89.8 and max(shown) <= 90.2


def test_changing_delay_fades_out():
    """What is not known cannot be calculated, but it weighs less with more energy."""
    source = random.Random(1)
    shown = _swing(lambda: source.uniform(2, 4), hours=4)
    assert all(abs(value - 90) < 9 for value in shown)
    assert all(abs(value - 90) < 2 for value in shown[len(shown) // 2 :])


def test_power_changes_evenly_between_readings():
    comparison = Comparison()
    comparison.stored.add_power(_at(0), 4, _at(0))
    comparison.stored.add_power(_at(30), 8, _at(30))
    assert comparison.stored.energy_at(_at(30)) == 3
    # The time of the readings changes first, the power right after it, and the time next again first.
    comparison.stored.add_power(_at(60), 8, _at(60))
    comparison.stored.add_power(_at(60), 4, _at(60) + timedelta(seconds=1))
    comparison.stored.add_power(_at(60), 10, _at(65))
    comparison.stored.add_power(_at(90), 10, _at(65))
    assert comparison.stored.energy_at(_at(90)) == 3 + 3 + 3.5


def test_break_is_left_out():
    comparison, _ = _run([(0, "provided", 0), (0, "stored", 0), (30, "provided", 4), (30, "stored", 3)])
    assert comparison.percent == 75
    comparison.interrupt()
    for minute, provided, stored in ((90, 4, 3), (95, 4.5, 3.4), (155, 8.5, 6.4)):
        comparison.provided.add_value(_at(minute), provided, _at(minute))
        comparison.stored.add_value(_at(minute), stored, _at(minute))
        comparison.update(1)
    assert comparison.percent == 75


def test_long_silence_of_one_side_and_restart():
    comparison, _ = _run([(0, "provided", 0), (0, "stored", 0)])
    for step in range(1, 2001):
        comparison.provided.add_value(_at(step), step / 10, _at(step))
    assert len(comparison.provided.points) <= 240
    comparison = from_stored(Comparison, to_stored(comparison))
    comparison.stored.add_value(_at(2000), 180, _at(2000))
    comparison.update(1)
    assert comparison.percent == 90 and len(comparison.provided.points) <= 2


async def test_real_order_of_data(world):
    """The car is asked every five minutes, its values change one by one and the charger is late."""
    from .conftest import car, charger

    world.set("sensor.one_soc", 30)
    m = await world.setup(car(), charger())
    world.silent.add("button.one_poll")
    await world.plug()
    await world.act("start_charging", charger="A")
    await world.charge(watts=6000)
    session, shown = world.session(), []
    for step in range(1, 241):
        await world.wait(30)
        if step % 10 == 4:
            watts = 5400 + (step % 3 - 1) * 100
            changes = [lambda: world.fresh("one")]
            changes.append(lambda watts=watts: world.set("sensor.one_power", -watts, unit_of_measurement="W"))
            for change in changes if step % 20 == 4 else reversed(changes):
                change()
        if step % 12 == 0:
            world.set("sensor.a_energy", 100 + 0.1 * (step / 2 - 3), unit_of_measurement="kWh")
        await world.settle()
        if (value := session.energy.comparison.percent) is not None:
            shown.append(value)
    assert m.results.useful_energy(session)[1] == "power"
    assert len(shown) > 100 and min(shown) >= 88.5 and max(shown) <= 91.5
