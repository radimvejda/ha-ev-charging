# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""The remaining time and the expected end."""

from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util
import pytest

from .conftest import car, charger, every


def _watts(world, provided=None, stored=None):
    if provided is not None:
        world.set("sensor.a_power", provided, unit_of_measurement="W")
    if stored is not None:
        world.set("sensor.one_power", -stored, unit_of_measurement="W")


async def _charging(world, *subentries, amps=8, soc=50, **options):
    """Charge from 8 A with 5.5 kW, of which 90 % reach the battery."""
    world.set("number.a_limit", amps, min=6, max=16, step=1)
    world.set("sensor.one_soc", soc)
    m = await world.setup(*(subentries or (car(), charger())), **options)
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
    assert m.forecast.needed(world.session()) == pytest.approx((30 - 1.5) * 0.4 / 0.9, abs=0.02)
    assert m.forecast.needed(world.session()) < needed


async def test_nothing_left(world):
    m = await _charging(world, soc=79)
    await world.wait(900)
    assert world.session() and m.forecast.shown_minutes(world.session()) == 5


async def test_time_goes_on_without_any_data(world):
    """Nothing comes for ten minutes, from the counter neither, so the end stays where it was."""
    m = await _charging(world, car(drop=("battery_power",)), charger())
    world.silent.add("button.one_poll")
    end, minutes = m.forecast.end(world.session()), _minutes(m, world)
    await world.wait(600)
    assert abs((m.forecast.end(world.session()) - end).total_seconds()) < 30
    assert _minutes(m, world) == pytest.approx(minutes - 10, abs=0.5)


async def test_time_goes_on_with_a_target_in_energy(world):
    """The counter moves once in five minutes."""
    m = await world.setup(car(), charger())
    await world.plug(None)
    await world.act("start_charging", charger="A", guest=True, target_energy=5)
    await world.charge(None, watts=6000)
    await world.wait(10)
    ends = []
    for step in range(1, 9):
        for _ in range(30):
            await world.wait(10)
            ends.append(m.forecast.end(world.session()))
        world.set("sensor.a_energy", 100 + step * 0.5, unit_of_measurement="kWh")
        await world.settle()
    assert (max(ends) - min(ends)).total_seconds() < 90


@pytest.mark.parametrize(("interval", "minutes"), [(5, 15), (1, 10), (20, 60), (0, 30)])
async def test_missing_state_of_charge(world, interval, minutes):
    """The last value is used for three requests for data, or for half an hour without them."""
    m = await _charging(world, car(intervals=every(charging=interval)), charger())
    session = world.session()
    needed = m.forecast.needed(session)
    world.set("sensor.one_soc", "unavailable")
    await world.wait(minutes * 60 - 30)
    assert m.results.soc(session) == 50 and 0 < m.forecast.needed(session) < needed
    await world.wait(60)
    assert world.session() is session
    assert m.results.soc(session) is None and m.forecast.needed(session) is None


async def test_kept_state_of_charge_does_not_end_charging(world):
    """The kept value has reached the target, but only the energy provided may end charging without the car."""
    m = await _charging(world)
    session = world.session()
    world.set("sensor.one_soc", "unavailable")
    await world.settle()
    session.battery.start_soc = 40
    m.targets.async_set_for_car(world.id("ONE"), 50)
    await world.wait(60)
    assert m.results.soc(session) == 50
    assert world.session() is session and session.progress.end_reason is None


@pytest.mark.parametrize("lost", ["power", "charger"])
async def test_missing_power(world, lost):
    """The last power is used for 15 minutes, or for 5 when the whole charger is away; it is not measured."""
    m = await _charging(world, car(drop=("battery_power",)), charger(only=("switch", "state", "power")))
    session, a = world.session(), world.id("A")
    delivered, minutes = session.energy.provided.kwh, _minutes(m, world)
    world.set("sensor.a_power", "unavailable")
    if lost == "charger":
        world.set("sensor.a_state", "unavailable")
    await world.wait(240)
    assert m.results.provided_power(a) == 5.5
    assert _minutes(m, world) == pytest.approx(minutes - 4, abs=0.5)
    assert session.energy.provided.kwh == pytest.approx(delivered, abs=0.02)
    await world.wait(120)
    assert m.results.provided_power(a) == (5.5 if lost == "power" else None)
    await world.wait(600)
    assert m.results.provided_power(a) is None and m.forecast.end(session) is None


async def test_steady_efficiency(hass, world):
    """Real case: a counter in steps of five minutes that come two minutes late made it swing by 30 %."""
    m = await _charging(world)
    session, shown = world.session(), []
    for step in range(1, 181):
        await world.wait(30)
        # Every five minutes the counter shows what was provided until two minutes before.
        if step % 10 == 0:
            world.set("sensor.a_energy", 100 + 5.5 * (step / 2) / 60, unit_of_measurement="kWh")
            await world.settle()
        if (value := session.energy.comparison.percent) is not None:
            shown.append(value)
        assert m.results.useful_energy(session)[1] == "power"
    assert len(shown) > 100 and min(shown) >= 88 and max(shown) <= 92
    # The record has the ratio of the final totals.
    await world.act("stop_charging", charger="A")
    await world.pause()
    _watts(world, stored=0)
    world.set("sensor.a_energy", 108.5, unit_of_measurement="kWh")
    await world.finish()
    record = m.store.history[-1]
    assert record["efficiency"] == round(record["energy_useful"] / record["energy_provided"] * 100, 1)


