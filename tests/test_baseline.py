# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Energy from the very start of charging, and chargers that were away."""

from datetime import UTC, datetime, timedelta

from homeassistant.util import dt as dt_util
import pytest

from custom_components.ev_charging.baseline import IdleCounter, start_of_growth
from custom_components.ev_charging.stored import from_stored, to_stored

from .conftest import car, charger

NOW = datetime(2026, 12, 30, 12, tzinfo=UTC)


def _energy(world, value):
    world.set("sensor.a_energy", value, unit_of_measurement="kWh")


def _away(world):
    for key in ("switch.a", "sensor.a_state", "sensor.a_power", "sensor.a_energy"):
        world.set(key, "unavailable")


def _back(world, energy, state="insert", switch="off", watts=0):
    world.set("switch.a", switch)
    world.set("sensor.a_state", state)
    world.set("sensor.a_power", watts, unit_of_measurement="W")
    _energy(world, energy)


async def _ready(world, *subentries):
    m = await world.setup(*(subentries or (car(), charger())))
    await world.plug()
    await world.wait(900)
    return m


async def test_growth_before_charging_is_reported(world):
    """The counter was faster than the state of the charger."""
    await _ready(world)
    grown = dt_util.utcnow()
    _energy(world, 100.3)
    await world.wait(120)
    _energy(world, 100.6)
    await world.wait(60)
    await world.charge()
    session = world.session()
    assert session.origin == "external" and session.energy.provided.kwh == pytest.approx(0.6)
    assert abs((session.progress.began - grown).total_seconds()) <= 10
    assert session.progress.charging_seconds == pytest.approx(180, abs=10)


async def test_growth_together_with_charging(world):
    await _ready(world)
    _energy(world, 100.3)
    await world.charge()
    assert world.session().energy.provided.kwh == pytest.approx(0.3)


async def test_growth_without_charging_is_dropped(world):
    await _ready(world)
    _energy(world, 100.3)
    await world.wait(700)
    await world.charge()
    assert world.session().energy.provided.kwh in (None, 0)


async def test_late_state_of_charge(world):
    """The charger reports charging later than the car, whose battery has moved meanwhile."""
    await _ready(world)
    world.set("binary_sensor.one_charging", "on")
    world.set("sensor.one_soc", 51)
    world.fresh("one")
    await world.charge()
    assert world.session().battery.start_soc == 50


async def test_charger_away_at_rest(world):
    """Used elsewhere: the difference belongs to nobody, even when the old value comes first."""
    await _ready(world)
    _away(world)
    await world.wait(7200)
    _back(world, 100)
    await world.wait(60)
    _energy(world, 120)
    await world.wait(60)
    await world.charge()
    assert world.session().energy.provided.kwh in (None, 0)
    _energy(world, 120.5)
    await world.settle()
    assert world.session().energy.provided.kwh == pytest.approx(0.5)


async def _outage(world, seconds, **back):
    m = await _ready(world)
    await world.charge()
    await world.wait(300)
    _energy(world, 101)
    await world.settle()
    _away(world)
    await world.wait(seconds)
    _back(world, **back)
    await world.settle()
    return m


async def test_still_charging_after_an_outage(world):
    await _outage(world, 3600, energy=112, state="charging", switch="on", watts=11000)
    await world.wait(60)
    assert world.session().energy.provided.kwh == pytest.approx(12)


async def test_car_stayed_connected(world):
    m = await _outage(world, 3600, energy=112)
    world.fresh("one")
    world.set("binary_sensor.one_charging", "off")
    await world.wait(60)
    world.fresh("one")
    await world.wait(60)
    session = world.session() or m.closing.finishing[0]
    assert session.energy.provided.kwh == pytest.approx(12) and not session.energy.doubtful


async def test_charger_was_used_elsewhere(world):
    """The car was unplugged during the outage, so the session ends with the value before it."""
    m = await _outage(world, 60, energy=101, state="charging", switch="on", watts=11000)
    _away(world)
    world.set("binary_sensor.one_plug", "off")
    world.set("binary_sensor.one_charging", "off")
    world.fresh("one")
    await world.wait(3600)
    _back(world, 130, state="free")
    world.fresh("one")
    await world.wait(60)
    await world.finish()
    record = m.store.history[-1]
    assert record["energy_provided"] == 1 and not record["energy_provided_verified"]
    assert world.session() is None


async def test_guest_after_an_outage(world):
    """Nobody can confirm where the charger was."""
    m = await world.setup(car(), charger())
    await world.plug(None)
    await world.act("assign_car", charger="A", mode="guest")
    await world.act("start_charging", charger="A")
    await world.charge(None)
    await world.wait(60)
    _energy(world, 101)
    await world.settle()
    _away(world)
    await world.wait(3600)
    _back(world, 130)
    await world.finish()
    await world.finish()
    record = m.store.history[-1]
    assert record["energy_provided"] == 1 and record["end_reason"] == "connection_lost"
    assert not record["energy_provided_verified"]


async def test_short_outage_changes_nothing(world):
    await _outage(world, 120, energy=101.4, state="charging", switch="on", watts=11000)
    await world.wait(30)
    assert world.session().energy.provided.kwh == pytest.approx(1.4)


def _points(*pairs):
    return [(NOW - timedelta(minutes=minutes), value) for minutes, value in pairs]


@pytest.mark.parametrize(
    ("points", "expected"),
    [
        (_points((300, 90), (120, 100), (12, 100.5), (7, 101), (2, 101.5)), (12, 100)),
        # Not available meanwhile: nothing before it is used.
        (_points((300, 90), (30, None), (12, 100.5), (7, 101), (2, 101.5)), (12, 100.5)),
        # A replaced or reset counter
        (_points((60, 500), (12, 0), (2, 0.5)), (12, 0)),
        # It has not grown lately.
        (_points((300, 90), (60, 100)), None),
        ([], None),
    ],
)
def test_start_in_history(points, expected):
    found = start_of_growth(points, NOW)
    assert found == (expected and (NOW - timedelta(minutes=expected[0]), expected[1]))


def test_impossible_growth_is_another_value():
    counter = IdleCounter("sensor.x", 100, 100, NOW)
    counter.observe(150, NOW + timedelta(minutes=1), 22)
    assert counter.grown is None and counter.base == 150
    assert from_stored(IdleCounter, to_stored(counter)) == counter


async def test_start_found_in_history(hass, world, monkeypatch):
    """The integration was added, or Home Assistant started, when charging was already on."""
    from homeassistant.components.recorder import history
    from homeassistant.core import State

    class Recorder:
        async def async_add_executor_job(self, target, *args):
            return target(*args)

    now = dt_util.utcnow()

    def changes(_hass, _since, _until, entity_id):
        return {
            entity_id: [
                State(
                    entity_id,
                    str(value),
                    {"unit_of_measurement": "kWh"},
                    last_changed=now - timedelta(minutes=at),
                )
                for at, value in ((120, 98), (12, 99), (7, 99.5), (2, 100))
            ]
        }

    monkeypatch.setattr("homeassistant.components.recorder.get_instance", lambda _hass: Recorder())
    monkeypatch.setattr(history, "state_changes_during_period", changes)
    hass.config.components.add("recorder")
    world.set("binary_sensor.one_plug", "on")
    world.set("switch.a", "on")
    await world.charge()
    await world.setup(car(), charger())
    await world.wait(20)
    session = world.session()
    assert session.energy.provided.kwh == pytest.approx(2)
    assert session.progress.began == now - timedelta(minutes=12)
