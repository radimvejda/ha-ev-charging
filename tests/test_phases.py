# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Current and phases as an entity or a value, with control allowed or not."""

from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_component import DATA_INSTANCES
import pytest

from custom_components.ev_charging.states import guess_phases

from .conftest import car, charger

STATES = {"phases_1": ["1P"], "phases_2": [], "phases_3": ["3P"]}


def _box(entity="select.a_phases", *, name="A", only=None, phases_control=True, **settings):
    data = charger(name, only=only, phases_control=phases_control, **settings)
    del data["data"]["settings"]["phases"]
    data["data"]["entities"]["phases"] = entity
    data["data"]["states"] = data["data"]["states"] | STATES
    return data


@pytest.fixture
def phases(world):
    """Simulate the entity that switches phases."""

    async def select(call):
        world.calls.append(("phases", call.data["option"]))
        if "select.a_phases" not in world.silent:
            world.set("select.a_phases", call.data["option"], options=["1P", "3P", "auto"])

    world._services = (*world._services, ("select", "select_option", select))
    world.set("select.a_phases", "3P", options=["1P", "3P", "auto"])


def _find(hass, world, platform, owner, key):
    entity_id = er.async_get(hass).async_get_entity_id(platform, "ev_charging", f"{world.id(owner)}_{key}")
    return entity_id and hass.data[DATA_INSTANCES][platform].get_entity(entity_id)


def _state(hass, entity):
    return hass.states.get(entity.entity_id).state


def test_guess():
    known = {"1": 1, "3.0": 3, "3 phases": 3, "1-phase": 1, "three_phase": 3, "single": 1, "L1": 1}
    known |= {"L1, L2, L3": 3, "3P": 3, "auto": None, "0": None, "16": None, "třífázově": 3, "13p": None}
    assert {value: guess_phases(value) for value in known} == known


async def test_switched_during_charging(hass, world, phases):
    """Charging is suspended, the phases change without load, and the same session continues."""
    m = await world.setup(car(), _box())
    await world.plug()
    await world.act("start_charging", charger="A", car="ONE")
    await world.charge()
    session, at_car = world.session(), _find(hass, world, "select", "ONE", "session_phases")
    assert _state(hass, at_car) == "3" and at_car.options == ["1", "3"]
    world.calls.clear()
    await at_car.async_select_option("1")
    await world.settle()
    assert ("turn_off", "switch.a") in world.calls and session.waiting_for == "phases"
    assert _state(hass, at_car) == "1"
    await world.wait(30)
    # The charger still reports charging, so nothing is switched yet.
    assert not [call for call in world.calls if call[0] == "phases"]
    await world.pause()
    await world.wait(60)
    order = [call for call in world.calls if call[0] in ("turn_off", "phases", "turn_on")]
    assert order == [("turn_off", "switch.a"), ("phases", "1P"), ("turn_on", "switch.a")]
    await world.charge()
    assert world.session() is session and session.state == "charging" and not m.store.phase_change
    assert m.phases(world.id("A")) == 1 and m._kw_per_amp(world.id("A")) == 0.23


async def test_refused_change(hass, world, phases):
    """A charger that ignores the change continues with its old phases."""
    m = await world.setup(car(), _box())
    world.silent.add("select.a_phases")
    await world.plug()
    await world.act("start_charging", charger="A", car="ONE")
    await world.charge()
    m.async_set_phases(world.id("A"), 1)
    await world.settle()
    await world.pause()
    await world.wait(120)
    assert not m.store.phase_change and world.calls[-1] == ("turn_on", "switch.a")
    assert _state(hass, _find(hass, world, "select", "A", "phases")) == "3"


async def test_without_session(hass, world, phases):
    m = await world.setup(car(), _box())
    at_charger = _find(hass, world, "select", "A", "phases")
    await at_charger.async_select_option("1")
    await world.settle()
    await world.settle()
    assert ("phases", "1P") in world.calls and _state(hass, at_charger) == "1"
    assert _state(hass, _find(hass, world, "select", "ONE", "session_phases")) == "unavailable"
    await world.wait(10)
    assert not m.store.phase_change


async def test_cannot_be_suspended(hass, world, phases):
    """Phases are never switched under load."""
    m = await world.setup(car(), _box(only=("connection", "state", "power")))
    await world.plug()
    await world.charge()
    await world.wait(20)
    assert world.session()
    with pytest.raises(ServiceValidationError):
        m.async_set_phases(world.id("A"), 1)
    await world.wait(60)
    assert not [call for call in world.calls if call[0] == "phases"]


