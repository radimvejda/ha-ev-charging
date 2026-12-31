# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Target and car changed at the running session."""

from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_component import DATA_INSTANCES
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.util import dt as dt_util
import pytest

from .conftest import car, charger


def _entity(hass, world, domain, key):
    """Find an entity at the charger, or at the car, where sessions are by default."""
    found = er.async_get(hass).async_get_entity_id
    entity_id = found(domain, "ev_charging", f"{world.id('A')}_{key}") or found(
        domain, "ev_charging", f"{world.id('ONE')}_{key}"
    )
    return hass.data[DATA_INSTANCES][domain].get_entity(entity_id)


def _state(hass, world, domain, key):
    return hass.states.get(_entity(hass, world, domain, key).entity_id).state


async def _select(hass, world, option):
    await _entity(hass, world, "select", "car_selection").async_select_option(option)
    await world.settle()


async def test_target_of_session(hass, world):
    m = await world.setup(car(), car("Two"), charger())
    m.targets.async_set_for_car(world.id("ONE"), 90)
    target = _entity(hass, world, "number", "session_target_soc")
    assert _state(hass, world, "number", "session_target_soc") == "unavailable"
    await world.plug()
    await world.act("start_charging", charger="A", car="ONE")
    await world.charge()
    assert float(_state(hass, world, "number", "session_target_soc")) == 90
    await target.async_set_native_value(70)
    await world.settle()
    assert m.targets.of_session(world.session()) == 70 and m.store.targets[world.id("ONE")] == 90
    # The car shows the target that applies and keeps its own.
    entity_id = er.async_get(hass).async_get_entity_id(
        "number", "ev_charging", f"{world.id('ONE')}_target_soc"
    )
    assert float(hass.states.get(entity_id).state) == 70
    assert hass.states.get(entity_id).attributes["car_target"] == 90
    with pytest.raises(ServiceValidationError):
        await target.async_set_native_value(50)
    assert world.session() and m.targets.of_session(world.session()) == 70
    world.set("sensor.one_soc", 70)
    world.fresh("one")
    await world.settle()
    assert not world.session()
    assert _state(hass, world, "number", "session_target_soc") == "unavailable"
    assert float(hass.states.get(entity_id).state) == 90


async def test_only_missing_car_can_be_selected(hass, world):
    m = await world.setup(car(), car("Two", capacity=60), charger(), session_at="charger")
    world.set("sensor.two_soc", 30)
    m.targets.async_set_for_car(world.id("Two"), 60)
    # Free choice before the start
    await world.plug(None)
    await _select(hass, world, "ONE")
    await _select(hass, world, "guest")
    await _select(hass, world, "auto")
    await world.charge(None)
    await world.wait(600)
    assert _state(hass, world, "sensor", "session_car") == "Guest"
    world.set("sensor.a_energy", 102, unit_of_measurement="kWh")
    world.set("sensor.two_soc", 33)
    world.fresh("two")
    await world.settle()
    await _select(hass, world, "Two")
    session = world.session()
    assert session.car_id == world.id("Two") and session.battery.start_soc == 30
    assert _state(hass, world, "sensor", "session_car") == "Two"
    assert m.targets.of_session(session) == 60 and session.energy.provided.kwh == 2
    assert m.results.useful_energy(session) == (pytest.approx(1.8), "soc")
    for option in ("ONE", "guest"):
        with pytest.raises(ServiceValidationError):
            await _select(hass, world, option)
    with pytest.raises(ServiceValidationError):
        m.matcher.async_assign_charger(world.id("ONE"), world.id("A"))
    # The choice can be cancelled, the car stays.
    m.matcher.async_assign_charger(world.id("Two"), None)
    assert m.assign_mode(world.id("A")) == "auto" and world.session().car_id == world.id("Two")
    await _select(hass, world, "Two")
    assert world.session().car_id == world.id("Two")
    # Free again once the cable is out
    world.set("sensor.a_state", "free")
    await world.wait(30)
    assert not world.session() and m.assigned_car(world.id("A")) is None


