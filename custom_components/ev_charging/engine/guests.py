# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Guests: cars that are not recognized, and charging refused where guests are forbidden."""

from __future__ import annotations

from datetime import datetime
import logging

from homeassistant.util import dt as dt_util

from ..const import CLEAR_TIMEOUT, COMMAND_RETRY, REFUSE_FOR, REFUSED_STARTS_REPORT, AssignMode
from ..errors import charger_error
from ..models import Charger
from ..session import Session
from . import issues
from .part import Part

_LOGGER = logging.getLogger(__name__)


class Guests(Part):
    """Decide who is a guest and refuse the forbidden ones."""

    def is_guest(self, session: Session) -> bool:
        """Return whether a session belongs to a guest: a car that is not recognized, where guests are allowed."""
        return session.car_id is None and self.chargers[session.charger_id].guest_allowed

    def connected_to(self, charger_id: str) -> bool:
        """Return whether a guest is connected to a charger."""
        return self.manager.assign_mode(charger_id) == AssignMode.GUEST or (
            self.charger_rt[charger_id].connected is True
            and self.chargers[charger_id].guest_allowed
            and self.manager.assigned_car(charger_id) is None
        )

    def check(self, charger: Charger) -> None:
        """Refuse a guest where guests are forbidden."""
        if not charger.guest_allowed:
            raise charger_error("guest_forbidden", charger)

    def refuse_start(self, charger_id: str, now: datetime) -> bool:
        """Stop charging started again from outside soon after a guest was refused."""
        since = dt_util.parse_datetime(self.store.refused.get(charger_id, ""))
        if since is None or self.manager.assigned_car(charger_id):
            return False
        if now - since >= REFUSE_FOR:
            self.forget_refusal(charger_id)
            return False
        rt = self.charger_rt[charger_id]
        if rt.command_at and now - rt.command_at < COMMAND_RETRY:
            return True  # do not switch the charger too often
        self.manager.closing.finish_previous(charger_id, now)
        rt.refused_starts += 1
        rt.refused_at = now
        _LOGGER.warning(
            "Charging at %s was started again without a known car", self.chargers[charger_id].name
        )
        if rt.refused_starts == REFUSED_STARTS_REPORT:
            issues.report(self.hass, self.chargers[charger_id], "guest_repeated")
        # Power may drop later than the switch; that is not another start.
        rt.clear_until = now + CLEAR_TIMEOUT
        self.manager.commands.stop_charger(charger_id, now)
        return True

    def forget_refusal(self, charger_id: str) -> None:
        """Withdraw the refusal of a guest, with everything reported about it."""
        self.charger_rt[charger_id].refused_starts = 0
        self.charger_rt[charger_id].refused_at = None
        if self.store.refused.pop(charger_id, None):
            self.store.save()
        for key in ("guest_repeated", "guest_not_stopped"):
            issues.clear(self.hass, charger_id, key)
