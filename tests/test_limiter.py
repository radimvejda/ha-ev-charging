# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Total limit and control from outside."""

from homeassistant.helpers import entity_registry as er

from custom_components.ev_charging.limiter import Load, allocate

from .conftest import car, charger


def test_allocate():
    def load(name, **kw):
        return Load(id=name, **({"min_current": 8, "max_current": 16, "kw_per_amp": 0.69} | kw))

    assert allocate(22.1, [load("A"), load("B")]) == {"A": 16, "B": 16}
    assert allocate(14, [load("A"), load("B")]) == {"A": 10, "B": 10}
    assert allocate(10, [load("A"), load("B")]) == {"A": 14, "B": None}
    assert allocate(5, [load("A"), load("B")]) == {"A": None, "B": None}
    assert allocate(14, [load("A", adjustable=False), load("B")]) == {"A": 16, "B": None}
    assert allocate(20, [load("A", max_current=9), load("B")]) == {"A": 9, "B": 16}
    assert allocate(9, [load("A", kw_per_amp=0.23), load("B")]) == {"A": 11, "B": 9}


async def test_fixed_limit_two_chargers(world):
    await world.setup(car(), car("Two"), charger(), charger("B"), limit_mode="fixed", limit_max_kw=14)

    def limit(name):
        return float(world.hass.states.get(f"number.{name}_limit").state)

    await world.plug("one", "a")
    await world.act("start_charging", charger="A")
    await world.charge("one", "a")
    assert limit("a") == 16
    await world.wait(300)
    await world.plug("two", "b")
    await world.act("start_charging", charger="B")
    assert (limit("a"), limit("b")) == (10, 10)
    # The new charger gets its current before it is turned on.
    assert world.calls.index(("turn_on", "switch.b")) > world.calls.index(("set", 10))
    await world.charge("two", "b")
    await world.act("stop_charging", charger="B")
    await world.pause("two", "b")
    await world.wait(80)
    assert limit("a") == 16 and limit("b") == 16


async def test_limit_too_low_waits_and_resumes(world):
    m = await world.setup(car(), car("Two"), charger(), charger("B"), limit_mode="fixed", limit_max_kw=10)
    await world.plug("one", "a")
    await world.act("start_charging", charger="A")
    await world.charge("one", "a")
    await world.wait(300)
    await world.plug("two", "b")
    await world.act("start_charging", charger="B")
    assert m.status.of_charger(world.id("B")) == "limited" and ("turn_on", "switch.b") not in world.calls
    await world.act("stop_charging", charger="A")
    assert ("turn_on", "switch.b") in world.calls


async def test_entity_limit(world):
    world.set("sensor.free", 12000, unit_of_measurement="W")
    await world.setup(car(), charger(), limit_mode="entity", limit_entity="sensor.free", limit_reserve_kw=0.5)

    def limit():
        return float(world.hass.states.get("number.a_limit").state)

    await world.plug()
    await world.act("start_charging", charger="A")
    await world.charge()
    # The meter already contains 11 kW of charging, so nothing changes.
    world.set("sensor.free", 1000, unit_of_measurement="W")
    await world.wait(60)
    assert limit() == 16
    world.set("sensor.free", -2000, unit_of_measurement="W")
    await world.wait(10)
    assert limit() == 12
    world.set("sensor.a_power", 8280, unit_of_measurement="W")
    world.set("sensor.free", 720, unit_of_measurement="W")
    await world.wait(120)
    assert limit() == 12
    world.set("sensor.free", -5000, unit_of_measurement="W")
    await world.wait(20)
    assert limit() == 8 and world.session().state == "charging"
    await world.wait(30)
    assert world.session().state == "limited"
    await world.pause()
    world.set("sensor.free", 9000, unit_of_measurement="W")
    await world.wait(60)
    assert world.session().state == "limited"
    session_id = world.session().id
    await world.wait(80)
    assert world.session().state == "starting" and world.session().id == session_id
    world.set("sensor.free", "unavailable")
    await world.wait(120)
    assert limit() == 8 and world.session().state != "limited"


async def test_outside_control(hass, world):
    m = await world.setup(car(), charger())

    def find(domain, key):
        return next(e for e in hass.states.async_entity_ids(domain) if key in e)

    permission, current = find("switch", "allowed"), find("number", "requested")
    state = hass.states.get(current)
    assert (state.attributes["min"], state.attributes["max"]) == (8, 16)
    await world.plug()
    await world.act("start_charging", charger="A")
    await world.charge()
    m.current.async_request(world.id("A"), 10)
    await world.settle()
    assert ("set", 10) in world.calls
    m.actions.async_set_allowed(world.id("A"), False)
    await world.settle()
    assert hass.states.get(permission).state == "off"
    assert world.session().state == "limited" and world.session().waiting_for == "permission"
    await world.pause()
    await world.wait(4000)
    assert world.session()
    m.actions.async_set_allowed(world.id("A"), True)
    await world.settle()
    assert hass.states.get("switch.a").state == "on"


