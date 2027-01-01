# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Current and phases as an entity or a value, with control allowed or not."""

from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.entity_component import DATA_INSTANCES
import pytest

from custom_components.ev_charging.states import guess_phases

from .conftest import car, charger, fields_of, filled, offered

STATES = {"phases_1": ["1P"], "phases_3": ["3P"]}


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
    assert m.phases.present(world.id("A")) == 1 and m.phases.kw_per_amp(world.id("A")) == 0.23


async def test_refused_change(hass, world, phases):
    """A charger that ignores the change continues with its old phases."""
    m = await world.setup(car(), _box())
    world.silent.add("select.a_phases")
    await world.plug()
    await world.act("start_charging", charger="A", car="ONE")
    await world.charge()
    m.phases.async_set(world.id("A"), 1)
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
    """A change is never refused: when nothing can suspend charging, the phases change at once."""
    m = await world.setup(car(), _box(only=("connection", "state", "power")))
    await world.plug()
    await world.charge()
    await world.wait(20)
    session = world.session()
    m.phases.async_set(world.id("A"), 1)
    await world.settle()
    await world.wait(10)
    assert [call for call in world.calls if call[0] == "phases"] == [("phases", "1P")]
    assert world.session() is session and session.state == "charging" and not m.store.phase_change


async def test_outage(hass, world, phases):
    """The last known value applies, also after a restart; before the first one the limit is not exceeded."""
    m = await world.setup(car(), _box())
    box = world.id("A")
    world.set("select.a_phases", "1P", options=["1P", "3P"])
    await world.settle()
    assert m.phases.present(box) == 1
    for value in ("unavailable", "auto"):
        world.set("select.a_phases", value)
        await world.settle()
        assert m.phases.present(box) == 1
    assert await hass.config_entries.async_reload(world.entry.entry_id)
    m = world.manager
    assert m.phases.present(box) == 1
    m.store.known.clear()
    assert m.phases.present(box) is None
    assert m.phases.kw_per_amp(box) == 0.69 and m.phases.kw_per_amp(box, unknown=1) == 0.23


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
    load = m.power_limit._load(box)
    assert (load.adjustable, load.max_current, load.kw_per_amp) == (False, 10, 0.23)
    m.current.async_request(box, 8)
    m.phases.async_set(box, 3)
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
        return await manager.async_configure(flow["flow_id"], filled("charger", **data))

    result = await submit(current_limit={"active_choice": "entity"})
    assert result["errors"] == {"supply": "value_required"}
    result = await submit(current_limit=16, current_control=True)
    assert result["errors"] == {"supply": "control_requires_entity"}
    result = await submit(phases="sensor.phases", phases_control=True)
    assert result["errors"] == {"supply": "control_requires_entity"}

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
    assert offered(result["data_schema"]) == {"phases": {"1P": "1", "3P": "3", "auto": "ignored"}}
    empty = {"phases": {"1P": "1", "3P": "ignored", "auto": "ignored"}}
    result = await manager.async_configure(result["flow_id"], empty)
    assert result["errors"] == {"base": "phases_required"}
    full = {"phases": {"1P": "1", "3P": "3", "auto": "ignored"}}
    result = await manager.async_configure(result["flow_id"], full)
    assert result["type"] == "create_entry"
    data = stored("New")
    assert data["entities"]["phases"] == "select.a_phases" and data["states"] == STATES | {
        "phases_ignored": ["auto"]
    }
    assert data["entities"]["current_limit"] == "number.a_limit"
    assert "max_current" not in data["settings"] and "phases" not in data["settings"]
    assert data["settings"]["current_control"] and data["settings"]["phases_control"]


def _car(name="ONE", *, buttons=("start", "stop"), **settings):
    result = car(name, **settings)
    result["data"]["entities"] |= {f"{key}_button": f"button.{name.lower()}_{key}" for key in buttons}
    return result


