# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Problems of chargers reported in Settings, Repairs."""

from __future__ import annotations

from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from ..const import DOMAIN
from ..models import Charger


def report(
    hass: HomeAssistant,
    charger: Charger,
    key: str,
    severity: ir.IssueSeverity = ir.IssueSeverity.ERROR,
    **values: str,
) -> None:
    """Report a problem of a charger."""
    ir.async_create_issue(
        hass,
        DOMAIN,
        f"{key}_{charger.id}",
        is_fixable=False,
        severity=severity,
        translation_key=key,
        translation_placeholders={"charger": charger.name, **values},
    )


def clear(hass: HomeAssistant, charger_id: str, key: str) -> None:
    """Withdraw a problem that no longer applies."""
    ir.async_delete_issue(hass, DOMAIN, f"{key}_{charger_id}")
