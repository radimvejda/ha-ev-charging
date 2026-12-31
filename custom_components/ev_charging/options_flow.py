# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""The form with common options: total limit, sessions, guests and notifications."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigFlowResult, OptionsFlow
from homeassistant.data_entry_flow import Optional as OptionalField
from homeassistant.data_entry_flow import Required as RequiredField
from homeassistant.data_entry_flow import section
from homeassistant.helpers import selector
from homeassistant.helpers.field_visibility import FieldCondition
import voluptuous as vol

from .const import (
    CONF_ALLOW_GUEST,
    CONF_GUEST_PAUSE_FOR_PHASES,
    CONF_LIMIT_ENTITY,
    CONF_LIMIT_INCLUDES_CHARGING,
    CONF_LIMIT_MAX_KW,
    CONF_LIMIT_MODE,
    CONF_LIMIT_RESERVE_KW,
    CONF_NOTIFY,
    CONF_POLL_MINUTES,
    CONF_SESSION_AT,
    DEFAULT_POLL_MINUTES,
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
)
from .form_fields import NUMBERS, choice_field, number_field, when
from .form_sections import OPTION_SECTIONS, arrange, flatten, section_errors
from .models import guests_allowed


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
        by_entity = when(CONF_LIMIT_MODE, LIMIT_ENTITY)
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
                vol.Required(CONF_LIMIT_MODE, default=LIMIT_OFF): choice_field(
                    [LIMIT_OFF, LIMIT_FIXED, LIMIT_ENTITY], "limit_mode"
                ),
                OptionalField(CONF_LIMIT_ENTITY, visible=by_entity): selector.EntitySelector(
                    selector.EntitySelectorConfig(domain=NUMBERS)
                ),
                RequiredField(
                    CONF_LIMIT_INCLUDES_CHARGING, default=True, visible=by_entity
                ): selector.BooleanSelector(),
                RequiredField(CONF_LIMIT_RESERVE_KW, default=0.5, visible=by_entity): number_field(
                    0, 50, 0.1, "kW"
                ),
                OptionalField(
                    CONF_LIMIT_MAX_KW, visible=when(CONF_LIMIT_MODE, LIMIT_FIXED, LIMIT_ENTITY)
                ): number_field(0, 200, 0.1, "kW"),
                vol.Required(CONF_POLL_MINUTES, default=DEFAULT_POLL_MINUTES): number_field(0, 120, 1, "min"),
                vol.Required(CONF_ALLOW_GUEST, default=guests_allowed(self.config_entry)): (
                    selector.BooleanSelector()
                ),
                RequiredField(
                    CONF_GUEST_PAUSE_FOR_PHASES,
                    default=True,
                    visible={"field": CONF_ALLOW_GUEST, "value": True},
                ): selector.BooleanSelector(),
                vol.Required(CONF_SESSION_AT, default=SESSION_AT_CAR): choice_field(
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
