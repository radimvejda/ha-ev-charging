# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Configuration, migration and presentation."""

from datetime import timedelta
import json
from pathlib import Path
import re

from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.template import Template
from homeassistant.helpers.translation import async_get_translations
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from homeassistant.util.yaml import load_yaml_dict
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ev_charging import readings
from custom_components.ev_charging.metering import Energy
from custom_components.ev_charging.states import guess

from .conftest import SECTIONS, car, charger, fields_of, filled, offered, open_form, send


@pytest.mark.parametrize(
    ("value", "meaning"),
    [
        ("disconnected", "disconnected"),
        ("Unplugged", "disconnected"),
        ("no_vehicle", "disconnected"),
        ("not_connected", "disconnected"),
        ("Available", "disconnected"),
        ("charger_free", "disconnected"),
        ("connected", "connected"),
        ("not_charging", "connected"),
        ("SuspendedEV", "connected"),
        ("waiting_for_charging", "connected"),
        ("controlpi_9v_pwm", "connected"),
        ("charging", "charging"),
        ("charger_charging", "charging"),
        ("charged", "complete"),
        ("charger_end", "complete"),
        ("charging_error", None),
        ("standby", None),
        ("charger_free_fault", None),
    ],
)
def test_guess(value, meaning):
    assert guess(value) == meaning


def test_energy_counter():
    now = dt_util.utcnow()
    energy = Energy()
    for minute, value in ((0, 100), (5, 100.8), (6, 100.7), (10, 0), (10, 100.7), (20, 101.7)):
        energy.add_counter(value, now + timedelta(minutes=minute))
    assert round(energy.counter, 2) == 1.8
    session = Energy()
    for minute, value in ((0, 7.5), (5, 0.4), (10, 1.2)):
        session.add_counter(value, now + timedelta(minutes=minute))
    assert round(session.counter, 2) == 1.2


async def _http(hass, hass_client):
    assert await async_setup_component(hass, "config", {})
    client = await hass_client()

    async def post(url, data):
        response = await client.post(f"/api/config/config_entries/{url}", json=data)
        assert response.status == 200, await response.text()
        return await response.json()

    return post


def _suggested(flow):
    """Return what the form of states offers, in the shape in which it is sent back."""
    return {
        part["name"]: {f["name"]: f["default"] for f in part["schema"] if "default" in f}
        for part in flow["data_schema"]
        if "schema" in part
    }


