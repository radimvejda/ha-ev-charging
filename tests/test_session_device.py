# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""The running session has a device of its own next to its car, charger or the guest."""

import json
from pathlib import Path
from types import MappingProxyType
import unicodedata

from homeassistant.config_entries import ConfigSubentry
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
import pytest

from custom_components.ev_charging.holders import SESSION_ENTITIES

from .conftest import car, charger

ALL_KEYS = {key for keys in SESSION_ENTITIES.values() for key in keys}
# The car reports its state of charge and power by itself.
AT_CHARGER_ONLY = {"session_car", "current_soc", "power_useful"}
AT_CAR_ONLY = {"session_charger"}


def _device(hass, world, identifier):
    return dr.async_get(hass).async_get_device_by_identifier(
        ("ev_charging", identifier), world.entry.entry_id
    )


def _keys(hass, world, owner):
    """Return keys of entities on the device with the session of an owner."""
    if (device := _device(hass, world, f"{owner}_session")) is None:
        return None
    entities = er.async_entries_for_device(er.async_get(hass), device.id)
    return {entity.unique_id.removeprefix(f"{owner}_"): entity.entity_id for entity in entities}


def _value(hass, world, owner, key):
    return hass.states.get(_keys(hass, world, owner)[key]).state


async def _choose(hass, world, choice):
    options = {**world.entry.options, "session_at": choice}
    hass.config_entries.async_update_entry(world.entry, options=options)
    await world.settle()


async def test_choice(hass, world, caplog):
    """Only chosen devices exist and entities return with the same IDs."""
    caplog.set_level("WARNING")
    await world.setup(car(), charger())
    one, box = world.id("ONE"), world.id("A")
    entities = er.async_get(hass)
    assert _device(hass, world, f"{one}_session").name == "ONE session"
    assert _device(hass, world, f"{one}_session").config_subentry_id == one
    assert _device(hass, world, "guest_session").name == "Guest session"
    guest = _device(hass, world, "guest")
    assert _device(hass, world, "guest_session").config_subentry_id == guest.config_subentry_id
    at_car, at_guest = _keys(hass, world, one), _keys(hass, world, "guest")
    assert set(at_car) == ALL_KEYS - AT_CHARGER_ONLY
    assert "energy_provided" in at_guest and not {
        "start_soc",
        "session_target_soc",
        "energy_needed_useful",
    } & {*at_guest}
    assert _keys(hass, world, box) is None
    entities.async_update_entity(at_car["start_soc"], new_entity_id="sensor.mine")
    at_car["start_soc"] = "sensor.mine"
    count = len(entities.entities)

    await _choose(hass, world, "charger")
    at_charger = _keys(hass, world, box)
    assert set(at_charger) == ALL_KEYS - AT_CAR_ONLY
    assert _device(hass, world, f"{box}_session").config_subentry_id == box
    assert _keys(hass, world, one) is None and _keys(hass, world, "guest") is None
    # Nothing is left without its device.
    assert all(entity.device_id for entity in entities.entities.values())
    assert not hass.states.get("sensor.mine")

    await _choose(hass, world, "both")
    assert _keys(hass, world, one) == at_car and _keys(hass, world, box) == at_charger
    await _choose(hass, world, "car")
    assert _keys(hass, world, one) == at_car and _keys(hass, world, "guest") == at_guest
    assert _keys(hass, world, box) is None and len(entities.entities) == count
    assert "different config subentry" not in caplog.text


async def test_choice_during_session(hass, world):
    await world.setup(car(), charger())
    await world.plug()
    await world.act("start_charging", charger="A", car="ONE")
    await world.charge()
    await _choose(hass, world, "both")
    assert world.session()
    for owner in (world.id("ONE"), world.id("A")):
        assert float(_value(hass, world, owner, "start_soc")) == 50
    assert _value(hass, world, world.id("ONE"), "session_charger") == "A"
    assert _value(hass, world, world.id("A"), "session_car") == "ONE"


