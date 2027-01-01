# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Present values of the selected entities in the forms."""

import pytest

from custom_components.ev_charging.form_fields import CAR_ENTITIES, CHARGER_ENTITIES

from .conftest import car, charger, filled, open_form


async def _open(hass, world, kind, name=None):
    context = {"source": "user"}
    if name:
        context = {"source": "reconfigure", "subentry_id": world.id(name)}
    return await open_form(hass.config_entries.subentries, (world.entry.entry_id, kind), context=context)


@pytest.mark.parametrize("language", ["en", "cs"])
async def test_values_below_fields(hass, world, language):
    await world.setup(car(), charger())
    await hass.config.async_update(language=language)
    world.set("sensor.one_soc", 64.4, unit_of_measurement="%")
    world.set("sensor.one_time", "2026-12-29T18:05:00+00:00", device_class="timestamp")
    world.set("binary_sensor.one_charging", "unavailable")
    world.set("binary_sensor.one_fault", "unknown")
    world.set("button.one_poll", "unknown")
    hass.states.async_remove("sensor.one_power")
    values = (await _open(hass, world, "car", "ONE"))["description_placeholders"]
    assert set(values) == {f"{key}_value" for key in CAR_ENTITIES}
    czech = language == "cs"
    assert values["soc_value"] == ("Aktuální hodnota: 64 %\n\n" if czech else "Current value: 64%\n\n")
    assert ("29. 12. 2026" if czech else "2026-12-29") in values["telemetry_value"]
    assert ("nedostupná" if czech else "unavailable") in values["charging_value"]
    assert ("není známá" if czech else "not known") in values["fault_value"]
    assert ("není" if czech else "is not in") in values["battery_power_value"]
    # Nothing selected, and a button that was never pressed
    assert values["tracker_value"] == values["force_poll_value"] == ""

    world.set("sensor.a_state", "not_*_known")
    # Units are the same as at the sensors of the integration.
    world.set("sensor.a_power", 7.1234, unit_of_measurement="kW", device_class="power")
    world.set("sensor.a_energy", 12345, unit_of_measurement="Wh", device_class="energy")
    values = (await _open(hass, world, "charger", "A"))["description_placeholders"]
    assert set(values) == {f"{key}_value" for key in CHARGER_ENTITIES}
    assert values["power_value"].strip().endswith(": 7123 W")
    assert values["energy_total_value"].strip().endswith("12,3 kWh" if czech else "12.3 kWh")
    assert values["current_limit_value"].strip().endswith(": 16")
    assert r"not\_\*\_known" in values["connection_value"]


async def test_values_of_new_device_are_in_next_step(hass, world):
    await world.setup()
    result = await _open(hass, world, "car")
    assert set(result["description_placeholders"].values()) == {""}
    world.set("sensor.one_soc", 64, unit_of_measurement="%")
    data = {"name": "X", "phases": "3", "response_seconds": 180, "soc": "sensor.one_soc"}
    data["plugged_in"] = "binary_sensor.one_plug"
    result = await hass.config_entries.subentries.async_configure(result["flow_id"], filled("car", **data))
    assert result["step_id"] == "states"
    assert result["description_placeholders"]["values"] == "\n\n- **State of charge:** 64%"


async def test_buttons_are_left_out_of_next_step(hass, world):
    """A time of the last press tells nothing, unlike the time of the last telemetry."""
    await world.setup(car(), charger())
    world.set("button.one_poll", "2026-12-29T18:05:00+00:00")
    world.set("sensor.one_time", "2026-12-29T18:00:00+00:00", device_class="timestamp")
    flow = await _open(hass, world, "car", "ONE")
    entities = world.entry.subentries[world.id("ONE")].data["entities"]
    result = await hass.config_entries.subentries.async_configure(
        flow["flow_id"], filled("car", name="ONE", phases="3", **entities)
    )
    values = result["description_placeholders"]["values"]
    assert "**Time of last telemetry:**" in values and "2026-12-29" in values
    assert "efresh" not in values and "orce" not in values and values.count("2026-12-29") == 1
