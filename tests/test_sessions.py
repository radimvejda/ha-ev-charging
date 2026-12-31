# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Lifecycle of sessions."""

import asyncio

from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util
import pytest

from .conftest import car, charger


async def test_whole_charge(hass, world):
    m = await world.setup(car(), charger())
    await world.plug()
    a, one = world.id("A"), world.id("ONE")
    assert m.assigned_car(a) == one
    m.targets.async_set_for_car(one, 80)
    await world.act("start_charging", charger="A")
    assert world.calls[-1] == ("turn_on", "switch.a")
    await world.charge()
    assert m.status.of_charger(a) == "charging"
    assert world.session().battery.start_soc == 50 and world.session().battery.start_soc_verified
    world.set("sensor.one_power", -12000, unit_of_measurement="W")
    await world.wait(600)
    assert m.results.useful_power(a) == 12
    await world.wait(3000)
    world.set("sensor.a_energy", 113.5, unit_of_measurement="kWh")
    world.set("sensor.one_soc", 80)
    world.fresh("one")
    await world.settle()
    assert world.session() is None and hass.states.get("switch.a").state == "off"
    await world.pause()
    await world.finish()
    record = m.store.history[-1]
    assert record["end_reason"] == "target_reached"
    assert (record["car"], record["charger"]) == ("ONE", "A")
    assert record["energy_provided"] == 13.5
    assert (
        record["energy_useful"] == pytest.approx(12, abs=0.05) and record["energy_useful_source"] == "power"
    )
    assert record["efficiency"] == pytest.approx(88.9, abs=0.4)
    assert (record["start_soc"], record["end_soc"], record["end_soc_verified"]) == (50, 80, True)
    assert record["charging_minutes"] == pytest.approx(60, abs=0.5)
    for key in (a, one):
        assert m.store.totals[key]["sessions"] == 1
        assert m.store.totals[key]["energy_provided"] == 13.5


async def test_stop_while_preparing(hass, world):
    m = await world.setup(car(), charger())
    await world.plug()
    world.silent.add("button.one_poll")
    await world.wait(200)
    task = hass.async_create_task(
        hass.services.async_call("ev_charging", "start_charging", {"charger": "A"}, blocking=True)
    )
    for _ in range(5):
        await asyncio.sleep(0)
    assert m.status.of_charger(world.id("A")) == "preparing"
    await hass.services.async_call("ev_charging", "stop_charging", {"charger": "A"}, blocking=True)
    await task
    await world.wait(60)
    assert ("turn_on", "switch.a") not in world.calls
    assert world.session() is None and m.status.of_charger(world.id("A")) == "connected"
    world.silent.clear()
    await world.wait(20)
    await world.act("start_charging", charger="A")
    assert world.calls[-1] == ("turn_on", "switch.a")


async def test_target_survives_late_identification(world):
    await world.setup(car(), car("Two"), charger())
    await world.plug(None)
    await world.act("start_charging", charger="A", target_soc=80)
    assert world.session().car_id is None
    await world.charge()
    assert world.session().car_id == world.id("ONE") and world.session().battery.start_soc == 50
    world.set("sensor.one_soc", 81)
    world.fresh("one")
    await world.settle()
    assert world.session() is None and world.calls.count(("turn_off", "switch.a")) == 1


async def test_cable_moved_to_another_car(world):
    m = await world.setup(car(), car("Two"), charger())
    await world.plug()
    await world.act("start_charging", charger="A")
    await world.charge()
    await world.pause()
    world.set("sensor.a_state", "free")
    world.set("binary_sensor.one_plug", "off")
    await world.wait(20)
    assert world.session() is None and m.assigned_car(world.id("A")) is None
    # Enabled by us, so it does not stay on for whoever comes next.
    assert world.hass.states.get("switch.a").state == "off"
    await world.wait(200)
    await world.plug("two")
    assert m.assigned_car(world.id("A")) == world.id("Two")


async def test_missed_disconnect_at_charger(world):
    m = await world.setup(car(), car("Two"), charger())
    await world.plug()
    await world.charge()
    world.set("binary_sensor.one_plug", "off")
    world.set("binary_sensor.one_charging", "off")
    await world.wait(60)
    world.set("binary_sensor.two_plug", "on")
    world.set("binary_sensor.two_charging", "on")
    await world.wait(80)
    assert world.session().car_id == world.id("Two")
    await world.wait(200)
    assert m.store.history[-1]["car"] == "ONE" and m.store.history[-1]["end_reason"] == "car_changed"


