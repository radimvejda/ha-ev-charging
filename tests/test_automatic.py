# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Automatic charging by modes of a car."""

from datetime import datetime, timedelta

from homeassistant.config_entries import ConfigSubentryData
from homeassistant.util import dt as dt_util
import pytest

from custom_components.ev_charging.modes import Mode, value_on

from .conftest import car, charger

STATUS = "sensor.one_automatic_charging_status"
SWITCH = "switch.one_automatic_charging"
GOAL = "number.daily_target_charge"


def night(target=70, **changes):
    """Return a mode from midnight to six."""
    row = {"id": "n", "name": "Night", "kind": "interval", "target": target, "reserve": 0}
    return row | {"start": "00:00:00", "end": "06:00:00", "at_end": "finish"} | changes


def least(target=30, **changes):
    """Return a continuous mode."""
    return {"id": "m", "name": "Least", "kind": "continuous", "target": target, "reserve": 5} | changes


def goals(**items):
    """Return the group with targets."""
    data = {name: {"name": name.capitalize(), "saved": "x", **goal} for name, goal in items.items()}
    return ConfigSubentryData(
        subentry_type="targets", title="Targets", unique_id="targets", data={"targets": data}
    )


async def start(world, clock, *modes, boxes=None, others=(), **settings):
    """Load the integration at a local time of Friday 1 January 2027."""
    await world.hass.config.async_set_time_zone("Europe/Prague")
    hour, minute = map(int, clock.split(":"))
    world.freezer.move_to(datetime(2027, 1, 1, hour, minute, tzinfo=dt_util.get_default_time_zone()))
    for name in ("one", "two"):
        world.fresh(name)
    await world.setup(car(modes=list(modes), **settings), *(boxes or [charger(allow_unknown=False)]), *others)
    return world


def status(world):
    return world.hass.states.get(STATUS).state


def turned_on(world):
    return world.calls.count(("turn_on", "switch.a"))


def test_windows():
    zone = dt_util.get_time_zone("Europe/Prague")
    dt_util.set_default_time_zone(zone)

    def since(mode, day, hour):
        return Mode.from_stored(mode).window(datetime(2027, 1, day, hour, tzinfo=zone))

    # The day is the one when the interval begins: 1 January is a Friday.
    late = night(start="22:00:00", end="06:00:00", days=["fri"])
    assert since(late, 1, 21) is None and since(late, 1, 5) is None
    assert since(late, 1, 23) == since(late, 2, 5) == datetime(2027, 1, 1, 22, tzinfo=zone)
    assert since(late, 2, 6) is None and since(late, 2, 23) is None
    assert since(least(days=["sat"]), 1, 12) is None and since(least(days=["sat"]), 2, 12)
    dt_util.set_default_time_zone(dt_util.UTC)


def test_year():
    points = [
        {"day": 15, "month": 9, "value": 40},
        {"day": 15, "month": 1, "value": 70},
        {"day": 15, "month": 4, "value": 40},
    ]
    assert [value_on(points, 15, month) for month in range(1, 13)] == [
        *(70, 60, 50, 40, 40, 40),
        *(40, 40, 40, 47, 55, 62),
    ]
    assert value_on(points, 1, 1) == 67 and value_on(points, 29, 2) == value_on(points, 28, 2)
    assert value_on(points[:1], 3, 3) == 40


async def test_interval(hass, world):
    """Charging begins at the start of the interval, has the target of the mode, and is not repeated."""
    await start(world, "23:50", night())
    await world.plug()
    assert status(world) == "waiting_time" and not turned_on(world)
    await world.wait(620)
    session = world.session()
    assert session.target_soc == 70 and session.origin == "manual" and turned_on(world) == 1
    assert status(world) == "charging"
    await world.charge()
    world.set("sensor.one_soc", 70)
    world.fresh("one")
    await world.settle()
    await world.pause()
    assert world.session() is None and status(world) == "target_met"
    await world.finish()
    assert world.manager.store.history[-1]["modes"] == ["Night"]
    # A percent lost during the night does not start it again.
    world.set("sensor.one_soc", 69)
    world.polls = 0
    await world.wait(7200, 120)
    assert turned_on(world) == 1 and world.polls == 0


