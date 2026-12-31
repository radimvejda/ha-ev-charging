# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""End of a session: charging stops first, the last data come later."""

from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import async_mock_service

from custom_components.ev_charging.const import EVENT_SESSION_FINISHED, EVENT_STOP_REQUIRED

from .conftest import car, charger


def _energy(world, value, name="a"):
    world.set(f"sensor.{name}_energy", value, unit_of_measurement="kWh")


async def _started(world, *subentries, **data):
    m = await world.setup(*(subentries or (car(), charger())))
    await world.plug()
    await world.act("start_charging", charger="A", **data)
    await world.charge()
    return m


def _total(hass, m, device_id, key="total_energy_provided"):
    entity = next(
        e for e in hass.data["entity_registry"].entities.values() if e.unique_id == f"{device_id}_{key}"
    )
    return float(hass.states.get(entity.entity_id).state)


async def test_counter_that_reports_late(hass, world):
    """The counter comes every five minutes, the last time after the end of charging."""
    finished = []
    hass.bus.async_listen(EVENT_SESSION_FINISHED, lambda event: finished.append(event.data))
    m = await _started(world, target_soc=60)
    a, one = world.id("A"), world.id("ONE")
    for step in range(1, 8):
        await world.wait(300)
        _energy(world, round(100 + step * 0.95, 2))
        await world.settle()
    await world.wait(180)
    world.set("sensor.one_soc", 60)
    world.fresh("one")
    await world.settle()
    assert world.session() is None and hass.states.get("switch.a").state == "off"
    await world.pause()
    assert m.status.of_charger(a) == m.status.of_car(one) == "stopping"
    await world.wait(120)
    world.fresh("one")
    await world.settle()
    assert not m.store.history and m.status.of_charger(a) == "stopping"
    _energy(world, 107.2)
    await world.wait(60)
    assert _total(hass, m, a) == _total(hass, m, one) == 7.2
    await world.wait(70)
    record = m.store.history[-1]
    assert record["energy_provided"] == 7.2 and record["energy_provided_verified"]
    assert len(finished) == 1 and m.status.of_charger(a) == "connected"
    # The end is when charging stopped, not when the last data came.
    assert record["charging_minutes"] == pytest.approx(38, abs=1)
    assert _total(hass, m, a) == _total(hass, m, one) == 7.2


async def test_energy_until_charging_really_stops(world):
    """After the command charging goes on until the charger or the car says otherwise."""
    m = await _started(world)
    await world.wait(60)
    await world.act("stop_charging", charger="A")
    await world.wait(30)
    ((old),) = m.closing.finishing
    assert (
        old.state == "stopping"
        and old.progress.ended is None
        and m.status.of_charger(world.id("A")) == "stopping"
    )
    assert m.results.provided_power(world.id("A")) == 11
    _energy(world, 100.4)
    await world.pause()
    assert old.progress.ended and old.energy.provided.kwh == pytest.approx(0.4)


async def test_car_confirms_the_end(world):
    m = await _started(world)
    await world.wait(60)
    await world.act("stop_charging", charger="A")
    await world.wait(20)
    world.set("binary_sensor.one_charging", "off")
    world.fresh("one")
    await world.settle()
    ((old),) = m.closing.finishing
    assert old.state == "settling" and old.progress.ended
    # The charger still reports power for a while; it is not another session.
    await world.wait(60)
    assert world.session() is None
    await world.pause()
    await world.finish()
    assert len(m.store.history) == 1


async def test_no_data_after_the_end(world):
    m = await _started(world)
    world.silent.add("button.one_poll")
    await world.wait(300)
    _energy(world, 101)
    await world.wait(60)
    await world.act("stop_charging", charger="A")
    await world.pause()
    await world.wait(570)
    assert not m.store.history
    await world.wait(50)
    record = m.store.history[-1]
    assert record["energy_provided"] == 1
    assert not record["energy_provided_verified"] and not record["end_soc_verified"]


async def test_next_charging_closes_the_previous(world):
    m = await _started(world)
    await world.wait(300)
    _energy(world, 101)
    await world.act("stop_charging", charger="A")
    await world.pause()
    await world.wait(30)
    _energy(world, 101.2)
    await world.settle()
    assert not m.store.history
    await world.act("start_charging", charger="A")
    assert [record["energy_provided"] for record in m.store.history] == [1.2]
    await world.charge()
    await world.wait(300)
    _energy(world, 102)
    await world.settle()
    assert world.session().energy.provided.kwh == pytest.approx(0.8)
    await world.finish()
    assert len(m.store.history) == 1 and world.session()


