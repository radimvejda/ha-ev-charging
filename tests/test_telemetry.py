# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""The car is asked for fresh data when its charger reports a change."""

import pytest

from .conftest import car, charger


async def _charging(world, **options):
    """Charge for a while, so that the requests at the start are over."""
    m = await world.setup(car(), charger(), **options)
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


@pytest.mark.parametrize(("poll_minutes", "asked"), [(60, 1), (0, 0)])
async def test_change_of_power(world, poll_minutes, asked):
    await _charging(world, poll_minutes=poll_minutes)
    assert await _polls(world, 600) == 0
    _power(world, 5500)
    assert await _polls(world, 10) == 0
    assert await _polls(world, 20) == asked
    assert await _polls(world, 600) == 0


async def test_small_and_short_changes_are_left_out(world):
    await _charging(world, poll_minutes=60)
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
    await _charging(world, poll_minutes=60)
    before = world.polls
    for step in range(60):
        _power(world, 4000 if step // 3 % 2 else 9000)
        await world.wait(10)
    assert 2 <= world.polls - before <= 5


async def test_start_and_pause(world):
    """A break of the charger is followed even with the regular requests turned off."""
    await world.setup(car(), charger(), poll_minutes=0)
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
    await _charging(world, poll_minutes=60)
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
    await world.setup(car(), _refreshing(), poll_minutes=0)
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
