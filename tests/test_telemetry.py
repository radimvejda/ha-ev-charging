# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""The car is asked for fresh data when its charger reports a change."""

import pytest

from .conftest import car, charger, fields_of, filled


async def _charging(world, **settings):
    """Charge for a while, so that the requests at the start are over."""
    m = await world.setup(car(**settings), charger())
    await world.plug()
    await world.act("start_charging", charger="A")
    await world.charge()
    await world.wait(150)
    return m


async def _polls(world, seconds):
    before = world.polls
    await world.wait(seconds)
    return world.polls - before


def _power(world, watts):
    world.set("sensor.a_power", watts, unit_of_measurement="W")


@pytest.mark.parametrize(("poll_charging", "asked"), [(60, 1), (0, 0)])
async def test_change_of_power(world, poll_charging, asked):
    await _charging(world, poll_charging=poll_charging)
    assert await _polls(world, 600) == 0
    _power(world, 5500)
    assert await _polls(world, 10) == 0
    assert await _polls(world, 20) == asked
    assert await _polls(world, 600) == 0


async def test_small_and_short_changes_are_left_out(world):
    await _charging(world, poll_charging=60)
    before = world.polls
    for watts in (10700, 11300, 10200, 11000) * 10:
        _power(world, watts)
        await world.wait(10)
    _power(world, 5500)
    await world.wait(10)
    _power(world, 11000)
    await world.wait(300)
    assert world.polls == before


