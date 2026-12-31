# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Errors shown to the user, with texts from the translations."""

from __future__ import annotations

from homeassistant.exceptions import ServiceValidationError

from .const import DOMAIN
from .models import Charger


def user_error(key: str, **placeholders: str) -> ServiceValidationError:
    """Return an error with a translated text."""
    return ServiceValidationError(
        translation_domain=DOMAIN, translation_key=key, translation_placeholders=placeholders or None
    )


def charger_error(key: str, charger: Charger) -> ServiceValidationError:
    """Return an error whose text names a charger."""
    return user_error(key, charger=charger.name)