async def test_add_devices_over_http(hass, hass_client, world):
    post = await _http(hass, hass_client)
    flow = await post("flow", {"handler": "ev_charging"})
    entry = (await post(f"flow/{flow['flow_id']}", {}))["result"]
    entry_id = entry["entry_id"]
    flow = await post("subentries/flow", {"handler": [entry_id, "car"]})
    url = f"subentries/flow/{flow['flow_id']}"
    flow = await post(
        url,
        filled("car", name="ONE", phases="3", soc="sensor.one_soc", plugged_in="binary_sensor.one_plug"),
    )
    assert flow["step_id"] == "states"
    suggested = _suggested(flow)
    assert suggested == {"plugged_in": {"on": "connected", "off": "disconnected"}}
    assert flow["data_schema"][0]["schema"][0]["selector"]["constant"]["value"] == "binary_sensor.one_plug"
    assert (await post(url, suggested))["step_id"] == "menu"
    assert (await post(url, {"next_step_id": "save"}))["type"] == "create_entry"

    world.set("sensor.wb", "charger_free")
    base = {
        "name": "Charger one",
        "phases": "3",
        "allow_unknown": True,
        "response_seconds": 60,
        "idle_minutes": 30,
        "max_minutes": 0,
    }
    flow = await post("subentries/flow", {"handler": [entry_id, "charger"]})
    url = f"subentries/flow/{flow['flow_id']}"
    assert (await post(url, filled("charger", **base)))["errors"] == {"base": "charger_signal_required"}
    same = filled("charger", **base, switch="switch.a", force_poll="switch.a")
    assert (await post(url, same))["errors"] == {"metering": "refresh_is_control"}
    flow = await post(
        url,
        filled(
            "charger",
            **base,
            switch="switch.a",
            connection="sensor.wb",
            state="sensor.wb",
            current_limit="number.a_limit",
            current_control=True,
        ),
    )
    suggested = _suggested(flow)
    # One entity has one part, and every state one field, so it cannot have two meanings.
    assert suggested == {
        "both": {
            "charger_charging": "charging",
            "charger_end": "complete",
            "charger_fault": "fault",
            "charger_free": "disconnected",
            "charger_free_fault": "fault",
            "charger_insert": "connected",
            "charger_pause": "connected",
            "charger_wait": "connected",
            "both_other": "ignored",
        }
    }
    # A state that is missing is typed in, and its meaning is chosen in the next round.
    suggested["both"]["charger_wait"] = "disconnected"
    flow = await post(url, {"both": suggested["both"] | {"both_add": ["car_ready", " new ", "charger_end"]}})
    suggested["both"] |= {"car_ready": "connected", "new": "ignored"}
    assert flow["step_id"] == "states" and not flow["errors"] and _suggested(flow) == suggested
    suggested["both"]["new"] = "fault"
    assert (await post(url, suggested))["step_id"] == "menu"
    assert (await post(url, {"next_step_id": "save"}))["type"] == "create_entry"
    await world.settle()

    entry = hass.config_entries.async_get_entry(entry_id)
    assert {c.name for c in entry.runtime_data.cars.values()} == {"ONE"}
    # Stored flat and without the current, which the control entity replaced.
    stored = next(s for s in entry.subentries.values() if s.title == "Charger one").data
    assert stored["states"] == {
        "connection_disconnected": ["charger_free", "charger_wait"],
        "connection_connected": ["car_ready", "charger_insert", "charger_pause"],
        "state_charging": ["charger_charging"],
        "state_complete": ["charger_end"],
        "connection_fault": ["charger_fault", "charger_free_fault", "new"],
        "connection_ignored": [],
        "connection_other": [],
    }
    assert "max_current" not in stored["settings"]
    sub = next(s for s in entry.subentries.values() if s.title == "Charger one")
    result = await open_form(
        hass.config_entries.subentries,
        (entry_id, "charger"),
        context={"source": "reconfigure", "subentry_id": sub.subentry_id},
    )
    fields = fields_of(result["data_schema"])
    values = {name: (key.description or {}).get("suggested_value") for name, (key, _) in fields.items()}
    assert values["name"] == "Charger one" and values["switch"] == "switch.a"
    assert values["phases"] == "3"
    assert values["current_limit"] == "number.a_limit" and values["current_control"] is True
    # The form puts the present value in the first choice.
    first = {
        name: next(iter(field.config["choices"]))
        for name, (_, field) in fields.items()
        if field.selector_type == "choose"
    }
    assert first == {"current_limit": "entity", "phases": "fixed"}
    result = await send(
        hass.config_entries.subentries,
        result["flow_id"],
        filled(
            "charger",
            **base
            | {"name": "Wallbox", "phases": "1", "switch": "switch.a", "start_button": "button.unused"},
        ),
    )
    assert result["reason"] == "reconfigure_successful"
    await world.settle()
    assert [(c.name, c.fixed_phases, dict(c.entities)) for c in entry.runtime_data.chargers.values()] == [
        ("Wallbox", 1, {"switch": "switch.a"})
    ]

    flow = await post("options/flow", {"handler": entry_id})
    url = f"options/flow/{flow['flow_id']}"
    data = {
        "limit_mode": "entity",
        "limit_includes_charging": True,
        "limit_reserve_kw": 0.5,
        "allow_guest": True,
        "guest_pause_for_phases": True,
        "session_at": "car",
        "notify": {"notify_enabled": False},
    }
    assert (await post(url, filled("options", **data)))["errors"] == {"limit": "entity_required"}
    assert (await post(url, filled("options", **data, limit_entity="sensor.a_power")))[
        "type"
    ] == "create_entry"
    await world.settle()
    # Values of the other modes are neither required nor stored.
    for mode, kept in (("fixed", {"limit_max_kw": 11}), ("off", {})):
        flow = await post("options/flow", {"handler": entry_id})
        sent = data | {"limit_mode": mode, "limit_max_kw": 11, "limit_entity": "sensor.a_power"}
        assert (await post(f"options/flow/{flow['flow_id']}", filled("options", **sent)))[
            "type"
        ] == "create_entry"
        assert (
            dict(entry.options)
            == {
                "limit_mode": mode,
                "allow_guest": True,
                "guest_pause_for_phases": True,
                "session_at": "car",
                "notify": {"notify_enabled": False},
            }
            | kept
        )
    # Notifications need a recipient; turning them off keeps how they were set.
    group = {
        "notify_enabled": True,
        "notify_panel": False,
        "notify_events": ["fault"],
        "notify_session_info": True,
    }
    flow = await post("options/flow", {"handler": entry_id})
    url = f"options/flow/{flow['flow_id']}"
    off = {"limit_mode": "off", "allow_guest": True, "session_at": "car"}
    assert (await post(url, filled("options", **off, notify=group)))["errors"] == {
        "notify": "recipient_required"
    }
    group["notify_targets"] = ["notify.phone"]
    assert (await post(url, filled("options", **off, notify=group)))["type"] == "create_entry"
    assert entry.options["notify"] == group
    flow = await post("options/flow", {"handler": entry_id})
    await post(f"options/flow/{flow['flow_id']}", filled("options", **off, notify={"notify_enabled": False}))
    assert entry.options["notify"] == group | {"notify_enabled": False}
    await world.settle()
    assert await hass.config_entries.async_unload(entry_id)


