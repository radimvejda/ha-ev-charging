# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Forms of modes and targets, and menus between the forms."""

from base64 import b64decode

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


NIGHT = {"name": "Night", "kind": "Interval", "start": "22:00:00", "end": "06:00:00", "at_end": "Stop"}
LEAST = {"name": "Least", "kind": "Continuous", "target": 30}


async def test_modes(hass, world):
    await world.setup(car(), charger())
    flow = await _open(hass, world, "car", "ONE")
    assert flow["menu_options"] == ["device", "states", "automatic", "save"]
    assert flow["description_placeholders"]["modes"] == ""
    flow = await _go(hass, flow, "automatic")
    world.set("input_number.goal", 65)
    for rows, error, name in (
        ([NIGHT], "mode_target_required", "Night"),
        ([LEAST, NIGHT | {"target": 70, "name": " "}], "mode_name_required", ""),
        ([LEAST, LEAST | {"name": "least"}], "mode_name_twice", "least"),
        ([NIGHT | {"target": 70, "end": "22:00:00"}], "mode_interval_empty", "Night"),
        ([LEAST | {"kind": "Interval"}], "mode_interval_required", "Least"),
        ([LEAST | {"reserve": 30}], "mode_reserve_high", "Least"),
        ([LEAST | {"target_entity": "input_number.goal"}], "mode_target_twice", "Least"),
        ([NIGHT | {"target_entity": "sensor.one_time"}], "mode_target_entity", "Night"),
    ):
        flow = await _send(hass, flow, modes=rows)
        assert flow["errors"] == {"modes": error}
        assert flow["description_placeholders"]["mode"] == name
        assert _suggested(flow)["modes"] == rows
    night = NIGHT | {"target_entity": "input_number.goal", "days": ["Mon", "Tue", "Wed", "Thu", "Fri"]}
    # A continuous mode does not use the times.
    flow = await _send(hass, flow, modes=[night, LEAST | {"start": "01:00:00", "end": "02:00:00"}])
    assert flow["step_id"] == "menu"
    assert flow["description_placeholders"]["modes"] == (
        "\n\n- **Night:** 22:00–06:00 · Reserve 0 % · Mon–Fri · target goal, now 65 %"
        "\n- **Least:** Continuous · Reserve 5 % · every day · target 30 %"
    )
    flow = await _go(hass, flow, "automatic")
    assert _suggested(flow)["modes"] == [night | {"reserve": 0}, LEAST | {"reserve": 5}]
    flow = await _send(hass, flow, modes=[night])
    # Nothing is stored until now.
    assert not world.manager.cars[world.id("ONE")].modes
    assert (await _go(hass, flow, "save"))["reason"] == "reconfigure_successful"
    await world.settle()
    (mode,) = world.manager.cars[world.id("ONE")].modes
    assert mode.name == "Night" and mode.target == "input_number.goal" and mode.at_end == "stop"

    # Other steps of the form keep the modes.
    flow = await _go(hass, await _open(hass, world, "car", "ONE"), "device")
    flow = await _send(hass, flow, **filled("car", name="ONE", phases="3", soc="sensor.one_soc"))
    # A changed mode is still the same one.
    flow = await _send(hass, await _go(hass, flow, "automatic"), modes=[LEAST, night | {"reserve": 10}])
    await _go(hass, flow, "save")
    await world.settle()
    changed = world.manager.cars[world.id("ONE")].modes[1]
    assert changed.id == mode.id and changed.reserve == 10


@pytest.mark.parametrize("new", [True, False])
async def test_menu_keeps_values(hass, world, new):
    """Steps opened again from the menu show what was entered, and nothing is stored before the end."""
    await world.setup(car(), charger())
    flow = await _open(hass, world, "charger", None if new else "A")
    if not new:
        flow = await _go(hass, flow, "device")
        assert _suggested(flow)["name"] == "A"
    data = filled("charger", name="Box", phases="1", switch="switch.b", state="sensor.b_state")
    flow = await _send(hass, flow, **data)
    assert flow["step_id"] == "states"
    chosen = offered(flow["data_schema"])
    chosen["state"]["free"] = "charging"
    flow = await _send(hass, flow, **chosen)
    assert flow["step_id"] == "menu" and flow["menu_options"] == ["device", "states", "save"]
    assert not any(s.title == "Box" for s in world.entry.subentries.values())
    flow = await _go(hass, flow, "device")
    values = _suggested(flow)
    assert (values["name"], values["phases"], values["switch"]) == ("Box", "1", "switch.b")
    flow = await _send(hass, flow, **data)
    assert offered(flow["data_schema"]) == chosen
    flow = await _send(hass, flow, **chosen)
    flow = await _go(hass, flow, "states")
    assert offered(flow["data_schema"]) == chosen
    flow = await _send(hass, flow, **chosen)
    flow = await _go(hass, flow, "save")
    await world.settle()
    sub = next(s for s in world.entry.subentries.values() if s.title == "Box")
    assert "free" in sub.data["states"]["state_charging"]


async def test_targets(hass, world):
    await world.setup(car(), charger())
    flow = await _open(hass, world, "targets")
    assert flow["menu_options"] == ["fixed", "year"]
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
    assert flow["step_id"] == "preview"
    picture = flow["description_placeholders"]["chart"].split("base64,")[1].rstrip(")")
    assert ">55 %<" in b64decode(picture).decode()
    flow = await _go(hass, flow, "year")
    assert _suggested(flow)["points"] == days and _suggested(flow)["name"] == "Daily"
    flow = await _send(hass, flow, name="Daily", points=days)
    assert (await _go(hass, flow, "keep"))["reason"] == "target_added"
    await world.settle()
    groups = [s for s in world.entry.subentries.values() if s.subentry_type == "targets"]
    assert len(groups) == 1 and hass.states.get("number.daily_target_charge")

    # A target used by a mode cannot be deleted, another one can.
    flow = await _go(hass, await _open(hass, world, "car", "ONE"), "automatic")
    flow = await _send(hass, flow, modes=[NIGHT | {"target_entity": "number.daily_target_charge"}])
    assert "target Daily, now" in flow["description_placeholders"]["modes"]
    await _go(hass, flow, "save")
    await world.settle()
    entity = hass.data["entity_components"]["number"].get_entity("number.trip_target_charge")
    await entity.async_set_native_value(80)
    flow = await _open(hass, world, "targets", groups[0].title)
    assert flow["description_placeholders"]["text_0"] == "Fixed value, 80 %"
    flow = await _go(hass, flow, "target_0")
    assert flow["menu_options"] == ["edit_target", "delete_target", "menu"]
    flow = await _go(hass, flow, "edit_target")
    # The present value is offered, not the one from the last settings.
    assert _suggested(flow)["value"] == 80
    flow = await _send(hass, flow, name="Trip", value=80)
    flow = await _go(hass, await _go(hass, flow, "target_0"), "delete_target")
    flow = await _go(hass, flow, "target_0")
    assert flow["menu_options"] == ["edit_target", "menu"]
    assert "cannot be deleted" in flow["description_placeholders"]["used"]
    flow = await _go(hass, flow, "menu")
    await _go(hass, flow, "save")
    await world.settle()
    assert hass.states.get("number.trip_target_charge") is None
    assert hass.states.get("number.daily_target_charge")