@pytest.mark.parametrize("path", [["unavailable", "off"], ["unknown", "unavailable", "off"]])
async def test_switch_turned_off_during_outage(world, path):
    await world.setup(car(), charger())
    await world.plug()
    await world.act("start_charging", charger="A")
    await world.charge()
    for state in path:
        world.set("switch.a", state)
        await world.settle()
    await world.pause()
    assert world.session() is None
    await world.wait(20)
    await world.act("start_charging", charger="A")
    assert world.session()


async def test_slow_car_does_not_stop_charger(world):
    await world.setup(car(), charger())
    await world.plug()
    await world.act("start_charging", charger="A")
    await world.charge(None)
    await world.wait(900)
    assert world.session().state == "charging"
    assert ("turn_off", "switch.a") not in world.calls


async def test_failing_car_does_not_block_other(world, caplog):
    m = await world.setup(car(), car("Two"), charger())
    world.broken.add("button.two_poll")
    await world.plug()
    assert m.assigned_car(world.id("A")) == world.id("ONE")
    await world.act("start_charging", charger="A")
    assert world.calls[-1] == ("turn_on", "switch.a")


async def test_quick_restart_and_external_start(world):
    m = await world.setup(car(), charger())
    await world.plug()
    world.set("switch.a", "on")
    await world.charge()
    first = world.session()
    assert first.origin == "external"
    world.set("switch.a", "off")
    await world.pause()
    world.set("switch.a", "on")
    await world.charge()
    assert world.session().id != first.id
    assert [r["session_id"] for r in m.store.history] == [first.id]


async def test_late_power_after_stop_is_not_new_session(world):
    m = await world.setup(car(), charger())
    await world.plug()
    await world.act("start_charging", charger="A")
    await world.charge()
    await world.act("stop_charging", charger="A")
    await world.wait(30)
    assert world.session() is None
    await world.pause()
    await world.finish()
    assert len(m.store.history) == 1


async def test_frozen_telemetry_stops_by_energy(world):
    m = await world.setup(car(), charger())
    await world.plug()
    await world.act("start_charging", charger="A", target_soc=60)
    await world.charge(watts=7000)
    world.silent.add("button.one_poll")
    await world.wait(1900)
    world.set("sensor.a_energy", 104, unit_of_measurement="kWh")
    await world.settle()
    assert world.session()
    await world.wait(60)
    world.set("sensor.a_energy", 104.6, unit_of_measurement="kWh")
    await world.wait(10)
    assert world.session() is None
    await world.pause()
    await world.finish()
    assert m.store.history[-1]["end_reason"] == "target_estimated"
    assert not m.store.history[-1]["end_soc_verified"]


async def test_full_car_and_idle(world):
    m = await world.setup(car(), charger())
    await world.plug()
    await world.act("start_charging", charger="A")
    await world.charge()
    await world.pause(state="end")
    assert world.session() is None
    await world.charge()
    await world.pause()
    await world.wait(1700)
    assert world.session().state == "paused"
    await world.wait(200)
    assert world.session() is None
    await world.wait(200)
    assert [r["end_reason"] for r in m.store.history] == ["complete", "idle"]


async def test_stop_is_retried_and_reported(hass, world):
    m = await world.setup(car(), charger())
    await world.plug()
    await world.act("start_charging", charger="A")
    await world.charge()
    world.silent.add("switch.a")
    await world.act("stop_charging", charger="A")
    assert m.status.of_charger(world.id("A")) == "stopping"
    await world.wait(120)
    issue = f"stop_failed_{world.id('A')}"
    assert world.calls.count(("turn_off", "switch.a")) >= 4
    assert ir.async_get(hass).async_get_issue("ev_charging", issue)
    world.set("switch.a", "off")
    await world.settle()
    assert ir.async_get(hass).async_get_issue("ev_charging", issue) is None


async def test_restart_keeps_session(hass, world):
    m = await world.setup(car(), charger())
    await world.plug()
    await world.act("start_charging", charger="A", target_soc=80)
    await world.charge()
    await world.wait(200)
    world.set("sensor.a_energy", 102, unit_of_measurement="kWh")
    await world.settle()
    before = world.session()
    assert await hass.config_entries.async_reload(world.entry.entry_id)
    await world.settle()
    after = world.session()
    assert world.manager is not m
    assert (after.id, after.target_soc, after.energy.provided.counter) == (before.id, 80, 2)
    assert after.created == before.created
    world.set("sensor.a_energy", 103, unit_of_measurement="kWh")
    await world.wait(10)
    assert after.energy.provided.counter == 3


