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
    assert float(_car(hass, world, "session_power_provided").state) == 11000
    assert float(_car(hass, world, "energy_provided").state) == 0.9
    assert float(_car(hass, world, "start_soc").state) == 50
    assert dt_util.parse_datetime(_car(hass, world, "session_start").state)
    assert dt_util.parse_datetime(_car(hass, world, "expected_end").state) > dt_util.utcnow()
    world.set("binary_sensor.one_charging", "on")
    await world.act("stop_charging", charger="A")
    await world.pause(None)
    await world.wait(30)
    # The car still reports charging, the charger knows better.
    assert _car(hass, world, "car_status").state == "connected"
    assert _car(hass, world, "session_power_provided").state == "unknown"
    assert _car(hass, world, "session_start").state == "unknown"
    assert _car(hass, world, "energy_provided").state == "unknown"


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
    assert _car(hass, world, "session_power_provided").state == "unknown"
    world.set("binary_sensor.one_fault", "on")
    await world.settle()
    assert _car(hass, world, "car_status").state == "fault"


def _links(hass, world):
    """Return functions that find a device and its link."""

    def device(identifier):
        return dr.async_get(hass).async_get_device_by_identifier(
            ("ev_charging", identifier), world.entry.entry_id
        )

    def page(owner):
        return f"homeassistant://config/devices/device/{device(f'{owner}_session').id}"

    return device, page, lambda identifier: device(identifier).configuration_url


async def test_links_to_running_session(hass, world):
    await world.setup(car(), car("Two"), charger(), charger("B"))
    device, page, link = _links(hass, world)
    a, b, one, hub = world.id("A"), world.id("B"), world.id("ONE"), world.entry.entry_id
    for owner in (one, "guest"):
        assert device(f"{owner}_session").via_device_id == device(owner).id
    assert link(a) is link(b) is link(hub) is None

    await world.plug()
    await world.act("start_charging", charger="A", car="ONE")
    await world.charge()
    assert link(a) == link(hub) == page(one) and link(b) is link(one) is None
    # The charger is connected to the session, the session to the car.
    assert device(a).via_device_id == device(f"{one}_session").id
    assert device(one).via_device_id is device(hub).via_device_id is None
    changes = []
    hass.bus.async_listen(dr.EVENT_DEVICE_REGISTRY_UPDATED, changes.append)
    await world.wait(120)
    assert not changes

    await world.plug(None, "b")
    await world.act("start_charging", charger="B", guest=True)
    assert link(b) == page("guest")
    assert link(hub) == "homeassistant://config/integrations/integration/ev_charging"
    await world.act("stop_charging", charger="A")
    assert link(a) is None and link(hub) == page("guest")
    assert device(a).via_device_id is None
    assert device(b).via_device_id == device("guest_session").id

    # Another choice leaves no link behind.
    options = {**world.entry.options, "session_at": "both"}
    hass.config_entries.async_update_entry(world.entry, options=options)
    await world.settle()
    assert world.session("B") and link(b) is device(b).via_device_id is None
    for owner in (one, "guest", a, b):
        assert device(f"{owner}_session").via_device_id == device(owner).id


async def test_links_to_session_at_charger(hass, world):
    await world.setup(car(), charger(), session_at="charger")
    device, page, link = _links(hass, world)
    a, one = world.id("A"), world.id("ONE")
    assert device(f"{a}_session").via_device_id == device(a).id and device(f"{one}_session") is None
    await world.plug()
    await world.act("start_charging", charger="A", car="ONE")
    await world.charge()
    assert link(one) == link(world.entry.entry_id) == page(a) and link(a) is None
    assert device(one).via_device_id == device(f"{a}_session").id and device(a).via_device_id is None
    await world.act("stop_charging", charger="A")
    assert link(one) is device(one).via_device_id is None
