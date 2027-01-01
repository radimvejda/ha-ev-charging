# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Stored data: a power cut at any moment, damaged data and the former single file."""

from copy import deepcopy
import json
from pathlib import Path

from homeassistant.config_entries import ConfigSubentryData
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ev_charging.const import EndReason
from custom_components.ev_charging.session import Session
from custom_components.ev_charging.stored import from_stored, to_stored

from .conftest import car, charger

STATE, HISTORY, FORMER = "ev_charging.state", "ev_charging.history", "ev_charging_runtime"
OLD = json.loads((Path(__file__).parent / "fixtures" / "v0_16_0.json").read_text())


async def _charging(world):
    m = await world.setup(car(), charger())
    await world.plug()
    await world.act("start_charging", charger="A")
    await world.charge()
    return m


async def _finished(world):
    """Charge 2 kWh and wait until the session is in the history."""
    await world.wait(600)
    world.set("sensor.a_energy", 102, unit_of_measurement="kWh")
    await world.act("stop_charging", charger="A")
    await world.pause()
    await world.finish()


async def _power_cut(hass, hass_storage, world, files):
    """Start again with the files as they were on the disk."""
    files = deepcopy(files)
    await hass.config_entries.async_unload(world.entry.entry_id)
    hass_storage.clear()
    hass_storage.update(files)
    assert await hass.config_entries.async_setup(world.entry.entry_id)
    for service in world._services:
        hass.services.async_register(*service)
    await world.settle()
    return world.manager


async def test_power_cut_during_charging(hass, hass_storage, world):
    await _charging(world)
    for step in range(1, 13):
        await world.wait(290)
        world.set("sensor.a_energy", 100 + step, unit_of_measurement="kWh")
        await world.settle()
    before = world.session()
    minutes, energy = before.progress.charging_seconds / 60, before.energy.provided.integral
    m = await _power_cut(hass, hass_storage, world, hass_storage)
    after = world.session()
    assert after.id == before.id and not m.store.history
    assert minutes - 6 < after.progress.charging_seconds / 60 <= minutes
    assert after.energy.provided.integral == pytest.approx(energy, abs=1.1)
    # The counter of the charger adds what is missing.
    assert after.energy.provided.kwh == 12


async def test_steady_charging_does_not_write_the_history(hass, hass_storage, world):
    await _charging(world)
    await world.wait(10)
    history = hass_storage.pop(HISTORY, None)
    await world.wait(1200)
    assert hass_storage[STATE]["data"]["sessions"] and HISTORY not in hass_storage
    assert not history or not history["data"]["history"]


async def test_power_cut_between_the_files(hass, hass_storage, world):
    """A finished session is neither lost nor counted twice, whichever file was written first."""
    await _charging(world)
    await world.wait(60)
    old = deepcopy(hass_storage)
    a = world.id("A")
    old.setdefault(HISTORY, {"version": 1, "minor_version": 1, "key": HISTORY, "data": {"history": []}})
    await _finished(world)
    record = world.manager.store.history[0]
    world.manager.store.save()
    await world.wait(10)
    new = deepcopy(hass_storage)
    assert not new[STATE]["data"]["unwritten"]

    # Only the history was written: the session still seems to be running.
    assert old[STATE]["data"]["sessions"]
    m = await _power_cut(hass, hass_storage, world, {STATE: old[STATE], HISTORY: new[HISTORY]})
    assert not m.sessions and m.store.history == [record] and m.store.totals[a]["sessions"] == 1

    # Only the state was written.
    state = deepcopy(new[STATE])
    state["data"]["unwritten"] = [record]
    m = await _power_cut(hass, hass_storage, world, {STATE: state, HISTORY: old[HISTORY]})
    assert m.store.history == [record] and m.store.totals[a]["energy_provided"] == 2
    assert hass_storage[HISTORY]["data"]["history"] == [record]

    # Both were written, the state still with the record.
    m = await _power_cut(hass, hass_storage, world, {STATE: state, HISTORY: new[HISTORY]})
    assert m.store.history == [record] and m.store.totals[a]["sessions"] == 1


async def test_finished_session_waits_in_the_state(hass, world, monkeypatch):
    """The record stays in the state until the history with it is written."""
    m = await _charging(world)
    write, waiting = m.store._history_file.async_save, []

    async def save(data):
        """Note what the state contains before the history is written."""
        waiting.append([record["session_id"] for record in m.store._state()["unwritten"]])
        await write(data)

    monkeypatch.setattr(m.store._history_file, "async_save", save)
    await _finished(world)
    assert waiting == [[m.store.history[0]["session_id"]]]
    assert not m.store._state()["unwritten"]


