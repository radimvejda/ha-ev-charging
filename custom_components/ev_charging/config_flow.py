# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Setup of the integration, cars, chargers and the load limiter."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from homeassistant.config_entries import (
    SOURCE_RECONFIGURE,
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
    OptionsFlow,
    SubentryFlowResult,
)
from homeassistant.core import callback
from homeassistant.data_entry_flow import Optional as OptionalField
from homeassistant.data_entry_flow import Required as RequiredField
from homeassistant.data_entry_flow import section
from homeassistant.helpers import selector
from homeassistant.helpers.field_visibility import FieldCondition
import voluptuous as vol

from .const import (
    CONF_ENTITIES,
    CONF_LEGACY_ID,
    CONF_LIMIT_ENTITY,
    CONF_LIMIT_INCLUDES_CHARGING,
    CONF_LIMIT_MAX_KW,
    CONF_LIMIT_MODE,
    CONF_LIMIT_RESERVE_KW,
    CONF_POLL_MINUTES,
    CONF_SETTINGS,
    CONF_STATES,
    DEFAULT_IDLE_MINUTES,
    DEFAULT_POLL_MINUTES,
    DEFAULT_RESPONSE_SECONDS,
    DOMAIN,
    HOME_ZONE,
    LIMIT_ENTITY,
    LIMIT_FIXED,
    LIMIT_OFF,
    SUBENTRY_CAR,
    SUBENTRY_CHARGER,
)
from .states import CHARGING, COMPLETE, CONNECTED, DISCONNECTED, guess, vocabulary

CONF_NAME = "name"
BUTTONS = ["button", "input_button", "script"]
STATE_DOMAINS = ["binary_sensor", "sensor", "select", "input_select", "input_boolean"]
NUMBERS = ["sensor", "number", "input_number"]

CAR_ENTITIES = {
    "soc": NUMBERS,
    "plugged_in": STATE_DOMAINS,
    "charging": STATE_DOMAINS,
    "battery_power": NUMBERS,
    "energy_total": NUMBERS,
    "telemetry": ["sensor"],
    "force_poll": BUTTONS,
    "tracker": ["device_tracker", "person"],
    "start_button": BUTTONS,
    "stop_button": BUTTONS,
}
CHARGER_ENTITIES = {
    "switch": ["switch", "input_boolean"],
    "start_button": BUTTONS,
    "stop_button": BUTTONS,
    "connection": STATE_DOMAINS,
    "state": STATE_DOMAINS,
    "power": NUMBERS,
    "energy_total": NUMBERS,
    "current": NUMBERS,
    "voltage": NUMBERS,
    "current_limit": ["number", "input_number"],
}


def _number(low: float, high: float, step: float, unit: str) -> selector.NumberSelector:
    return selector.NumberSelector(
        selector.NumberSelectorConfig(
            min=low, max=high, step=step, unit_of_measurement=unit, mode=selector.NumberSelectorMode.BOX
        )
    )


def _choice(options: list[str], key: str) -> selector.SelectSelector:
    return selector.SelectSelector(
        selector.SelectSelectorConfig(
            options=options, translation_key=key, mode=selector.SelectSelectorMode.DROPDOWN
        )
    )


def _is(field: str, *values: str) -> FieldCondition:
    return {"field": field, "operator": "in", "value": list(values)}


def _unset(field: str) -> FieldCondition:
    return {"field": field, "operator": "not_exists"}


