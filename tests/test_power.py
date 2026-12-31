# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""One of power, total energy and session energy is enough."""

from datetime import timedelta

from homeassistant.util import dt as dt_util
import pytest

from custom_components.ev_charging.engine.results import efficiency
from custom_components.ev_charging.metering import CounterPower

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
    assert m.results.provided_power(a) is None
    for step in range(1, 9):
        await world.wait(60)
        world.set("sensor.a_energy", round(start + step * 0.1, 1), unit_of_measurement="kWh")
        await world.settle()
    assert m.results.provided_power(a) == 6
    assert world.session().energy.provided.kwh == pytest.approx(0.8)
    needed, end = m.forecast.needed(world.session()), m.forecast.end(world.session())
    assert needed == pytest.approx(19.2) and end is not None
    state = next(s for s in hass.states.async_all("sensor") if s.entity_id.endswith("a_charger_power"))
    assert state.state == "6000" and state.attributes["source"] == "counter"
    await world.pause()
    assert m.results.provided_power(a) == 0
    await world.act("stop_charging", charger="A")
    await world.finish()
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
    assert (
        m.results.provided_power(world.id("A")) == 7
        and m.results.power_source(world.id("A"), False) == "power"
    )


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
    assert m.results.useful_power(a) == 9 and m.results.power_source(a, True) == "counter"


async def _drive(world, minutes, *, provided, stored, total):
    """Charge for some minutes; the counter of the charger moves every minute."""
    for _ in range(minutes):
        await world.wait(60)
        total += provided / 60
        world.set("sensor.a_energy", round(total, 3), unit_of_measurement="kWh")
        if stored is not None:
            world.set("sensor.one_power", -stored * 1000, unit_of_measurement="W")
            world.fresh("one")
        await world.settle()
    return total


async def _start(world, **changes):
    m = await world.setup(car(**changes), charger())
    await world.plug()
    await world.act("start_charging", charger="A")
    await world.charge()
    return m


async def test_stored_energy_comes_from_power_not_from_whole_percents(world):
    m = await _start(world)
    total = await _drive(world, 20, provided=10, stored=9, total=100)
    # Rounding of the state of charge would give more than the charger provided.
    world.set("sensor.one_soc", 58, unit_of_measurement="%")
    await _drive(world, 10, provided=10, stored=9, total=total)
    session = world.session()
    useful, source = m.results.useful_energy(session)
    assert source == "power" and useful / session.energy.provided.kwh == pytest.approx(0.9, abs=0.02)


async def test_late_and_missing_power_is_filled_in(hass, world):
    m = await _start(world)
    # The car still says zero from before the start.
    total = await _drive(world, 5, provided=10, stored=0, total=100)
    total = await _drive(world, 20, provided=10, stored=9, total=total)
    world.set("sensor.one_power", "unavailable")
    total = await _drive(world, 5, provided=10, stored=None, total=total)
    # Home Assistant was restarted and the counter moved meanwhile.
    await hass.config_entries.async_unload(world.entry.entry_id)
    world.freezer.tick(600)
    world.set("sensor.a_energy", total + 10 / 6, unit_of_measurement="kWh")
    assert await hass.config_entries.async_setup(world.entry.entry_id)
    m = world.entry.runtime_data
    await _drive(world, 20, provided=10, stored=9, total=total + 10 / 6)
    session = world.session()
    useful, source = m.results.useful_energy(session)
    assert session.energy.provided.kwh == pytest.approx(10, abs=0.1)
    assert source == "power" and useful == pytest.approx(9, abs=0.3)


@pytest.mark.parametrize("stored", [None, 0, 1, 20], ids=["no data", "zero", "too low", "too high"])
async def test_soc_when_power_is_not_usable(world, stored):
    m = await _start(world)
    await _drive(world, 30, provided=10, stored=stored, total=100)
    world.set("sensor.one_soc", 57, unit_of_measurement="%")
    await world.settle()
    assert m.results.useful_energy(world.session())[1] == "soc"


@pytest.mark.parametrize(("useful", "shown"), [(9.0, 90.0), (10.0, 100.0), (10.1, None), (12.0, None)])
def test_impossible_efficiency_is_not_shown(useful, shown):
    assert efficiency(10.0, useful) == shown