def _commands(world):
    kinds = ("turn_off", "turn_on", "press", "phases")
    return [call for call in world.calls if call[0] in kinds and not str(call[1]).endswith("_poll")]


WATCHED = ("connection", "state", "power", "energy_total")


@pytest.mark.parametrize(
    ("at_car", "at_charger", "paused"),
    [(True, True, True), (True, False, True), (False, True, True), (False, False, False)],
)
async def test_either_side_asks_for_pause(world, phases, at_car, at_charger, paused):
    m = await world.setup(car(pause_for_phases=at_car), _box(pause_for_phases=at_charger))
    await world.plug()
    await world.act("start_charging", charger="A", car="ONE")
    await world.charge()
    world.calls.clear()
    m.phases.async_set(world.id("A"), 1)
    await world.settle()
    await world.wait(20)
    assert _commands(world)[0] == (("turn_off", "switch.a") if paused else ("phases", "1P"))
    if not paused:
        assert len(_commands(world)) == 1 and world.session().state == "charging"
        assert not m.store.phase_change


@pytest.mark.parametrize(("option", "paused"), [({}, True), ({"guest_pause_for_phases": False}, False)])
@pytest.mark.parametrize("known", [True, False])
async def test_phases_of_guest(world, phases, option, paused, known):
    """A car that is not recognized is a guest, chosen or not, and follows the setting of the guest."""
    m = await world.setup(car(), _box(pause_for_phases=False), **option)
    await world.plug(None)
    if known:
        await world.act("start_charging", charger="A", guest=True)
    else:
        world.set("switch.a", "on")
    await world.charge(None)
    assert world.session().guest is known
    world.calls.clear()
    m.phases.async_set(world.id("A"), 1)
    await world.settle()
    expected = ("turn_off", "switch.a") if paused else ("phases", "1P")
    assert _commands(world)[0] == expected


@pytest.mark.parametrize(("at_charger", "side"), [(False, "car"), (True, "charger")])
async def test_pause_at_side_that_asks(world, phases, at_charger, side):
    """Only the side that needs a pause is suspended, when it can also start again."""
    m = await world.setup(_car(), _box(pause_for_phases=at_charger))
    await world.plug()
    await world.act("start_charging", charger="A", car="ONE")
    await world.charge()
    session = world.session()
    world.calls.clear()
    m.phases.async_set(world.id("A"), 1)
    await world.settle()
    await world.pause()
    await world.wait(40)
    stop, start = (
        (("press", "button.one_stop"), ("press", "button.one_start"))
        if side == "car"
        else (("turn_off", "switch.a"), ("turn_on", "switch.a"))
    )
    assert _commands(world) == [stop, ("phases", "1P"), start]
    await world.charge()
    assert world.session() is session and session.state == "charging"


async def test_charger_helps_car_that_does_not_stop(world, phases):
    m = await world.setup(_car(), _box(pause_for_phases=False))
    await world.plug()
    await world.act("start_charging", charger="A", car="ONE")
    await world.charge()
    session = world.session()
    world.calls.clear()
    m.phases.async_set(world.id("A"), 1)
    await world.settle()
    await world.wait(170)
    assert ("turn_off", "switch.a") not in world.calls and ("phases", "1P") not in world.calls
    await world.wait(30)
    assert ("turn_off", "switch.a") in world.calls
    await world.pause()
    await world.wait(60)
    assert _commands(world)[-2:] == [("phases", "1P"), ("turn_on", "switch.a")]
    assert world.session() is session