async def test_cable_connected_later(hass, world):
    """Nobody asks the car without a cable, and it is charged right after it is connected."""
    await start(world, "00:00", night())
    world.polls = 0
    await world.wait(4000, 120)
    assert status(world) == "waiting_cable" and world.polls == 0
    await world.plug()
    await world.wait(20)
    assert world.session() and turned_on(world) == 1


@pytest.mark.parametrize("answers", [True, False])
async def test_old_data_do_not_prevent_start(hass, world, answers):
    """The state of charge is from before a drive. The car is asked, and its silence does not matter."""
    await start(world, "20:00", night())
    world.set("sensor.one_soc", 90)
    world.silent.add("button.one_poll")
    world.set("binary_sensor.one_plug", "on")
    await world.wait(3600, 120)
    world.set("sensor.a_state", "insert")
    # The cable of the car was reported long ago, so the pair is not clear at once.
    await world.wait(3 * 3600 - 240, 120)
    if answers:
        world.silent.clear()
        world.set("sensor.one_soc", 50)
    await world.wait(300)
    if not answers:
        assert status(world) == "asking" and not turned_on(world)
        await world.wait(180)
    assert world.session().target_soc == 70 and turned_on(world) == 1


async def test_old_location_does_not_prevent_start(hass, world):
    """The car is the only one, its charger reports a cable and the location is from before the return."""
    one = car(modes=[night()], drop=("plugged_in",))
    one["data"]["entities"]["tracker"] = "device_tracker.one"
    await hass.config.async_update(latitude=50, longitude=14)
    hass.states.async_set("zone.home", "0", {"latitude": 50, "longitude": 14, "radius": 100})
    world.set("device_tracker.one", "not_home", latitude=51, longitude=14, gps_accuracy=5)
    world.silent.add("button.one_poll")
    world.set("sensor.a_state", "insert")
    world.freezer.move_to("2027-01-01T00:00:00+00:00")
    world.set("sensor.one_time", (dt_util.utcnow() - timedelta(hours=5)).isoformat())
    await hass.config.async_set_time_zone("UTC")
    await world.setup(one, charger())
    await world.wait(60)
    assert status(world) == "asking"
    await world.wait(200)
    assert world.session() and world.session().car_id == world.id("ONE")


async def test_fresh_location_elsewhere(hass, world):
    """With fresh data, a cable at the charger belongs to somebody else."""
    one = car(modes=[night()], drop=("plugged_in",))
    one["data"]["entities"]["tracker"] = "device_tracker.one"
    hass.states.async_set("zone.home", "0", {"latitude": 50, "longitude": 14, "radius": 100})
    world.set("device_tracker.one", "not_home", latitude=51, longitude=14, gps_accuracy=5)
    world.set("sensor.a_state", "insert")
    await hass.config.async_set_time_zone("UTC")
    world.freezer.move_to("2027-01-01T00:00:00+00:00")
    world.fresh("one")
    await world.setup(one, charger())
    await world.wait(900)
    assert not world.manager.sessions and not turned_on(world)


async def test_stopped_by_hand(hass, world):
    """It waits for the next interval, even when the cable is connected again."""
    await start(world, "00:00", night())
    await world.plug()
    await world.wait(20)
    await world.charge()
    await world.act("stop_charging", charger="A")
    await world.pause()
    assert status(world) == "stopped"
    await world.wait(4000, 120)
    world.set("sensor.a_state", "free")
    world.set("binary_sensor.one_plug", "off")
    await world.wait(60)
    world.fresh("one")
    await world.plug()
    await world.wait(600)
    assert turned_on(world) == 1 and status(world) == "stopped"
    # Another day
    world.freezer.move_to(datetime(2027, 1, 2, 0, 0, tzinfo=dt_util.get_default_time_zone()))
    world.fresh("one")
    await world.wait(20)
    assert turned_on(world) == 2


