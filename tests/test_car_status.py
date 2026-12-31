# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Progress of charging shown at the car."""

from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
import pytest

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
    assert _car(hass, world, "car_status").state == "stopping"
    assert float(_car(hass, world, "session_power_provided").state) == 0
    await world.finish()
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


def _device(hass, world, identifier):
    return dr.async_get(hass).async_get_device_by_identifier(
        ("ev_charging", identifier), world.entry.entry_id
    )


def _linked(hass, world):
    """Return pairs of devices that lead to each other, as connected or as "Connected via"."""
    names = {world.id(name): name for name in ("A", "B", "ONE")} | {"guest": "guest"}
    names |= {f"{key}_session": f"{name} session" for key, name in names.items()}
    devices = {name: device for key, name in names.items() if (device := _device(hass, world, key))}
    ids = {device.id: name for name, device in devices.items()}
    assert not any(device.configuration_url for device in devices.values())
    return {
        frozenset((name, ids[device.via_device_id]))
        for name, device in devices.items()
        if device.via_device_id
    }


def _pairs(*texts):
    return {frozenset(text.split("-")) for text in texts}


OWN = {
    "car": _pairs("ONE-ONE session", "guest-guest session"),
    "charger": _pairs("A-A session", "B-B session"),
}
OWN["both"] = OWN["car"] | OWN["charger"]


@pytest.mark.parametrize("session_at", ["car", "charger", "both"])
async def test_car_charger_and_session_are_linked(hass, world, session_at):
    """Each of the three leads to the other two."""
    await world.setup(car(), charger(), charger("B"), session_at=session_at)
    own = OWN[session_at]
    assert _linked(hass, world) == own

    # The car is linked with its charger even without charging.
    await world.plug()
    await world.act("assign_car", charger="A", car="ONE")
    assert not world.manager.sessions and _linked(hass, world) == own | _pairs("ONE-A")

    await world.act("start_charging", charger="A")
    await world.charge()
    circle = own | _pairs(
        "ONE-A", *{"car": ["A-ONE session"], "charger": ["ONE-A session"]}.get(session_at, [])
    )
    assert _linked(hass, world) == circle
    changes = []
    hass.bus.async_listen(dr.EVENT_DEVICE_REGISTRY_UPDATED, changes.append)
    await world.wait(120)
    assert not changes

    # The same after a restart.
    assert await hass.config_entries.async_reload(world.entry.entry_id)
    await world.settle()
    assert world.session() and _linked(hass, world) == circle

    await world.act("stop_charging", charger="A")
    await world.pause()
    assert _linked(hass, world) == circle
    await world.finish()
    assert _linked(hass, world) == own | _pairs("ONE-A")
    world.set("sensor.a_state", "free")
    world.set("binary_sensor.one_plug", "off")
    await world.wait(300)
    assert world.manager.car_charger(world.id("ONE")) is None and _linked(hass, world) == own

    # Another charger
    await world.plug(name="b")
    await world.act("assign_car", charger="B", car="ONE")
    assert _linked(hass, world) == own | _pairs("ONE-B")


@pytest.mark.parametrize("session_at", ["car", "charger", "both"])
async def test_guest_is_linked_too(hass, world, session_at):
    await world.setup(car(), charger(), charger("B"), session_at=session_at)
    own = OWN[session_at]
    await world.plug(None, "a")
    await world.act("start_charging", charger="A", guest=True)
    first = {"car": ["A-guest session"], "charger": ["guest-A session"]}.get(session_at, [])
    assert _linked(hass, world) == own | _pairs("guest-A", *first)
    # The guest can be connected to one charger only; more chargers can be connected to it.
    await world.plug(None, "b")
    await world.act("assign_car", charger="B", mode="guest")
    second = ["guest-B"] if session_at == "charger" else []
    assert _linked(hass, world) == own | _pairs("guest-A", *first, *second)


async def test_change_of_the_choice_and_removal(hass, world):
    """A circle of links prevents neither another choice nor removal of its devices."""
    await world.setup(car(), charger(), charger("B"), session_at="car")
    await world.plug()
    await world.act("start_charging", charger="A", car="ONE")
    await world.charge()
    for choice, more in (("charger", ["ONE-A session"]), ("both", []), ("car", ["A-ONE session"])):
        options = {**world.entry.options, "session_at": choice}
        hass.config_entries.async_update_entry(world.entry, options=options)
        await world.settle()
        assert _linked(hass, world) == OWN[choice] | _pairs("ONE-A", *more)
    hass.config_entries.async_remove_subentry(world.entry, world.id("ONE"))
    await world.settle()
    left = dr.async_entries_for_config_entry(dr.async_get(hass), world.entry.entry_id)
    ids = {device.id for device in left}
    assert len(left) == 5 and all(device.via_device_id in {None, *ids} for device in left)


async def test_integration_leads_to_running_session(hass, world):
    """Its device is connected to nothing, so a button remains there."""
    await world.setup(car(), charger(), charger("B"))
    hub = world.entry.entry_id

    def link():
        return _device(hass, world, hub).configuration_url

    # A button of an older version is removed.
    dr.async_get(hass).async_update_device(
        _device(hass, world, world.id("A")).id, configuration_url="http://x"
    )
    assert link() is None
    await world.plug()
    await world.act("start_charging", charger="A", car="ONE")
    await world.charge()
    page = "homeassistant://config/devices/device/"
    assert link() == page + _device(hass, world, f"{world.id('ONE')}_session").id
    assert _device(hass, world, world.id("A")).configuration_url is None
    await world.plug(None, "b")
    await world.act("start_charging", charger="B", guest=True)
    assert link() == "homeassistant://config/integrations/integration/ev_charging"
    await world.act("stop_charging", charger="A")
    await world.pause()
    assert link() == page + _device(hass, world, "guest_session").id
    assert _device(hass, world, hub).via_device_id is None


async def test_active_session(hass, world):
    """On from the start until the charger is off; charging without a session does not count."""
    m = await world.setup(car(), charger(), charger("B"))

    def active():
        found = er.async_get(hass).async_get_entity_id
        owners = (world.id("ONE"), world.id("A"), world.id("B"), "guest")
        ids = [found("binary_sensor", "ev_charging", f"{owner}_active_session") for owner in owners]
        return [hass.states.get(entity_id).state for entity_id in ids]

    # Elsewhere
    world.set("binary_sensor.one_plug", "on")
    world.set("binary_sensor.one_charging", "on")
    await world.settle()
    assert m.status.of_car(world.id("ONE")) == "charging" and active() == ["off"] * 4
    world.set("binary_sensor.one_charging", "off")
    world.set("binary_sensor.one_plug", "off")
    await world.settle()

    await world.plug()
    assert active() == ["off"] * 4
    await world.act("start_charging", charger="A", car="ONE")
    assert active() == ["on", "on", "off", "off"]
    await world.charge()
    m.actions.async_set_allowed(world.id("A"), False)
    await world.settle()
    assert world.session().state == "limited" and active() == ["on", "on", "off", "off"]
    m.actions.async_set_allowed(world.id("A"), True)
    await world.settle()
    # The switch does not answer, so the charger is still being stopped after the session.
    world.silent.add("switch.a")
    await world.act("stop_charging", charger="A")
    assert not world.session() and m.status.of_car(world.id("ONE")) == "stopping"
    assert active() == ["on", "on", "off", "off"]
    await world.pause()
    world.set("switch.a", "off")
    await world.wait(20)
    assert active() == ["off"] * 4