async def test_damaged_data(hass, hass_storage, world, caplog):
    """What cannot be read is left out, the rest works."""
    await _charging(world)
    await _finished(world)
    await world.plug()
    await world.act("start_charging", charger="A")
    await world.charge()
    m = world.manager
    await m.store.async_flush()
    a, one, record = world.id("A"), world.id("ONE"), m.store.history[0]
    files = deepcopy(hass_storage)
    state, history = files[STATE]["data"], files[HISTORY]["data"]
    state["sessions"][a]["progress"]["charging_seconds"] = "many"
    state["settling"] = [None]
    state["idle"] = {a: {"value": 1}}
    state["targets"] = {one: 70.0, "x": "y"}
    state["owned"] = 5
    history["history"] = [{"start": "yesterday"}, "text", *history["history"]]

    m = await _power_cut(hass, hass_storage, world, files)
    assert m.store.history == [record] and m.store.targets == {one: 70}
    assert m.store.totals[a]["sessions"] == 1
    # Charging goes on, so it is noticed again.
    assert world.session().state == "charging"
    assert "charging_seconds: unexpected value" in caplog.text
    # Damaged records are not used, but they are not deleted either.
    await m.store.async_flush()
    assert hass_storage[HISTORY]["data"]["unreadable"] == [{"start": "yesterday"}, "text"]


async def _upgrade(hass, hass_storage, world, files):
    hass_storage.update(deepcopy(files))
    old = OLD["entry"]
    world.entry = MockConfigEntry(
        domain="ev_charging",
        entry_id=old["entry_id"],
        version=old["version"],
        minor_version=old["minor_version"],
        options=old["options"],
        subentries_data=[ConfigSubentryData(**sub) for sub in old["subentries"]],
    )
    world.entry.add_to_hass(hass)
    await world.plug("one", "a")
    await world.charge("one", "a")
    world.set("switch.a", "on")
    world.set("sensor.a_energy", 105.5, unit_of_measurement="kWh")
    assert await hass.config_entries.async_setup(world.entry.entry_id)
    return world.manager


@pytest.mark.parametrize("interrupted", [False, True])
async def test_former_file(hass, hass_storage, world, freezer, interrupted):
    """Data of 0.16.0 with one session finished, one running and one being closed."""
    freezer.move_to("2026-12-30T10:43:00+00:00")
    former = OLD["storage"][FORMER]
    m = await _upgrade(hass, hass_storage, world, OLD["storage"])
    if interrupted:
        # The power went off before the history was written.
        m = await _power_cut(hass, hass_storage, world, {FORMER: former, STATE: hass_storage[STATE]})
    old = former["data"]
    a = world.id("A")
    session, flat = m.sessions[a], old["sessions"][a]
    assert session.id == flat["id"] and session.car_id == world.id("ONE")
    assert session.progress.charging_started.isoformat() == flat["charging_started"]
    assert session.battery.start_soc == flat["start_soc"]
    assert session.energy.provided.counter == flat["provided"]["counter"] == 3.5
    assert [item.id for item in m.store.settling] == [item["id"] for item in old["settling"]]
    assert m.store.settling[0].progress.end_reason is EndReason.STOPPED
    assert m.store.history == old["history"] and m.store.totals == old["totals"]
    # The former file is a backup.
    assert hass_storage[FORMER] == former
    assert hass_storage[HISTORY]["data"]["history"] == old["history"]


def test_every_field_is_converted():
    """No field of 0.16.0 is lost and the present shape is restored as it was."""
    from custom_components.ev_charging.storage_migration import _grouped

    flat = next(iter(OLD["storage"][FORMER]["data"]["sessions"].values()))
    grouped = _grouped(flat)
    session = from_stored(Session, grouped)
    stored = to_stored(session)
    # Fields added since then
    del stored["estimate"], stored["energy"]["comparison"], stored["automatic"], stored["automatic_target"]
    del stored["battery"]["seen_soc"], stored["battery"]["seen_at"]
    for side in ("provided", "useful"):
        del stored["energy"][side]["previous_change"]
    assert stored == grouped
    assert sum(
        len(v) if k in ("progress", "energy", "battery", "interruption", "sent") else 1
        for k, v in grouped.items()
    ) == len(flat)
