# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Forms for adding and changing cars and chargers.

The steps meet in a menu. Nothing is stored until its last item is chosen, so every step can be opened again
with the values that were entered, and left without a change.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from homeassistant.config_entries import SOURCE_RECONFIGURE, ConfigSubentryFlow, SubentryFlowResult
from homeassistant.const import ATTR_UNIT_OF_MEASUREMENT, PERCENTAGE
from homeassistant.data_entry_flow import Optional as OptionalField
from homeassistant.data_entry_flow import section
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import selector
from homeassistant.util.unit_conversion import EnergyConverter
import probatio as vol

from . import readings
from .const import (
    CONF_ACTIVITY,
    CONF_ENTITIES,
    CONF_INTERVALS,
    CONF_MODES,
    CONF_PHASES_CONTROL,
    CONF_SETTINGS,
    CONF_SOURCE_DEVICE,
    CONF_STATES,
    DEFAULT_POLL_MINUTES,
    DOMAIN,
    Situation,
)
from .form_fields import (
    AFTER,
    BACK,
    BUTTONS,
    CAPACITY_WHEN_NEW,
    CAR_ENTITIES,
    CAR_SETTINGS,
    CHARGER_ENTITIES,
    CHARGER_PHASE_COUNTS,
    CHARGER_SETTINGS,
    CONF_NAME,
    CONTROLS,
    DEFAULT_CURRENT,
    GUEST_SETTING,
    REFRESH,
    after_field,
    intervals_field,
    is_entity,
    when_unset,
)
from .form_sections import CAR_SECTIONS, CHARGER_SECTIONS, arrange, flatten, section_errors, section_of
from .links import is_own, main_device
from .mode_flow import ModeSteps
from .models import guests_allowed, interval
from .preview import async_texts, async_values
from .state_meanings import StateMeanings
from .states import CHARGING, COMPLETE, CONNECTED, DISCONNECTED, FAULT, OTHER


