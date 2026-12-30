# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""One of power, total energy and session energy is enough."""

from datetime import timedelta

from homeassistant.util import dt as dt_util
import pytest

from custom_components.ev_charging.models import CounterPower

from .conftest import car, charger

NOW = dt_util.utcnow()


def feed(meter, readings):
    """Add readings given as (seconds, kWh)."""
    for seconds, value in readings:
        meter.add(value, NOW + timedelta(seconds=seconds))


def kw(meter, seconds):
    """Return power at a time."""
    return meter.kw(NOW + timedelta(seconds=seconds))


def test_power_from_counter():
    meter = CounterPower()
    feed(meter, [(0, 100), (50, 100.1)])
    assert kw(meter, 60) is None  # nobody knows when the first step began
    feed(meter, [(140, 100.2), (230, 100.3), (320, 100.4)])  # 0.1 kWh in 90 s
    assert kw(meter, 320) == pytest.approx(4)
    assert kw(meter, 400) == pytest.approx(4)
    # Nothing for ten minutes means at most one step in that time.
    assert kw(meter, 920) == pytest.approx(0.6)


def test_only_recent_steps_count():
    meter = CounterPower()
    feed(meter, [(i * 60, 10 + i * 0.1) for i in range(10)])  # 6 kW
    feed(meter, [(540 + i * 60, 10.9 + i * 0.05) for i in range(1, 7)])  # 3 kW
    assert kw(meter, 900) == pytest.approx(3)


def test_coarse_counter_burst_and_reset():
    coarse = CounterPower()
    feed(coarse, [(0, 7), (900, 8), (2700, 9)])  # whole kWh in 30 minutes
    assert kw(coarse, 2700) == pytest.approx(2)
    burst = CounterPower()
    feed(burst, [(0, 1), (300, 1.4), (301, 1.5)])
    assert kw(burst, 301) is None
    reset = CounterPower()
    feed(reset, [(0, 20), (60, 20.2), (120, 0), (180, 0.1), (240, 0.2)])
    assert kw(reset, 240) == pytest.approx(6)
    feed(reset, [(250, 0.19)])  # rounding
    assert kw(reset, 250) == pytest.approx(6)


@pytest.mark.parametrize("start", [100, 0])
async def test_counter_only_charger(hass, world, start):
    """A total counter and a counter of one session, which still shows the last session at the start."""
    m = await world.setup(car(), charger(only=("switch", "connection", "state", "energy_total")))
    a = world.id("A")
    world.set("sensor.a_energy", start or 9, unit_of_measurement="kWh")
    await world.plug()
    await world.act("start_charging", charger="A", target_energy=20)
    await world.charge()
    assert m.provided_power(a) is None
    for step in range(1, 9):
        await world.wait(60)
        world.set("sensor.a_energy", round(start + step * 0.1, 1), unit_of_measurement="kWh")
        await world.settle()
    assert m.provided_power(a) == 6
    assert world.session().provided.kwh == pytest.approx(0.8)
    needed, end = m.forecast(world.session())
    assert needed == pytest.approx(19.2) and end is not None
    state = next(
        s for s in hass.states.async_all("sensor") if s.entity_id.endswith("a_power_from_the_charger")
    )
    assert state.state == "6000" and state.attributes["source"] == "counter"
    await world.pause()
    assert m.provided_power(a) == 0
    await world.act("stop_charging", charger="A")
    await world.wait(200)
    assert m.store.totals[a]["energy_provided"] == pytest.approx(0.8)


async def test_measured_power_wins(world):
    m = await world.setup(car(), charger())
    await world.plug()
    await world.act("start_charging", charger="A")
    await world.charge(watts=7000)
    for step in range(1, 5):
        await world.wait(60)
        world.set("sensor.a_energy", 100 + step, unit_of_measurement="kWh")
    await world.settle()
    assert m.provided_power(world.id("A")) == 7 and m.power_source(world.id("A"), False) == "power"


async def test_car_counter(world):
    definition = car(drop=("battery_power",))
    definition["data"]["entities"]["energy_total"] = "sensor.one_energy"
    world.set("sensor.one_energy", 500, unit_of_measurement="kWh")
    m = await world.setup(definition, charger())
    a = world.id("A")
    await world.plug()
    await world.act("start_charging", charger="A")
    await world.charge()
    for step in range(1, 6):
        await world.wait(60)
        world.set("sensor.one_energy", 500 + step * 0.15, unit_of_measurement="kWh")
        await world.settle()
    assert m.useful_power(a) == 9 and m.power_source(a, True) == "counter"