@pytest.mark.parametrize("language", ["cs", "en"])
def test_order(language):
    """The device page sorts entities by name: values of the same kind have to be together."""
    path = Path(__file__).parent.parent / f"custom_components/ev_charging/translations/{language}.json"
    names = json.loads(path.read_text())["entity"]["sensor"]
    ordered = sorted(
        SESSION_ENTITIES["sensor"],
        key=lambda key: unicodedata.normalize("NFD", names[key]["name"]).encode("ascii", "ignore").lower(),
    )
    time = ["session_start", "expected_end", "session_duration", "remaining_time"]
    to_battery = ["energy_useful", "energy_needed_useful"]
    from_charger = ["energy_provided", "energy_needed"]
    if language == "cs":
        expected = [
            *("session_charger", "session_car", *time, "efficiency", *to_battery, *from_charger),
            *("current_soc", "start_soc", "charged_soc", "remaining_soc"),
            *("power_useful", "session_power_provided"),
        ]
    else:
        expected = [
            *("session_car", "session_charger", "efficiency", *from_charger, *to_battery),
            *("session_power_provided", "power_useful"),
            *("start_soc", "charged_soc", "current_soc", "remaining_soc", *time),
        ]
    assert ordered == expected


@pytest.mark.parametrize("version", ["0.5", "0.6.0", "0.6.1"])
@pytest.mark.parametrize("choice", ["charger", "car"])
async def test_upgrade(hass, world, caplog, version, choice):
    """Put everything where older versions had it, then load again."""
    caplog.set_level("WARNING")
    await world.setup(car(), charger(), session_at="both")
    entities, devices = er.async_get(hass), dr.async_get(hass)
    entry_id, one, box = world.entry.entry_id, world.id("ONE"), world.id("A")
    garage = ar.async_get(hass).async_create("Garage")
    old = _device(hass, world, box)
    devices.async_update_device(old.id, area_id=garage.id)
    at_charger, at_car = _keys(hass, world, box), _keys(hass, world, one)
    assert await hass.config_entries.async_unload(entry_id)
    for owner in (one, "guest", box):
        for entity_id in _keys(hass, world, owner).values():
            entities.async_update_entity(entity_id, device_id=None)
        devices.async_remove_device(_device(hass, world, f"{owner}_session").id)
    # The registry would restore removed devices; older versions never had them.
    devices._deleted_devices.clear()

    place = box
    if version == "0.6.1":
        group = ConfigSubentry(
            data=MappingProxyType({}), subentry_type="sessions", title="Sessions", unique_id="sessions"
        )
        hass.config_entries.async_add_subentry(world.entry, group)
        place = group.subentry_id
    new = old
    if version != "0.5":
        new = devices.async_get_or_create(
            config_entry_id=entry_id,
            config_subentry_id=place,
            identifiers={("ev_charging", f"{box}_session")},
        )
        devices.async_update_device(new.id, area_id=garage.id, name_by_user="Mine")
    for key, entity_id in list(at_charger.items()):
        at_charger[key] = entity_id.replace(".", ".my_")
        entities.async_update_entity(
            entity_id, new_entity_id=at_charger[key], name=f"My {key}", config_subentry_id=place
        )
        entities.async_update_entity(at_charger[key], device_id=new.id)
    # 0.6.1 had some values at the car too.
    before = {
        "start_soc": "start_soc",
        "session_start": "session_start",
        "expected_end": "expected_end",
        "session_power_provided": "car_power",
        "energy_provided": "car_energy",
    }
    for key, entity_id in list(at_car.items()):
        if version != "0.6.1" or key not in before:
            entities.async_remove(entity_id)
            del at_car[key]
            continue
        at_car[key] = f"sensor.car_{key}"
        if before[key] != key:
            entities.async_update_entity(entity_id, new_unique_id=f"{one}_{before[key]}")
        entities.async_update_entity(
            entity_id,
            new_entity_id=at_car[key],
            device_id=_device(hass, world, one).id,
        )
    hass.config_entries.async_update_entry(world.entry, options={**world.entry.options, "session_at": choice})

    owner, kept = (box, at_charger) if choice == "charger" else (one, at_car)
    for _ in range(2):  # the second load changes nothing
        assert await hass.config_entries.async_setup(entry_id)
        await world.settle()
        found = _keys(hass, world, owner)
        assert set(found) == ALL_KEYS - (AT_CHARGER_ONLY if choice == "car" else AT_CAR_ONLY)
        assert found | kept == found
        device = _device(hass, world, f"{owner}_session")
        assert device.config_subentry_id == owner
        if choice == "charger":
            assert device.area_id == garage.id
            assert all(entities.async_get(e).name == f"My {key}" for key, e in kept.items())
            if version != "0.5":
                assert device.id == new.id and device.name_by_user == "Mine"
        assert all(hass.states.get(entity_id) for entity_id in found.values())
        other = one if choice == "charger" else box
        assert _device(hass, world, f"{other}_session") is None
        assert not [
            entity.unique_id
            for entity in entities.entities.values()
            if entity.device_id is None
            or entity.unique_id.endswith(("_car_power", "_car_energy"))
            or any(entity.unique_id == f"{other}_{key}" for key in ALL_KEYS)
        ]
        assert "sessions" not in {s.subentry_type for s in world.entry.subentries.values()}
        assert await hass.config_entries.async_unload(entry_id)
    assert "different config subentry" not in caplog.text