async def test_charger_that_counts_one_phase(hass, world):
    """Real case: the charger reported a third of the power, so 65 minutes were expected instead of 22."""
    world.set("number.a_limit", 10, min=8, max=16, step=1)
    world.set("sensor.one_soc", 75)
    m = await world.setup(car(capacity=43.2), charger())
    m.targets.async_set_for_car(world.id("ONE"), 80)
    await world.plug()
    await world.act("start_charging", charger="A")
    await world.charge(watts=2204)
    _watts(world, stored=5800)
    world.fresh("one")
    await world.wait(30)
    session = world.session()
    assert _minutes(m, world) == pytest.approx(22, abs=1)
    assert m.results.provided_power(world.id("A")) == 2.204
    # A lower current makes it longer at once, and the wrong power reported then changes nothing.
    world.silent.add("button.one_poll")
    before = _minutes(m, world)
    _set_current(world, 8)
    await world.settle()
    assert _minutes(m, world) == pytest.approx(before * 10 / 8, abs=0.3)
    _watts(world, 1800)
    await world.wait(40)
    assert _minutes(m, world) == pytest.approx(before * 10 / 8 - 0.7, abs=0.5)
    _watts(world, stored=4900)
    world.fresh("one")
    for _ in range(4):
        await world.wait(240)
        world.fresh("one")
    world.set("sensor.one_soc", 79)
    await world.settle()
    issue = ("ev_charging", f"energy_too_low_{world.id('A')}")
    assert _minutes(m, world) < 10 and not ir.async_get(hass).async_get_issue(*issue)
    world.set("sensor.a_energy", 100.6, unit_of_measurement="kWh")
    await world.act("stop_charging", charger="A")
    _watts(world, stored=0)
    await world.pause()
    await world.wait(20)
    world.set("sensor.a_energy", 100.7, unit_of_measurement="kWh")
    world.fresh("one")
    await world.finish()
    assert m.store.history[-1]["session_id"] == session.id
    assert ir.async_get(hass).async_get_issue(*issue)


async def test_lower_power_of_the_charger_is_believed(world):
    """The car does not know yet that the power has dropped, so its older value proves nothing."""
    m = await _charging(world)
    world.silent.add("button.one_poll")
    _watts(world, 3000)
    await world.wait(60)
    assert m.forecast._power(world.session(), dt_util.utcnow()) == 3
    # The car still says the same in a new message.
    world.fresh("one")
    await world.settle()
    assert m.forecast._power(world.session(), dt_util.utcnow()) == pytest.approx(5.5)


async def test_lower_current_of_a_car_with_one_phase(world):
    """The phases of the car are not known, and the car sends no power."""
    m = await _charging(world, car(drop=("battery_power",)), charger(), amps=10)
    _watts(world, 2200)
    await world.wait(10)
    before = _minutes(m, world)
    _set_current(world, 8)
    await world.settle()
    assert _minutes(m, world) == pytest.approx(before * 10 / 8, rel=0.02)


async def test_short_outage_of_power(world):
    """Late steps of the counter would give a much higher power than the real one."""
    m = await _charging(world, car(drop=("battery_power",)), charger())
    for value in (100.5, 101.2):
        world.set("sensor.a_energy", value, unit_of_measurement="kWh")
        await world.wait(65)
    minutes = _minutes(m, world)
    world.set("sensor.a_power", "unknown")
    await world.wait(10)
    assert _minutes(m, world) == pytest.approx(minutes, abs=0.5)


async def test_impossible_power(world):
    """Real case: 14.9 kW for a few seconds from a charger with 11 kW, and 10 minutes left instead of 65."""
    m = await _charging(
        world, car(drop=("battery_power",)), charger(only=("switch", "state", "power", "current_limit"))
    )
    a, session = world.id("A"), world.session()
    minutes, provided = _minutes(m, world), session.energy.provided.kwh
    _watts(world, 14900)
    await world.wait(10)
    assert m.results.provided_power(a) == 5.5
    assert _minutes(m, world) == pytest.approx(minutes, abs=0.5)
    # The limiter must not overlook a real overload.
    assert m.power_limit._session_power(session) == 14.9
    await world.wait(90)
    assert session.energy.provided.kwh - provided == pytest.approx(5.5 * 100 / 3600, abs=0.02)
    # Power that lasts is real and the settings are wrong.
    await world.wait(60)
    assert m.results.provided_power(a) == 14.9
    _watts(world, 5500)
    await world.settle()
    assert m.results.provided_power(a) == 5.5
