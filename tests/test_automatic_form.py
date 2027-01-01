# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Forms of modes and targets, and the way back in all forms."""

import pytest

from .conftest import car, charger, fields_of, filled, offered


def _flows(hass):
    return hass.config_entries.subentries


async def _open(hass, world, kind, name=None):
    context = {"source": "reconfigure", "subentry_id": world.id(name)} if name else {"source": "user"}
    return await _flows(hass).async_init((world.entry.entry_id, kind), context=context)


async def _go(hass, flow, step):
    return await _flows(hass).async_configure(flow["flow_id"], {"next_step_id": step})


async def _send(hass, flow, **data):
    return await _flows(hass).async_configure(flow["flow_id"], data)


def _suggested(flow):
    return {
        name: (key.description or {}).get("suggested_value")
        for name, (key, _) in fields_of(flow["data_schema"]).items()
    }


NIGHT = {"name": "Night", "start": "22:00:00", "end": "06:00:00", "reserve": 0, "at_end": "stop"}


async def test_modes(hass, world):
    await world.setup(car(), charger())
    flow = await _open(hass, world, "car", "ONE")
    assert flow["menu_options"] == ["device", "states", "automatic", "save"]
    flow = await _go(hass, flow, "automatic")
    assert flow["menu_options"] == ["add_interval", "add_continuous", "menu"]
    flow = await _go(hass, flow, "add_interval")
    for changes, errors in (
        ({}, {"target": "mode_target_required"}),
        ({"target": 70, "name": " "}, {"name": "name_required"}),
        ({"target": 70, "end": "22:00:00"}, {"end": "mode_interval_empty"}),
        ({"target": 10, "reserve": 10}, {"reserve": "mode_reserve_high"}),
        ({"target": "sensor.one_time"}, {"target": "mode_target_entity"}),
    ):
        flow = await _send(hass, flow, **NIGHT | changes)
        assert flow["errors"] == errors
    world.set("input_number.goal", 65)
    flow = await _send(
        hass, flow, **NIGHT, target="input_number.goal", days=["mon", "tue", "wed", "thu", "fri"]
    )
    flow = await _go(hass, flow, "add_continuous")
    assert _suggested(flow)["name"] == "Minimum" and "start" not in fields_of(flow["data_schema"])
    flow = await _send(hass, flow, name="Least", target=30, reserve=5)
    assert flow["menu_options"][:2] == ["mode_0", "mode_1"]
    texts = flow["description_placeholders"]
    assert texts["name_0"] == "Night" and texts["name_1"] == "Least"
    assert texts["text_0"] == "22:00–06:00 · Reserve 0 % · Mon–Fri · target goal, now 65 %"
    assert texts["text_1"] == "Continuous · Reserve 5 % · every day · target 30 %"

    # Back leaves the mode as it was, also when nothing is filled in.
    flow = await _go(hass, flow, "mode_1")
    assert _suggested(flow)["target"] == 30
    flow = await _send(hass, flow, name="Other", reserve=5, after="back")
    assert flow["description_placeholders"]["name_1"] == "Least"
    flow = await _send(hass, await _go(hass, flow, "mode_1"), name="Least", reserve=5, after="delete")
    assert flow["menu_options"] == ["mode_0", "add_interval", "add_continuous", "menu"]
    flow = await _go(hass, flow, "menu")
    assert flow["description_placeholders"]["modes"] == "Night"
    # Nothing is stored until now.
    assert not world.manager.cars[world.id("ONE")].modes
    assert (await _go(hass, flow, "save"))["reason"] == "reconfigure_successful"
    await world.settle()
    (mode,) = world.manager.cars[world.id("ONE")].modes
    assert mode.name == "Night" and mode.target == "input_number.goal"

    # Other steps of the form keep the modes.
    flow = await _go(hass, await _open(hass, world, "car", "ONE"), "device")
    flow = await _send(hass, flow, **filled("car", name="ONE", phases="3", soc="sensor.one_soc"))
    await _go(hass, flow, "save")
    await world.settle()
    assert [mode.name for mode in world.manager.cars[world.id("ONE")].modes] == ["Night"]


