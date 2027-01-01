# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""The cable entity answers only the cable, the charging entity only charging."""

from datetime import timedelta

from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ev_charging import readings
from custom_components.ev_charging.matching import CarEvidence, ChargerEvidence, match

from .conftest import car, charger

NOW = dt_util.utcnow()
HOUR = timedelta(hours=1)


def separate(**entities):
    """Return a charger with two independent entities."""
    definition = charger(only=("switch",), allow_unknown=False)
    definition["data"]["entities"] |= entities
    definition["data"]["states"] = {
        "connection_connected": ["on"],
        "connection_disconnected": ["off"],
        "state_charging": ["active"],
        "state_complete": ["done"],
    }
    return definition


BOTH = {"connection": "binary_sensor.a_cable", "state": "sensor.a_charging"}


@pytest.mark.parametrize(
    ("cable", "charging", "expected"),
    [
        ("on", "active", (True, True)),
        ("on", "idle", (True, False)),
        ("on", "done", (True, False)),
        ("on", "unavailable", (True, None)),
        ("off", "idle", (False, False)),
        ("off", "active", (True, True)),  # the cable entity lags behind
        ("unavailable", "active", (True, True)),
        ("unavailable", "idle", (None, False)),  # not charging says nothing about the cable
    ],
)
async def test_combination(hass, world, cable, charging, expected):
    world.set(BOTH["connection"], cable)
    world.set(BOTH["state"], charging)
    m = await world.setup(separate(**BOTH))
    device = m.chargers[world.id("A")]
    assert (readings.charger_connected(hass, device), readings.charger_charging(hass, device)) == expected


async def test_whole_session_with_separate_entities(world):
    world.set(BOTH["connection"], "off")
    world.set(BOTH["state"], "idle")
    m = await world.setup(car(), separate(**BOTH))
    world.set(BOTH["connection"], "on")
    world.set("binary_sensor.one_plug", "on")
    await world.settle()
    assert m.assigned_car(world.id("A")) == world.id("ONE")
    assert m.status.of_charger(world.id("A")) == "connected"
    await world.act("start_charging", charger="A")
    world.set(BOTH["state"], "active")
    world.set("binary_sensor.one_charging", "on")
    await world.settle()
    assert world.session().state == "charging"
    world.set(BOTH["state"], "done")
    world.set("binary_sensor.one_charging", "off")
    await world.wait(60)
    assert world.session() is None and m.assigned_car(world.id("A")) == world.id("ONE")
    world.set(BOTH["connection"], "off")
    await world.wait(30)
    assert m.assigned_car(world.id("A")) is None


async def test_charging_entity_alone_does_not_claim_a_cable(hass, world):
    world.set(BOTH["state"], "idle")
    m = await world.setup(separate(state=BOTH["state"]))
    assert readings.charger_connected(hass, m.chargers[world.id("A")]) is None


def evidence(charging, reported, age=HOUR):
    """Return a plugged car and an occupied charger with their view of charging."""
    return (
        CarEvidence(id="1", plugged=True, charging=charging, charging_since=NOW - age),
        ChargerEvidence(id="A", connected=True, reported=reported, reported_since=NOW - age),
    )


def test_charging_must_agree_when_matching():
    idle_car = CarEvidence(id="2", plugged=True, charging=False, charging_since=NOW - HOUR)
    for state in (True, False):
        one, box = evidence(state, state)
        assert match([one], [box], now=NOW) == {"A": "1"}
    # A car charging elsewhere is ruled out, which leaves the other one.
    one, box = evidence(True, False)
    assert match([one], [box], only_car=True, now=NOW) == {}
    assert match([one, idle_car], [box], now=NOW) == {"A": "2"}
    # A car that does not know about charging may only be late, so it is neither matched nor ruled out.
    one, box = evidence(False, True)
    assert match([one], [box], now=NOW) == {}
    assert match([one], [box], only_car=True, now=NOW) == {"A": "1"}
    # A difference shorter than the response time proves nothing.
    one, box = evidence(True, False, timedelta(seconds=60))
    assert match([one], [box], now=NOW) == {"A": "1"}


OLD = {
    "state_disconnected": ["free"],
    "state_connected": ["insert"],
    "state_charging": ["charging"],
    "state_complete": ["end"],
    "connection_disconnected": ["12v"],
    "connection_connected": ["9v"],
    "connection_charging": ["6v"],
    "connection_complete": [],
}


@pytest.mark.parametrize(
    ("entities", "states", "cable", "charging"),
    [
        (
            {"state": "sensor.s", "connection": "sensor.c"},
            OLD,
            ("sensor.c", ["9v", "6v"], ["12v"]),
            ("sensor.s", ["charging"], ["end"]),
        ),
        (
            {"state": "sensor.s"},
            OLD,
            ("sensor.s", ["insert"], ["free"]),
            ("sensor.s", ["charging"], ["end"]),
        ),
        ({"connection": "sensor.c"}, OLD, ("sensor.c", ["9v"], ["12v"]), ("sensor.c", ["6v"], [])),
        ({"switch": "switch.a"}, {}, (None, None, None), (None, None, None)),
    ],
)
async def test_migration_from_0_3(hass, world, entities, states, cable, charging):
    definition = charger()
    definition["data"] |= {"entities": entities | {"switch": "switch.a"}, "states": states}
    entry = MockConfigEntry(domain="ev_charging", version=2, minor_version=1, subentries_data=[definition])
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await world.settle()
    assert entry.minor_version == 5
    device = next(iter(entry.runtime_data.chargers.values()))
    found = device.entities, device.states
    assert (
        found[0].get("connection"),
        found[1].get("connection_connected"),
        found[1].get("connection_disconnected"),
    ) == cable
    assert (found[0].get("state"), found[1].get("state_charging"), found[1].get("state_complete")) == charging
    await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("path", [["in", "run"], ["run"]])
async def test_shared_entity_during_a_session(hass, world, path):
    """Changes between connected and charging are one cable and one session, also right from disconnected."""
    one, wallbox = car(), charger(only=("switch", "connection", "state"))
    for item, cable, activity in ((one, "plugged_in", "charging"), (wallbox, "connection", "state")):
        name = "sensor.car" if item is one else "sensor.box"
        world.set(name, "out")
        item["data"]["entities"] |= {cable: name, activity: name}
        item["data"]["states"] = {
            f"{cable}_connected": ["in"],
            f"{cable}_disconnected": ["out"],
            f"{activity}_charging": ["run"],
        }
    m = await world.setup(one, wallbox)
    a, one_id = world.id("A"), world.id("ONE")
    started, finished = [], []
    hass.bus.async_listen("ev_charging_session_started", started.append)
    hass.bus.async_listen("ev_charging_session_finished", finished.append)

    async def both(state, seconds=60):
        world.set("sensor.box", state)
        world.set("sensor.car", state)
        await world.wait(seconds)

    world.set("switch.a", "on")
    await world.wait(60)
    assert not m.car_charger(one_id) and not world.session()
    for state in path:
        await both(state)
    session, assignment = world.session(), dict(m.store.assignments[a])
    assert session.state == "charging" and session.car_id == one_id
    plugged = m.car_rt[one_id].plugged_at
    for state in ("in", "run", "in", "run"):
        await both(state, 120)
        assert world.session() is session and m.charger_rt[a].connected
        assert m.store.assignments[a] == assignment and m.car_rt[one_id].plugged_at == plugged
    assert len(started) == 1 and not finished
    await both("out", 300)
    assert not world.session() and not m.car_charger(one_id)
    assert len(m.store.history) == len(finished) == 1