async def test_errors(world):
    await world.setup(car(), charger(), charger("B", only=("connection", "state", "power")))
    with pytest.raises(ServiceValidationError, match="No car|not_connected"):
        await world.act("start_charging", charger="A")
    world.set("sensor.b_state", "insert")
    with pytest.raises(ServiceValidationError):
        await world.act("start_charging", charger="B")
    with pytest.raises(ServiceValidationError):
        await world.act("start_charging", charger="nothing")
    await world.plug()
    await world.act("start_charging", charger="A")
    with pytest.raises(ServiceValidationError):
        await world.act("start_charging", charger="A")


async def test_real_timeline_of_slow_cloud(world):
    """The charger reports at once, the car's cloud minutes later."""
    m = await world.setup(car(), car("Two"), charger())
    world.silent |= {"button.one_poll", "button.two_poll"}
    await world.plug(None)
    await world.wait(120)
    assert m.assigned_car(world.id("A")) is None
    world.set("binary_sensor.one_plug", "on")
    world.fresh("one")
    await world.settle()
    assert m.assigned_car(world.id("A")) == world.id("ONE")


async def test_unplug_during_preparation(hass, world):
    await world.setup(car(), charger())
    await world.plug()
    world.silent.add("button.one_poll")
    await world.wait(200)
    task = hass.async_create_task(
        hass.services.async_call("ev_charging", "start_charging", {"charger": "A"}, blocking=True)
    )
    for _ in range(5):
        await asyncio.sleep(0)
    world.set("sensor.a_state", "free")
    for _ in range(4):
        world.freezer.tick(10)
        world.manager.evaluate(dt_util.utcnow())
        await asyncio.sleep(0)
    await task
    await world.settle()
    assert ("turn_on", "switch.a") not in world.calls and world.session() is None
    assert world.manager.status.of_charger(world.id("A")) == "idle"


async def test_outage_of_everything_keeps_session(world):
    await world.setup(car(), charger())
    await world.plug()
    await world.act("start_charging", charger="A")
    await world.charge()
    session = world.session()
    for entity in (
        "switch.a",
        "sensor.a_state",
        "sensor.a_power",
        "sensor.a_energy",
        "binary_sensor.one_plug",
        "binary_sensor.one_charging",
    ):
        world.set(entity, "unavailable")
    await world.wait(300)
    assert world.session() is session and session.state == "charging"


async def test_stop_of_paused_session_is_recorded_once(world):
    """The switch may turn off while the stop is still being processed."""
    m = await world.setup(car(), charger())
    await world.plug()
    await world.act("start_charging", charger="A")
    await world.charge()
    await world.wait(60)
    await world.pause()
    await world.act("stop_charging", charger="A")
    await world.finish()
    assert [record["end_reason"] for record in m.store.history] == ["stopped"]
    assert m.store.totals[world.id("A")]["sessions"] == 1


@pytest.mark.parametrize("cause", ["phases", "permission"])
async def test_reported_end_during_own_break(world, cause):
    """A charger may report the end while the integration suspends charging; the session goes on."""
    box = charger(phases_control=True, response_seconds=60)
    box["data"]["entities"]["phases"] = "select.a_phases"
    box["data"]["states"] = box["data"]["states"] | {"phases_1": ["1P"], "phases_3": ["3P"]}
    world.set("select.a_phases", "3P", options=["1P", "3P"])
    m = await world.setup(car(), box)
    await world.plug()
    await world.act("start_charging", charger="A")
    await world.charge()
    session = world.session()
    if cause == "phases":
        m.phases.async_set(world.id("A"), 1)
    else:
        m.actions.async_set_allowed(world.id("A"), False)
    await world.wait(10)
    await world.pause(state="end")
    await world.wait(50)
    if cause == "phases":
        world.set("select.a_phases", "1P", options=["1P", "3P"])
    else:
        m.actions.async_set_allowed(world.id("A"), True)
    # The charger still reports the end for a moment after it is turned on.
    await world.wait(40)
    assert world.session() is session and world.hass.states.get("switch.a").state == "on"
    await world.charge()
    assert session.state == "charging"
    await world.pause(state="end")
    await world.settle()
    assert not world.session() and session.progress.end_reason == "complete"