async def test_restart_while_finishing(hass, world):
    m = await _started(world)
    await world.wait(300)
    _energy(world, 101)
    await world.act("stop_charging", charger="A")
    await world.pause()
    assert await hass.config_entries.async_reload(world.entry.entry_id)
    await world.settle()
    m = world.manager
    assert m.status.of_charger(world.id("A")) == "stopping" and _total(hass, m, world.id("A")) == 1
    _energy(world, 101.3)
    await world.finish()
    assert [record["energy_provided"] for record in m.store.history] == [1.3]
    assert _total(hass, m, world.id("A")) == 1.3
    assert await hass.config_entries.async_reload(world.entry.entry_id)
    await world.settle()
    assert _total(hass, world.manager, world.id("A")) == 1.3


async def test_car_that_does_not_stop(hass, world):
    """Only the car can stop, and it does not listen."""
    events = []
    hass.bus.async_listen(EVENT_STOP_REQUIRED, events.append)
    definition = car()
    definition["data"]["entities"]["stop_button"] = "button.one_stop"
    world.set("button.one_stop", "unknown")
    m = await world.setup(definition, charger(only=("connection", "state", "power", "energy_total")))
    await world.plug()
    await world.charge()
    await world.wait(60)
    m.actions.async_stop_by_car(world.id("ONE"))
    await world.settle()
    world.calls.clear()
    await world.wait(900)
    assert world.calls.count(("press", "button.one_stop")) in (2, 3) and len(events) == 1
    assert m.status.of_charger(world.id("A")) == "stopping" and not m.store.history
    _energy(world, 103)
    await world.pause()
    await world.finish()
    assert m.store.history[-1]["energy_provided"] == 3


async def test_totals_grow_during_a_session(hass, world):
    """A car recognized later gets everything from the start; energy outside sessions is not added."""
    m = await world.setup(car(), car("Two"), charger())
    a, one = world.id("A"), world.id("ONE")
    await world.plug(None)
    await world.wait(900)
    await world.charge(None)
    await world.wait(120)
    _energy(world, 100.5)
    await world.settle()
    assert _total(hass, m, a) == 0.5 and _total(hass, m, one) == 0
    world.set("binary_sensor.one_plug", "on")
    world.set("binary_sensor.one_charging", "on")
    world.fresh("one")
    await world.act("assign_car", charger="A", car="ONE")
    assert _total(hass, m, a) == _total(hass, m, one) == 0.5
    assert _total(hass, m, one, "total_energy_useful") == 0
    await world.act("stop_charging", charger="A")
    await world.pause()
    await world.finish()
    _energy(world, 110)
    await world.wait(60)
    assert _total(hass, m, a) == _total(hass, m, one) == 0.5


async def _stuck(world, *drop):
    """Stop a charger that turns off, but whose state stays at charging."""
    box = charger(only=("switch", "connection", "state", "power", "energy_total"))
    m = await _started(world, car(drop=drop), box)
    world.set("sensor.one_power", -5000, unit_of_measurement="W")
    world.silent.add("button.one_poll")
    await world.wait(300)
    _energy(world, 101)
    await world.wait(120)
    await world.act("stop_charging", charger="A")
    return m, dt_util.utcnow()


async def test_charger_that_sends_the_end_late(hass, world):
    """Real case: the car stopped in a minute, the charger said so after 12.5 minutes."""
    m, stopped = await _stuck(world)
    refreshed = async_mock_service(hass, "homeassistant", "update_entity")
    a = world.id("A")
    await world.wait(60)
    world.set("sensor.one_power", 0, unit_of_measurement="W")
    world.fresh("one")
    await world.settle()
    ((old),) = m.closing.finishing
    assert old.state == "settling" and old.progress.ended == stopped
    await world.wait(390)
    _energy(world, 101.4)
    await world.wait(120)
    assert world.session() is None and m.status.of_charger(a) == "stopping" and not m.store.history
    assert m.results.provided_power(a) == 0
    await world.wait(180)
    assert not m.store.history
    assert "sensor.a_state" in refreshed[0].data["entity_id"] and 5 <= len(refreshed) <= 13
    _energy(world, 101.6)
    await world.pause(None)
    await world.wait(110)
    assert not m.store.history
    await world.wait(20)
    (record,) = m.store.history
    assert record["energy_provided"] == 1.6 and record["energy_provided_verified"]
    # It ended when the switch turned off.
    assert record["end"] == stopped.isoformat() and record["charging_minutes"] == pytest.approx(7, abs=0.2)
    assert world.session() is None and len(m.store.history) == 1
    await world.charge()
    assert not world.session().energy.provided.kwh
    assert world.session().origin == "external" and "stale_charging" not in m.store.known.get(a, {})