async def test_migration(hass, hass_storage, world):
    hass_storage["ev_charging_runtime"] = {
        "version": 1,
        "minor_version": 1,
        "key": "ev_charging_runtime",
        "data": {
            "pairs": {"WB": "one"},
            "sessions": {},
            "history": [
                {
                    "session_id": "x",
                    "car_id": "one",
                    "charger_id": "WB",
                    "started_at": "2026-12-01T10:00:00+00:00",
                    "ended_at": "2026-12-01T12:00:00+00:00",
                    "energy_charged_kwh": 20.0,
                    "start_soc": 20.0,
                    "final_soc": 60.0,
                }
            ],
        },
    }
    entry = MockConfigEntry(
        domain="ev_charging",
        version=1,
        options={
            "cars": {
                "one": {
                    "name": "ONE",
                    "battery_capacity_kwh": 60,
                    "entities": {
                        "soc": "sensor.one_soc",
                        "plugged_in": "binary_sensor.one_plug",
                        "telemetry_last_updated": "sensor.one_time",
                    },
                    "state_rules": {"plugged_values": ["on"]},
                }
            },
            "chargers": {
                "WB": {
                    "name": "Charger one",
                    "entities": {"switch": "switch.a", "state": "sensor.a_state"},
                    "state_rules": {
                        "state_connected_values": ["insert", "charging"],
                        "state_charging_values": ["charging"],
                    },
                }
            },
        },
    )
    entry.add_to_hass(hass)
    er.async_get(hass).async_get_or_create("sensor", "ev_charging", "ev_pairs", config_entry=entry)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await world.settle()
    m = entry.runtime_data
    assert (entry.version, entry.minor_version, dict(entry.options)) == (2, 5, {})
    one, wallbox = next(iter(m.cars.values())), next(iter(m.chargers.values()))
    assert one.entities["telemetry"] == "sensor.one_time" and one.states["plugged_in_disconnected"] == ["off"]
    # One entity answered both questions, so it is used for both.
    assert wallbox.entities["connection"] == wallbox.entities["state"] == "sensor.a_state"
    assert wallbox.states["connection_connected"] == ["insert"]
    assert wallbox.states["state_charging"] == ["charging"] and "state_connected" not in wallbox.states
    assert m.store.totals[one.id] == {
        "sessions": 1,
        "energy_provided": 20.0,
        "energy_useful": 0.0,
        "charging_minutes": 120.0,
    }
    assert not er.async_get(hass).async_get_entity_id("sensor", "ev_charging", "ev_pairs")
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_history_action_and_entities(hass, world):
    await world.setup(car(), charger(), limit_mode="fixed", limit_max_kw=20)
    await world.plug()
    for energy in (105, 112):
        await world.act("start_charging", charger="A")
        await world.charge()
        await world.wait(600)
        world.set("sensor.a_energy", energy, unit_of_measurement="kWh")
        await world.act("stop_charging", charger="A")
        await world.pause()
        await world.finish()
    result = await hass.services.async_call(
        "ev_charging", "get_history", {"car": "one", "limit": 1}, blocking=True, return_response=True
    )
    assert result["summary"]["sessions"] == 2 and result["summary"]["energy_provided"] == 12
    assert result["by_charger"]["A"]["sessions"] == 2 and len(result["sessions"]) == 1
    names = {
        s.entity_id: s.state
        for s in hass.states.async_all()
        if s.entity_id.split(".")[1].startswith(("a_", "one_", "ev_"))
    }
    guide = (Path(__file__).parent.parent / "docs" / "automation.md").read_text()
    card = guide.split("content: |\n")[1].split("```")[0].replace("\n  ", "\n")
    rendered = Template(card, hass).async_render()
    assert rendered.count("| ONE | A |") == 2
    seen = []
    hass.services.async_register("notify", "notify", lambda call: seen.append(call.data["message"]))
    packages = Path(__file__).parent.parent / "packages"
    examples = [load_yaml_dict(str(packages / f"ev_charging_example{end}.yaml")) for end in ("", "_cs")]
    rules = [rule | {"id": f"{n}_{rule['id']}"} for n, e in enumerate(examples) for rule in e["automation"]]
    assert await async_setup_component(hass, "automation", {"automation": rules})
    hass.bus.async_fire("ev_charging_session_finished", result["sessions"][0])
    hass.bus.async_fire("ev_charging_stop_required", result["sessions"][0])
    await world.settle()
    assert sum("7.0 kWh" in text for text in seen) == 2 and len(seen) == 4
    assert names["sensor.a_total_delivered"] == "12.0" and names["sensor.one_number_of_sessions"] == "2"