async def test_guest_started_on_purpose_stays(hass, world):
    await world.setup(car(), charger(), session_at="charger")
    await world.plug(None)
    await world.act("start_charging", charger="A", guest=True)
    await world.charge(None)
    assert _state(hass, world, "sensor", "session_car") == "Guest"
    assert _state(hass, world, "number", "session_target_soc") == "unavailable"
    with pytest.raises(ServiceValidationError):
        await _select(hass, world, "ONE")
    await _select(hass, world, "guest")
    assert world.session().guest


async def test_matched_car_stays(hass, world):
    m = await world.setup(car(), car("Two"), charger())
    await world.plug()
    await world.charge()
    assert m.assign_mode(world.id("A")) == "auto" and world.session().car_id == world.id("ONE")
    with pytest.raises(ServiceValidationError):
        await _select(hass, world, "Two")


async def test_end_session(hass, world):
    m = await world.setup(car(), charger())
    assert _state(hass, world, "button", "end_session") == "unavailable"
    await world.plug()
    await world.charge()
    button = _entity(hass, world, "button", "end_session")
    assert button.available
    await button.async_press()
    await world.pause()
    await world.finish()
    assert not world.session() and hass.states.get("switch.a").state == "off"
    assert m.store.history[-1]["end_reason"] == "stopped"
    assert _state(hass, world, "button", "end_session") == "unavailable"


async def test_end_session_that_cannot_be_stopped(hass, world):
    """Charging goes on, so the session does too and the user is told."""
    await world.setup(car(), charger(only=("connection", "state", "power")))
    await world.plug()
    await world.charge()
    with pytest.raises(ServiceValidationError) as error:
        await _entity(hass, world, "button", "end_session").async_press()
    assert error.value.translation_key == "cannot_stop" and world.session()


async def test_done_and_remaining(hass, world):
    m = await world.setup(car(), charger())
    keys = ("charged_soc", "remaining_soc", "energy_needed", "remaining_time")

    def values():
        return [_state(hass, world, "sensor", key) for key in keys]

    m.targets.async_set_for_car(world.id("ONE"), 80)
    await world.plug()
    assert values() == ["unknown"] * 4
    world.set("switch.a", "on")
    await world.charge()
    await world.wait(60)
    # 30 % of 40 kWh with losses at 11 kW
    charged, soc, energy, minutes = map(float, values())
    assert (charged, soc, energy) == (0, 30, 13.3) and minutes in (70, 75)
    assert float(_state(hass, world, "sensor", "energy_needed_useful")) == 12
    end = dt_util.parse_datetime(_state(hass, world, "sensor", "expected_end"))
    assert abs((end - dt_util.utcnow()).total_seconds() / 60 - minutes) <= 6
    world.set("sensor.one_soc", 62)
    world.fresh("one")
    await world.wait(10)
    assert [float(value) for value in values()[:2]] == [12, 18]
    changes = []
    entity_id = _entity(hass, world, "sensor", "remaining_time").entity_id
    async_track_state_change_event(hass, entity_id, changes.append)
    await world.wait(600)
    assert len(changes) <= 5
    await world.pause()
    assert values()[3] == "unknown" and float(values()[1]) == 18
    # Efficiency of the pair from history replaces the assumed 90 %.
    record = {"car_id": world.id("ONE"), "charger_id": world.id("A"), "energy_provided": 12}
    session = world.session()
    for shares, expected in (((80, 80), 0.9), ((80, 80, 82), 0.8), ((30, 30, 30), 0.9)):
        m.store.history[:] = [record | {"efficiency": share} for share in shares]
        assert m.results.expected_share(session) == expected
        # 18 % of 40 kWh, of which one percent has been stored since the state of charge changed.
        assert m.forecast.needed(session) == pytest.approx((7.2 - 0.4) / expected)
