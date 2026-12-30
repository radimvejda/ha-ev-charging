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
from homeassistant.const import ATTR_UNIT_OF_MEASUREMENT, PERCENTAGE
from homeassistant.core import callback
from homeassistant.data_entry_flow import Optional as OptionalField
from homeassistant.data_entry_flow import Required as RequiredField
from homeassistant.data_entry_flow import section
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import selector
from homeassistant.helpers.field_visibility import FieldCondition
from homeassistant.util.unit_conversion import EnergyConverter
import voluptuous as vol

from .const import (
    CONF_ALLOW_GUEST,
    CONF_CURRENT_CONTROL,
    CONF_ENTITIES,
    CONF_FAULT_RETAIN,
    CONF_GUEST_PAUSE_FOR_PHASES,
    CONF_LEGACY_ID,
    CONF_LIMIT_ENTITY,
    CONF_LIMIT_INCLUDES_CHARGING,
    CONF_LIMIT_MAX_KW,
    CONF_LIMIT_MODE,
    CONF_LIMIT_RESERVE_KW,
    CONF_NOTIFY,
    CONF_PAUSE_FOR_PHASES,
    CONF_PHASES_CONTROL,
    CONF_POLL_MINUTES,
    CONF_SESSION_AT,
    CONF_SETTINGS,
    CONF_SOURCE_DEVICE,
    CONF_STATES,
    DEFAULT_IDLE_MINUTES,
    DEFAULT_POLL_MINUTES,
    DEFAULT_RESPONSE_SECONDS,
    DOMAIN,
    HOME_ZONE,
    LIMIT_ENTITY,
    LIMIT_FIXED,
    LIMIT_OFF,
    NOTIFY_ENABLED,
    NOTIFY_END,
    NOTIFY_EVENTS,
    NOTIFY_EXTERNAL,
    NOTIFY_FAULT,
    NOTIFY_PANEL,
    NOTIFY_SESSION_INFO,
    NOTIFY_START,
    NOTIFY_STOP_REQUIRED,
    NOTIFY_TARGETS,
    SESSION_AT_BOTH,
    SESSION_AT_CAR,
    SESSION_AT_CHARGER,
    SUBENTRY_CAR,
    SUBENTRY_CHARGER,
)
from .form_sections import (
    CAR_SECTIONS,
    CHARGER_SECTIONS,
    OPTION_SECTIONS,
    arrange,
    flatten,
    section_errors,
    section_of,
)
from .links import is_own, main_device
from .models import guests_allowed
from .preview import async_texts, async_values
from .states import (
    CHARGING,
    COMPLETE,
    CONNECTED,
    DISCONNECTED,
    FAULT,
    IGNORED,
    NO_FAULT,
    NOT_CHARGING,
    OTHER,
    guess,
    guess_phases,
    is_fault,
    vocabulary,
)

CONF_NAME = "name"
GUEST_SETTING = "allow_unknown"
BUTTONS = ["button", "input_button", "script"]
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
    "current_limit": NUMBERS,
    "phases": [*NUMBERS, "select", "input_select", "switch", "input_boolean", "binary_sensor"],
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


def _entity_or(domains: list[str], value: selector.Selector) -> _EntityOrValue:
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


def _is_binary(entity_id: str) -> bool:
    return entity_id.split(".", 1)[0] in ("binary_sensor", "input_boolean", "switch")


def _is_entity(value: Any) -> bool:
    return isinstance(value, str) and "." in value


def _is(field: str, *values: str) -> FieldCondition:
    return {"field": field, "operator": "in", "value": list(values)}


def _unset(field: str) -> FieldCondition:
    return {"field": field, "operator": "not_exists"}


