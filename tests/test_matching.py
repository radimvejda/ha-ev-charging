# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Matching of two cars and two chargers."""

from datetime import timedelta

from homeassistant.util import dt as dt_util
import pytest

from custom_components.ev_charging.matching import CarEvidence as Car
from custom_components.ev_charging.matching import ChargerEvidence as Charger
from custom_components.ev_charging.matching import match

from .conftest import car, charger

NOW = dt_util.utcnow()


def test_elimination():
    assert match(
        [Car(id="1", plugged=True), Car(id="2", plugged=False)],
        [Charger(id="A", connected=True), Charger(id="B", connected=False)],
    ) == {"A": "1"}


def test_unknown_blocks_elimination():
    one = Car(id="1", plugged=True)
    assert match([one, Car(id="2")], [Charger(id="A", connected=True)]) == {}
    assert match([one], [Charger(id="A", connected=True), Charger(id="B")]) == {}
    # The case where 0.2.0 paired a car to the wrong charger.
    assert (
        match([one, Car(id="2", has_signals=False)], [Charger(id="A"), Charger(id="B", connected=True)]) == {}
    )


def test_same_moment_resolves_two_pairs():
    cars = [
        Car(id="1", plugged=True, plugged_at=NOW),
        Car(id="2", plugged=True, plugged_at=NOW + timedelta(minutes=10)),
    ]
    chargers = [
        Charger(id="A", connected=True, connected_at=NOW + timedelta(minutes=9)),
        Charger(id="B", connected=True, connected_at=NOW),
    ]
    assert match(cars, chargers) == {"B": "1", "A": "2"}
    cars[1].plugged_at = NOW
    chargers[0].connected_at = NOW
    assert match(cars, chargers) == {}


def test_away_and_stale():
    charger_ = Charger(id="A", connected=True, connected_at=NOW)
    assert match([Car(id="1", plugged=True, away_from=frozenset("A"))], [charger_]) == {}
    old = Car(id="1", plugged=True, telemetry_at=NOW - timedelta(hours=5))
    assert match([old, Car(id="2", plugged=False)], [charger_]) == {}
    assert match([old], [charger_], only_car=True) == {"A": "1"}


async def test_two_cars_two_chargers(world):
    m = await world.setup(car(), car("Two"), charger(), charger("B"))
    await world.plug("one", "b")
    await world.wait(300)
    await world.plug("two", "a")
    assert m.assigned_car(world.id("B")) == world.id("ONE")
    assert m.assigned_car(world.id("A")) == world.id("Two")
    for name, car_name in (("A", "two"), ("B", "one")):
        await world.act("start_charging", charger=name)
        await world.charge(car_name, name.lower())
    await world.wait(600)
    world.set("sensor.a_energy", 101, unit_of_measurement="kWh")
    world.set("sensor.b_energy", 102, unit_of_measurement="kWh")
    await world.act("stop_charging", charger="A")
    assert world.session("B").car_id == world.id("ONE")
    await world.act("stop_charging", charger="B")
    await world.pause("two", "a")
    await world.pause("one", "b")
    await world.finish()
    assert {(r["car"], r["charger"], r["energy_provided"]) for r in m.store.history} == {
        ("Two", "A", 1),
        ("ONE", "B", 2),
    }


async def test_manual_choice_wins(hass, world):
    m = await world.setup(car(), car("Two"), charger())
    await world.plug()
    entity = next(s.entity_id for s in hass.states.async_all("select"))
    await hass.services.async_call(
        "select", "select_option", {"entity_id": entity, "option": "Two"}, blocking=True
    )
    await world.wait(60)
    assert m.assigned_car(world.id("A")) == world.id("Two")
    world.set("sensor.a_state", "free")
    await world.wait(20)
    assert hass.states.get(entity).state == "auto"


def test_allowed_guest_blocks_elimination():
    one, guest = Car(id="1", plugged=True), Charger(id="A", connected=True, guest_allowed=True)
    assert match([one], [guest], only_car=True) == {}
    assert match([Car(id="1", has_signals=False)], [guest], only_car=True) == {}
    # The same moment on both sides is a proof even when guests are allowed.
    one.plugged_at, guest.connected_at = NOW, NOW + timedelta(seconds=170)
    assert match([one], [guest]) == {"A": "1"}


def test_response_time_is_the_longer_one():
    one = Car(id="1", plugged=True, plugged_at=NOW + timedelta(seconds=400))
    box = Charger(id="A", connected=True, connected_at=NOW, guest_allowed=True)
    assert match([one], [box]) == {}
    one.response = timedelta(seconds=420)
    assert match([one], [box]) == {"A": "1"}


async def test_guest_next_to_home_car(world):
    """ONE stands at home with a cable in elsewhere; a visitor connects to A."""
    world.set("binary_sensor.one_plug", "on")
    m = await world.setup(car(), charger())
    await world.wait(600)
    await world.plug(None)
    await world.charge(None)
    await world.wait(900)
    assert m.assigned_car(world.id("A")) is None and world.session().state == "charging"
    await world.act("stop_charging", charger="A")
    await world.pause(None)
    await world.finish()
    assert m.store.history[-1]["guest"] and m.store.history[-1]["car"] is None


async def test_guest_forbidden_allows_elimination(world):
    world.set("binary_sensor.one_plug", "on")
    m = await world.setup(car(), charger(allow_unknown=False))
    await world.wait(600)
    await world.plug(None)
    assert m.assigned_car(world.id("A")) == world.id("ONE")


async def test_slow_car_with_configured_response(world):
    m = await world.setup(car(response_seconds=600), charger())
    world.silent.add("button.one_poll")
    await world.plug(None)
    await world.wait(500)
    polls = world.polls
    assert polls >= 7
    world.set("binary_sensor.one_plug", "on")
    await world.settle()
    assert m.assigned_car(world.id("A")) == world.id("ONE")


async def test_rarely_reporting_car_is_asked_at_once(world):
    """A car started from its own app sends data every two hours; the charger reports first."""
    m = await world.setup(car(), charger())
    await world.plug()
    await world.wait(1800)
    before = world.polls
    await world.charge(None)
    assert world.session() and world.polls == before + 1
    world.set("binary_sensor.one_charging", "on")
    await world.settle()
    assert m.assigned_car(world.id("A")) == world.id("ONE")


@pytest.mark.parametrize(("meters", "matched"), [(0, True), (90, True), (110, False), (580, False)])
async def test_location_in_selected_zone(world, meters, matched):
    """The selected zone decides exactly as the user drew it."""
    definition = car()
    definition["data"]["entities"]["tracker"] = "device_tracker.one"
    world.set("zone.garage", 0, latitude=50.0, longitude=14.0, radius=100)
    world.set(
        "device_tracker.one", "not_home", latitude=50 + meters / 111200, longitude=14.0, gps_accuracy=300
    )
    m = await world.setup(definition, charger(zone="zone.garage"))
    await world.plug()
    assert (m.assigned_car(world.id("A")) is not None) is matched
    if not matched:
        # A late position only delays the match.
        world.set("device_tracker.one", "not_home", latitude=50.0, longitude=14.0)
        await world.settle()
        assert m.assigned_car(world.id("A")) == world.id("ONE")


async def test_missing_location_or_zone_is_ignored(world):
    definition = car()
    definition["data"]["entities"]["tracker"] = "device_tracker.one"
    world.set("device_tracker.one", "unavailable")
    m = await world.setup(definition, charger(zone="zone.deleted"))
    await world.plug()
    assert m.assigned_car(world.id("A")) == world.id("ONE")
