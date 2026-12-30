# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Setup of the integration, cars, chargers and the load limiter."""

from __future__ import annotations

from collections.abc import Mapping
from itertools import combinations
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
    CONF_ENTITIES,
    CONF_LEGACY_ID,
    CONF_LIMIT_ENTITY,
    CONF_LIMIT_INCLUDES_CHARGING,
    CONF_LIMIT_MAX_KW,
    CONF_LIMIT_MODE,
    CONF_LIMIT_RESERVE_KW,
    CONF_NOTIFY,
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
from .links import is_own, main_device
from .models import guests_allowed
from .preview import async_texts, async_values
from .states import (
    CHARGING,
    COMPLETE,
    CONNECTED,
    DISCONNECTED,
    FAULT,
    guess,
    is_fault,
    single_meanings,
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


SOURCE_DEVICE = {OptionalField(CONF_SOURCE_DEVICE): selector.DeviceSelector()}
PHASES = _choice(["1", "2", "3"], "phases")
RESPONSE = vol.Required("response_seconds", default=DEFAULT_RESPONSE_SECONDS)
CAR_SETTINGS: dict[Any, Any] = {
    vol.Optional("battery_capacity_kwh"): _number(0, 250, 0.1, "kWh"),
    **SOURCE_DEVICE,
    vol.Required("phases", default="3"): PHASES,
    RESPONSE: _number(10, 1800, 1, "s"),
}
CHARGER_SETTINGS: dict[Any, Any] = {
    **SOURCE_DEVICE,
    vol.Required("phases", default="3"): PHASES,
    RequiredField("max_current", default=16, visible=_unset("current_limit")): _number(6, 80, 1, "A"),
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
    MINOR_VERSION = 3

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
            elif (notify := user_input[CONF_NOTIFY])[NOTIFY_ENABLED]:
                if not notify.get(NOTIFY_TARGETS) and not notify.get(NOTIFY_PANEL):
                    errors["base"] = "recipient_required"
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
                        options=[NOTIFY_FAULT, NOTIFY_START, NOTIFY_END, NOTIFY_STOP_REQUIRED],
                        multiple=True,
                        translation_key="notify_events",
                        mode=selector.SelectSelectorMode.LIST,
                    )
                ),
                RequiredField(NOTIFY_SESSION_INFO, default=True, visible=enabled): selector.BooleanSelector(),
            }
        )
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
                vol.Required(CONF_SESSION_AT, default=SESSION_AT_CAR): _choice(
                    [SESSION_AT_CAR, SESSION_AT_CHARGER, SESSION_AT_BOTH], "session_at"
                ),
                vol.Required(CONF_NOTIFY): section(notify_schema, {"collapsed": False}),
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
                errors = self._check(user_input) or self._check_source(user_input.get(CONF_SOURCE_DEVICE))
            if not errors:
                self._name = name
                self._entities = {k: user_input[k] for k in self.entity_domains if user_input.get(k)}
                if self._entities.get("fault") in [
                    self._entities.get(k) for k in self.state_keys if k != "fault"
                ]:
                    # Faults of this entity are chosen together with its other states.
                    self._entities.pop("fault", None)
                self._settings = {
                    str(key): user_input[str(key)] for key in self.settings if str(key) in user_input
                }
                if self.source == SOURCE_RECONFIGURE:
                    self._settings.setdefault(CONF_SOURCE_DEVICE, "")
                if self.source == SOURCE_RECONFIGURE and not guests_allowed(self._get_entry()):
                    # The field is hidden, but the choice comes back together with guests.
                    old = self._get_reconfigure_subentry().data.get(CONF_SETTINGS, {})
                    self._settings |= {k: v for k, v in old.items() if k == GUEST_SETTING}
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
            **{
                key: value
                for key, value in self.settings.items()
                if str(key) != GUEST_SETTING or guests_allowed(self._get_entry())
            },
        }
        filled = user_input or current
        values = await async_values(self.hass, self.entity_domains, filled)
        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(vol.Schema(schema), filled),
            # Each stands before the help of its field, as a paragraph of its own.
            description_placeholders={
                f"{key}_value": f"{text}\n\n" if text else "" for key, text in values.items()
            },
            errors=errors,
        )

    async def _other_values(self) -> str:
        """Return present values of the entities that have no section in the second step."""
        # When a button was last pressed tells nothing about the car or the charger.
        others = [
            key
            for key in self._entities
            if key not in self.state_keys and self.entity_domains[key] != BUTTONS
        ]
        values = await async_values(self.hass, others, self._entities, bare=True)
        labels = await async_texts(self.hass, "config_subentries")
        lines = [
            f"- **{labels[f'{self._subentry_type}.step.user.data.{key}']}:** {text}"
            for key, text in values.items()
            if text
        ]
        return "\n\n" + "\n".join(lines) if lines else ""

    async def async_step_states(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Choose what the states of the selected entities mean."""
        errors: dict[str, str] = {}
        fields = self._state_fields()
        if user_input is not None:
            # Every entity has its own section in the form, stored data are flat.
            chosen = {
                field: list(user_input.get(key, {}).get(field, [])) for field, (key, _) in fields.items()
            }
            self._unite_faults(chosen, fields)
            if self._separate(chosen, fields):
                return self._save(chosen)
            errors["base"] = "state_overlap"
        else:
            chosen = self._suggested_states(fields)
        self._shown = chosen

        schema: dict[Any, Any] = {}
        placeholders = {"values": await self._other_values()}
        for key in self.state_keys:
            if (entity_id := self._entities.get(key)) is None:
                continue
            state = self.hass.states.get(entity_id)
            placeholders |= {
                f"{key}_name": state.name if state else entity_id,
                f"{key}_state": state.state if state else "?",
            }
            own = {field: meaning for field, (owner, meaning) in fields.items() if owner == key}
            options, _ = self._state_options(entity_id, list(own.values()))
            options = sorted({*options, *(value for field in own for value in chosen[field])})
            # Shown only, never stored.
            part: dict[Any, Any] = {
                vol.Optional(f"{key}_id"): selector.ConstantSelector(
                    selector.ConstantSelectorConfig(value=entity_id)
                )
            }
            for field in own:
                marker = vol.Optional(field, default=[], description={"suggested_value": chosen[field]})
                part[marker] = selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=options,
                        multiple=True,
                        custom_value=True,
                        mode=selector.SelectSelectorMode.DROPDOWN,
                    )
                )
            schema[vol.Required(key)] = section(vol.Schema(part), {"collapsed": False})
        return self.async_show_form(
            step_id="states",
            data_schema=vol.Schema(schema),
            description_placeholders=placeholders,
            errors=errors,
        )

    def _state_fields(self) -> dict[str, tuple[str, str]]:
        """Return fields of the form with the section they are in and what they mean."""
        return {
            f"{key}_{meaning}": (key, meaning)
            for key in self.state_keys
            if key in self._entities
            for meaning in self.state_keys[key]
        }

    def _same_faults(self, fields: dict[str, tuple[str, str]]) -> list[list[str]]:
        """Return fields with faults, together those of one entity."""
        groups: dict[str, list[str]] = {}
        for field, (key, meaning) in fields.items():
            if meaning == FAULT:
                groups.setdefault(self._entities[key], []).append(field)
        return list(groups.values())

    def _unite_faults(self, states: dict[str, list[str]], fields: dict[str, tuple[str, str]]) -> None:
        """Take over a fault added or removed in one section to the other section of the same entity."""
        for group in self._same_faults(fields):
            values = dict.fromkeys(value for field in group for value in states[field])
            kept = [
                value
                for value in values
                if all(value in states[field] for field in group)
                or not any(value in self._shown.get(field, []) for field in group)
            ]
            for field in group:
                states[field] = list(kept)

    def _suggested_states(self, fields: dict[str, tuple[str, str]]) -> dict[str, list[str]]:
        """Return stored states, or a guess for new entities."""
        stored: Mapping[str, Any] = {}
        old_entities: Mapping[str, str] = {}
        if self.source == SOURCE_RECONFIGURE:
            data = self._get_reconfigure_subentry().data
            stored, old_entities = data.get(CONF_STATES, {}), data.get(CONF_ENTITIES, {})
        # Older versions had faults of an entity used twice only in one section.
        stored = dict(stored)
        for group in self._same_faults(fields):
            known_in = [
                field
                for field in group
                if field in stored and old_entities.get(fields[field][0]) == self._entities[fields[field][0]]
            ]
            if known_in:
                union = list(dict.fromkeys(value for field in known_in for value in stored[field]))
                stored |= dict.fromkeys(group, union)
                old_entities = {**old_entities, **{fields[f][0]: self._entities[fields[f][0]] for f in group}}
        result: dict[str, list[str]] = {}
        guessed: set[str] = set()
        for field, (key, meaning) in fields.items():
            entity_id = self._entities[key]
            if field in stored and old_entities.get(key) == entity_id:
                result[field] = list(stored[field])
            else:
                guessed.add(field)
                result[field] = self._state_options(entity_id, self.state_keys[key])[1][meaning]
        for field, (key, meaning) in fields.items():
            if meaning != FAULT or field not in guessed:
                continue
            known = {
                value
                for other, (other_key, other_meaning) in fields.items()
                if other_meaning != FAULT and self._entities[other_key] == self._entities[key]
                for value in result[other]
            }
            result[field] = [value for value in result[field] if value not in known]
        return single_meanings(self._entities, result)

    def _separate(self, states: dict[str, list[str]], fields: dict[str, tuple[str, str]]) -> bool:
        """Leave a state only where it was just added; return False if it is not clear."""
        clear = True
        for first, second in combinations(fields, 2):
            (key, meaning), (other_key, other_meaning) = fields[first], fields[second]
            if self._entities[key] != self._entities[other_key] or meaning == other_meaning:
                continue
            proof = {CHARGING, COMPLETE} & {meaning, other_meaning}
            for value in set(states[first]) & set(states[second]):
                if proof and CONNECTED in (meaning, other_meaning):
                    # Such a state means a connected cable by itself, there is no need to repeat it.
                    loser = first if meaning == CONNECTED else second
                    states[loser] = [item for item in states[loser] if item != value]
                    continue
                added = [field for field in (first, second) if value not in self._shown.get(field, [])]
                if len(added) != 1:
                    clear = False
                    continue
                loser = second if added[0] == first else first
                states[loser] = [item for item in states[loser] if item != value]
        return clear

    def _state_options(self, entity_id: str, meanings: list[str]) -> tuple[list[str], dict[str, list[str]]]:
        """Return known states of an entity and a guess what they mean."""
        if entity_id.split(".", 1)[0] in ("binary_sensor", "input_boolean"):
            active = meanings[0]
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
            meaning: [
                value
                for value in options
                if (is_fault(value) if meaning == FAULT else self._fits(guess(value), meaning, meanings))
            ]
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
    state_keys = {
        "plugged_in": [CONNECTED, DISCONNECTED, FAULT],
        "charging": [CHARGING, FAULT],
        "fault": [FAULT],
    }

    def _check(self, user_input: dict[str, Any]) -> dict[str, str]:
        state = self.hass.states.get(user_input.get("battery_capacity") or "")
        unit = state.attributes.get(ATTR_UNIT_OF_MEASUREMENT) if state else None
        if unit == PERCENTAGE:
            # The health of the battery needs the capacity it had when new.
            if not user_input.get("battery_capacity_kwh"):
                return {"battery_capacity_kwh": "capacity_required"}
        elif unit is not None and unit not in EnergyConverter.VALID_UNITS:
            return {"battery_capacity": "capacity_unit"}
        return {}


class ChargerFlow(DeviceFlow):
    """Add or change a charger."""

    entity_domains = CHARGER_ENTITIES
    settings = CHARGER_SETTINGS
    replaced_by = {"start_button": "switch", "stop_button": "switch"}
    state_keys = {
        "connection": [CONNECTED, DISCONNECTED, FAULT],
        "state": [CHARGING, COMPLETE, FAULT],
        "fault": [FAULT],
    }

    def _check(self, user_input: dict[str, Any]) -> dict[str, str]:
        # Without any of these the integration could neither start nor notice charging.
        if not any(user_input.get(key) for key in ("switch", "state", "power", "current")):
            return {"base": "charger_signal_required"}
        return {}
