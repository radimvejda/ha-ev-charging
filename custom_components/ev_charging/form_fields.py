# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Fields of the forms: which entities and settings a car and a charger have."""

from __future__ import annotations

from typing import Any

from homeassistant.data_entry_flow import Optional as OptionalField
from homeassistant.data_entry_flow import Required as RequiredField
from homeassistant.helpers import selector
from homeassistant.helpers.field_visibility import ConditionOperator, FieldCondition
import probatio as vol

from .const import (
    CONF_ACTIVITY,
    CONF_CURRENT_CONTROL,
    CONF_FAULT_RETAIN,
    CONF_INTERVALS,
    CONF_PAUSE_FOR_PHASES,
    CONF_PHASES_CONTROL,
    CONF_SOURCE_DEVICE,
    DEFAULT_IDLE_MINUTES,
    DEFAULT_RESPONSE_SECONDS,
    HOME_ZONE,
)

CONF_NAME = "name"
# What to do after a form is sent
AFTER = "after"
CONTINUE, BACK, DELETE = "continue", "back", "delete"
GUEST_SETTING = "allow_unknown"
BUTTONS = ["button", "input_button", "script"]
# Some devices start to send live data when a switch is turned on.
REFRESH = [*BUTTONS, "switch"]
STATE_DOMAINS = ["binary_sensor", "sensor", "select", "input_select", "input_boolean"]
NUMBERS = ["sensor", "number", "input_number"]

CAR_ENTITIES = {
    "soc": NUMBERS,
    "plugged_in": STATE_DOMAINS,
    "charging": STATE_DOMAINS,
    "fault": STATE_DOMAINS,
    "battery_power": NUMBERS,
    "energy_total": NUMBERS,
    "telemetry": ["sensor"],
    "force_poll": BUTTONS,
    "tracker": ["device_tracker", "person"],
    "start_button": BUTTONS,
    "stop_button": BUTTONS,
    "battery_capacity": NUMBERS,
}
CHARGER_ENTITIES = {
    "switch": ["switch", "input_boolean"],
    "start_button": BUTTONS,
    "stop_button": BUTTONS,
    "connection": STATE_DOMAINS,
    "state": STATE_DOMAINS,
    "fault": STATE_DOMAINS,
    "power": NUMBERS,
    "energy_total": NUMBERS,
    "current": NUMBERS,
    "voltage": NUMBERS,
    "force_poll": REFRESH,
    "current_limit": NUMBERS,
    "phases": [*NUMBERS, "select", "input_select", "switch", "input_boolean", "binary_sensor"],
}


def number_field(low: float, high: float, step: float, unit: str) -> selector.NumberSelector:
    """Return a field for a number with a unit."""
    return selector.NumberSelector(
        selector.NumberSelectorConfig(
            min=low, max=high, step=step, unit_of_measurement=unit, mode=selector.NumberSelectorMode.BOX
        )
    )


def choice_field(options: list[str], key: str) -> selector.SelectSelector:
    """Return a field with a list of choices."""
    return selector.SelectSelector(
        selector.SelectSelectorConfig(
            options=options, translation_key=key, mode=selector.SelectSelectorMode.DROPDOWN
        )
    )


def after_field(*, delete: bool = False) -> dict[Any, Any]:
    """Return a field that leads back without a change. Home Assistant offers only one button in a form."""
    return {
        vol.Required(AFTER, default=CONTINUE): selector.SelectSelector(
            selector.SelectSelectorConfig(
                options=[CONTINUE, BACK, *([DELETE] if delete else [])],
                translation_key=AFTER,
                mode=selector.SelectSelectorMode.LIST,
            )
        )
    }


class _EntityOrValue(selector.ChooseSelector):
    """An entity, or an entered value, in one field."""

    def starting_with(self, choice: str) -> _EntityOrValue:
        """Return the same field with another choice in the first place.

        The form fills the present value always in the first choice, whatever the value is.
        """
        choices = self.config["choices"]
        return _EntityOrValue({**self.config, "choices": {choice: choices[choice], **choices}})

    def __call__(self, data: Any) -> Any:
        """Return the selected one; None when it was left empty."""
        if isinstance(data, dict) and data.get(data.get("active_choice", "")) in (None, ""):
            return None
        return super().__call__(data)


def entity_or(domains: list[str], value: selector.Selector) -> _EntityOrValue:
    """Return a field for an entity, or for a value entered in another field."""
    return _EntityOrValue(
        selector.ChooseSelectorConfig(
            # Written as plain configuration, instances are not accepted when a value is checked.
            choices={
                "fixed": {"selector": value.serialize()["selector"]},
                "entity": {"selector": {"entity": {"domain": domains}}},
            },
            translation_key="entity_or_value",
        )
    )


def is_binary(entity_id: str) -> bool:
    """Return whether an entity can be only on or off."""
    return entity_id.split(".", 1)[0] in ("binary_sensor", "input_boolean", "switch")


def is_entity(value: Any) -> bool:
    """Return whether a value of a field is an entity."""
    return isinstance(value, str) and "." in value


