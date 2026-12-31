# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Notifications about faults and charging, sent through the real mobile app integration."""

from homeassistant.components.persistent_notification.helpers import _async_get_or_create_notifications
from homeassistant.core import CoreState
from homeassistant.setup import async_setup_component
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ev_charging.states import is_fault

from .conftest import car, charger

PUSH = "https://push.example/send"
ALL = ["fault", "start", "end", "stop_required"]


@pytest.fixture
async def phone(hass, aioclient_mock):
    """Return what the phone received."""
    aioclient_mock.post(PUSH, status=201, json={"rateLimits": None})
    entry = MockConfigEntry(
        domain="mobile_app",
        title="Phone",
        data={
            "app_data": {"push_token": "T", "push_url": PUSH},
            "app_id": "a",
            "app_name": "a",
            "app_version": "1",
            "device_id": "d",
            "device_name": "Phone",
            "manufacturer": "m",
            "model": "m",
            "os_name": "Android",
            "os_version": "16",
            "secret": "s",
            "supports_encryption": False,
            "user_id": "u",
            "webhook_id": "w",
        },
    )
    entry.add_to_hass(hass)
    assert await async_setup_component(hass, "mobile_app", {})
    await hass.async_block_till_done()
    assert hass.states.get("notify.phone")

    def received():
        result = [call[2] for call in aioclient_mock.mock_calls]
        aioclient_mock.mock_calls.clear()
        return [
            (m.get("title"), m["message"], {k: v for k, v in m["data"].items() if k != "group"})
            for m in result
        ]

    return received


def options(*events, **changes):
    return {
        "notify": {
            "notify_enabled": True,
            "notify_targets": ["notify.phone"],
            "notify_panel": True,
            "notify_events": list(events),
            "notify_session_info": True,
        }
        | changes
    }


def panel(hass):
    return set(_async_get_or_create_notifications(hass))


@pytest.mark.parametrize(
    ("value", "fault"),
    [("charger_fault", True), ("charger_free_fault", True), ("no_error", False), ("charging", False)],
)
def test_is_fault(value, fault):
    assert is_fault(value) is fault


async def test_fault_is_replaced_and_removed(hass, world, phone):
    await world.setup(car(), charger(), **options("fault"))
    tag = f"ev_charging_fault_{world.id('A')}"
    world.set("sensor.a_state", "fault")
    await world.settle()
    assert phone() == []  # may be only a flicker
    await world.wait(20)
    assert phone() == [("A: fault", "Reported state: fault.", {"tag": tag})] and panel(hass) == {tag}
    await world.wait(60)
    world.set("sensor.a_state", "unavailable")
    await world.wait(20)
    assert phone() == [] and panel(hass) == {tag}
    world.set("sensor.a_state", "leak")
    await world.settle()
    assert phone() == [("A: fault", "Reported state: leak.", {"tag": tag})]
    world.set("sensor.a_state", "free")
    await world.settle()
    assert phone() == [(None, "clear_notification", {"tag": tag})] and panel(hass) == set()
    # The car has its own notification.
    world.set("binary_sensor.one_fault", "on")
    await world.wait(20)
    assert phone() == [
        ("ONE: fault", "The device reports a fault.", {"tag": f"ev_charging_fault_{world.id('ONE')}"})
    ]


async def test_ended_by_fault_of_car(hass, world, phone):
    await world.setup(car(), charger(), **options("fault"))
    await world.plug()
    await world.charge()
    world.set("binary_sensor.one_fault", "on")
    await world.wait(20)
    ((title, text, _),) = phone()
    assert title == "ONE: fault" and "Charging was ended: ONE." in text


async def test_ended_by_fault(hass, world, phone):
    await world.setup(car(), charger(), **options("fault", "end"))
    await world.plug()
    await world.act("start_charging", charger="A")
    await world.charge()
    await world.pause(state="fault")
    await world.wait(20)
    assert [m[:2] for m in phone()] == [
        ("A: fault", "Reported state: fault. Charging was ended: ONE. Provided 0.0 kWh in 0 min.")
    ]
    await world.finish()
    ((title, text, _),) = phone()
    assert title == "Charging finished" and "The charger reported a fault." in text