@pytest.mark.parametrize("new", [True, False])
async def test_back_keeps_values(hass, world, new):
    """The way back from the meaning of states, and from the menu, does not lose anything."""
    await world.setup(car(), charger())
    flow = await _open(hass, world, "charger", None if new else "A")
    if not new:
        flow = await _go(hass, flow, "device")
        flow = await _send(hass, flow, **filled("charger", name="X", phases="3"), after="back")
        assert flow["description_placeholders"]["name"] == "A"
        flow = await _go(hass, flow, "device")
        assert _suggested(flow)["name"] == "A"
    else:
        assert "after" not in fields_of(flow["data_schema"])
    data = filled("charger", name="Box", phases="1", switch="switch.b", state="sensor.b_state")
    flow = await _send(hass, flow, **data)
    assert flow["step_id"] == "states"
    chosen = offered(flow["data_schema"])
    chosen["state"]["free"] = "charging"
    flow = await _send(hass, flow, **chosen, after="back")
    assert flow["step_id"] == "device"
    values = _suggested(flow)
    assert (values["name"], values["phases"], values["switch"]) == ("Box", "1", "switch.b")
    flow = await _send(hass, flow, **data)
    assert offered(flow["data_schema"]) == chosen
    flow = await _send(hass, flow, **chosen)
    assert flow["step_id"] == "menu" and flow["menu_options"] == ["device", "states", "save"]
    flow = await _send(hass, await _go(hass, flow, "states"), **chosen, after="back")
    assert flow["step_id"] == "menu"
    flow = await _go(hass, flow, "save")
    await world.settle()
    sub = next(s for s in world.entry.subentries.values() if s.title == "Box")
    assert "free" in sub.data["states"]["state_charging"]


async def test_targets(hass, world):
    await world.setup(car(), charger())
    flow = await _open(hass, world, "targets")
    assert flow["menu_options"] == ["fixed", "year"]
    flow = await _send(hass, await _go(hass, flow, "fixed"), name="", after="back")
    flow = await _go(hass, flow, "fixed")
    assert (await _send(hass, flow, name=" "))["errors"] == {"name": "name_required"}
    assert (await _send(hass, flow, name="Trip"))["type"] == "create_entry"
    await world.settle()
    assert hass.states.get("number.trip_target_charge").state == "unknown"

    flow = await _go(hass, await _open(hass, world, "targets"), "year")
    days = [{"day": 15, "month": "January", "value": 70}, {"day": 15, "month": "September", "value": 40}]
    for points, error in (
        ([], "points_required"),
        ([days[0], days[0]], "point_twice"),
        ([{"day": 31, "month": "April", "value": 50}], "point_not_in_month"),
    ):
        flow = await _send(hass, flow, name="Daily", points=points)
        assert flow["errors"] == {"points": error}
    assert (await _send(hass, flow, name="trip", points=days))["errors"] == {"name": "name_exists"}
    flow = await _send(hass, flow, name="Daily", points=days)
    assert flow["step_id"] == "preview" and "| 70 |" in flow["description_placeholders"]["table"]
    assert "data:image/svg+xml;base64," in flow["description_placeholders"]["chart"]
    flow = await _go(hass, flow, "year")
    assert _suggested(flow)["points"] == days and _suggested(flow)["name"] == "Daily"
    flow = await _send(hass, flow, name="Daily", points=days)
    assert (await _go(hass, flow, "keep"))["reason"] == "target_added"
    await world.settle()
    groups = [s for s in world.entry.subentries.values() if s.subentry_type == "targets"]
    assert len(groups) == 1 and hass.states.get("number.daily_target_charge")

    # A target used by a mode cannot be deleted, another one can.
    flow = await _go(hass, await _open(hass, world, "car", "ONE"), "automatic")
    flow = await _send(
        hass, await _go(hass, flow, "add_interval"), **NIGHT, target="number.daily_target_charge"
    )
    assert "target Daily, now" in flow["description_placeholders"]["text_0"]
    await _go(hass, await _go(hass, flow, "menu"), "save")
    await world.settle()
    entity = hass.data["entity_components"]["number"].get_entity("number.trip_target_charge")
    await entity.async_set_native_value(80)
    flow = await _open(hass, world, "targets", groups[0].title)
    assert flow["description_placeholders"]["text_0"] == "Fixed value, 80 %"
    flow = await _go(hass, flow, "target_0")
    # The present value is offered, not the one from the last settings.
    assert _suggested(flow)["value"] == 80
    flow = await _send(hass, flow, name="Trip", after="delete")
    flow = await _go(hass, flow, "target_0")
    flow = await _send(hass, flow, name="Daily", points=days, after="delete")
    assert flow["errors"] == {"after": "target_used"}
    flow = await _send(hass, flow, name="Daily", points=days, after="back")
    await _go(hass, flow, "save")
    await world.settle()
    assert hass.states.get("number.trip_target_charge") is None
    assert hass.states.get("number.daily_target_charge")
