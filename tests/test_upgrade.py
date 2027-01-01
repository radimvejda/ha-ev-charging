# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Data written by 0.4.2 are taken over. The fixture was saved by that version after one session."""

import json
from pathlib import Path

from homeassistant.config_entries import ConfigSubentryData
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ev_charging.states import single_meanings

OLD = json.loads((Path(__file__).parent / "fixtures" / "v0_4_2.json").read_text())


async def test_upgrade_from_0_4_2(hass, hass_storage, world):
    hass_storage.update(json.loads(json.dumps(OLD["storage"])))
    stored = OLD["storage"]["ev_charging_runtime"]["data"]
    old = OLD["entry"]
    entry = world.entry = MockConfigEntry(
        domain="ev_charging",
        entry_id=old["entry_id"],
        version=old["version"],
        minor_version=old["minor_version"],
        options=old["options"] | {"session_at": "charger"},
        subentries_data=[ConfigSubentryData(**sub) for sub in old["subentries"]],
    )
    entry.add_to_hass(hass)
    devices, entities = dr.async_get(hass), er.async_get(hass)
    for entity_id, unique_id, subentry_id, identifier in OLD["entities"]:
        device = devices.async_get_or_create(
            config_entry_id=entry.entry_id,
            config_subentry_id=subentry_id,
            identifiers={("ev_charging", identifier)},
        )
        domain, name = entity_id.split(".")
        entities.async_get_or_create(
            domain,
            "ev_charging",
            unique_id,
            config_entry=entry,
            config_subentry_id=subentry_id,
            device_id=device.id,
            suggested_object_id=f"my_{name}",
        )

    await world.plug()
    assert await hass.config_entries.async_setup(entry.entry_id)
    for service in world._services:
        hass.services.async_register(*service)
    await world.settle()
    m = world.manager

    # Settings
    options = {key: value for key, value in old["options"].items() if key != "poll_minutes"}
    assert dict(entry.options) == options | {"session_at": "charger"}
    assert [
        dict(sub.data) for sub in entry.subentries.values() if sub.subentry_type in ("car", "charger")
    ] == [
        # A state that means charging means a connected cable by itself.
        # A selected entity with the current was always used to control it.
        sub["data"]
        | {"states": single_meanings(sub["data"]["entities"], sub["data"]["states"])}
        | (
            {"settings": sub["data"]["settings"] | {"current_control": True}}
            if "current_limit" in sub["data"]["entities"]
            else {
                "settings": sub["data"]["settings"] | {"intervals": [{"situation": "charging", "minutes": 5}]}
            }  # it was common to all cars
        )
        for sub in old["subentries"]
    ]
    assert m.guests_allowed and m.power_limit.budget == 22

    # Every entity lives on under the ID it had.
    for entity_id, unique_id, *_ in OLD["entities"]:
        domain, name = entity_id.split(".")
        if unique_id.endswith("_session_target_soc"):  # replaced by a number
            assert entities.async_get(f"{domain}.my_{name}") is None
            assert entities.async_get_entity_id("number", "ev_charging", unique_id)
            continue
        assert entities.async_get(f"{domain}.my_{name}").unique_id == unique_id
        state = hass.states.get(f"{domain}.my_{name}")
        assert state and not state.attributes.get("restored"), entity_id

    # History, totals and the paired car
    assert m.store.history == stored["history"]
    assert {key: m.store.totals[key] for key in stored["totals"]} == stored["totals"]
    assert m.store.totals["guest"]["sessions"] == 0
    assert m.assigned_car(world.id("A")) == world.id("ONE")

    await world.act("start_charging", charger="A")
    await world.charge()
    assert world.session().state == "charging"