PHASES = _choice(["1", "2", "3"], "phases")
RESPONSE = vol.Required("response_seconds", default=DEFAULT_RESPONSE_SECONDS)
CAR_SETTINGS: dict[Any, Any] = {
    vol.Optional("battery_capacity_kwh"): _number(0, 250, 0.1, "kWh"),
    vol.Required("phases", default="3"): PHASES,
    RESPONSE: _number(10, 1800, 1, "s"),
}
CHARGER_SETTINGS: dict[Any, Any] = {
    vol.Required("phases", default="3"): PHASES,
    RequiredField("max_current", default=16, visible=_unset("current_limit")): _number(6, 80, 1, "A"),
    vol.Required("allow_unknown", default=True): selector.BooleanSelector(),
    vol.Required("zone", default=HOME_ZONE): selector.EntitySelector(
        selector.EntitySelectorConfig(domain="zone")
    ),
    RESPONSE: _number(10, 1800, 1, "s"),
    vol.Required("idle_minutes", default=DEFAULT_IDLE_MINUTES): _number(0, 1440, 1, "min"),
    vol.Required("max_minutes", default=0): _number(0, 5760, 1, "min"),
}


class EVChargingConfigFlow(ConfigFlow, domain=DOMAIN):
    """Create the single entry."""

    VERSION = 2
    MINOR_VERSION = 2

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Confirm the setup."""
        if user_input is not None:
            return self.async_create_entry(title="EV Charging", data={})
        return self.async_show_form(step_id="user")

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Return flow of common options."""
        return EVChargingOptionsFlow()

    @classmethod
    @callback
    def async_get_supported_subentry_types(
        cls, config_entry: ConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        """Cars and chargers are added separately."""
        return {SUBENTRY_CAR: CarFlow, SUBENTRY_CHARGER: ChargerFlow}


class EVChargingOptionsFlow(OptionsFlow):
    """Common options, mainly the load limiter."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Edit options."""
        errors: dict[str, str] = {}
        if user_input is not None:
            mode = user_input[CONF_LIMIT_MODE]
            if mode == LIMIT_FIXED and not user_input.get(CONF_LIMIT_MAX_KW):
                errors[CONF_LIMIT_MAX_KW] = "limit_required"
            elif mode == LIMIT_ENTITY and not user_input.get(CONF_LIMIT_ENTITY):
                errors[CONF_LIMIT_ENTITY] = "entity_required"
            else:
                return self.async_create_entry(data=user_input)
        by_entity = _is(CONF_LIMIT_MODE, LIMIT_ENTITY)
        schema = vol.Schema(
            {
                vol.Required(CONF_LIMIT_MODE, default=LIMIT_OFF): _choice(
                    [LIMIT_OFF, LIMIT_FIXED, LIMIT_ENTITY], "limit_mode"
                ),
                OptionalField(CONF_LIMIT_ENTITY, visible=by_entity): selector.EntitySelector(
                    selector.EntitySelectorConfig(domain=NUMBERS)
                ),
                RequiredField(
                    CONF_LIMIT_INCLUDES_CHARGING, default=True, visible=by_entity
                ): selector.BooleanSelector(),
                RequiredField(CONF_LIMIT_RESERVE_KW, default=0.5, visible=by_entity): _number(
                    0, 50, 0.1, "kW"
                ),
                OptionalField(
                    CONF_LIMIT_MAX_KW, visible=_is(CONF_LIMIT_MODE, LIMIT_FIXED, LIMIT_ENTITY)
                ): _number(0, 200, 0.1, "kW"),
                vol.Required(CONF_POLL_MINUTES, default=DEFAULT_POLL_MINUTES): _number(0, 120, 1, "min"),
            }
        )
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(schema, user_input or self.config_entry.options),
            errors=errors,
        )