async def test_interrupted_by_car(hass, world, phases):
    """The charger cannot be controlled, so the car stops and starts; the session goes on."""
    m = await world.setup(_car(), _box(only=WATCHED))
    await world.plug()
    await world.act("start_charging", charger="A", car="ONE")
    await world.charge()
    session = world.session()
    assert session.started_by == "car"
    world.calls.clear()
    m.phases.async_set(world.id("A"), 1)
    await world.settle()
    assert _commands(world) == [("press", "button.one_stop")]
    # The car is slow, so it is asked again.
    await world.wait(60)
    assert _commands(world) == [("press", "button.one_stop")] * 2 and session.state == "limited"
    world.calls.clear()
    # The charger may even report the end meanwhile.
    await world.pause()
    world.set("sensor.a_state", "end")
    await world.wait(60)
    assert _commands(world) == [("phases", "1P"), ("press", "button.one_start")]
    assert world.session() is session
    await world.charge()
    assert session.state == "charging" and session.interruption.restart_since is None and not m.store.settling


async def test_car_does_not_stop(world, phases):
    """The car ignores the stop: the phases change after a while anyway and the session continues."""
    m = await world.setup(_car(), _box(only=WATCHED))
    await world.plug()
    await world.act("start_charging", charger="A", car="ONE")
    await world.charge()
    session = world.session()
    m.phases.async_set(world.id("A"), 1)
    await world.settle()
    await world.wait(160)
    assert not [call for call in world.calls if call[0] == "phases"]
    await world.wait(80)
    assert ("phases", "1P") in world.calls and not m.store.phase_change
    assert world.session() is session and session.state == "charging"


@pytest.mark.parametrize("origin", ["charger", "car"])
async def test_start_returns_to_its_side(hass, world, phases, origin):
    """The car stops charging; it starts where the session was started, then from the other side."""
    box = _box(only=(*WATCHED, "switch"))
    del box["data"]["entities"]["switch"]
    box["data"]["entities"]["start_button"] = "button.a_start"
    m = await world.setup(_car(), box)
    await world.plug()
    await world.act("start_charging", charger="A", car="ONE")
    if origin == "car":
        await world.wait(50)
    await world.charge()
    session = world.session()
    assert session.started_by == origin
    world.calls.clear()
    m.phases.async_set(world.id("A"), 1)
    await world.settle()
    await world.pause()
    await world.wait(100)
    first, second = ("a", "one") if origin == "charger" else ("one", "a")
    assert _commands(world) == [
        ("press", "button.one_stop"),
        ("phases", "1P"),
        ("press", f"button.{first}_start"),
        ("press", f"button.{second}_start"),
    ]


async def test_failed_restart(hass, world, phases):
    """It is tried repeatedly and reported, and the session does not end at once."""
    issues = ir.async_get(hass)
    m = await world.setup(car(), _box(response_seconds=60), idle_minutes=30)
    await world.plug()
    await world.act("start_charging", charger="A", car="ONE")
    await world.charge()
    session, issue = world.session(), ("ev_charging", f"restart_failed_{world.id('A')}")
    m.phases.async_set(world.id("A"), 1)
    await world.settle()
    await world.pause()
    world.silent.add("switch.a")
    world.calls.clear()
    await world.wait(120)
    assert not issues.async_get_issue(*issue)
    await world.wait(60)
    assert (
        issues.async_get_issue(*issue) and session.interruption.restart_failed and world.session() is session
    )
    assert _commands(world).count(("turn_on", "switch.a")) >= 3
    # Started by hand
    world.set("switch.a", "on")
    await world.charge()
    assert not issues.async_get_issue(*issue) and session.state == "charging"
    assert not session.interruption.restart_failed and world.session() is session


@pytest.mark.parametrize(("since", "side"), [(0, "charger"), (120, "car")])
async def test_side_of_external_start(world, since, side):
    await world.setup(car(), charger())
    world.set("sensor.a_state", "insert")
    world.set("switch.a", "on")
    await world.settle()
    await world.wait(since)
    await world.charge()
    assert world.session().started_by == side


