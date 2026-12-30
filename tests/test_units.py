# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Every entity shows the same unit and number of decimals, calculations stay precise."""

from homeassistant.components.sensor import async_rounded_state
from homeassistant.helpers import entity_registry as er
import pytest

from .conftest import car, charger

# Unit: decimals. Hours are only the totals of charging time.
DECIMALS = {"W": 0, "kWh": 1, "%": 0, "min": 0, "h": 1}


def _entities(hass, world):
    return er.async_entries_for_config_entry(er.async_get(hass), world.entry.entry_id)


def _entity(hass, world, name, key):
    return er.async_get(hass).async_get_entity_id("sensor", "ev_charging", f"{world.id(name)}_{key}")


async def test_units_and_decimals(hass, world):
    await world.setup(car(), charger(), session_at="both", guests=True, limit_mode="fixed", limit_max_kw=10.4)
    await world.plug()
    await world.act("start_charging", charger="A", target_soc=80)
    await world.charge(watts=7123.4)
    world.set("sensor.one_soc", 57.4, unit_of_measurement="%")
    await world.settle()
    seen = set()
    for entry in _entities(hass, world):
        if entry.domain != "sensor" or not (state := hass.states.get(entry.entity_id)):
            continue
        unit = state.attributes.get("unit_of_measurement")
        if unit in (None, "sessions"):
            continue
        seen.add(unit)
        assert entry.options.get("sensor", {}).get("suggested_display_precision") == DECIMALS[unit], (
            entry.entity_id
        )
        if unit == "W" and state.state != "unknown":
            assert state.state.isdigit(), entry.entity_id
    assert seen == set(DECIMALS)
    power = _entity(hass, world, "A", "power_provided")
    assert hass.states.get(power).state == "7123"
    budget = next(e.entity_id for e in _entities(hass, world) if e.unique_id.endswith("limit_budget"))
    assert hass.states.get(budget).state == "10400"


@pytest.mark.parametrize("kept", [False, True], ids=["from 0.7.1", "from 0.14.0"])
@pytest.mark.parametrize("chosen", [None, "kW"])
async def test_entity_that_was_in_kilowatts(hass, world, chosen, kept):
    """A registered entity takes over the new unit, a unit chosen by the user stays.

    Home Assistant keeps the previous unit of a registered sensor. Up to 0.14.0 nothing prevented it.
    """
    await world.setup(car(), charger())
    registry = er.async_get(hass)
    power = _entity(hass, world, "A", "power_provided")
    options = {"suggested_display_precision": 2}
    if chosen:
        options["unit_of_measurement"] = chosen
    await hass.config_entries.async_unload(world.entry.entry_id)
    registry.async_update_entity_options(power, "sensor", options)
    registry.async_update_entity(power, unit_of_measurement="kW")
    if kept:
        registry.async_update_entity_options(power, "sensor.private", {"suggested_unit_of_measurement": "kW"})
    assert await hass.config_entries.async_setup(world.entry.entry_id)
    await world.plug()
    await world.charge(watts=7123)
    state = hass.states.get(power)
    assert state.attributes["unit_of_measurement"] == (chosen or "W")
    assert float(state.state) == (7.123 if chosen else 7123)
    assert async_rounded_state(hass, power, state) == ("7.123" if chosen else "7123")


async def test_target_is_reached_by_the_precise_charge(hass, world):
    """79.6 % is shown as 80 %, but charging to 80 % goes on."""
    await world.setup(car(), charger())
    await world.plug()
    await world.act("start_charging", charger="A", target_soc=80)
    await world.charge()
    world.set("sensor.one_soc", 79.6, unit_of_measurement="%")
    await world.wait(60)
    assert world.session() and hass.states.get("switch.a").state == "on"
    world.set("sensor.one_soc", 80, unit_of_measurement="%")
    await world.wait(60)
    assert hass.states.get("switch.a").state == "off"


async def test_records_are_rounded_only_when_shown(hass, world):
    m = await world.setup(car(), charger())
    record = {
        "charger_id": world.id("A"), "charger": "A", "car_id": world.id("ONE"), "car": "ONE", "guest": False,
        "start": "2026-12-29T18:00:00+00:00", "end": "2026-12-29T19:00:00+00:00", "end_reason": "stopped",
        "charging_minutes": 44.6, "start_soc": 50.4, "end_soc": 59.6, "target_soc": None,
        "energy_provided": 7.144, "energy_useful": 6.349, "efficiency": 88.9,
    }  # fmt: skip
    m.store.history.extend(dict(record, session_id=str(i)) for i in range(3))
    result = await hass.services.async_call(
        "ev_charging", "get_history", {"charger": "A"}, blocking=True, return_response=True
    )
    shown = result["sessions"][0]
    assert (shown["energy_provided"], shown["energy_useful"], shown["efficiency"]) == (7.1, 6.3, 89)
    assert (shown["start_soc"], shown["end_soc"], shown["charging_minutes"]) == (50, 60, 45)
    # The sum comes from precise values: three times 7.144, not 7.1.
    assert result["summary"]["energy_provided"] == 21.4
    assert result["summary"]["efficiency"] == 89 and result["summary"]["charging_hours"] == 2.2
    assert m.store.history[0]["energy_provided"] == 7.144
