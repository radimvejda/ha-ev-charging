# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Common base of the parts of the engine."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from ..session import Session

if TYPE_CHECKING:
    from ..manager import ChargingManager


class Part:
    """One responsibility of the engine.

    Parts keep no copy of common data: configured devices, volatile facts and stored data belong to the
    manager. Another part is reached through the manager, for example ``self.manager.phases``.
    """

    def __init__(self, manager: ChargingManager) -> None:
        """Give short names to the common data."""
        self.manager = manager
        self.hass = manager.hass
        self.store = manager.store
        self.cars = manager.cars
        self.chargers = manager.chargers
        self.car_rt = manager.car_rt
        self.charger_rt = manager.charger_rt

    @property
    def options(self) -> Mapping[str, Any]:
        """Return common options of the integration."""
        return self.manager.options

    @property
    def sessions(self) -> dict[str, Session]:
        """Return running sessions by charger."""
        return self.store.sessions