async def test_outage(hass, world, phases):
    """The last known value applies, also after a restart; before the first one the limit is not exceeded."""
    m = await world.setup(car(), _box())
    box = world.id("A")
    world.set("select.a_phases", "1P", options=["1P", "3P"])
    await world.settle()
    assert m.phases(box) == 1
    for value in ("unavailable", "auto"):
        world.set("select.a_phases", value)
        await world.settle()
        assert m.phases(box) == 1
    assert await hass.config_entries.async_reload(world.entry.entry_id)
    m = world.manager
    assert m.phases(box) == 1
    m.store.known.clear()
    assert m.phases(box) is None
    assert m._kw_per_amp(box) == 0.69 and m._kw_per_amp(box, unknown=1) == 0.23


async def test_only_read(hass, world, phases):
    """Without permission there are no controls, and values are used in calculations only."""
    m = await world.setup(
        car(), _box(phases_control=False, current_control=False), limit_mode="fixed", limit_max_kw=5
    )
    world.set("select.a_phases", "1P")
    world.set("number.a_limit", 10, min=8, max=16, step=1)
    await world.settle()
    box = world.id("A")
    for platform, owner, key in (
        ("number", "A", "requested_current"),
        ("select", "A", "phases"),
        ("number", "ONE", "session_current"),
        ("select", "ONE", "session_phases"),
    ):
        assert _find(hass, world, platform, owner, key) is None
    load = m._load(box)
    assert (load.adjustable, load.max_current, load.kw_per_amp) == (False, 10, 0.23)
    m.async_set_requested_current(box, 8)
    m.async_set_phases(box, 3)
    await world.plug()
    await world.act("start_charging", charger="A", car="ONE")
    await world.charge()
    await world.act("stop_charging", charger="A")
    await world.settle()
    assert not [call for call in world.calls if call[0] in ("set", "phases")]


async def test_current_of_session(hass, world):
    m = await world.setup(car(), charger(), session_at="both")
    numbers = [_find(hass, world, "number", owner, "session_current") for owner in ("ONE", "A")]
    assert [_state(hass, number) for number in numbers] == ["unavailable"] * 2
    await world.plug()
    await world.act("start_charging", charger="A", car="ONE")
    await world.charge()
    assert (numbers[0].native_min_value, numbers[0].native_max_value) == (8, 16)
    await numbers[0].async_set_native_value(10)
    await world.settle()
    assert ("set", 10) in world.calls and m.store.requested[world.id("A")] == 10
    assert [float(_state(hass, number)) for number in numbers] == [10, 10]


async def test_form(hass, world, phases):
    """An entity or a value is entered in one field; control needs an entity that can be changed."""
    await world.setup(car(), charger())
    world.set("sensor.phases", "3")
    manager = hass.config_entries.subentries

    async def submit(**changes):
        flow = await manager.async_init((world.entry.entry_id, "charger"), context={"source": "user"})
        data = {"name": "New", "switch": "switch.new"} | changes
        return await manager.async_configure(flow["flow_id"], data)

    result = await submit(current_limit={"active_choice": "entity"})
    assert result["errors"] == {"current_limit": "value_required"}
    result = await submit(current_limit=16, current_control=True)
    assert result["errors"] == {"current_control": "control_requires_entity"}
    result = await submit(phases="sensor.phases", phases_control=True)
    assert result["errors"] == {"phases_control": "control_requires_entity"}

    def stored(name):
        return next(dict(s.data) for s in world.entry.subentries.values() if s.title == name)

    # A numeric entity needs no explanation of states.
    result = await submit(
        name="Read", phases="sensor.phases", current_limit={"active_choice": "fixed", "fixed": 10}
    )
    assert result["type"] == "create_entry"
    data = stored("Read")
    assert data["entities"] == {"switch": "switch.new", "phases": "sensor.phases"}
    assert data["settings"]["max_current"] == 10 and "phases" not in data["settings"]

    result = await submit(
        phases={"active_choice": "entity", "entity": "select.a_phases", "fixed": "1"},
        phases_control=True,
        current_limit="number.a_limit",
        current_control=True,
    )
    assert result["step_id"] == "states"
    empty = {"phases": {"phases_1": ["1P"], "phases_2": [], "phases_3": []}}
    result = await manager.async_configure(result["flow_id"], empty)
    assert result["errors"] == {"base": "phases_required"}
    full = {"phases": {"phases_1": ["1P"], "phases_2": [], "phases_3": ["3P"]}}
    result = await manager.async_configure(result["flow_id"], full)
    assert result["type"] == "create_entry"
    data = stored("New")
    assert data["entities"]["phases"] == "select.a_phases" and data["states"] == STATES
    assert data["entities"]["current_limit"] == "number.a_limit"
    assert "max_current" not in data["settings"] and "phases" not in data["settings"]
    assert data["settings"]["current_control"] and data["settings"]["phases_control"]