DEFAULT_CURRENT = 16
PHASE_COUNTS = ["1", "2", "3"]
# Domains that Home Assistant can change
CONTROLS = {
    CONF_CURRENT_CONTROL: ("current_limit", ["number", "input_number"]),
    CONF_PHASES_CONTROL: (
        "phases",
        ["number", "input_number", "select", "input_select", "switch", "input_boolean"],
    ),
}
SOURCE_DEVICE = {OptionalField(CONF_SOURCE_DEVICE): selector.DeviceSelector()}
PHASES = _choice(PHASE_COUNTS, "phases")
CAPACITY_WHEN_NEW = "battery_capacity_kwh"
RETAIN = RequiredField(CONF_FAULT_RETAIN, default=False, visible={"field": "fault", "operator": "exists"})
RESPONSE = vol.Required("response_seconds", default=DEFAULT_RESPONSE_SECONDS)
CAR_SETTINGS: dict[Any, Any] = {
    vol.Optional("battery_capacity"): _entity_or(
        CAR_ENTITIES["battery_capacity"], _number(1, 250, 0.1, "kWh")
    ),
    vol.Optional(CAPACITY_WHEN_NEW): _number(1, 250, 0.1, "kWh"),
    RETAIN: selector.BooleanSelector(),
    **SOURCE_DEVICE,
    vol.Required("phases", default="3"): PHASES,
    vol.Optional("max_power_kw"): _number(1, 50, 0.1, "kW"),
    vol.Optional("max_current"): _number(6, 80, 1, "A"),
    vol.Required(CONF_PAUSE_FOR_PHASES, default=True): selector.BooleanSelector(),
    RESPONSE: _number(10, 1800, 1, "s"),
}
CHARGER_SETTINGS: dict[Any, Any] = {
    RETAIN: selector.BooleanSelector(),
    vol.Required("current_limit", default=DEFAULT_CURRENT): _entity_or(
        CHARGER_ENTITIES["current_limit"], _number(6, 80, 1, "A")
    ),
    vol.Required(CONF_CURRENT_CONTROL, default=False): selector.BooleanSelector(),
    vol.Required("phases", default="3"): _entity_or(CHARGER_ENTITIES["phases"], PHASES),
    vol.Required(CONF_PHASES_CONTROL, default=False): selector.BooleanSelector(),
    vol.Required(CONF_PAUSE_FOR_PHASES, default=True): selector.BooleanSelector(),
    **SOURCE_DEVICE,
    vol.Required(GUEST_SETTING, default=True): selector.BooleanSelector(),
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
    MINOR_VERSION = 4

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
            user_input = flatten(OPTION_SECTIONS, user_input)
            mode = user_input[CONF_LIMIT_MODE]
            if mode == LIMIT_FIXED and not user_input.get(CONF_LIMIT_MAX_KW):
                errors[CONF_LIMIT_MAX_KW] = "limit_required"
            elif mode == LIMIT_ENTITY and not user_input.get(CONF_LIMIT_ENTITY):
                errors[CONF_LIMIT_ENTITY] = "entity_required"
            elif (notify := user_input[CONF_NOTIFY])[NOTIFY_ENABLED]:
                if not notify.get(NOTIFY_TARGETS) and not notify.get(NOTIFY_PANEL):
                    errors[CONF_NOTIFY] = "recipient_required"
            else:
                # Turning notifications off does not forget how they were set.
                notify = {**self.config_entry.options.get(CONF_NOTIFY, {}), NOTIFY_ENABLED: False}
                user_input = {**user_input, CONF_NOTIFY: notify}
            if not errors:
                return self.async_create_entry(data=user_input)
        by_entity = _is(CONF_LIMIT_MODE, LIMIT_ENTITY)
        enabled: FieldCondition = {"field": NOTIFY_ENABLED, "value": True}
        notify_schema = vol.Schema(
            {
                vol.Required(NOTIFY_ENABLED, default=False): selector.BooleanSelector(),
                OptionalField(NOTIFY_TARGETS, default=[], visible=enabled): selector.EntitySelector(
                    selector.EntitySelectorConfig(domain="notify", multiple=True)
                ),
                RequiredField(NOTIFY_PANEL, default=False, visible=enabled): selector.BooleanSelector(),
                RequiredField(
                    NOTIFY_EVENTS, default=[NOTIFY_FAULT, NOTIFY_STOP_REQUIRED], visible=enabled
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=[
                            NOTIFY_FAULT,
                            NOTIFY_START,
                            NOTIFY_EXTERNAL,
                            NOTIFY_END,
                            NOTIFY_STOP_REQUIRED,
                        ],
                        multiple=True,
                        translation_key="notify_events",
                        mode=selector.SelectSelectorMode.LIST,
                    )
                ),
                RequiredField(NOTIFY_SESSION_INFO, default=True, visible=enabled): selector.BooleanSelector(),
            }
        )
        errors = section_errors(OPTION_SECTIONS, errors)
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
                vol.Required(CONF_ALLOW_GUEST, default=guests_allowed(self.config_entry)): (
                    selector.BooleanSelector()
                ),
                RequiredField(
                    CONF_GUEST_PAUSE_FOR_PHASES,
                    default=True,
                    visible={"field": CONF_ALLOW_GUEST, "value": True},
                ): selector.BooleanSelector(),
                vol.Required(CONF_SESSION_AT, default=SESSION_AT_CAR): _choice(
                    [SESSION_AT_CAR, SESSION_AT_CHARGER, SESSION_AT_BOTH], "session_at"
                ),
                vol.Required(CONF_NOTIFY): section(notify_schema, {"collapsed": CONF_NOTIFY not in errors}),
            }
        )
        filled = self.add_suggested_values_to_schema(schema, user_input or self.config_entry.options)
        fields = arrange(OPTION_SECTIONS, filled.schema, {"limit", *errors})
        # Notifications have been a section of their own from the beginning and stay the last one.
        fields |= {key: fields.pop(key) for key in list(fields) if key == CONF_NOTIFY}
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(fields),
            errors=errors,
        )