@pytest.mark.parametrize(
    ("limits", "current"),
    [
        ({"max_power_kw": 11}, 16),  # 15.94 A, but 11 kW means 16 A
        ({"max_power_kw": 7.4}, 10),
        ({"max_current": 13}, 13),
        ({"max_power_kw": 7.4, "max_current": 9}, 9),
        ({"max_power_kw": 7.4, "phases": 1}, 16),
        ({"max_power_kw": 3, "phases": 1}, 13),
        ({"max_current": 6}, 8),  # below the minimum of the charger the car limits itself
        ({}, 16),
    ],
)
async def test_current_for_car(hass, world, limits, current):
    """The charger gets a current the car can take, and the original one after the session."""
    m = await world.setup(car(**limits), charger())

    def value():
        return float(hass.states.get("number.a_limit").state)

    await world.plug()
    await world.act("start_charging", charger="A", car="ONE")
    assert value() == current
    if current != 16:
        assert world.calls.index(("set", current)) < world.calls.index(("turn_on", "switch.a"))
    await world.charge()
    number = _find(hass, world, "number", "ONE", "session_current")
    assert number.native_max_value == current == float(_state(hass, number))
    # A break does not lower the current further, and a higher request does not exceed the limit.
    await world.pause()
    await world.wait(90)
    assert value() == current
    await world.charge()
    m.current.async_request(world.id("A"), 16)
    await world.wait(90)
    assert value() == current
    await world.act("stop_charging", charger="A")
    await world.pause()
    await world.wait(30)
    assert value() == 16


async def test_phases_for_car(hass, world, phases):
    """A single-phase car gets one phase before the start and the charger returns to three afterwards."""
    m = await world.setup(car(phases=1), _box())
    await world.plug()
    await world.act("start_charging", charger="A", car="ONE")
    await world.wait(30)
    assert _commands(world)[:2] == [("phases", "1P"), ("turn_on", "switch.a")]
    await world.charge()
    assert _find(hass, world, "select", "ONE", "session_phases").options == ["1"]
    await world.act("stop_charging", charger="A")
    await world.wait(20)
    assert _commands(world)[-1] == ("turn_off", "switch.a")  # not under load
    await world.pause()
    await world.wait(20)
    assert _commands(world)[-1] == ("phases", "3P") and not m.store.phase_change
    assert m.phases.present(world.id("A")) == 3


async def test_running_single_phase_car_is_left(world, phases):
    """Charging started elsewhere is not interrupted when fewer phases would change nothing."""
    m = await world.setup(car(phases=1), _box())
    world.set("switch.a", "on")
    await world.plug()
    await world.charge()
    await world.wait(60)
    assert world.session().car_id and not _commands(world)
    assert m.phases.kw_per_amp(world.id("A")) == 0.23


async def test_lowest_current_is_too_much(world, phases):
    """8 A on three phases is 5.5 kW, so a car for 3.7 kW needs a single phase."""
    m = await world.setup(car(max_power_kw=3.7), _box())
    await world.plug()
    await world.act("start_charging", charger="A", car="ONE")
    await world.wait(30)
    assert ("phases", "1P") in world.calls and m.phases.present(world.id("A")) == 1
    assert m.current.allowed_range(world.id("A"))[1] == 16 and ("turn_on", "switch.a") in world.calls


async def test_limits_only_in_calculations(world):
    """Nothing can be controlled, so the limits of the car are only counted with."""
    m = await world.setup(
        car(max_power_kw=7.4), charger(current_control=False), limit_mode="fixed", limit_max_kw=9
    )
    await world.plug()
    await world.act("start_charging", charger="A", car="ONE")
    load = m.power_limit._load(world.id("A"))
    assert round(load.max_current * load.kw_per_amp, 1) == 7.5 and ("turn_on", "switch.a") in world.calls
    assert not [call for call in world.calls if call[0] == "set"]