@pytest.mark.parametrize("lost", ["charger", "state", "nothing"])
async def test_stuck_charger_is_waited_for(hass, world, lost):
    """The final data have no limit, not even over a restart, until the connection is lost."""
    m, stopped = await _stuck(world, "battery_power")
    a = world.id("A")
    await world.wait(1200)
    # One late report is not new charging.
    _energy(world, 101.5)
    await world.wait(3600)
    assert world.session() is None and not m.store.history
    assert m.status.of_charger(a) == "stopping" and m.results.provided_power(a) == 0
    # Neither is a restart of Home Assistant.
    assert await hass.config_entries.async_reload(world.entry.entry_id)
    await world.wait(900)
    m = world.manager
    assert world.session() is None and not m.store.history
    if lost == "nothing":
        await world.pause()
        await world.wait(590)
        assert not m.store.history
        await world.wait(20)
    else:
        # A short outage changes nothing.
        for seconds in (200, 310):
            assert not m.store.history
            for key in ("state", "power", "energy") if lost == "charger" else ("state", "power"):
                world.set(f"sensor.a_{key}", "unavailable")
            await world.wait(seconds)
            if seconds == 200:
                world.set("sensor.a_state", "charging")
                world.set("sensor.a_power", 11000, unit_of_measurement="W")
                _energy(world, 101.5)
                await world.wait(400)
    (record,) = m.store.history
    assert record["end"] == stopped.isoformat() and record["energy_provided"] == 1.5
    assert record["energy_provided_verified"] is (lost != "charger")
    assert world.session() is None


@pytest.mark.parametrize("proof", ["switch", "power of the car", "car", "counter", "power", "restart"])
async def test_new_charging_at_a_stuck_charger(hass, world, proof):
    m, _ = await _stuck(world, *(() if proof == "power of the car" else ("battery_power",)))
    if proof == "power of the car":
        world.set("sensor.one_power", 0, unit_of_measurement="W")
    await world.wait(1800)
    assert world.session() is None and not m.store.history
    if proof == "switch":
        world.set("switch.a", "on")
    elif proof == "power of the car":
        world.set("sensor.one_power", -5000, unit_of_measurement="W")
    elif proof == "car":
        world.set("binary_sensor.one_charging", "off")
        await world.wait(60)
        world.set("binary_sensor.one_charging", "on")
    elif proof == "counter":
        for value in (101.4, 101.8):
            await world.wait(300)
            _energy(world, value)
            await world.settle()
    elif proof == "power":
        world.set("sensor.a_power", 10800, unit_of_measurement="W")
    else:
        # Turned on while Home Assistant was off
        assert await hass.config_entries.async_unload(world.entry.entry_id)
        world.set("switch.a", "on")
        assert await hass.config_entries.async_setup(world.entry.entry_id)
    await world.wait(10)
    assert world.session() and world.session().origin == "external"
    # The previous session is closed at once.
    assert len(world.manager.store.history) == 1


async def test_counter_does_not_outvote_the_car(world):
    m, _ = await _stuck(world)
    world.set("sensor.one_power", 0, unit_of_measurement="W")
    await world.wait(1800)
    for value in (101.4, 101.8, 102):
        await world.wait(300)
        _energy(world, value)
        await world.settle()
    assert world.session() is None and not m.store.history


async def test_energy_still_flowing_with_the_switch_off(world):
    """The switch says off, but the counter goes on, so the end is not confirmed."""
    m, _ = await _stuck(world)
    for step in range(1, 9):
        await world.wait(60)
        _energy(world, round(101 + step * 0.2, 1))
        await world.settle()
    ((old),) = m.closing.finishing
    assert old.state == "stopping" and old.energy.provided.kwh == pytest.approx(2.6)


async def _end_at_once(world, *steps, together=False):
    """Stop a charger that reports the end at once; its counter moved these seconds before that."""
    m = await _started(world)
    await world.wait(300)
    value = 101.0
    for wait in steps:
        _energy(world, value)
        value = round(value + 0.01, 2)
        await world.wait(wait)
    if together:
        _energy(world, value)
    await world.act("stop_charging", charger="A")
    await world.pause()
    return m


@pytest.mark.parametrize(("steps", "together"), [((10,) * 6, False), ((300,), True)])
async def test_final_counter_came_with_the_end(world, steps, together):
    """Real case: live data until the end, and then ten minutes of waiting for nothing."""
    m = await _end_at_once(world, *steps, together=together)
    await world.wait(60)
    world.fresh("one")
    assert not m.store.history
    await world.wait(80)
    (record,) = m.store.history
    assert record["energy_provided_verified"] and record["energy_provided"] == (1.01 if together else 1.05)


async def test_counter_in_steps_is_waited_for(world):
    """A step a minute before the end says nothing about the energy after it."""
    m = await _end_at_once(world, 300, 300, 50)
    world.fresh("one")
    await world.wait(270)
    assert not m.store.history
    _energy(world, 101.9)
    await world.wait(130)
    (record,) = m.store.history
    assert record["energy_provided"] == 1.9 and record["energy_provided_verified"]


async def test_live_counter_of_a_silent_charger(world):
    """Without a report of the end from the charger itself, the counter is not known to be final."""
    m = await _started(world, car(), charger(only=("switch", "energy_total")))
    await world.wait(300)
    for step in range(6):
        _energy(world, round(101 + step / 100, 2))
        await world.wait(10)
    await world.act("stop_charging", charger="A")
    await world.pause()
    world.fresh("one")
    await world.wait(300)
    assert not m.store.history