async def test_changing_power_does_not_ask_too_often(world):
    await _charging(world, poll_charging=60)
    before = world.polls
    for step in range(60):
        _power(world, 4000 if step // 3 % 2 else 9000)
        await world.wait(10)
    assert 2 <= world.polls - before <= 5


async def test_start_and_pause(world):
    """A break of the charger is followed even with the regular requests turned off."""
    await world.setup(car(poll_charging=0), charger())
    await world.plug()
    world.set("switch.a", "on")
    await world.wait(900)
    await world.charge()
    assert world.session().car_id == world.id("ONE")
    assert await _polls(world, 100) == 1
    await world.pause()
    assert await _polls(world, 300) == 1
    assert world.session().state == "paused"


async def test_unavailable_charger_is_not_a_change(world):
    await _charging(world, poll_charging=60)
    world.set("sensor.a_state", "unavailable")
    world.set("sensor.a_power", "unavailable")
    assert await _polls(world, 200) == 0


def _refreshing(entity="switch.a_live", **settings):
    data = charger(**settings)
    data["data"]["entities"] = data["data"]["entities"] | {"force_poll": entity}
    return data


def _asked(world, entity="switch.a_live"):
    count = sum(call[1] == entity for call in world.calls)
    world.calls.clear()
    return count


@pytest.mark.parametrize("shown", ["unknown", "on", "off"])
async def test_charger_is_asked_at_start_and_end(world, shown):
    """The switch is turned on, whatever it shows. It returns by itself, or was on before, so it is not turned off."""
    world.silent.add("switch.a_live")
    world.set("switch.a_live", shown)
    await world.setup(car(poll_charging=0), _refreshing())
    await world.plug()
    await world.wait(600)
    assert _asked(world) == 0
    await world.act("start_charging", charger="A")
    # Asked at once, a charger that sends its values once would send the old ones.
    assert _asked(world) == 0
    await world.wait(30)
    assert _asked(world) == 1
    await world.wait(240)
    assert _asked(world) == 2
    await world.charge()
    await world.wait(30)
    assert _asked(world) == 1
    await world.wait(1200)
    assert _asked(world) == 0
    world.set("number.a_limit", 10, min=8, max=16, step=1)
    await world.wait(30)
    assert ("turn_off", "switch.a_live") not in world.calls and _asked(world) == 1
    # The charger goes on reporting charging after the end, so it is asked until it sends the last data.
    await world.act("stop_charging", charger="A")
    await world.wait(600)
    assert ("turn_off", "switch.a_live") not in world.calls and _asked(world) >= 5
    await world.pause()
    await world.finish()
    world.calls.clear()
    await world.wait(600)
    assert _asked(world) == 0 and not world.manager.store.settling


async def test_charger_that_cannot_be_asked(world):
    """A failure changes nothing, and a button is pressed."""
    world.set("button.a_live", "unknown")
    world.broken.add("button.a_live")
    m = await world.setup(car(), _refreshing("button.a_live"))
    await world.plug()
    await world.act("start_charging", charger="A")
    await world.charge()
    await world.wait(300)
    assert ("press", "button.a_live") in world.calls and world.session().state == "charging"
    assert not m.charger_rt[world.id("A")].polling


async def test_charger_without_refresh(world):
    m = await _charging(world)
    assert m.charger_rt[world.id("A")].last_poll is None


async def _switched(world, seconds):
    """Return commands to the switch that refreshes data."""
    world.calls.clear()
    await world.wait(seconds)
    return [call[0] for call in world.calls if call[1] == "switch.a_live"]


async def test_switch_that_stays_on(hass, world):
    """It is turned off when it has done its work, even after a restart, and at the end once the session is closed."""
    world.set("switch.a_live", "off")
    await world.setup(car(), _refreshing())
    await world.plug()
    await world.act("start_charging", charger="A")
    await world.charge()
    assert await _switched(world, 30) == ["turn_on"]
    assert await _switched(world, 120) == []
    assert await hass.config_entries.async_reload(world.entry.entry_id)
    for service in world._services:
        hass.services.async_register(*service)
    # Loading again asks once more, because it is not known what was missed.
    assert await _switched(world, 60) == ["turn_on"]
    assert await _switched(world, 1200) == ["turn_off"]
    assert hass.states.get("switch.a_live").state == "off"
    await world.act("stop_charging", charger="A")
    commands = await _switched(world, 600)
    assert len(commands) >= 4 and set(commands) == {"turn_on"}
    await world.pause()
    await world.finish()
    assert not world.manager.store.settling
    assert (await _switched(world, 600))[-1] == "turn_off"
    assert await _switched(world, 1200) == []
    assert not [key for key in world.manager.store.known[world.id("A")] if key.startswith("refresh_on")]


async def test_switch_that_cannot_be_turned_off(world):
    world.set("switch.a_live", "off")
    await world.setup(car(), _refreshing())
    await world.plug()
    await world.act("start_charging", charger="A")
    await world.charge()
    await world.wait(30)
    world.silent.add("switch.a_live")
    assert await _switched(world, 3600) == ["turn_off"] * 3


ACTIVITY = ["binary_sensor.one_on", "lock.one"]


async def test_car_in_use(world):
    """A car in use is asked at its interval although it sends nothing new, and once after that."""
    world.silent.add("button.one_poll")
    world.set("lock.one", "locked")
    await world.setup(car(poll_in_use=5, activity=ACTIVITY), car("TWO"), charger())
    assert await _polls(world, 1200) == 0
    world.set("lock.one", "unlocked")
    assert await _polls(world, 20) == 1
    assert await _polls(world, 1200) == 4
    world.set("lock.one", "locked")
    assert await _polls(world, 1200) == 1
    # Used again and again, it is not asked more often.
    before = world.polls
    for step in range(60):
        world.set("binary_sensor.one_on", "off" if step % 2 else "on")
        await world.wait(20)
    assert 3 <= world.polls - before <= 5


async def test_car_sends_data_by_itself(world):
    await world.setup(car(poll_other=5), charger())
    before = world.polls
    for _ in range(20):
        world.fresh("one")
        await world.wait(60)
    assert world.polls == before


async def test_every_car_has_its_interval(world):
    for name in ("one", "two"):
        world.silent.add(f"button.{name}_poll")
    await world.setup(car(poll_other=5), car("TWO", poll_other=20), charger())
    await world.wait(1500)
    world.calls.clear()
    await world.wait(3600)
    pressed = [entity_id for _, entity_id in world.calls]
    assert (pressed.count("button.one_poll"), pressed.count("button.two_poll")) == (12, 3)


SITUATIONS = {
    "poll_helper": 1,
    "poll_helper_entity": "input_boolean.often",
    "poll_charging": 2,
    "poll_in_use": 3,
    "activity": ["binary_sensor.one_on"],
    "poll_home": 4,
    "poll_home_entity": "device_tracker.one",
    "poll_unused": 5,
    "poll_other": 6,
}


@pytest.mark.parametrize(
    ("states", "empty", "minutes"),
    [
        ({}, (), 6),
        ({}, ("poll_other",), None),
        ({"binary_sensor.one_on": "off"}, (), 5),
        ({"binary_sensor.one_on": "unavailable"}, (), 6),
        ({"binary_sensor.one_on": "off", "device_tracker.one": "home"}, (), 4),
        ({"binary_sensor.one_on": "off", "device_tracker.one": "home"}, ("poll_home",), 5),
        ({"binary_sensor.one_on": "on", "device_tracker.one": "home"}, (), 3),
        ({"binary_sensor.one_on": "on", "binary_sensor.one_charging": "on"}, (), 2),
        ({"binary_sensor.one_charging": "on", "input_boolean.often": "on"}, (), 1),
        ({"binary_sensor.one_charging": "on"}, ("poll_charging",), 6),
    ],
)
async def test_situations(world, states, empty, minutes):
    """The first situation that applies and has an interval decides."""
    world.silent.add("button.one_poll")
    for entity_id, state in states.items():
        world.set(entity_id, state)
    settings = {key: None if key in empty else value for key, value in SITUATIONS.items()}
    await world.setup(car(**settings), charger())
    await world.wait(600)
    assert await _polls(world, 3600) == (60 / minutes if minutes else 0)


async def test_zero_means_never(world):
    """Zero does not pass the decision on, and nothing follows after the use ends."""
    world.silent.add("button.one_poll")
    world.set("device_tracker.one", "home")
    world.set("binary_sensor.one_on", "on")
    await world.setup(car(**SITUATIONS | {"poll_home": 0}), charger())
    assert await _polls(world, 1200) > 0
    world.set("binary_sensor.one_on", "off")
    assert await _polls(world, 3600) == 0


@pytest.mark.parametrize(
    ("place", "entity", "zone", "home"),
    [
        ({"latitude": 50.0, "longitude": 14.0}, "person.one", "zone.work", True),
        ({"latitude": 51.0, "longitude": 14.0}, "person.one", "zone.work", False),
        ({}, "binary_sensor.garage", "zone.work", True),
    ],
)
async def test_home(hass, world, place, entity, zone, home):
    world.silent.add("button.one_poll")
    world.set(zone, 0, latitude=50.0, longitude=14.0, radius=100)
    world.set(entity, "on" if entity.startswith("binary") else "not_home", **place)
    await world.setup(car(poll_home=10, poll_home_entity=entity, poll_home_zone=zone), charger())
    await world.wait(600)
    assert await _polls(world, 3600) == (6 if home else 0)


async def test_form(hass, world):
    """A situation filled in only partly is refused, and an empty one is taken away."""
    await world.setup(car(), charger())
    flows = hass.config_entries.subentries
    values = {"name": "ONE", "phases": "3", "soc": "sensor.one_soc", "force_poll": "button.one_poll"}

    async def submit(**changes):
        context = {"source": "reconfigure", "subentry_id": world.id("ONE")}
        flow = await flows.async_init((world.entry.entry_id, "car"), context=context)
        result = await flows.async_configure(flow["flow_id"], filled("car", **values | changes))
        await world.settle()
        return result.get("errors") or {
            key: value
            for key, value in world.manager.cars[world.id("ONE")].settings.items()
            if key.startswith("poll_") or key == "activity"
        }

    assert await submit(poll_helper=1) == {"refresh": "helper_entity_required"}
    assert await submit(poll_home=0) == {"refresh": "home_entity_required"}
    assert await submit(poll_in_use=5) == {"refresh": "activity_required"}
    assert await submit(poll_unused=60) == {"refresh": "activity_required"}
    assert await submit(activity=ACTIVITY) == {"refresh": "activity_interval_required"}
    everything = SITUATIONS | {"poll_home": 0, "poll_home_zone": "zone.home"}
    assert await submit(**everything) == everything
    assert await submit() == {}
    # Without the button the intervals are hidden; the usual one is offered together with it again.
    del values["force_poll"]
    assert await submit(poll_charging=5) == {}
    context = {"source": "reconfigure", "subentry_id": world.id("ONE")}
    flow = await flows.async_init((world.entry.entry_id, "car"), context=context)
    key, _ = fields_of(flow["data_schema"])["poll_charging"]
    assert key.description["suggested_value"] == 5