@pytest.mark.parametrize("by", ["switch", "cable"])
async def test_waiting_ends_sooner(hass, world, by):
    """A continuous mode stopped by hand waits for another connection, or for the switch turned on again."""
    await start(world, "12:00", least())
    world.set("sensor.one_soc", 20)
    await world.plug()
    await world.wait(20)
    await world.charge()
    await world.act("stop_charging", charger="A")
    await world.pause()
    await world.wait(4000, 120)
    assert turned_on(world) == 1 and status(world) == "stopped"
    world.fresh("one")
    if by == "switch":
        for service in ("turn_off", "turn_on"):
            entity = hass.data["entity_components"]["switch"].get_entity(SWITCH)
            await getattr(entity, f"async_{service}")()
    else:
        world.set("sensor.a_state", "free")
        world.set("binary_sensor.one_plug", "off")
        await world.wait(40)
        await world.plug()
    await world.wait(20)
    assert turned_on(world) == 2


async def test_continuous(hass, world):
    """It starts below the target without the reserve, and ends at the target."""
    await start(world, "12:00", least())
    world.set("sensor.one_soc", 26)
    await world.plug()
    await world.wait(60)
    assert status(world) == "target_met" and not world.session()
    world.set("sensor.one_soc", 24)
    world.fresh("one")
    await world.wait(20)
    assert world.session().target_soc == 30


async def test_continuous_asks_rarely(hass, world):
    """Data of a connected car are good for six hours."""
    await start(world, "08:00", least())
    await world.plug()
    await world.wait(60)
    world.polls = 0
    await world.wait(5 * 3600, 120)
    assert world.polls == 0
    await world.wait(2 * 3600, 120)
    assert world.polls == 1 and not world.session()


@pytest.mark.parametrize("at_end", ["stop", "finish"])
async def test_end_of_interval(hass, world, at_end):
    await start(world, "05:50", night(at_end=at_end))
    await world.plug()
    await world.wait(20)
    await world.charge()
    await world.wait(660)
    if at_end == "finish":
        assert world.session().target_soc == 70
        return
    assert world.session() is None and ("turn_off", "switch.a") in world.calls
    await world.pause()
    await world.finish()
    assert world.manager.store.history[-1]["end_reason"] == "interval_end"
    assert status(world) == "waiting_time"


async def test_highest_target_wins(hass, world):
    """A mode joins charging that runs for another one."""
    await start(world, "23:50", least(), night())
    world.set("sensor.one_soc", 20)
    await world.plug()
    await world.wait(20)
    assert world.session().target_soc == 30
    await world.charge()
    await world.wait(620)
    assert world.session().target_soc == 70
    # A target chosen by hand is not changed back.
    world.manager.targets.async_set(world.id("A"), 50, None)
    await world.wait(60)
    assert world.session().target_soc == 50 and status(world) == "other_session"


async def test_failed_start_is_repeated_in_an_hour(hass, world):
    await start(world, "00:00", night())
    world.silent.add("switch.a")
    await world.plug()
    await world.wait(120)
    assert world.session() is None and status(world) == "waiting_retry"
    assert hass.states.get(STATUS).attributes["next_attempt"]
    world.silent.discard("switch.a")
    tries = turned_on(world)
    await world.wait(3000, 120)
    assert turned_on(world) == tries
    world.fresh("one")
    await world.wait(700)
    assert turned_on(world) == tries + 1 and world.session()


async def test_car_ends_early(hass, world):
    """The car has its own limit below the target, so it is not started again and again."""
    await start(world, "00:00", night())
    await world.plug()
    await world.wait(20)
    await world.charge()
    await world.wait(120)
    await world.pause(state="end")
    await world.wait(4000, 120)
    assert turned_on(world) == 1 and status(world) == "ended"


async def test_car_does_not_begin(hass, world):
    """A car that did not react may have been asleep, so it is tried again and nothing is given up."""
    await start(world, "00:00", night())
    await world.plug()
    await world.wait(2000)
    assert world.session() is None and status(world) == "waiting_retry"
    await world.wait(1800)
    assert world.session() and turned_on(world) == 2


