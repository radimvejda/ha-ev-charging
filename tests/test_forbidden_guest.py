"""Charging started from outside where guests are forbidden."""

from homeassistant.helpers import issue_registry as ir
import pytest

from .conftest import car, charger


def _issue(hass, world, key):
    return ir.async_get(hass).async_get_issue("ev_charging", f"{key}_{world.id('A')}")


async def _external(world, car_name=None):
    """Another integration turns the charger on."""
    world.set("switch.a", "on")
    await world.charge(car_name)


async def _refused(world, *cars, **settings):
    """Let charging without a known car be stopped."""
    m = await world.setup(*(cars or (car(), car("Two"))), charger(allow_unknown=False, **settings))
    await world.plug(None)
    await _external(world)
    for name in ("one", "two"):
        world.fresh(name)
    await world.wait(330)
    assert not world.session() and world.hass.states.get("switch.a").state == "off"
    await world.pause(None)
    return m


async def test_known_pair_is_valid(world):
    await world.setup(car(), charger(allow_unknown=False))
    await world.plug()
    await _external(world, "one")
    assert world.session().car_id == world.id("ONE") and world.session().origin == "external"
    await world.wait(900)
    assert world.session()


async def test_car_recognized_after_start(world):
    await world.setup(car(), car("Two"), charger(allow_unknown=False))
    await world.plug(None)
    await _external(world)
    assert world.session().car_id is None
    await world.wait(60)
    world.set("binary_sensor.two_plug", "on")
    world.set("binary_sensor.two_charging", "on")
    world.fresh("two")
    await world.wait(900)
    assert world.session().car_id == world.id("Two")


async def test_silent_car_gets_more_time(world):
    """A car whose data have not come yet must not be stopped as a guest."""
    await world.setup(car(drop=("force_poll",)), charger(allow_unknown=False))
    await world.wait(60)
    await world.plug(None)
    await _external(world)
    await world.wait(500)
    assert world.session() and world.session().car_id is None
    world.fresh("one")
    await world.settle()
    # The other entities come a moment later.
    await world.wait(10)
    assert world.session()
    world.set("binary_sensor.one_plug", "on")
    world.set("binary_sensor.one_charging", "on")
    await world.settle()
    assert world.session().car_id == world.id("ONE")


async def test_silent_car_does_not_wait_forever(world):
    await world.setup(car(drop=("force_poll",)), charger(allow_unknown=False))
    await world.wait(60)
    await world.plug(None)
    await _external(world)
    await world.wait(560)
    assert world.session()
    await world.wait(80)
    assert not world.session() and world.hass.states.get("switch.a").state == "off"


async def test_repeated_start_is_stopped_at_once(hass, world):
    m = await _refused(world)
    for count in range(1, 4):
        await world.wait(60)
        await _external(world)
        await world.wait(40)
        assert not world.session() and hass.states.get("switch.a").state == "off"
        assert bool(_issue(hass, world, "guest_repeated")) is (count == 3)
        await world.pause(None)
    # Refused starts do not fill the history.
    assert len(m.store.history) == 1
    # Another car may come once the cable is out.
    world.set("sensor.a_state", "free")
    await world.wait(20)
    assert not m.store.refused and not _issue(hass, world, "guest_repeated")
    await world.plug(None)
    await _external(world)
    assert world.session()


@pytest.mark.parametrize("way", ["time", "restart", "manual", "assigned"])
async def test_new_chance(hass, world, way):
    m = await _refused(world)
    if way == "restart":
        await hass.config_entries.async_reload(world.entry.entry_id)
        await world.settle()
        await _external(world)
        await world.wait(40)
        assert not world.session() and hass.states.get("switch.a").state == "off"
        return
    if way == "manual":
        await world.act("start_charging", charger="A")
        await world.charge(None)
    else:
        if way == "time":
            await world.wait(3700)
        else:
            await world.act("assign_car", charger="A", car="ONE")
        await _external(world)
    await world.wait(60)
    assert world.session() and not m.store.refused


async def test_charger_that_cannot_be_stopped(hass, world):
    box = charger(allow_unknown=False, only=("connection", "state", "power", "energy_total"))
    await world.setup(car(), car("Two"), box)
    await world.plug(None)
    await world.charge(None)
    await world.wait(700)
    session = world.session()
    assert session and session.sent.stop_announced and _issue(hass, world, "guest_not_stopped")
    await world.act("assign_car", charger="A", car="ONE")
    assert world.session() is session and not session.sent.stop_announced
    assert not _issue(hass, world, "guest_not_stopped")