class DeviceFlow(ConfigSubentryFlow):
    """Two steps shared by cars and chargers: entities, then meaning of their states."""

    entity_domains: Mapping[str, list[str]]
    settings: Mapping[Any, Any]
    state_keys: Mapping[str, list[str]]
    sections: Mapping[str, list[str]]
    expanded: tuple[str, ...]
    # Entities that are of no use once another one is selected.
    replaced_by: Mapping[str, str] = {}
    # Fields with an entity or a value, and the setting in which the value is stored.
    entity_or_value: Mapping[str, str] = {}
    # Those of them that may stay empty
    optional: tuple[str, ...] = ()

    def __init__(self) -> None:
        """Prepare values carried between steps."""
        self._name = ""
        self._entities: dict[str, str] = {}
        self._settings: dict[str, Any] = {}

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
        for key, setting in self.entity_or_value.items():
            if not _is_entity(current.get(key)) and current.get(setting):
                current[key] = current[setting]
        if "current_limit" in self.entity_or_value:
            # Older settings may have neither; this value is used then.
            current.setdefault("current_limit", DEFAULT_CURRENT)
        if not _is_entity(current.get("phases")):
            current["phases"] = str(current.get("phases", 3))
        chosen = current.get(CONF_SOURCE_DEVICE)
        # An empty value means that the user does not want any.
        if chosen is None or (chosen and main_device(self.hass, chosen) is None):
            current[CONF_SOURCE_DEVICE] = self._device_of(subentry.data.get(CONF_ENTITIES, {}))
        if not current[CONF_SOURCE_DEVICE]:
            del current[CONF_SOURCE_DEVICE]
        return await self._step_entities("reconfigure", user_input, current)

    def _check(self, user_input: dict[str, Any]) -> dict[str, str]:
        return {}

    def _device_of(self, selected: Mapping[str, str]) -> str | None:
        """Return the device that most of the entities belong to, the first one of equals."""
        entities = er.async_get(self.hass)
        devices = [
            entity.device_id
            for entity_id in selected.values()
            if (entity := entities.async_get(entity_id)) and entity.device_id and entity.platform != DOMAIN
        ]
        return max(devices, key=devices.count, default=None)

    def _check_source(self, device_id: str | None) -> dict[str, str]:
        """Refuse a device that cannot be connected."""
        if (device := main_device(self.hass, device_id)) is None:
            return {}
        if is_own(device):
            return {CONF_SOURCE_DEVICE: "own_device"}
        own_id = self._reconfigure_subentry_id if self.source == SOURCE_RECONFIGURE else None
        used = {
            other.id
            for sub in self._get_entry().subentries.values()
            if sub.subentry_id != own_id
            and (other := main_device(self.hass, sub.data.get(CONF_SETTINGS, {}).get(CONF_SOURCE_DEVICE)))
        }
        return {CONF_SOURCE_DEVICE: "device_used"} if device.id in used else {}

    async def _step_entities(
        self, step_id: str, user_input: dict[str, Any] | None, current: dict[str, Any]
    ) -> SubentryFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            user_input = flatten(self.sections, user_input)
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
            elif empty := [
                key
                for key in self.entity_or_value
                if key not in self.optional and user_input.get(key) is None
            ]:
                errors = dict.fromkeys(empty, "value_required")
            else:
                errors = self._check(user_input) or self._check_source(user_input.get(CONF_SOURCE_DEVICE))
            if not errors:
                self._name = name
                self._entities = self._selected(user_input)
                self._settings = {
                    self.entity_or_value.get(str(key), str(key)): user_input[str(key)]
                    for key in self.settings
                    if user_input.get(str(key)) is not None and str(key) not in self._entities
                }
                if self.source == SOURCE_RECONFIGURE:
                    self._settings.setdefault(CONF_SOURCE_DEVICE, "")
                if self.source == SOURCE_RECONFIGURE and not guests_allowed(self._get_entry()):
                    # The field is hidden, but the choice comes back together with guests.
                    old = self._get_reconfigure_subentry().data.get(CONF_SETTINGS, {})
                    self._settings |= {k: v for k, v in old.items() if k == GUEST_SETTING}
                if self.source == SOURCE_RECONFIGURE and self._unit_unknown():
                    # It may be in percent, so the capacity it is a share of is kept.
                    old = self._get_reconfigure_subentry().data.get(CONF_SETTINGS, {})
                    self._settings |= {k: v for k, v in old.items() if k == CAPACITY_WHEN_NEW}
                if "phases" in self._settings:
                    self._settings["phases"] = int(self._settings["phases"])
                if self._with_states():
                    return await self.async_step_states()
                return self._save({})
        filled = user_input or current
        in_entity = [key for key in self.entity_or_value if _is_entity(filled.get(key))]
        schema = {
            vol.Required(CONF_NAME): selector.TextSelector(),
            **{
                OptionalField(
                    key, visible=_unset(self.replaced_by[key]) if key in self.replaced_by else None
                ): selector.EntitySelector(selector.EntitySelectorConfig(domain=domains))
                for key, domains in self.entity_domains.items()
                if key not in self.entity_or_value
            },
            **{
                key: value.starting_with("entity") if str(key) in in_entity else value
                for key, value in self.settings.items()
                if self._offers(str(key), filled)
            },
        }
        values = await async_values(self.hass, self.entity_domains, self._selected(filled))
        expanded = {*self.expanded, *section_errors(self.sections, errors)}
        if "base" in errors:
            expanded.update(self.sections)
        fields = self.add_suggested_values_to_schema(vol.Schema(schema), filled).schema
        return self.async_show_form(
            step_id=step_id,
            data_schema=vol.Schema(arrange(self.sections, fields, expanded)),
            # Each stands before the help of its field, as a paragraph of its own.
            description_placeholders={
                f"{key}_value": f"{text}\n\n" if text else "" for key, text in values.items()
            },
            errors=section_errors(self.sections, errors),
        )

    def _unit_unknown(self) -> bool:
        """Return whether the entity with the capacity of the battery is not available now."""
        entity_id = self._entities.get("battery_capacity")
        state = self.hass.states.get(entity_id) if entity_id else None
        return bool(entity_id) and (state is None or not state.attributes.get(ATTR_UNIT_OF_MEASUREMENT))

    def _offers(self, key: str, values: Mapping[str, Any]) -> bool:
        """Return whether a setting belongs to the form."""
        return key != GUEST_SETTING or guests_allowed(self._get_entry())

    def _selected(self, values: Mapping[str, Any]) -> dict[str, str]:
        """Return entities from values of the form."""
        return {
            key: value
            for key in self.entity_domains
            if (value := values.get(key)) and (key not in self.entity_or_value or _is_entity(value))
        }

    def _with_states(self) -> dict[str, list[str]]:
        """Return selected entities whose states need a meaning, with what they can mean."""
        return {
            key: meanings
            for key, meanings in self.state_keys.items()
            if key in self._entities and not (key == "phases" and self._numeric(self._entities[key]))
        }

    def _numeric(self, entity_id: str) -> bool:
        """Return whether an entity reports a number, which needs no explanation."""
        if entity_id.split(".", 1)[0] in ("number", "input_number"):
            return True
        state = self.hass.states.get(entity_id)
        if state is None or not entity_id.startswith("sensor.") or state.attributes.get("options"):
            return False
        try:
            float(state.state)
        except ValueError:
            return False
        return True

    def _check_states(self, states: Mapping[str, list[str]]) -> str | None:
        """Return an error in chosen meanings."""
        if "fault" in self._entities and not (states[f"fault_{FAULT}"] or states.get(f"fault_{OTHER}")):
            return "fault_required"
        return None

    async def _other_values(self) -> str:
        """Return present values of the entities that have no section in the second step."""
        # When a button was last pressed tells nothing about the car or the charger.
        others = [
            key
            for key in self._entities
            if key not in self._with_states() and self.entity_domains[key] != BUTTONS
        ]
        values = await async_values(self.hass, others, self._entities, bare=True)
        labels = await async_texts(self.hass, "config_subentries")
        step = f"{self._subentry_type}.step.user.sections"
        lines = [
            f"- **{labels[f'{step}.{section_of(self.sections, key)}.data.{key}']}:** {text}"
            for key, text in values.items()
            if text
        ]
        return "\n\n" + "\n".join(lines) if lines else ""

    async def async_step_states(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Choose what the states of the selected entities mean, every state just once."""
        errors: dict[str, str] = {}
        parts = self._state_parts()
        chosen = self._suggested_meanings(parts)
        if user_input is not None:
            added = False
            for name, keys in parts.items():
                sent = dict(user_input.get(name, {}))
                sent.pop(f"{name}_id", None)
                typed = [text for value in sent.pop(f"{name}_add", []) if (text := value.strip())]
                chosen[name] |= sent
                for value in typed:
                    if value not in chosen[name]:
                        added = True
                        chosen[name][value] = self._guess_meaning(self._entities[keys[0]], keys, value)
            states = self._stored_states(parts, chosen)
            if added:
                pass  # shown again, so that the meaning of the added states can be chosen
            elif error := self._check_states(states):
                errors["base"] = error
            else:
                return self._save(states)

        schema: dict[Any, Any] = {}
        placeholders = {"values": await self._other_values()}
        for name, keys in parts.items():
            entity_id = self._entities[keys[0]]
            state = self.hass.states.get(entity_id)
            placeholders |= {
                f"{name}_name": state.name if state else entity_id,
                f"{name}_state": state.state if state else "?",
            }
            # Shown only, never stored.
            part: dict[Any, Any] = {
                vol.Optional(f"{name}_id"): selector.ConstantSelector(
                    selector.ConstantSelectorConfig(value=entity_id)
                )
            }
            other = f"{name}_other"
            meanings = [*self._meanings(keys), self._neutral(keys)]
            for value in sorted(set(chosen[name]) - {other}):
                part[vol.Required(value, default=chosen[name][value])] = _choice(meanings, "state_meaning")
            if not _is_binary(entity_id):
                if other in chosen[name]:
                    rest = DISCONNECTED if self._cable(keys) else FAULT
                    part[vol.Required(other, default=chosen[name][other])] = _choice(
                        [rest, self._neutral(keys)], "state_meaning"
                    )
                part[vol.Optional(f"{name}_add")] = selector.TextSelector(
                    selector.TextSelectorConfig(multiple=True)
                )
            schema[vol.Required(name)] = section(vol.Schema(part), {"collapsed": False})
        return self.async_show_form(
            step_id="states",
            data_schema=vol.Schema(schema),
            description_placeholders=placeholders,
            errors=errors,
        )

    def _state_parts(self) -> dict[str, list[str]]:
        """Return parts of the form, one for every entity, with the questions that the entity answers."""
        groups: dict[tuple[str, bool], list[str]] = {}
        for key in self._with_states():
            groups.setdefault((self._entities[key], key == "phases"), []).append(key)
        return {
            "both" if self._cable(keys) and self._activity(keys) else keys[0]: keys
            for keys in groups.values()
        }

    @staticmethod
    def _cable(keys: list[str]) -> str | None:
        return next((key for key in keys if key in ("connection", "plugged_in")), None)

    @staticmethod
    def _activity(keys: list[str]) -> str | None:
        return next((key for key in keys if key in ("state", "charging")), None)

    def _meanings(self, keys: list[str]) -> list[str]:
        """Return what a state of an entity can mean. A separate entity with faults replaces the others."""
        offered = {meaning for key in keys for meaning in self.state_keys[key]}
        if "fault" in self._entities and "fault" not in keys:
            offered.discard(FAULT)
        order = [DISCONNECTED, CONNECTED, CHARGING, COMPLETE, FAULT, *PHASE_COUNTS]
        return [meaning for meaning in order if meaning in offered]

    def _neutral(self, keys: list[str]) -> str:
        """Return the choice for a state that has none of the meanings."""
        if keys == ["fault"]:
            return NO_FAULT
        return IGNORED if self._cable(keys) or not self._activity(keys) else NOT_CHARGING

    def _guess_meaning(self, entity_id: str, keys: list[str], value: str) -> str:
        """Guess what a state of an entity means."""
        meanings, neutral = self._meanings(keys), self._neutral(keys)
        if keys == ["phases"]:
            if _is_binary(entity_id):
                return {"off": "1", "on": "3"}.get(value, neutral)
            return str(guess_phases(value) or neutral)
        if _is_binary(entity_id):
            if value == "off":
                return DISCONNECTED if DISCONNECTED in meanings else neutral
            return next((m for m in (CHARGING, CONNECTED, FAULT) if m in meanings), neutral)
        if is_fault(value):
            return FAULT if FAULT in meanings else neutral
        guessed = guess(value)
        if guessed in (CHARGING, COMPLETE) and guessed not in meanings and CONNECTED in meanings:
            return CONNECTED  # these prove a cable too
        return guessed if guessed in meanings else neutral

    def _known_states(self, entity_id: str) -> list[str]:
        """Return states of an entity worth offering."""
        if _is_binary(entity_id):
            return ["off", "on"]
        state = self.hass.states.get(entity_id)
        raw = state.attributes.get("options") if state else None
        known = [str(value) for value in raw] if isinstance(raw, (list, tuple)) else []
        return vocabulary(state.state if state else None, known)

    def _suggested_meanings(self, parts: Mapping[str, list[str]]) -> dict[str, dict[str, str]]:
        """Return the stored meaning of every state, or a guess for new entities."""
        stored: Mapping[str, list[str]] = {}
        old_entities: Mapping[str, str] = {}
        if self.source == SOURCE_RECONFIGURE:
            data = self._get_reconfigure_subentry().data
            stored, old_entities = data.get(CONF_STATES, {}), data.get(CONF_ENTITIES, {})
        result: dict[str, dict[str, str]] = {}
        for name, keys in parts.items():
            entity_id = self._entities[keys[0]]
            meanings, neutral = self._meanings(keys), self._neutral(keys)
            same = [key for key in keys if old_entities.get(key) == entity_id]
            fresh = {meaning for key in keys if key not in same for meaning in self.state_keys[key]}
            kept: dict[str, str] = {}
            # The strongest meaning is the last one.
            for meaning in (IGNORED, *PHASE_COUNTS, DISCONNECTED, CONNECTED, COMPLETE, CHARGING, FAULT):
                for key in same:
                    kept |= dict.fromkeys(stored.get(f"{key}_{meaning}", []), meaning)
            cable = self._cable(keys)
            rest = cable or ("fault" if keys == ["fault"] else None)
            others = neutral
            if rest in same:
                explicit = stored.get(f"{rest}_{OTHER}")
                if explicit is None and cable and stored.get(f"{cable}_{CONNECTED}"):
                    # Without states chosen as disconnected, every other one meant it.
                    explicit = [] if stored.get(f"{cable}_{DISCONNECTED}") else [DISCONNECTED]
                others = next(iter(explicit or []), neutral)
            row: dict[str, str] = {}
            for value in dict.fromkeys([*self._known_states(entity_id), *kept]):
                guessed = self._guess_meaning(entity_id, keys, value)
                if not same or (guessed in fresh and kept.get(value) not in (*fresh, FAULT)):
                    row[value] = guessed
                elif value in kept:
                    row[value] = kept[value] if kept[value] in meanings else neutral
                else:
                    row[value] = others
            if not same and cable and DISCONNECTED not in row.values():
                others = DISCONNECTED
            if rest and not _is_binary(entity_id):
                row[f"{name}_{OTHER}"] = others
            result[name] = row
        return result

    def _stored_states(
        self, parts: Mapping[str, list[str]], chosen: Mapping[str, Mapping[str, str]]
    ) -> dict[str, list[str]]:
        """Return meanings in the shape in which they are stored."""
        states: dict[str, list[str]] = {}
        for name, keys in parts.items():
            other = f"{name}_{OTHER}"
            for meaning in (*self._meanings(keys), IGNORED):
                if meaning in (CONNECTED, DISCONNECTED):
                    owner = self._cable(keys)
                elif meaning in (CHARGING, COMPLETE):
                    owner = self._activity(keys)
                else:
                    owner = "fault" if meaning == FAULT and "fault" in keys else keys[0]
                states[f"{owner}_{meaning}"] = [
                    value
                    for value, selected in sorted(chosen[name].items())
                    if value != other
                    and (IGNORED if selected in (NOT_CHARGING, NO_FAULT) else selected) == meaning
                ]
            if other in chosen[name]:
                rest = chosen[name][other]
                owner = self._cable(keys) or keys[0]
                states[f"{owner}_{OTHER}"] = [rest] if rest in (DISCONNECTED, FAULT) else []
        return states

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
    sections = CAR_SECTIONS
    expanded = ("battery", "detection")
    state_keys = {
        "plugged_in": [DISCONNECTED, CONNECTED, FAULT],
        "charging": [CHARGING, FAULT],
        "fault": [FAULT],
    }

    entity_or_value = {"battery_capacity": CAPACITY_WHEN_NEW}
    optional = ("battery_capacity",)

    def _capacity_unit(self, values: Mapping[str, Any]) -> str | None:
        """Return the unit of the entity with the capacity."""
        entity_id = values.get("battery_capacity")
        state = self.hass.states.get(entity_id) if _is_entity(entity_id) else None
        return state.attributes.get(ATTR_UNIT_OF_MEASUREMENT) if state else None

    def _offers(self, key: str, values: Mapping[str, Any]) -> bool:
        # The health of the battery is a share of the capacity it had when new.
        return key != CAPACITY_WHEN_NEW or self._capacity_unit(values) == PERCENTAGE

    def _check(self, user_input: dict[str, Any]) -> dict[str, str]:
        unit = self._capacity_unit(user_input)
        if unit == PERCENTAGE:
            if not user_input.get(CAPACITY_WHEN_NEW):
                return {CAPACITY_WHEN_NEW: "capacity_required"}
            return {}
        if unit is not None and unit not in EnergyConverter.VALID_UNITS:
            return {"battery_capacity": "capacity_unit"}
        return {}


class ChargerFlow(DeviceFlow):
    """Add or change a charger."""

    entity_domains = CHARGER_ENTITIES
    settings = CHARGER_SETTINGS
    sections = CHARGER_SECTIONS
    expanded = ("control", "detection")
    replaced_by = {"start_button": "switch", "stop_button": "switch"}
    state_keys = {
        "connection": [CONNECTED, DISCONNECTED, FAULT],
        "state": [CHARGING, COMPLETE, FAULT],
        "fault": [FAULT],
        "phases": PHASE_COUNTS,
    }
    entity_or_value = {"current_limit": "max_current", "phases": "phases"}

    def _check(self, user_input: dict[str, Any]) -> dict[str, str]:
        # Without any of these the integration could neither start nor notice charging.
        if not any(user_input.get(key) for key in ("switch", "state", "power", "current")):
            return {"base": "charger_signal_required"}
        return {
            control: "control_requires_entity"
            for control, (key, domains) in CONTROLS.items()
            if user_input.get(control)
            and not (_is_entity(user_input[key]) and user_input[key].split(".", 1)[0] in domains)
        }

    def _check_states(self, states: Mapping[str, list[str]]) -> str | None:
        if self._settings.get(CONF_PHASES_CONTROL) and "phases" in self._with_states():
            if sum(bool(states[f"phases_{count}"]) for count in PHASE_COUNTS) < 2:
                return "phases_required"
        return super()._check_states(states)