async def test_turned_off(hass, world):
    await start(world, "00:00", night())
    world.manager.automatic.async_enable(world.id("ONE"), False)
    await world.plug()
    await world.wait(4000, 120)
    assert status(world) == "off" and not turned_on(world)
    assert hass.states.get(SWITCH).state == "off"


async def test_after_restart(hass, world):
    """A stopped mode still waits, and nothing starts until the charger is available."""
    await start(world, "00:00", night())
    await world.plug()
    await world.wait(20)
    await world.charge()
    await world.act("stop_charging", charger="A")
    await world.pause()
    await world.finish()
    await hass.config_entries.async_reload(world.entry.entry_id)
    await world.wait(4000, 120)
    assert status(world) == "stopped" and turned_on(world) == 1
    await hass.config_entries.async_unload(world.entry.entry_id)
    world.freezer.move_to(datetime(2027, 1, 2, 1, 0, tzinfo=dt_util.get_default_time_zone()))
    world.fresh("one")
    for entity in ("switch.a", "sensor.a_state", "sensor.a_power"):
        world.set(entity, "unavailable")
    await hass.config_entries.async_setup(world.entry.entry_id)
    for service in world._services:
        hass.services.async_register(*service)
    await world.wait(60)
    assert turned_on(world) == 1 and status(world) == "charger_unavailable"
    world.add_charger("a", "insert")
    await world.wait(20)
    assert turned_on(world) == 2


async def test_session_survives_restart(hass, world):
    """Charging still ends at the end of its interval."""
    await start(world, "05:50", night(at_end="stop"))
    await world.plug()
    await world.wait(20)
    await world.charge()
    await hass.config_entries.async_reload(world.entry.entry_id)
    for service in world._services:
        hass.services.async_register(*service)
    await world.settle()
    assert world.session().automatic == {"n": 70.0}
    await world.wait(660)
    assert world.session() is None


async def test_goals(hass, world):
    """A target without a value charges nothing; one by the year returns to its curve at midnight."""
    fixed = {"kind": "fixed", "value": None}
    year = {"kind": "year", "points": [{"day": 1, "month": 1, "value": 60}]}
    await start(world, "00:10", night(GOAL), others=[goals(daily=fixed, yearly=year)])
    await world.plug()
    await world.wait(60)
    assert hass.states.get(GOAL).state == "unknown" and status(world) == "no_target"
    assert not world.session()
    entity = hass.data["entity_components"]["number"].get_entity(GOAL)
    await entity.async_set_native_value(65)
    await world.wait(20)
    assert hass.states.get(GOAL).state == "65" and world.session().target_soc == 65
    # A session goes on with the last target.
    await hass.services.async_call("ev_charging", "clear_target", {"entity_id": GOAL}, blocking=True)
    await world.wait(20)
    assert hass.states.get(GOAL).state == "unknown" and world.session().target_soc == 65

    yearly = "number.yearly_target_charge"
    assert hass.states.get(yearly).state == "60"
    await hass.data["entity_components"]["number"].get_entity(yearly).async_set_native_value(90)
    await hass.config_entries.async_reload(world.entry.entry_id)
    await world.settle()
    assert hass.states.get(yearly).state == "90"
    world.freezer.move_to(datetime(2027, 1, 2, 0, 0, 5, tzinfo=dt_util.get_default_time_zone()))
    await world.wait(10)
    assert hass.states.get(yearly).state == "60"


async def test_more_cars(hass, world):
    """With two cars, only the one recognized at the charger is charged."""
    boxes = [charger(), charger("B")]
    await start(world, "00:00", night(), boxes=boxes, others=[car("TWO")])
    await world.plug("two", "a")
    await world.wait(900)
    assert not world.manager.sessions
    await world.plug("one", "b")
    await world.wait(30)
    assert world.session("B").car_id == world.id("ONE") and not world.session("A")


async def test_without_modes(hass, world):
    """Nothing is added to a car without modes."""
    await world.setup(car(), charger())
    assert hass.states.get(STATUS) is None and hass.states.get(SWITCH) is None