def _requested(hass):
    return next(s for s in hass.states.async_all("number") if "requested" in s.entity_id)


async def test_requested_current_is_written_without_session(hass, world):
    world.set("number.a_limit", 8, min=8, max=16, step=1)
    m = await world.setup(car(), charger())
    assert float(_requested(hass).state) == 8
    m.current.async_request(world.id("A"), 12)
    await world.settle()
    assert hass.states.get("number.a_limit").state == "12" and float(_requested(hass).state) == 12
    # Changed in the application of the charger, at rest and while charging.
    await world.wait(120)
    world.set("number.a_limit", 10, min=8, max=16, step=1)
    await world.settle()
    assert float(_requested(hass).state) == 10
    await world.plug()
    await world.act("start_charging", charger="A")
    await world.charge()
    world.calls.clear()
    world.set("number.a_limit", 9, min=8, max=16, step=1)
    await world.wait(120)
    assert float(_requested(hass).state) == 9 and not [c for c in world.calls if c[0] == "set"]


async def test_refused_current_shows_reality(hass, world):
    world.set("number.a_limit", 8, min=8, max=16, step=1)
    m = await world.setup(car(), charger())

    async def ignore(call):
        return

    hass.services.async_register("number", "set_value", ignore)
    m.current.async_request(world.id("A"), 12)
    await world.wait(30)
    assert float(_requested(hass).state) == 12
    await world.wait(60)
    assert float(_requested(hass).state) == 8


async def test_limiter_never_exceeds_and_restores_requested(hass, world):
    world.set("number.a_limit", 13, min=8, max=16, step=1)
    world.set("sensor.left", 20, unit_of_measurement="kW")
    options = {"limit_mode": "entity", "limit_entity": "sensor.left", "limit_reserve_kw": 0}
    m = await world.setup(car(), charger(), limit_includes_charging=False, **options)
    await world.plug()
    await world.act("start_charging", charger="A")
    await world.charge()
    await world.wait(120)
    assert float(hass.states.get("number.a_limit").state) == 13
    world.set("sensor.left", 6, unit_of_measurement="kW")
    await world.wait(60)
    assert float(hass.states.get("number.a_limit").state) == 8
    state = _requested(hass)
    assert float(state.state) == 13 and state.attributes["charger_current"] == 8
    await world.act("stop_charging", charger="A")
    await world.pause()
    await world.wait(120)
    assert float(hass.states.get("number.a_limit").state) == 13 and m.store.requested[world.id("A")] == 13


def _number(hass, world):
    entity_id = er.async_get(hass).async_get_entity_id(
        "number", "ev_charging", f"{world.id('A')}_requested_current"
    )
    return entity_id, float(hass.states.get(entity_id).state)


async def test_current_changed_elsewhere(hass, world):
    """Also right after a change made here, and back to the previous value."""
    await world.setup(car(), charger())
    entity_id, _ = _number(hass, world)
    await hass.services.async_call("number", "set_value", {"entity_id": entity_id, "value": 8})
    world.manager.current.async_request(world.id("A"), 10)
    await world.settle()
    for value in (13, 10, 16):
        world.set("number.a_limit", value, min=8, max=16, step=1)
        await world.settle()
        assert _number(hass, world)[1] == value
    assert [call for call in world.calls if call[0] == "set"][1:] == [("set", 10)]


async def test_current_changed_elsewhere_with_limiter(hass, world):
    await world.setup(car(), charger(), limit_mode="fixed", limit_max_kw=7)
    await world.plug()
    await world.act("start_charging", charger="A")
    await world.charge()
    assert hass.states.get("number.a_limit").state == "10.0"
    # The charger shows the old value for a moment, this is not a request.
    world.set("number.a_limit", 16, min=8, max=16, step=1)
    await world.settle()
    world.set("number.a_limit", 10, min=8, max=16, step=1)
    await world.wait(60)
    assert _number(hass, world)[1] == 16
    # Lower than the limiter allows: kept. Higher: a new request, but the limiter has the last word.
    world.set("number.a_limit", 8, min=8, max=16, step=1)
    await world.wait(120)
    assert _number(hass, world)[1] == 8 and hass.states.get("number.a_limit").state == "8"
    world.set("number.a_limit", 13, min=8, max=16, step=1)
    await world.wait(120)
    assert _number(hass, world)[1] == 13 and hass.states.get("number.a_limit").state == "10.0"
    # A reload in the middle does not turn the limited current into a request.
    assert await hass.config_entries.async_reload(world.entry.entry_id)
    await world.wait(60)
    assert _number(hass, world)[1] == 13