async def test_changes_during_charging_do_not_reload(hass, world, phases):
    """Only saved settings load the integration again. Nothing becomes unavailable by using its controls."""
    m = await world.setup(car(), _box())
    await world.plug()
    await world.act("start_charging", charger="A", car="ONE")
    await world.charge()
    session, lost = world.session(), []
    ours = {
        entity.entity_id
        for entity in er.async_entries_for_config_entry(er.async_get(hass), world.entry.entry_id)
    }
    always = {entity_id for entity_id in ours if hass.states.get(entity_id).state != "unavailable"}

    def watch(event):
        state = event.data["new_state"]
        if event.data["entity_id"] in always and (state is None or state.state == "unavailable"):
            lost.append(event.data["entity_id"])

    hass.bus.async_listen("state_changed", watch)
    for owner, key, value in (
        ("A", "requested_current", 10),
        ("ONE", "session_current", 12),
        ("ONE", "target_soc", 85),
        ("ONE", "session_target_soc", 90),
    ):
        entity = _find(hass, world, "number", owner, key)
        assert entity, key
        await entity.async_set_native_value(value)
        await world.wait(60)
    # The same at the charger itself
    world.set("number.a_limit", 9, min=8, max=16, step=1)
    await world.wait(60)
    await _find(hass, world, "select", "ONE", "session_phases").async_select_option("1")
    await world.wait(30)
    await world.pause()
    await world.wait(60)
    await world.charge()
    await world.wait(60)
    assert m.phases.present(world.id("A")) == 1 and m.targets.of_session(session) == 90
    assert not lost and world.manager is m and not m.stopped and world.session() is session
    # Saved settings do it, and the session goes on.
    hass.config_entries.async_update_entry(world.entry, options={**world.entry.options, "session_at": "both"})
    await world.settle()
    assert lost and world.manager is not m and world.session().id == session.id


async def test_two_phase_car(world, phases):
    """A car with two phases needs three at the charger, one would halve its power."""
    m = await world.setup(car(phases=2), _box())
    await world.plug()
    await world.act("start_charging", charger="A", car="ONE")
    await world.charge()
    assert m.phases.allowed(world.id("A")) == [1, 3] and m.phases.kw_per_amp(world.id("A")) == 0.46
    assert not [call for call in world.calls if call[0] == "phases"]


async def test_lowest_current_of_two_phase_car(world, phases):
    """The highest power is compared with the phases the car uses: 8 A on two of them is 3.7 kW."""
    m = await world.setup(car(phases=2, max_power_kw=3.7), _box())
    await world.plug()
    await world.act("start_charging", charger="A", car="ONE")
    assert m.phases.allowed(world.id("A")) == [1, 3]


async def test_number_of_phases(world):
    """A number entity from 1 to 3 is never set to two phases."""
    world.set("number.a_phases", "3", min=1, max=3, step=1)
    m = await world.setup(car(), _box("number.a_phases"))
    assert m.phases.choices(world.id("A")) == [1, 3]


async def test_two_phases_stored_before(hass, world, phases):
    """A charger with two phases from an older version counts as three-phase and its form can be saved."""
    old = _box(name="B")
    old["data"]["states"] = old["data"]["states"] | {"phases_1": ["1P"], "phases_2": ["auto"]}
    m = await world.setup(car(), charger(phases="2"), old)
    assert m.phases.present(world.id("A")) == 3 and m.phases.choices(world.id("B")) == [1, 3]
    manager = hass.config_entries.subentries

    async def form(name):
        context = {"source": "reconfigure", "subentry_id": world.id(name)}
        return await manager.async_init((world.entry.entry_id, "charger"), context=context)

    phases_field = fields_of((await form("A"))["data_schema"])["phases"]
    assert phases_field[0].description["suggested_value"] == "3"
    flow = await form("B")
    data = filled("charger", name="B", switch="switch.b", phases="select.a_phases", phases_control=True)
    flow = await manager.async_configure(flow["flow_id"], data)
    assert offered(flow["data_schema"])["phases"] == {"1P": "1", "3P": "3", "auto": "ignored"}