def when(field: str, *values: str) -> FieldCondition:
    """Return a condition: another field has one of the values."""
    return {"field": field, "operator": ConditionOperator.IN, "value": list(values)}


def when_unset(field: str) -> FieldCondition:
    """Return a condition: another field is empty."""
    return {"field": field, "operator": ConditionOperator.NOT_EXISTS}


DEFAULT_CURRENT = 16
PHASE_COUNTS = ["1", "2", "3"]
# A charger is wired to one phase or to three; only some cars charge from two.
CHARGER_PHASE_COUNTS = ["1", "3"]
# Domains that Home Assistant can change
CONTROLS = {
    CONF_CURRENT_CONTROL: ("current_limit", ["number", "input_number"]),
    CONF_PHASES_CONTROL: (
        "phases",
        ["number", "input_number", "select", "input_select", "switch", "input_boolean"],
    ),
}
SOURCE_DEVICE = {OptionalField(CONF_SOURCE_DEVICE): selector.DeviceSelector()}
PHASES = choice_field(PHASE_COUNTS, "phases")
CAPACITY_WHEN_NEW = "battery_capacity_kwh"
RETAIN = RequiredField(
    CONF_FAULT_RETAIN, default=False, visible={"field": "fault", "operator": ConditionOperator.EXISTS}
)
RESPONSE = vol.Required("response_seconds", default=DEFAULT_RESPONSE_SECONDS)
ON_OFF = ["binary_sensor", "input_boolean", "switch", "schedule"]
# A car in use; a lock counts when it is unlocked.
ACTIVITY = ["binary_sensor", "input_boolean", "switch", "lock"]
# Besides numbers, also a time such as 00:30
DURATIONS = [*NUMBERS, "input_datetime", "time"]


def intervals_field(situations: list[str]) -> selector.ObjectSelector:
    """Return a list with a button that adds a row. Rows can be moved, and the first one that applies decides.

    A row shows the chosen situation as it is, without a translation, so the names themselves are the choices.
    """

    def entity(domains: list[str]) -> selector.ObjectSelectorField:
        return {"selector": selector.EntitySelector(selector.EntitySelectorConfig(domain=domains))}

    return selector.ObjectSelector(
        selector.ObjectSelectorConfig(
            multiple=True,
            translation_key="intervals",
            fields={
                "situation": {
                    "required": True,
                    "selector": selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=situations, mode=selector.SelectSelectorMode.DROPDOWN
                        )
                    ),
                },
                "minutes": {"selector": number_field(0, 1440, 1, "min")},
                "minutes_entity": entity(DURATIONS),
                # The last one, because a narrow screen cuts off the end of a row
                "entity": entity(ON_OFF),
            },
        )
    )


CAR_SETTINGS: dict[Any, Any] = {
    OptionalField(CONF_ACTIVITY): selector.EntitySelector(
        selector.EntitySelectorConfig(domain=ACTIVITY, multiple=True)
    ),
    OptionalField(
        CONF_INTERVALS, visible={"field": "force_poll", "operator": ConditionOperator.EXISTS}
    ): intervals_field([]),
    vol.Optional("battery_capacity"): entity_or(
        CAR_ENTITIES["battery_capacity"], number_field(1, 250, 0.1, "kWh")
    ),
    vol.Optional(CAPACITY_WHEN_NEW): number_field(1, 250, 0.1, "kWh"),
    RETAIN: selector.BooleanSelector(),
    **SOURCE_DEVICE,
    vol.Required("phases", default="3"): PHASES,
    vol.Optional("max_power_kw"): number_field(1, 50, 0.1, "kW"),
    vol.Optional("max_current"): number_field(6, 80, 1, "A"),
    vol.Required(CONF_PAUSE_FOR_PHASES, default=True): selector.BooleanSelector(),
    RESPONSE: number_field(10, 1800, 1, "s"),
}
CHARGER_SETTINGS: dict[Any, Any] = {
    RETAIN: selector.BooleanSelector(),
    vol.Required("current_limit", default=DEFAULT_CURRENT): entity_or(
        CHARGER_ENTITIES["current_limit"], number_field(6, 80, 1, "A")
    ),
    vol.Required(CONF_CURRENT_CONTROL, default=False): selector.BooleanSelector(),
    vol.Required("phases", default="3"): entity_or(
        CHARGER_ENTITIES["phases"], choice_field(CHARGER_PHASE_COUNTS, "phases")
    ),
    vol.Required(CONF_PHASES_CONTROL, default=False): selector.BooleanSelector(),
    vol.Required(CONF_PAUSE_FOR_PHASES, default=True): selector.BooleanSelector(),
    **SOURCE_DEVICE,
    vol.Required(GUEST_SETTING, default=True): selector.BooleanSelector(),
    vol.Required("zone", default=HOME_ZONE): selector.EntitySelector(
        selector.EntitySelectorConfig(domain="zone")
    ),
    RESPONSE: number_field(10, 1800, 1, "s"),
    vol.Required("idle_minutes", default=DEFAULT_IDLE_MINUTES): number_field(0, 1440, 1, "min"),
    vol.Required("max_minutes", default=0): number_field(0, 5760, 1, "min"),
}