async def test_diagnostics(hass, world):
    from custom_components.ev_charging.diagnostics import async_get_config_entry_diagnostics

    await world.setup(car(), charger())
    json.dumps(await async_get_config_entry_diagnostics(hass, world.entry))


def test_translations_complete():
    folder = Path(__file__).parent.parent / "custom_components/ev_charging/translations"

    def keys(value, path=""):
        """Return every text with its placeholders."""
        return (
            {(path, *sorted(re.findall(r"{\w+}", value)))}
            if not isinstance(value, dict)
            else {k for n, v in value.items() for k in keys(v, f"{path}.{n}")}
        )

    en, cs = (json.loads((folder / f"{lang}.json").read_text()) for lang in ("en", "cs"))
    assert keys(en) == keys(cs)


async def _states_form(hass, world, name, kind, **changes):
    """Open the second step of a stored device; return the flow and what is selected by section."""
    flows = hass.config_entries.subentries
    sub_id = world.id(name)
    flow = await open_form(
        flows, (world.entry.entry_id, kind), context={"source": "reconfigure", "subentry_id": sub_id}
    )
    entities = world.entry.subentries[sub_id].data["entities"] | changes
    entities = {key: value for key, value in entities.items() if value}
    flow = await send(flows, flow["flow_id"], filled(kind, name=name, phases="3", **entities))
    return flow, offered(flow["data_schema"])


async def _save_states(hass, world, name, flow, shown):
    result = await send(hass.config_entries.subentries, flow["flow_id"], shown)
    if result.get("errors"):
        return result["errors"]
    assert result["reason"] == "reconfigure_successful"
    await world.settle()
    return {
        key: value for key, value in world.entry.subentries[world.id(name)].data["states"].items() if value
    }


@pytest.mark.parametrize(
    ("name", "kind", "cable", "activity"),
    [("ONE", "car", "plugged_in", "charging"), ("A", "charger", "connection", "state")],
)
async def test_state_has_one_meaning(hass, world, name, kind, cable, activity):
    """One entity with both answers has one part of the form, where every state has one choice."""
    one, wallbox = car(), charger()
    data = (one if kind == "car" else wallbox)["data"]
    data["entities"][cable] = data["entities"][activity] = "sensor.shared"
    data["entities"].pop("fault", None)
    data["states"] = {
        f"{cable}_connected": ["in"],
        f"{cable}_disconnected": ["out"],
        f"{activity}_charging": ["run"],
        # Older versions kept a fault in both parts, or only in one.
        f"{activity}_fault": ["bad"],
    }
    world.set("sensor.shared", "out")
    await world.setup(one, wallbox)
    flow, shown = await _states_form(hass, world, name, kind)
    assert shown == {
        "both": {"in": "connected", "out": "disconnected", "run": "charging", "bad": "fault"}
        | {"both_other": "ignored"}
    }
    shown["both"] |= {"in": "fault", "out": "ignored", "both_other": "disconnected"}
    states = await _save_states(hass, world, name, flow, shown)
    assert states == {
        f"{cable}_fault": ["bad", "in"],
        f"{cable}_ignored": ["out"],
        f"{cable}_other": ["disconnected"],
        f"{activity}_charging": ["run"],
    }
    # Without any connected state nothing can be told from the others.
    flow, again = await _states_form(hass, world, name, kind)
    assert again == shown
    again["both"]["in"] = "connected"
    await _save_states(hass, world, name, flow, again)

    reading = readings.car_plugged if kind == "car" else readings.charger_connected
    manager = world.manager
    device = (manager.cars if kind == "car" else manager.chargers)[world.id(name)]
    for state, expected in (("run", True), ("in", True), ("out", None), ("bad", None), ("new", False)):
        world.set("sensor.shared", state)
        assert reading(hass, device) is expected, state


