# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Present values of entities as text for the forms.

A form does not tell the language of its user, so the language of the system is used, as for names of entities.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
import re

from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.components.sensor import SensorDeviceClass, async_rounded_state
from homeassistant.const import (
    ATTR_DEVICE_CLASS,
    ATTR_UNIT_OF_MEASUREMENT,
    PERCENTAGE,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    UnitOfEnergy,
    UnitOfPower,
)
from homeassistant.core import HomeAssistant, State, split_entity_id
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.translation import async_get_translations, async_translate_state
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import EnergyConverter, PowerConverter

from .const import DOMAIN

BUTTONS = ("button", "input_button")


async def async_texts(hass: HomeAssistant, category: str) -> dict[str, str]:
    """Return texts of the integration without the common prefix."""
    prefix = f"component.{DOMAIN}.{category}."
    texts = await async_get_translations(hass, hass.config.language, category, [DOMAIN])
    return {key.removeprefix(prefix): text for key, text in texts.items()}


async def async_values(
    hass: HomeAssistant, keys: Iterable[str], entities: Mapping[str, str], *, bare: bool = False
) -> dict[str, str]:
    """Return a sentence about the present value of every field, or the value alone; empty where nothing is selected."""
    texts = await async_texts(hass, "common")
    if bare:
        texts["value"] = "{value}"
    return {
        key: _sentence(hass, entity_id, texts)
        # A switch used only to refresh data has no state that would mean anything.
        if (entity_id := entities.get(key)) and not (key == "force_poll" and entity_id.startswith("switch."))
        else ""
        for key in keys
    }


def _sentence(hass: HomeAssistant, entity_id: str, texts: Mapping[str, str]) -> str:
    if (state := hass.states.get(entity_id)) is None:
        return texts["value_missing"]
    if state.state == STATE_UNAVAILABLE:
        return texts["value_unavailable"]
    if state.domain == "script" or (state.domain in BUTTONS and state.state == STATE_UNKNOWN):
        return ""  # there is no value to compare
    if state.state == STATE_UNKNOWN:
        return texts["value_unknown"]
    text = texts["value_pressed" if state.domain in BUTTONS else "value"]
    # The form shows Markdown, a state such as not_home must stay as it is.
    return text.replace("{value}", re.sub(r"([\\`*_\[\]<>#|~])", r"\\\1", _value(hass, state)))


def _value(hass: HomeAssistant, state: State) -> str:
    """Return a state the way Home Assistant shows it."""
    czech = hass.config.language == "cs"
    device_class = state.attributes.get(ATTR_DEVICE_CLASS)
    if state.domain in BUTTONS or device_class == SensorDeviceClass.TIMESTAMP:
        if (at := dt_util.parse_datetime(state.state)) is None:
            return state.state
        at = dt_util.as_local(at)
        return f"{at.day}. {at.month}. {at:%Y %H:%M}" if czech else f"{at:%Y-%m-%d %H:%M}"
    try:
        number = float(state.state)
    except ValueError:
        entry = er.async_get(hass).async_get(state.entity_id)
        return async_translate_state(
            hass,
            state.state,
            split_entity_id(state.entity_id)[0],
            entry.platform if entry else None,
            entry.translation_key if entry else None,
            device_class,
        )
    unit = state.attributes.get(ATTR_UNIT_OF_MEASUREMENT)
    # Entities have various units; these are shown in the ones used by the sensors of the integration.
    if unit in PowerConverter.VALID_UNITS:
        number, unit = PowerConverter.convert(number, unit, UnitOfPower.WATT), UnitOfPower.WATT
        value = f"{number:.0f}"
    elif unit in EnergyConverter.VALID_UNITS:
        number = EnergyConverter.convert(number, unit, UnitOfEnergy.KILO_WATT_HOUR)
        value, unit = f"{number:.1f}", UnitOfEnergy.KILO_WATT_HOUR
    elif unit == PERCENTAGE:
        value = f"{number:.0f}"
    elif state.domain == SENSOR_DOMAIN:
        value = async_rounded_state(hass, state.entity_id, state)
    else:
        value = state.state
    if czech:
        value = value.replace(".", ",")
    if not unit:
        return value
    return f"{value}{unit}" if unit == PERCENTAGE and not czech else f"{value} {unit}"
