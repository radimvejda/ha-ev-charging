# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Setup of the integration. The forms themselves are in device_flow and options_flow."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
    OptionsFlow,
)
from homeassistant.core import callback

from .const import DOMAIN, SUBENTRY_CAR, SUBENTRY_CHARGER, SUBENTRY_GOALS
from .device_flow import CarFlow, ChargerFlow
from .goal_flow import GoalFlow
from .options_flow import EVChargingOptionsFlow


class EVChargingConfigFlow(ConfigFlow, domain=DOMAIN):
    """Create the single entry."""

    VERSION = 2
    MINOR_VERSION = 5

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
        """Cars, chargers and targets are added separately."""
        return {SUBENTRY_CAR: CarFlow, SUBENTRY_CHARGER: ChargerFlow, SUBENTRY_GOALS: GoalFlow}