async def test_old_meaning_of_other_states_is_shown(hass, world):
    """Without disconnected states every other one meant a disconnected cable; the form says it."""
    wallbox = charger()
    wallbox["data"]["states"] = {"connection_connected": ["insert"], "state_charging": ["charging"]}
    await world.setup(car(), wallbox)
    flow, shown = await _states_form(hass, world, "A", "charger")
    assert shown["both"] == {
        "insert": "connected",
        "charging": "charging",
        "free": "disconnected",
        "both_other": "disconnected",
    }


async def test_separate_entity_with_faults(hass, world):
    """It replaces faults of the other entities, which are then not offered."""
    world.set("sensor.a_error", "0")
    await world.setup(car(), charger())
    flow, shown = await _states_form(hass, world, "A", "charger")
    assert set(shown) == {"both"} and shown["both"]["leak"] == "fault"
    options = flow["data_schema"].schema["both"].schema.schema["leak"].config["options"]
    assert "fault" in options
    flow, shown = await _states_form(hass, world, "A", "charger", fault="sensor.a_error")
    options = flow["data_schema"].schema["both"].schema.schema["leak"].config["options"]
    assert "fault" not in options and shown["both"]["leak"] == "ignored"
    assert shown["fault"] == {"0": "no_fault", "fault_other": "no_fault"}
    assert await _save_states(hass, world, "A", flow, shown) == {"base": "fault_required"}
    shown["fault"]["fault_other"] = "fault"
    states = await _save_states(hass, world, "A", flow, shown)
    assert states["fault_other"] == ["fault"] and states["fault_ignored"] == ["0"]
    assert "connection_fault" not in states and "state_fault" not in states
    m, a = world.manager, world.id("A")
    for state, fault in (("0", False), ("None", True), ("E17", True), ("0", False)):
        world.set("sensor.a_error", state)
        await world.settle()
        assert bool(m.faults.since(a)) is fault


async def test_battery_capacity_in_one_field(hass, world):
    await world.setup(car(), charger())
    flows = hass.config_entries.subentries

    async def submit(**changes):
        flow = await open_form(flows, (world.entry.entry_id, "car"), context={"source": "user"})
        assert "battery_capacity_kwh" not in fields_of(flow["data_schema"])
        data = filled("car", name="New", phases="3", **changes)
        return data, await send(flows, flow["flow_id"], data)

    world.set("sensor.capacity", 130, unit_of_measurement="Ah")
    assert (await submit(battery_capacity="sensor.capacity"))[1]["errors"] == {"battery": "capacity_unit"}
    # The health of the battery needs the original capacity, whose field then appears.
    world.set("sensor.capacity", 95, unit_of_measurement="%")
    data, result = await submit(battery_capacity="sensor.capacity")
    assert result["errors"] == {"battery": "capacity_required"}
    assert "battery_capacity_kwh" in fields_of(result["data_schema"])
    data["battery"]["battery_capacity_kwh"] = 60
    result = await send(flows, result["flow_id"], data)
    assert result["type"] == "create_entry"
    assert result["data"]["entities"] == {"battery_capacity": "sensor.capacity"}
    assert result["data"]["settings"]["battery_capacity_kwh"] == 60
    await world.settle()

    # The original capacity is not lost when the entity is not available.
    sub = next(s for s in world.entry.subentries.values() if s.title == "New")
    for state in ("unavailable", 95):
        world.set(
            "sensor.capacity", state, **({} if state == "unavailable" else {"unit_of_measurement": "%"})
        )
        flow = await open_form(
            flows,
            (world.entry.entry_id, "car"),
            context={"source": "reconfigure", "subentry_id": sub.subentry_id},
        )
        data["battery"].pop("battery_capacity_kwh", None)
        if state == 95:
            key, _ = fields_of(flow["data_schema"])["battery_capacity_kwh"]
            assert key.description["suggested_value"] == 60
            data["battery"]["battery_capacity_kwh"] = 60
        assert (await send(flows, flow["flow_id"], data))["reason"] == "reconfigure_successful"
        await world.settle()
        sub = world.entry.subentries[sub.subentry_id]
        assert sub.data["settings"]["battery_capacity_kwh"] == 60

    # A stored number is shown in the same field.
    flow = await open_form(
        flows,
        (world.entry.entry_id, "car"),
        context={"source": "reconfigure", "subentry_id": world.id("ONE")},
    )
    key, _ = fields_of(flow["data_schema"])["battery_capacity"]
    assert (
        key.description["suggested_value"]
        == world.entry.subentries[world.id("ONE")].data["settings"]["battery_capacity_kwh"]
    )
    for value, stored in ((55.5, 55.5), (None, None)):
        flow = await open_form(
            flows,
            (world.entry.entry_id, "car"),
            context={"source": "reconfigure", "subentry_id": world.id("ONE")},
        )
        data = filled("car", name="ONE", phases="3", **({"battery_capacity": value} if value else {}))
        await send(flows, flow["flow_id"], data)
        await world.settle()
        data = world.entry.subentries[world.id("ONE")].data
        assert data["settings"].get("battery_capacity_kwh") == stored
        assert "battery_capacity" not in data["entities"] and "battery_capacity" not in data["settings"]