@pytest.mark.parametrize("choice", ["car", "charger"])
async def test_device_in_action(hass, world, choice):
    """The device with the session can be chosen instead of its owner."""
    await world.setup(car(), charger(), session_at=choice)
    owner = world.id("ONE" if choice == "car" else "A")
    await world.plug()
    device = _device(hass, world, f"{owner}_session").id
    await world.act("start_charging", charger=device if choice == "charger" else "A")
    assert world.session()


async def test_removed_with_owner(hass, world):
    world.add_charger("b")
    await world.setup(car(), car("Two"), charger(), charger("B"), session_at="both")
    one, box = world.id("ONE"), world.id("A")
    for owner in (one, box):
        hass.config_entries.async_remove_subentry(world.entry, owner)
        await world.settle()
        assert _device(hass, world, f"{owner}_session") is None
    assert _device(hass, world, f"{world.id('Two')}_session")
    assert _device(hass, world, f"{world.id('B')}_session")


async def test_guests(hass, world):
    """Of two guests at once, the first one is shown until it ends."""
    world.add_charger("b")
    await world.setup(car(), charger(), charger("B"), session_at="both")
    assert _value(hass, world, "guest", "end_session") == "unavailable"
    for name in ("A", "B"):
        await world.plug(None, name.lower())
        await world.act("start_charging", charger=name, guest=True)
        await world.charge(None, name.lower())
        await world.wait(60)
    a, b = world.id("A"), world.id("B")

    def start(owner):
        return _value(hass, world, owner, "session_start")

    assert start("guest") == start(a) != start(b)
    assert _value(hass, world, world.id("ONE"), "session_start") == "unknown"
    await world.act("stop_charging", charger="A")
    await world.pause(None)
    await world.wait(30)
    assert start("guest") == start(b) != "unknown"


async def test_unset_counters(hass, world):
    """Entities that lost their source do not stay unavailable, and return with it."""
    await world.setup(car(), charger())
    before = _keys(hass, world, world.id("ONE"))
    box = world.entry.subentries[world.id("A")]
    less = {k: v for k, v in box.data["entities"].items() if k not in ("power", "energy_total")}
    hass.config_entries.async_update_subentry(world.entry, box, data={**box.data, "entities": less})
    await world.settle()
    gone = {"session_power_provided", "energy_provided", "efficiency"}
    assert set(before) - set(_keys(hass, world, world.id("ONE"))) == gone
    box = world.entry.subentries[box.subentry_id]
    entities = {**less, "power": "sensor.a_power", "energy_total": "sensor.a_energy"}
    hass.config_entries.async_update_subentry(world.entry, box, data={**box.data, "entities": entities})
    await world.settle()
    assert _keys(hass, world, world.id("ONE")) == before


async def test_no_values_without_session(hass, world):
    """Nothing is left from the last session, not even after a restart."""
    await world.setup(car(), charger(), session_at="both")
    owners = (world.id("ONE"), world.id("A"), "guest")

    def values(*selected):
        return {
            (owner, key): state.state
            for owner in selected or owners
            for key, entity_id in _keys(hass, world, owner).items()
            if (state := hass.states.get(entity_id)).state not in ("unknown", "unavailable")
        }

    async def reload():
        assert await hass.config_entries.async_reload(world.entry.entry_id)
        await world.settle()

    assert not values()
    await world.plug()
    await world.wait(10)
    assert not values()
    world.set("switch.a", "on")
    await world.charge()
    world.set("sensor.a_energy", 101, unit_of_measurement="kWh")
    await world.wait(60)
    running = values()
    assert {owner for owner, _ in running} == set(owners[:2])
    await reload()
    assert values().keys() == running.keys()
    # A break belongs to the session: the power is a true zero.
    await world.pause()
    assert world.session()
    for owner in owners[:2]:
        assert float(_value(hass, world, owner, "session_power_provided")) == 0
    # The values go with the end, before the record in the history is complete.
    await world.act("stop_charging", charger="A")
    assert not world.session() and not values()
    await reload()
    assert not values()
    await world.wait(300)
    assert not values() and len(world.manager.store.history) == 1
    power = er.async_get(hass).async_get_entity_id("sensor", "ev_charging", f"{owners[1]}_power_provided")
    assert float(hass.states.get(power).state) == 0