class DeviceFlow(ConfigSubentryFlow):
    """Two steps shared by cars and chargers: entities, then meaning of their states."""

    entity_domains: Mapping[str, list[str]]
    settings: Mapping[Any, Any]
    state_keys: Mapping[str, list[str]]
    # Entities that are of no use once another one is selected.
    replaced_by: Mapping[str, str] = {}

    def __init__(self) -> None:
        """Prepare values carried between steps."""
        self._name = ""
        self._entities: dict[str, str] = {}
        self._settings: dict[str, Any] = {}
        self._shown: dict[str, list[str]] = {}

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Add a new device."""
        return await self._step_entities("user", user_input, {})

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Change an existing device; present values are filled in."""
        subentry = self._get_reconfigure_subentry()
        current = {
            CONF_NAME: subentry.title,
            **subentry.data.get(CONF_ENTITIES, {}),
            **subentry.data.get(CONF_SETTINGS, {}),
        }
        current["phases"] = str(current.get("phases", 3))
        return await self._step_entities("reconfigure", user_input, current)

    def _check(self, user_input: dict[str, Any]) -> dict[str, str]:
        return {}

    async def _step_entities(
        self, step_id: str, user_input: dict[str, Any] | None, current: dict[str, Any]
    ) -> SubentryFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            name = user_input[CONF_NAME].strip()
            own_id = self._reconfigure_subentry_id if self.source == SOURCE_RECONFIGURE else None
            if not name:
                errors[CONF_NAME] = "name_required"
            elif any(
                sub.subentry_type == self._subentry_type
                and sub.title.casefold() == name.casefold()
                and sub.subentry_id != own_id
                for sub in self._get_entry().subentries.values()
            ):
                errors[CONF_NAME] = "name_exists"
            else:
                errors = self._check(user_input)
            if not errors:
                self._name = name
                self._entities = {k: user_input[k] for k in self.entity_domains if user_input.get(k)}
                self._settings = {
                    str(key): user_input[str(key)] for key in self.settings if str(key) in user_input
                }
                self._settings["phases"] = int(self._settings["phases"])
                if any(key in self._entities for key in self.state_keys):
                    return await self.async_step_states()
                return self._save({})
        schema = {
            vol.Required(CONF_NAME): selector.TextSelector(),
            **{
                OptionalField(
                    key, visible=_unset(self.replaced_by[key]) if key in self.replaced_by else None
                ): selector.EntitySelector(selector.EntitySelectorConfig(domain=domains))
                for key, domains in self.entity_domains.items()
            },
            **self.settings,
        }
        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(vol.Schema(schema), user_input or current),
            errors=errors,
        )

    async def async_step_states(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Choose what the states of the selected entities mean."""
        errors: dict[str, str] = {}
        if user_input is not None:
            # Every entity has its own section in the form, stored data are flat.
            user_input = {
                f"{key}_{meaning}": user_input.get(key, {}).get(f"{key}_{meaning}", [])
                for key, meanings in self.state_keys.items()
                if key in self._entities
                for meaning in meanings
            }
            if not all(self._separate(user_input, key) for key in self.state_keys if key in self._entities):
                errors["base"] = "state_overlap"
            if not errors:
                return self._save(user_input)

        stored: Mapping[str, Any] = {}
        old_entities: Mapping[str, str] = {}
        if self.source == SOURCE_RECONFIGURE:
            subentry = self._get_reconfigure_subentry()
            stored = subentry.data.get(CONF_STATES, {})
            old_entities = subentry.data.get(CONF_ENTITIES, {})

        schema: dict[Any, Any] = {}
        placeholders: dict[str, str] = {}
        for key, meanings in self.state_keys.items():
            if (entity_id := self._entities.get(key)) is None:
                continue
            state = self.hass.states.get(entity_id)
            placeholders |= {
                f"{key}_name": state.name if state else entity_id,
                f"{key}_state": state.state if state else "?",
            }
            keep = old_entities.get(key) == entity_id
            options, suggested = self._state_options(entity_id, meanings)
            # Shown only; the template editor is the one read-only field with a copy button.
            fields: dict[Any, Any] = {
                vol.Optional(
                    f"{key}_id", description={"suggested_value": entity_id}
                ): selector.TemplateSelector({"read_only": True})
            }
            for meaning in meanings:
                field = f"{key}_{meaning}"
                if user_input is not None:
                    suggested[meaning] = user_input[field]
                elif keep and field in stored:
                    suggested[meaning] = list(stored[field])
                self._shown[field] = suggested[meaning]
                options = sorted({*options, *suggested[meaning]})
            for meaning in meanings:
                marker = vol.Optional(
                    f"{key}_{meaning}", default=[], description={"suggested_value": suggested[meaning]}
                )
                fields[marker] = selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=options,
                        multiple=True,
                        custom_value=True,
                        mode=selector.SelectSelectorMode.DROPDOWN,
                    )
                )
            schema[vol.Required(key)] = section(vol.Schema(fields), {"collapsed": False})
        return self.async_show_form(
            step_id="states",
            data_schema=vol.Schema(schema),
            description_placeholders=placeholders,
            errors=errors,
        )

    def _separate(self, states: dict[str, list[str]], key: str) -> bool:
        """Leave a state only in the field to which it was just added; return False if unclear."""
        fields = [f"{key}_{meaning}" for meaning in self.state_keys[key]]
        clear = True
        for value in {value for field in fields for value in states[field]}:
            holders = [field for field in fields if value in states[field]]
            if len(holders) == 1:
                continue
            added = [field for field in holders if value not in self._shown.get(field, [])]
            if len(added) != 1:
                clear = False
                continue
            for field in holders:
                if field != added[0]:
                    states[field] = [item for item in states[field] if item != value]
        return clear

    def _state_options(self, entity_id: str, meanings: list[str]) -> tuple[list[str], dict[str, list[str]]]:
        """Return known states of an entity and a guess what they mean."""
        if entity_id.split(".", 1)[0] in ("binary_sensor", "input_boolean"):
            active = CONNECTED if CONNECTED in meanings else CHARGING
            defaults = {meaning: [] for meaning in meanings}
            defaults[active] = ["on"]
            if DISCONNECTED in meanings:
                defaults[DISCONNECTED] = ["off"]
            return ["off", "on"], defaults
        state = self.hass.states.get(entity_id)
        raw = state.attributes.get("options") if state else None
        known = [str(value) for value in raw] if isinstance(raw, (list, tuple)) else []
        options = vocabulary(state.state if state else None, known)
        return options, {
            meaning: [value for value in options if self._fits(guess(value), meaning, meanings)]
            for meaning in meanings
        }

    @staticmethod
    def _fits(guessed: str | None, meaning: str, meanings: list[str]) -> bool:
        if guessed == meaning:
            return True
        # Charging and complete also prove a cable; one entity may answer both questions.
        return meaning == CONNECTED and guessed in (CHARGING, COMPLETE) and guessed not in meanings

    def _save(self, states: dict[str, Any]) -> SubentryFlowResult:
        data: dict[str, Any] = {
            CONF_ENTITIES: self._entities,
            CONF_STATES: states,
            CONF_SETTINGS: self._settings,
        }
        if self.source == SOURCE_RECONFIGURE:
            subentry = self._get_reconfigure_subentry()
            if legacy := subentry.data.get(CONF_LEGACY_ID):
                data[CONF_LEGACY_ID] = legacy
            return self.async_update_and_abort(self._get_entry(), subentry, title=self._name, data=data)
        return self.async_create_entry(title=self._name, data=data)


class CarFlow(DeviceFlow):
    """Add or change a car."""

    entity_domains = CAR_ENTITIES
    settings = CAR_SETTINGS
    state_keys = {"plugged_in": [CONNECTED, DISCONNECTED], "charging": [CHARGING]}


class ChargerFlow(DeviceFlow):
    """Add or change a charger."""

    entity_domains = CHARGER_ENTITIES
    settings = CHARGER_SETTINGS
    replaced_by = {"start_button": "switch", "stop_button": "switch"}
    state_keys = {
        "connection": [CONNECTED, DISCONNECTED],
        "state": [CHARGING, COMPLETE],
    }

    def _check(self, user_input: dict[str, Any]) -> dict[str, str]:
        # Without any of these the integration could neither start nor notice charging.
        if not any(user_input.get(key) for key in ("switch", "state", "power", "current")):
            return {"base": "charger_signal_required"}
        return {}