async def test_stored_crossing_is_corrected(hass, world):
    """The meaning that applied before remains."""
    one, wallbox = car(), charger()
    for item, cable, activity in ((one, "plugged_in", "charging"), (wallbox, "connection", "state")):
        item["data"]["entities"][cable] = item["data"]["entities"][activity] = "sensor.shared"
        item["data"]["states"] = {
            f"{cable}_connected": ["in", "run", "both"],
            f"{cable}_disconnected": ["out", "both", "end", "bad"],
            f"{activity}_charging": ["run"],
            f"{activity}_fault": ["bad"],
        }
    wallbox["data"]["states"]["state_complete"] = ["end", "done"]
    # Different entities may have equal states with different meanings.
    other = charger("B")
    other["data"]["states"] = {"connection_connected": ["on"], "state_charging": ["on"]}
    other["data"]["entities"] |= {"connection": "sensor.b_cable", "state": "sensor.b_state"}
    world.set("sensor.shared", "out")
    entry = MockConfigEntry(
        domain="ev_charging", version=2, minor_version=2, subentries_data=[one, wallbox, other]
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    assert entry.minor_version == 5
    states = {sub.title: dict(sub.data.get("states", {})) for sub in entry.subentries.values()}
    assert states["ONE"] == {
        "plugged_in_connected": ["in", "both"],
        "plugged_in_disconnected": ["out", "end"],
        "charging_charging": ["run"],
        "charging_fault": ["bad"],
    }
    assert states["A"] == {
        "connection_connected": ["in", "both"],
        "connection_disconnected": ["out", "end"],
        "state_charging": ["run"],
        "state_fault": ["bad"],
        "state_complete": ["done"],
    }
    assert states["B"] == other["data"]["states"]


async def test_sections(hass, hass_client, world):
    """Every field has its place, and a section with an error opens."""
    await world.setup(car(), charger())
    post = await _http(hass, hass_client)
    entry_id = world.entry.entry_id
    for kind in ("car", "charger"):
        flow = await post("subentries/flow", {"handler": [entry_id, kind]})
        parts = {part["name"]: part for part in flow["data_schema"]}
        assert list(parts)[0] == "name" and set(parts) == {"name", *SECTIONS[kind]}
        assert sum(len(part.get("schema", [])) for part in parts.values()) == sum(
            len(fields) for fields in SECTIONS[kind].values()
        ) - (kind == "car")  # the capacity of a new battery is only for its health in percent
        assert [name for name, part in parts.items() if part.get("expanded")] == list(parts)[1:3]
    flow = await post("subentries/flow", {"handler": [entry_id, "charger"]})
    data = filled("charger", name="X", switch="switch.x", phases_control=True)
    flow = await post(f"subentries/flow/{flow['flow_id']}", data)
    parts = {part["name"]: part for part in flow["data_schema"]}
    assert flow["errors"] == {"supply": "control_requires_entity"} and parts["supply"]["expanded"]
    assert not parts["more"]["expanded"]
    for language in ("en", "cs"):
        texts = await async_get_translations(hass, language, "config_subentries", ["ev_charging"])
        for kind in ("car", "charger"):
            for step in ("user", "device"):
                prefix = f"component.ev_charging.config_subentries.{kind}.step.{step}.sections"
                for name, fields in SECTIONS[kind].items():
                    assert texts[f"{prefix}.{name}.name"]
                    assert all(texts[f"{prefix}.{name}.data.{field}"] for field in fields)
