# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Progress of charging shown at the car."""

from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from .conftest import car, charger


def _car(hass, world, key, name="ONE"):
    registry = er.async_get(hass)
    return hass.states.get(registry.async_get_entity_id("sensor", "ev_charging", f"{world.id(name)}_{key}"))


async def test_started_from_integration(hass, world):
    await world.setup(car(), charger())
    assert _car(hass, world, "car_status").state == "disconnected"
    world.set("sensor.a_state", "insert")
    world.set("binary_sensor.one_plug", "on")
    await world.settle()
    assert _car(hass, world, "car_status").state == "connected"
    await world.act("start_charging", charger="A", car="ONE")
    assert _car(hass, world, "car_status").state == "starting"
    await world.charge(None)
    assert _car(hass, world, "car_status").state == "charging"
    world.set("sensor.one_power", -9900, unit_of_measurement="W")
    world.set("sensor.a_energy", 100.9, unit_of_measurement="kWh")
    await world.wait(60)
    # Numbers of the charger, not of the battery
    assert float(_car(hass, world, "car_power").state) == 11
    assert float(_car(hass, world, "car_energy").state) == 0.9
    assert float(_car(hass, world, "session_power_provided", "A").state) == 11
    assert float(_car(hass, world, "start_soc").state) == 50
    assert dt_util.parse_datetime(_car(hass, world, "session_start").state)
    assert dt_util.parse_datetime(_car(hass, world, "expected_end").state) > dt_util.utcnow()
    world.set("binary_sensor.one_charging", "on")
    await world.act("stop_charging", charger="A")
    await world.pause(None)
    await world.wait(30)
    # The car still reports charging, the charger knows better.
    assert _car(hass, world, "car_status").state == "connected"
    assert float(_car(hass, world, "car_power").state) == 0
    assert _car(hass, world, "session_start").state == "unknown"
    assert _car(hass, world, "car_energy").state == "unknown"


async def test_started_from_car(hass, world):
    """Charging started outside the integration, reported by the charger and later by the car."""
    m = await world.setup(car(), charger())
    await world.plug()
    await world.wait(900)
    await world.charge(None)
    assert world.session()
    await world.wait(150)
    world.set("binary_sensor.one_charging", "on")
    await world.settle()
    assert m.car_charger(world.id("ONE")) == world.id("A")
    assert _car(hass, world, "car_status").state == "charging"


async def test_unknown_charger(hass, world):
    """The car tells the truth even when its charger is not known, for example away from home."""
    m = await world.setup(car(), charger())
    world.set("binary_sensor.one_charging", "on")
    await world.settle()
    assert m.car_charger(world.id("ONE")) is None
    assert _car(hass, world, "car_status").state == "charging"
    assert _car(hass, world, "car_power").state == "unknown"
    world.set("binary_sensor.one_fault", "on")
    await world.settle()
    assert _car(hass, world, "car_status").state == "fault"


async def test_links_to_running_session(hass, world):
    devices = dr.async_get(hass)
    await world.setup(car(), car("Two"), charger(), charger("B"))

    def device(identifier):
        return devices.async_get_device_by_identifier(("ev_charging", identifier), world.entry.entry_id)

    def link(identifier):
        return device(identifier).configuration_url

    a, b, one = world.id("A"), world.id("B"), world.id("ONE")
    session_a = f"homeassistant://config/devices/device/{device(f'{a}_session').id}"
    session_b = f"homeassistant://config/devices/device/{device(f'{b}_session').id}"
    hub = world.entry.entry_id
    assert device(f"{a}_session").via_device_id == device(a).id
    assert link(one) is link("guest") is link(hub) is None

    await world.plug()
    await world.act("start_charging", charger="A", car="ONE")
    await world.charge()
    assert link(one) == link(hub) == session_a and link("guest") is None
    changes = []
    hass.bus.async_listen(dr.EVENT_DEVICE_REGISTRY_UPDATED, changes.append)
    await world.wait(120)
    assert not changes

    await world.plug(None, "b")
    await world.act("start_charging", charger="B", guest=True)
    assert link("guest") == session_b
    assert link(hub) == "homeassistant://config/integrations/integration/ev_charging"
    await world.act("stop_charging", charger="A")
    assert link(one) is None and link(hub) == session_b