async def test_session(hass, world, phone):
    await world.setup(car(), charger(), **options(*ALL))
    tag = f"ev_charging_session_{world.id('A')}"
    await world.plug()
    await world.act("start_charging", charger="A")
    assert phone() == []
    await world.charge()
    ((title, text, data),) = phone()
    assert (title, data) == ("Charging started", {"tag": tag})
    assert text.startswith("ONE is charging at A. Battery 50 %.")
    await world.wait(600)
    await world.pause()
    await world.charge()
    assert phone() == []  # a pause is not a new start
    world.set("sensor.a_energy", 107.5, unit_of_measurement="kWh")
    world.set("sensor.one_soc", 70)
    await world.act("stop_charging", charger="A")
    await world.pause()
    await world.finish()
    ((title, text, data),) = phone()
    assert (title, data) == ("Charging finished", {"tag": tag}) and panel(hass) == {tag}
    assert text == "ONE, A. Stopped by hand. Provided 7.5 kWh in 10 min. Battery 50 → 70 %."
    await world.wait(600)
    assert phone() == [] and panel(hass) == {tag}


async def test_start_disappears_without_end(hass, world, phone):
    await world.setup(car(), charger(), **options("start", notify_session_info=False))
    await world.plug()
    await world.charge()
    assert [m[:2] for m in phone()] == [("Charging started", "ONE is charging at A.")]
    await world.act("stop_charging", charger="A")
    await world.pause()
    assert [m[1] for m in phone()] == ["clear_notification"] and panel(hass) == set()
    await world.wait(300)
    assert phone() == []


async def test_recognized_car_replaces_text_silently(hass, world, phone):
    await world.setup(car(), car("TWO"), charger(), **options("start", notify_session_info=False))
    await world.plug(car_name=None)
    await world.charge(car_name=None)
    assert [m[1] for m in phone()] == ["Guest is charging at A."]
    await world.act("assign_car", charger="A", car="TWO", mode="manual")
    ((_, text, data),) = phone()
    assert text == "TWO is charging at A." and data["alert_once"] is True


async def test_stop_required(hass, world, phone):
    await world.setup(
        car(), charger(only=("connection", "state", "power", "energy_total")), **options("stop_required")
    )
    await world.plug()
    await world.charge()
    await world.act("set_target", charger="A", target_energy=5)
    await world.wait(600)
    world.set("sensor.a_energy", 106, unit_of_measurement="kWh")
    await world.settle()
    assert [m[0] for m in phone()] == ["Stop charging by hand"]
    await world.pause()
    world.set("sensor.a_state", "free")
    world.set("binary_sensor.one_plug", "off")
    await world.wait(30)
    assert [m[1] for m in phone()] == ["clear_notification"]


async def test_charging_did_not_continue(hass, world, phone):
    """Shown while attempts to start charging after a change of phases fail."""
    world.set("number.phases", 3, min=1, max=3, step=2)
    box = charger(phases_control=True)
    box["data"]["entities"]["phases"] = "number.phases"
    m = await world.setup(car(), box, **options("fault"))
    await world.plug()
    await world.act("start_charging", charger="A")
    await world.charge()
    m.phases.async_set(world.id("A"), 1)
    world.silent.add("switch.a")
    await world.pause()
    await world.wait(240)
    assert [message[0] for message in phone()] == ["Charging did not continue"]
    await world.charge()
    await world.wait(10)
    assert [message[1] for message in phone()] == ["clear_notification"]


async def test_restart_and_turning_off(hass, world, phone):
    await world.setup(car(), charger(), **options("fault"))
    world.set("sensor.a_state", "fault")
    await world.wait(20)
    assert len(phone()) == 1
    # After a restart the panel is empty, the phone still shows the notification.
    entry_id = world.entry.entry_id
    assert await hass.config_entries.async_unload(entry_id)
    _async_get_or_create_notifications(hass).clear()
    hass.set_state(CoreState.starting)
    assert await hass.config_entries.async_setup(entry_id)
    await world.wait(20)
    assert phone() == [] and panel(hass) == set()
    hass.set_state(CoreState.running)
    await world.wait(20)
    assert phone() == [] and len(panel(hass)) == 1
    hass.config_entries.async_update_entry(world.entry, options=options("fault", notify_enabled=False))
    await world.wait(10)
    assert [m[1] for m in phone()] == ["clear_notification"] and panel(hass) == set()


