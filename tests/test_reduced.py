# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Cars and chargers with missing entities."""

from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
import pytest

from .conftest import car, charger


async def test_switch_only_and_soc_only(hass, world):
    m = await world.setup(
        car(drop=("plugged_in", "charging", "force_poll", "telemetry", "battery_power")),
        charger(only=("switch",), allow_unknown=False),
    )
    await world.act("start_charging", charger="A", target_soc=60)
    assert world.session().state == "charging"
    assert world.session().car_id == world.id("ONE")
    world.set("sensor.one_soc", 60)
    await world.settle()
    assert world.session() is None
    await world.finish()
    record = m.store.history[-1]
    assert record["energy_provided"] is None and record["energy_useful"] == 4
    assert record["start_soc"] == 50 and record["end_soc"] == 60


async def test_monitor_only_charger_and_nameless_car(hass, world):
    m = await world.setup(
        car(drop=("soc", "plugged_in", "charging", "force_poll", "telemetry", "battery_power"), capacity=0),
        charger(only=("power",), allow_unknown=False),
    )
    events = []
    hass.bus.async_listen("ev_charging_stop_required", events.append)
    await world.charge(None)
    assert world.session().car_id == world.id("ONE")
    await world.act("set_target", charger="A", target_energy=1)
    await world.wait(360)
    assert world.session() and len(events) == 1
    assert 1 < world.session().energy.provided.kwh < 1.2
    await world.pause(None)
    await world.wait(2000)
    assert world.session() is None and m.store.history[-1]["energy_provided"] > 1
    ids = {e.unique_id.split("_", 1)[1] for e in er.async_get(hass).entities.values()}
    assert not ids & {"start", "stop", "charging_allowed", "requested_current", "start_soc", "power_useful"}


async def test_buttons_instead_of_switch(world):
    definition = charger(only=("connection", "state", "power"))
    definition["data"]["entities"] |= {"start_button": "button.a_on", "stop_button": "button.a_off"}
    await world.setup(car(), definition)
    await world.plug()
    await world.act("start_charging", charger="A")
    assert world.calls[-1] == ("press", "button.a_on")
    await world.charge()
    await world.act("stop_charging", charger="A")
    assert ("press", "button.a_off") in world.calls
    await world.pause()
    assert world.manager.status.of_charger(world.id("A")) == "stopping"
    await world.finish()
    assert world.manager.status.of_charger(world.id("A")) == "connected"


async def test_push_car_without_poll_has_start_soc(world):
    await world.setup(car(drop=("force_poll", "telemetry")), charger())
    await world.plug()
    await world.act("start_charging", charger="A")
    await world.charge()
    assert world.session().battery.start_soc == 50 and world.session().battery.start_soc_verified


async def test_guest(world):
    m = await world.setup(car(), charger())
    await world.plug(None)
    await world.act("assign_car", charger="A", mode="guest")
    await world.act("start_charging", charger="A", target_energy=5)
    await world.charge(None)
    await world.wait(600)
    assert world.session()
    world.set("sensor.a_energy", 105, unit_of_measurement="kWh")
    await world.settle()
    assert world.session() is None
    await world.pause(None)
    await world.finish()
    assert m.store.history[-1]["guest"] and m.store.history[-1]["car"] is None


async def test_unidentified_not_allowed(world):
    await world.setup(car(), car("Two"), charger(allow_unknown=False))
    await world.plug(None)
    await world.act("start_charging", charger="A")
    await world.charge(None)
    await world.wait(280)
    assert world.session()
    await world.wait(40)
    assert world.session() is None and world.hass.states.get("switch.a").state == "off"


async def test_disabled_sensor_does_not_matter(hass, world):
    await world.setup(car(), charger())
    registry = er.async_get(hass)
    entity = registry.async_get_entity_id("sensor", "ev_charging", f"{world.id('A')}_status")
    registry.async_update_entity(entity, disabled_by=er.RegistryEntryDisabler.USER)
    await hass.config_entries.async_reload(world.entry.entry_id)
    await world.plug()
    await world.act("start_charging", charger="A")
    assert world.session()


async def test_guest_button(hass, world):
    m = await world.setup(car(), charger())
    world.set("binary_sensor.one_plug", "on")
    await world.plug(None)
    entity = er.async_get(hass).async_get_entity_id("button", "ev_charging", f"{world.id('A')}_start_guest")
    await m.actions.async_start(world.id("A"), guest=True)
    await world.settle()
    assert entity and world.calls[-1] == ("turn_on", "switch.a")
    # The home car starting elsewhere at the same time must not take the session over.
    await world.charge("one")
    assert world.session().guest and world.session().car_id is None
    world.set("sensor.a_state", "free")
    world.set("sensor.a_power", 0)
    await world.wait(20)
    assert m.assign_mode(world.id("A")) is None


async def test_guest_action(world):
    await world.setup(car(), charger(), charger("B", allow_unknown=False))
    await world.plug(None)
    await world.plug(None, "b")
    await world.act("start_charging", charger="A", guest=True, target_energy=10)
    assert world.session().guest and world.session().target_energy == 10
    for data in ({"charger": "B", "guest": True}, {"charger": "B", "guest": True, "car": "ONE"}):
        with pytest.raises(ServiceValidationError):
            await world.act("start_charging", **data)
    with pytest.raises(ServiceValidationError):
        await world.act("assign_car", charger="B", mode="guest")
    assert world.session("B") is None


async def test_guest_without_connection_info_is_forgotten(world):
    m = await world.setup(car(), charger(only=("switch", "power")))
    await world.act("start_charging", charger="A", guest=True)
    await world.act("stop_charging", charger="A")
    assert m.assign_mode(world.id("A")) is None


@pytest.mark.parametrize(
    ("value", "unit", "entered", "capacity"),
    [
        (50, "kWh", 0, 50),
        (50000, "Wh", 40, 50),
        (90, "%", 40, 36),
        ("unavailable", None, 40, 40),
        (0, "kWh", 40, 40),
    ],
)
async def test_capacity_from_entity(hass, world, value, unit, entered, capacity):
    one = car(drop=("battery_power",), capacity=entered)
    one["data"]["entities"]["battery_capacity"] = "sensor.capacity"
    world.set("sensor.capacity", value, unit_of_measurement=unit)
    m = await world.setup(one, charger())
    assert m.results.capacity(m.cars[world.id("ONE")]) == capacity
    await world.plug()
    await world.act("start_charging", charger="A", target_soc=80)
    await world.charge()
    world.set("sensor.one_soc", 60, unit_of_measurement="%")
    await world.settle()
    assert m.results.useful_energy(world.session()) == (pytest.approx(capacity / 10), "soc")
    assert m.results.forecast(world.session())[0] == pytest.approx(capacity * 0.2 / 0.9)
    # The last value applies while the entity is not available.
    world.set("sensor.capacity", "unavailable")
    await world.settle()
    assert m.results.capacity(m.cars[world.id("ONE")]) == capacity