class DeviceFlow(ConfigSubentryFlow):
    """Steps shared by cars and chargers: entities, meaning of their states, and a menu that saves them."""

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
        # What will be stored, None until the first steps of a new device are done
        self._draft: dict[str, Any] | None = None
        self._title = ""
        # Values of the form with entities whose states have not been explained yet
        self._entered: dict[str, Any] | None = None
        # Meanings chosen before the user went back, by entity
        self._meant: dict[tuple[str, str], dict[str, str]] = {}

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Add a new device."""
        return await self._step_entities("user", user_input, {})

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Change an existing device."""
        subentry = self._get_reconfigure_subentry()
        self._title, self._draft = subentry.title, dict(subentry.data)
        return await self.async_step_menu()

    async def async_step_menu(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Offer all steps, and the end."""
        draft = self._draft or {}
        self._name, self._entered, self._meant = self._title, None, {}
        self._entities = dict(draft.get(CONF_ENTITIES, {}))
        self._settings = dict(draft.get(CONF_SETTINGS, {}))
        states = ["states"] if self._state_meanings().explained() else []
        return self.async_show_menu(
            step_id="menu",
            menu_options=["device", *states, *self._more_steps(), "save"],
            description_placeholders={"name": self._title, **self._menu_texts()},
        )

    def _more_steps(self) -> list[str]:
        """Return other steps in the menu."""
        return []

    def _menu_texts(self) -> dict[str, str]:
        """Return texts for the descriptions in the menu."""
        return {}

    async def async_step_device(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Change entities and settings; present values are filled in."""
        if user_input is not None and user_input.get(AFTER) == BACK:
            return await self.async_step_menu()
        return await self._step_entities("device", user_input, self._entered or self._present())

    def _present(self) -> dict[str, Any]:
        """Return the present values of the form."""
        draft = self._draft or {}
        current = {CONF_NAME: self._title, **draft.get(CONF_ENTITIES, {}), **draft.get(CONF_SETTINGS, {})}
        for key, setting in self.entity_or_value.items():
            if not is_entity(current.get(key)) and current.get(setting):
                current[key] = current[setting]
        if "current_limit" in self.entity_or_value:
            # Older settings may have neither; this value is used then.
            current.setdefault("current_limit", DEFAULT_CURRENT)
        if not is_entity(current.get("phases")):
            current["phases"] = str(current.get("phases", 3))
            if "phases" in self.entity_or_value and current["phases"] not in CHARGER_PHASE_COUNTS:
                current["phases"] = "3"  # two phases could be entered before
        chosen = current.get(CONF_SOURCE_DEVICE)
        # An empty value means that the user does not want any.
        if chosen is None or (chosen and main_device(self.hass, chosen) is None):
            current[CONF_SOURCE_DEVICE] = self._device_of(draft.get(CONF_ENTITIES, {}))
        if not current[CONF_SOURCE_DEVICE]:
            del current[CONF_SOURCE_DEVICE]
        return current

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
            user_input = self._received(flatten(self.sections, user_input))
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
                self._name, self._entered = name, user_input
                self._entities = self._selected(user_input)
                self._settings = {
                    self.entity_or_value.get(str(key), str(key)): user_input[str(key)]
                    for key in self.settings
                    if user_input.get(str(key)) is not None and str(key) not in self._entities
                }
                old = (self._draft or {}).get(CONF_SETTINGS, {})
                if self._draft is not None:
                    self._settings.setdefault(CONF_SOURCE_DEVICE, "")
                # Changed in a step of its own
                self._settings |= {k: v for k, v in old.items() if k == CONF_MODES}
                if not guests_allowed(self._get_entry()):
                    # The field is hidden, but the choice comes back together with guests.
                    self._settings |= {k: v for k, v in old.items() if k == GUEST_SETTING}
                if self._unit_unknown():
                    # It may be in percent, so the capacity it is a share of is kept.
                    self._settings |= {k: v for k, v in old.items() if k == CAPACITY_WHEN_NEW}
                if "phases" in self._settings:
                    self._settings["phases"] = int(self._settings["phases"])
                if self._state_meanings().explained():
                    return await self.async_step_states()
                return await self._keep({})
        filled = user_input or current
        in_entity = [key for key in self.entity_or_value if is_entity(filled.get(key))]
        schema = {
            vol.Required(CONF_NAME): selector.TextSelector(),
            **{
                OptionalField(
                    key, visible=when_unset(self.replaced_by[key]) if key in self.replaced_by else None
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
        fields = self.add_suggested_values_to_schema(vol.Schema(schema), self._shown(filled)).schema
        back = after_field() if self._draft is not None else {}
        return self.async_show_form(
            step_id=step_id,
            data_schema=vol.Schema({**arrange(self.sections, fields, expanded), **back}),
            last_step=False,
            # Each stands before the help of its field, as a paragraph of its own.
            description_placeholders={
                f"{key}_value": f"{text}\n\n" if text else "" for key, text in values.items()
            },
            errors=section_errors(self.sections, errors),
        )

    def _received(self, values: dict[str, Any]) -> dict[str, Any]:
        """Return values of the form in the shape in which they are stored."""
        return values

    def _shown(self, values: dict[str, Any]) -> dict[str, Any]:
        """Return stored values in the shape in which the form shows them."""
        return values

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
            if (value := values.get(key)) and (key not in self.entity_or_value or is_entity(value))
        }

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
            if key not in self._state_meanings().explained()
            and self.entity_domains[key] not in (BUTTONS, REFRESH)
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
        meanings = self._state_meanings()
        parts = meanings.parts()
        chosen = meanings.suggested(parts)
        for name, keys in parts.items():
            chosen[name] |= self._meant.get((name, self._entities[keys[0]]), {})
        if user_input is not None:
            user_input = dict(user_input)
            back = user_input.pop(AFTER, None) == BACK
            # Added states are shown first, so that their meaning can be chosen.
            added = meanings.take(parts, chosen, user_input)
            self._meant = {(name, self._entities[keys[0]]): chosen[name] for name, keys in parts.items()}
            if back:
                return await (self.async_step_menu() if self._entered is None else self.async_step_device())
            if not added:
                states = meanings.stored(parts, chosen)
                if (error := self._check_states(states)) is None:
                    return await self._keep(states)
                errors["base"] = error

        schema: dict[Any, Any] = {}
        placeholders = {"values": await self._other_values()}
        for name, keys in parts.items():
            entity_id = self._entities[keys[0]]
            state = self.hass.states.get(entity_id)
            placeholders |= {
                f"{name}_name": state.name if state else entity_id,
                f"{name}_state": state.state if state else "?",
            }
            fields = vol.Schema(meanings.fields(name, keys, chosen[name]))
            schema[vol.Required(name)] = section(fields, {"collapsed": False})
        return self.async_show_form(
            step_id="states",
            data_schema=vol.Schema({**schema, **after_field()}),
            last_step=False,
            description_placeholders=placeholders,
            errors=errors,
        )

    def _state_meanings(self) -> StateMeanings:
        """Return meanings of states of the entities selected in the first step."""
        return StateMeanings(self.hass, self.state_keys, self._entities, self._draft or {})

    async def _keep(self, states: dict[str, Any]) -> SubentryFlowResult:
        """Keep both steps for the end and return to the menu."""
        self._title = self._name
        self._draft = {
            **(self._draft or {}),
            CONF_ENTITIES: self._entities,
            CONF_STATES: states,
            CONF_SETTINGS: self._settings,
        }
        return await self.async_step_menu()

    async def async_step_save(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Store everything."""
        data = self._draft or {}
        if self.source == SOURCE_RECONFIGURE:
            return self.async_update_and_abort(
                self._get_entry(), self._get_reconfigure_subentry(), title=self._title, data=data
            )
        return self.async_create_entry(title=self._title, data=data)


class CarFlow(ModeSteps, DeviceFlow):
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
        state = self.hass.states.get(entity_id) if entity_id and is_entity(entity_id) else None
        return state.attributes.get(ATTR_UNIT_OF_MEASUREMENT) if state else None

    def _offers(self, key: str, values: Mapping[str, Any]) -> bool:
        # The health of the battery is a share of the capacity it had when new.
        return key != CAPACITY_WHEN_NEW or self._capacity_unit(values) == PERCENTAGE

    def __init__(self) -> None:
        """Prepare names of situations, which the form shows as they are."""
        super().__init__()
        self._situations: dict[str, str] = {}

    async def _step_entities(
        self, step_id: str, user_input: dict[str, Any] | None, current: dict[str, Any]
    ) -> SubentryFlowResult:
        if not self._situations:
            texts = await async_texts(self.hass, "selector")
            self._situations = {item.value: texts[f"situation.options.{item.value}"] for item in Situation}
        field = intervals_field(list(self._situations.values()))
        self.settings = {
            key: field if str(key) == CONF_INTERVALS else value for key, value in CAR_SETTINGS.items()
        }
        return await super()._step_entities(step_id, user_input, current)

    def _received(self, values: dict[str, Any]) -> dict[str, Any]:
        situations = {name: situation for situation, name in self._situations.items()}
        rows = [
            {key: value for key, value in row.items() if value not in (None, "")}
            | {"situation": situations[row["situation"]]}
            for row in values.get(CONF_INTERVALS) or []
        ]
        return {**values, CONF_INTERVALS: rows} if rows else values

    def _shown(self, values: dict[str, Any]) -> dict[str, Any]:
        rows = [
            {**row, "situation": self._situations[row["situation"]]}
            for row in values.get(CONF_INTERVALS) or []
        ]
        return {**values, CONF_INTERVALS: rows} if rows else values

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Add a new car; only the interval while charging is offered."""
        return await self._step_entities("user", user_input, self._refreshing({}))

    def _present(self) -> dict[str, Any]:
        return self._refreshing(super()._present())

    def _refreshing(self, values: dict[str, Any]) -> dict[str, Any]:
        """Offer an interval to a car without a refresh button, whose intervals are hidden."""
        if not values.get("force_poll"):
            values.setdefault(CONF_INTERVALS, [interval(Situation.CHARGING, DEFAULT_POLL_MINUTES)])
        return values

    def _tells_duration(self, entity_id: str) -> bool:
        """Return whether the value of an entity is usable, or not known now."""
        return readings.state_of(self.hass, entity_id) is None or (
            readings.duration_minutes(self.hass, entity_id) is not None
        )

    def _check_intervals(self, values: dict[str, Any]) -> dict[str, str]:
        """Refuse rows that could never apply or are not clear, and put the default one last."""
        if not (rows := values.get(CONF_INTERVALS)):
            return {}
        seen: set[tuple[str, str | None]] = set()
        for row in rows:
            situation, entity_id = row["situation"], row.get("entity")
            error = None
            if situation == Situation.ENTITY and not entity_id:
                error = "interval_entity_required"
            elif situation != Situation.ENTITY and entity_id:
                error = "interval_entity_unused"
            elif (situation, entity_id) in seen:
                error = "interval_twice"
            elif situation in (Situation.IN_USE, Situation.UNUSED) and not values.get(CONF_ACTIVITY):
                error = "activity_required"
            elif situation == Situation.HOME and not values.get("tracker"):
                error = "location_required"
            elif ("minutes" in row) is ("minutes_entity" in row):
                error = "interval_required"
            elif (source := row.get("minutes_entity")) and not self._tells_duration(source):
                error = "interval_entity_value"
            if error:
                return {CONF_INTERVALS: error}
            seen.add((situation, entity_id))
        values[CONF_INTERVALS] = sorted(rows, key=lambda row: row["situation"] == Situation.OTHER)
        return {}

    def _check(self, user_input: dict[str, Any]) -> dict[str, str]:
        return self._check_capacity(user_input) or self._check_intervals(user_input)

    def _check_capacity(self, user_input: dict[str, Any]) -> dict[str, str]:
        """Refuse an entity whose unit is of no use, or a share without the whole."""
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
        "phases": CHARGER_PHASE_COUNTS,
    }
    entity_or_value = {"current_limit": "max_current", "phases": "phases"}

    def _check(self, user_input: dict[str, Any]) -> dict[str, str]:
        # Without any of these the integration could neither start nor notice charging.
        if not any(user_input.get(key) for key in ("switch", "state", "power", "current")):
            return {"base": "charger_signal_required"}
        # Pressed again and again during charging, so it must not be what starts or stops it.
        if (refresh := user_input.get("force_poll")) and refresh in (
            user_input.get(key) for key in ("switch", "start_button", "stop_button")
        ):
            return {"force_poll": "refresh_is_control"}
        return {
            control: "control_requires_entity"
            for control, (key, domains) in CONTROLS.items()
            if user_input.get(control)
            and not (is_entity(user_input[key]) and user_input[key].split(".", 1)[0] in domains)
        }

    def _check_states(self, states: Mapping[str, list[str]]) -> str | None:
        if self._settings.get(CONF_PHASES_CONTROL) and "phases" in self._state_meanings().explained():
            if sum(bool(states[f"phases_{count}"]) for count in CHARGER_PHASE_COUNTS) < 2:
                return "phases_required"
        return super()._check_states(states)