async def test_recipient_without_tags(hass, world, phone):
    sent = []

    async def broken_or_sent(call):
        if call.data["entity_id"] == ["notify.broken"]:
            raise RuntimeError("no connection")
        sent.append(call.data)

    targets = ["notify.broken", "notify.chat", "notify.phone"]
    await world.setup(car(), charger(), **options("fault", notify_targets=targets))
    hass.services.async_register("notify", "send_message", broken_or_sent)
    world.set("sensor.a_state", "fault")
    await world.wait(20)
    world.set("sensor.a_state", "free")
    await world.settle()
    assert len(phone()) == 2  # shown and removed
    assert [d["message"] for d in sent if "chat" in str(d["entity_id"])] == [
        "A: fault: Reported state: fault."
    ]


async def test_czech(hass, world, phone):
    hass.config.language = "cs"
    await world.setup(car(), charger(), **options("fault"))
    world.set("sensor.a_state", "fault")
    await world.wait(20)
    assert phone()[0][:2] == ("A: chyba", "Hlášený stav: fault.")


async def test_language_changes_while_running(hass, world, phone):
    await world.setup(car(), charger(), **options("fault"))
    await hass.config.async_update(language="cs")
    await world.settle()
    world.set("sensor.a_state", "fault")
    await world.wait(20)
    assert phone()[0][:2] == ("A: chyba", "Hlášený stav: fault.")


@pytest.mark.parametrize("events", [("external_start",), ("external_start", "start")])
async def test_external_start(hass, world, phone, events):
    """One message about charging started elsewhere, replaced silently once the car is known."""
    await world.setup(car(), charger(), **options(*events, notify_session_info=False))
    await world.plug(None)
    world.set("switch.a", "on")
    await world.charge(None)
    ((title, message, data),) = phone()
    assert title == "Charging started elsewhere" and "alert_once" not in data
    assert message == (
        "Guest is charging at A. It was not started by this integration. The car is not recognized."
    )
    world.set("binary_sensor.one_plug", "on")
    world.set("binary_sensor.one_charging", "on")
    await world.settle()
    ((_, message, data),) = phone()
    assert message == "ONE is charging at A. It was not started by this integration."
    assert data["alert_once"]
    # Neither a break, nor a permission given back, nor a restart is another start.
    m = world.manager
    m.store.paused.add(world.id("A"))
    await world.wait(20)
    await world.pause()
    m.store.paused.clear()
    await world.wait(20)
    assert hass.states.get("switch.a").state == "on"
    await world.charge()
    await hass.config_entries.async_reload(world.entry.entry_id)
    await world.settle()
    assert world.session().state == "charging" and phone() == []


async def test_own_start_is_not_external(world, phone):
    await world.setup(car(), charger(), **options("external_start"))
    await world.plug()
    await world.act("start_charging", charger="A", car="ONE")
    await world.charge()
    assert world.session().progress.charging_started and phone() == []


async def test_every_refused_start_is_reported(world, phone):
    await world.setup(
        car(), charger(allow_unknown=False), **options("external_start", notify_session_info=False)
    )
    await world.plug(None)
    world.set("switch.a", "on")
    await world.charge(None)
    ((_, message, _),) = phone()
    assert message.startswith("Charging has started at A. The car is not recognized yet")
    await world.wait(700)
    assert not world.session()
    phone()
    for _ in range(2):
        await world.pause(None)
        await world.wait(60)
        world.set("switch.a", "on")
        await world.charge(None)
        await world.wait(20)
        ((title, message, _),) = phone()
        assert title == "Charging started elsewhere" and message.startswith(
            "Charging was started again at A."
        )


async def test_retained_fault(hass, world, phone):
    """Even a short one is reported, and a restart of the device leaves the message."""
    box = charger()
    box["data"]["entities"]["fault"] = "sensor.a_error"
    box["data"]["states"] = {"connection_connected": ["insert", "charging"], "fault_fault": ["overheat"]}
    box["data"]["settings"]["fault_retain"] = True
    world.set("sensor.a_error", "ok")
    await world.setup(car(), box, **options("fault"))
    await world.plug()
    world.set("sensor.a_error", "overheat")
    world.set("sensor.a_error", "ok")
    await world.settle()
    ((title, message, data),) = phone()
    assert title == "A: fault" and message.startswith("Reported state: overheat. It is retained")
    world.set("sensor.a_error", "unavailable")
    await world.wait(30)
    assert phone() == []
    world.set("sensor.a_error", "ok")
    await world.settle()
    ((_, message, data),) = phone()
    assert message.endswith("The fault ended when the device disappeared and came back.")
    await world.wait(60)
    assert phone() == [] and panel(hass) == {data["tag"]}
    await world.act("start_charging", charger="A")
    assert phone()[0][1] == "clear_notification" and not panel(hass)
