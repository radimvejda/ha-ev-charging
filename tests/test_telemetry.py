# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""The car is asked for fresh data when its charger reports a change."""

import pytest

from .conftest import car, charger, every, fields_of, filled, open_form, send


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


@pytest.mark.parametrize(("minutes", "asked"), [(60, 1), (0, 0)])
async def test_change_of_power(world, minutes, asked):
    await _charging(world, intervals=every(charging=minutes))
    assert await _polls(world, 600) == 0
    _power(world, 5500)
    assert await _polls(world, 10) == 0
    assert await _polls(world, 20) == asked
    assert await _polls(world, 600) == 0


async def test_small_and_short_changes_are_left_out(world):
    await _charging(world, intervals=every(charging=60))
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
    await _charging(world, intervals=every(charging=60))
    before = world.polls
    for step in range(60):
        _power(world, 4000 if step // 3 % 2 else 9000)
        await world.wait(10)
    assert 2 <= world.polls - before <= 5


async def test_start_and_pause(world):
    """A break of the charger is followed even with the regular requests turned off."""
    await world.setup(car(intervals=every(charging=0)), charger())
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
    await _charging(world, intervals=every(charging=60))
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
    await world.setup(car(intervals=every(charging=0)), _refreshing())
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
    await world.setup(car(intervals=every(in_use=5), activity=ACTIVITY), car("TWO"), charger())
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
    await world.setup(car(intervals=every(other=5)), charger())
    before = world.polls
    for _ in range(20):
        world.fresh("one")
        await world.wait(60)
    assert world.polls == before


async def test_every_car_has_its_interval(world):
    for name in ("one", "two"):
        world.silent.add(f"button.{name}_poll")
    await world.setup(car(intervals=every(other=5)), car("TWO", intervals=every(other=20)), charger())
    await world.wait(1500)
    world.calls.clear()
    await world.wait(3600)
    pressed = [entity_id for _, entity_id in world.calls]
    assert (pressed.count("button.one_poll"), pressed.count("button.two_poll")) == (12, 3)


OWN = {"situation": "entity", "minutes": 1, "entity": "input_boolean.often"}
ROWS = [OWN, *every(charging=2, in_use=3, home=4, unused=5, other=6)]
NAMES = {
    "charging": "While charging",
    "in_use": "Driving or in use",
    "home": "At home",
    "unused": "Not used",
    "entity": "Own entity",
    "other": "Default",
}
SENSORS = {"activity": ["binary_sensor.one_on"]}


def _located(**settings):
    data = car(**SENSORS | settings)
    data["data"]["entities"] = data["data"]["entities"] | {"tracker": "device_tracker.one"}
    return data


@pytest.mark.parametrize(
    ("states", "without", "minutes"),
    [
        ({}, (), 6),
        ({}, ("other",), None),
        ({"binary_sensor.one_on": "off"}, (), 5),
        ({"binary_sensor.one_on": "unavailable"}, (), 6),
        ({"binary_sensor.one_on": "off", "device_tracker.one": "home"}, (), 4),
        ({"binary_sensor.one_on": "off", "device_tracker.one": "home"}, ("home",), 5),
        ({"binary_sensor.one_on": "on", "device_tracker.one": "home"}, (), 3),
        ({"binary_sensor.one_on": "on", "binary_sensor.one_charging": "on"}, (), 2),
        ({"binary_sensor.one_charging": "on", "input_boolean.often": "on"}, (), 1),
        ({"binary_sensor.one_charging": "on"}, ("charging",), 6),
    ],
)
async def test_situations(world, states, without, minutes):
    """The first row that applies decides."""
    world.silent.add("button.one_poll")
    for entity_id, state in states.items():
        world.set(entity_id, state)
    rows = [row for row in ROWS if row["situation"] not in without]
    await world.setup(_located(intervals=rows), charger())
    await world.wait(600)
    assert await _polls(world, 3600) == (60 / minutes if minutes else 0)


async def test_order_of_rows(world):
    world.silent.add("button.one_poll")
    world.set("device_tracker.one", "home")
    world.set("binary_sensor.one_charging", "on")
    await world.setup(_located(intervals=every(home=20, charging=2)), charger())
    await world.wait(1800)
    assert await _polls(world, 3600) == 3


async def test_zero_means_never(world):
    """Zero does not pass the decision on, and nothing follows after the use ends."""
    world.silent.add("button.one_poll")
    world.set("device_tracker.one", "home")
    world.set("binary_sensor.one_on", "on")
    await world.setup(_located(intervals=every(in_use=3, home=0, other=6)), charger())
    assert await _polls(world, 1200) > 0
    world.set("binary_sensor.one_on", "off")
    assert await _polls(world, 3600) == 0


@pytest.mark.parametrize(
    ("latitude", "zones", "home"),
    [
        (50.0, ["zone.home", "zone.work"], True),
        (51.0, ["zone.home", "zone.work"], False),
        (50.0, ["zone.home"], False),
        (52.0, [], True),
    ],
)
async def test_home(world, latitude, zones, home):
    """Home is the zone of any charger, or the home zone without chargers."""
    world.silent.add("button.one_poll")
    world.set("zone.home", 0, latitude=52.0, longitude=14.0, radius=100)
    world.set("zone.work", 0, latitude=50.0, longitude=14.0, radius=100)
    world.set("device_tracker.one", "not_home", latitude=latitude, longitude=14.0)
    chargers = [charger(name, zone=zone) for name, zone in zip("AB", zones, strict=False)]
    await world.setup(_located(intervals=every(home=10)), *chargers)
    await world.wait(600)
    assert await _polls(world, 3600) == (6 if home else 0)


@pytest.mark.parametrize(
    ("value", "unit", "minutes"),
    [
        (10, None, 10),
        (10, "min", 10),
        (600, "s", 10),
        (0.5, "h", 30),
        ("00:20:00", None, 20),
        (5, "s", 1),
        (0, "min", None),
        ("unavailable", None, 6),
        (-5, "min", 6),
        (10, "kWh", 6),
        ("2027-01-01 00:20:00", None, 6),
    ],
)
async def test_interval_from_entity(world, value, unit, minutes):
    """Various durations are understood, a minute is the least, and a row without a valid one is skipped."""
    world.silent.add("button.one_poll")
    world.set("sensor.pace", value, unit_of_measurement=unit)
    await world.setup(
        _located(
            intervals=[{"situation": "charging", "minutes_entity": "sensor.pace"}, *every(other=6)],
        ),
        charger(),
    )
    world.set("binary_sensor.one_charging", "on")
    await world.wait(1800)
    assert await _polls(world, 3600) == (60 / minutes if minutes else 0)


async def test_interval_changes_at_once(world):
    """A new value needs no restart, and the last valid one stays while the entity is not available."""
    world.silent.add("button.one_poll")
    world.set("input_number.pace", 20)
    await world.setup(
        car(intervals=[{"situation": "other", "minutes_entity": "input_number.pace"}]), charger()
    )
    m = world.manager
    await world.wait(1800)
    assert await _polls(world, 3600) == 3
    world.set("input_number.pace", 5)
    await world.wait(300)
    assert await _polls(world, 3600) == 12
    world.set("input_number.pace", "unavailable")
    assert await _polls(world, 3600) == 12 and world.manager is m


async def test_form(hass, world):
    """Rows that could not work are refused, and the default one is put at the end."""
    await world.setup(car(), charger())
    flows = hass.config_entries.subentries
    values = {"name": "ONE", "phases": "3", "soc": "sensor.one_soc", "force_poll": "button.one_poll"}

    async def submit(*rows, **changes):
        context = {"source": "reconfigure", "subentry_id": world.id("ONE")}
        flow = await open_form(flows, (world.entry.entry_id, "car"), context=context)
        sent = [row | {"situation": NAMES[row["situation"]]} for row in rows]
        data = filled("car", **values | changes, **({"intervals": sent} if rows else {}))
        result = await send(flows, flow["flow_id"], data)
        await world.settle()
        errors = result.get("errors")
        return errors or world.manager.cars[world.id("ONE")].settings.get("intervals")

    assert await submit({"situation": "entity", "minutes": 1}) == {"refresh": "interval_entity_required"}
    extra = {"situation": "charging", "minutes": 5, "entity": "input_boolean.often"}
    assert await submit(extra) == {"refresh": "interval_entity_unused"}
    assert await submit(OWN, *every(charging=5), OWN) == {"refresh": "interval_twice"}
    assert await submit(*every(home=5), *every(home=6), tracker="person.one") == {"refresh": "interval_twice"}
    assert await submit(*every(in_use=5)) == {"refresh": "activity_required"}
    assert await submit(*every(unused=5)) == {"refresh": "activity_required"}
    assert await submit(*every(home=0)) == {"refresh": "location_required"}
    told = {"situation": "charging", "minutes_entity": "sensor.pace"}
    assert await submit({"situation": "charging"}) == {"refresh": "interval_required"}
    assert await submit(told | {"minutes": 5}) == {"refresh": "interval_required"}
    world.set("sensor.pace", "often")
    assert await submit(told) == {"refresh": "interval_entity_value"}
    world.set("sensor.pace", 12)
    assert await submit(told) == [told]
    other = OWN | {"entity": "schedule.night"}
    rows = [OWN, other, *every(other=60, home=0, unused=120)]
    sorted_rows = [OWN, other, *every(home=0, unused=120, other=60)]
    assert await submit(*rows, tracker="person.one", activity=ACTIVITY) == sorted_rows
    assert await submit() is None
    # Without the button the list is hidden; the usual interval is offered together with it again.
    del values["force_poll"]
    assert await submit(*every(other=5)) is None
    context = {"source": "reconfigure", "subentry_id": world.id("ONE")}
    flow = await open_form(flows, (world.entry.entry_id, "car"), context=context)
    key, _ = fields_of(flow["data_schema"])["intervals"]
    assert key.description["suggested_value"] == [{"situation": "While charging", "minutes": 5}]
