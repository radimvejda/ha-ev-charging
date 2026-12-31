# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Whose devices show the running session: cars, chargers, or both."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from .const import (
    CONF_SESSION_AT,
    DOMAIN,
    GUEST_ID,
    SESSION_AT_BOTH,
    SESSION_AT_CAR,
    SESSION_AT_CHARGER,
)
from .models import Session

if TYPE_CHECKING:
    from .manager import ChargingManager

# Entities of a session by platform, with what has to be known to show them
SESSION_ENTITIES: Final[dict[str, dict[str, tuple[str, ...]]]] = {
    "sensor": {
        # Each side names the other one.
        "session_car": ("charger",),
        "session_charger": ("at_car",),
        "session_start": (),
        "session_duration": (),
        "start_soc": ("soc",),
        # The car has this one from its own integration.
        "current_soc": ("charger", "soc"),
        "energy_provided": ("provided",),
        "session_power_provided": ("provided",),
        "energy_useful": ("useful",),
        "power_useful": ("useful_power",),
        "efficiency": ("provided", "useful"),
        "energy_needed": (),
        "energy_needed_useful": ("name",),
        "charged_soc": ("soc",),
        "remaining_soc": ("soc",),
        "remaining_time": (),
        "expected_end": (),
    },
    "number": {"session_target_soc": ("soc",), "session_current": ("current",)},
    "select": {"session_phases": ("phases",)},
    "button": {"end_session": ()},
}


@dataclass(frozen=True, kw_only=True)
class Holder:
    """A car, a charger or the guest that has a device with its session."""

    id: str
    # None for the guest, whose name is translated.
    name: str | None
    charger: bool = False
    # What can be known about the session with the mapped entities
    soc: bool = False
    provided: bool = False
    useful: bool = False
    useful_power: bool = False
    # What can be changed
    current: bool = False
    phases: bool = False

    @property
    def identifier(self) -> tuple[str, str]:
        """Return the identifier of the device with the session."""
        return (DOMAIN, f"{self.id}_session")

    @property
    def at_car(self) -> bool:
        """Return whether it is a car or the guest."""
        return not self.charger

    def shows(self, platform: str, key: str) -> bool:
        """Return whether an entity of the session can have a value here."""
        return all(getattr(self, need) for need in SESSION_ENTITIES[platform][key])


def session_holders(manager: ChargingManager) -> dict[str, Holder]:
    """Return holders by ID as chosen in the main settings."""
    choice = manager.options.get(CONF_SESSION_AT, SESSION_AT_CAR)
    cars, chargers = manager.cars.values(), manager.chargers.values()
    holders: list[Holder] = []
    if not chargers:
        return {}
    if choice in (SESSION_AT_CAR, SESSION_AT_BOTH):
        provided = any(charger.measures_energy for charger in chargers)
        current = any(charger.controls_current for charger in chargers)
        phases = any(charger.controls_phases for charger in chargers)
        holders.extend(
            Holder(
                id=car.id,
                name=car.name,
                soc=car.has("soc"),
                provided=provided,
                useful=car.measures_energy,
                # Power reported by the car would only be copied.
                useful_power=car.has("energy_total") and not car.has("battery_power"),
                current=current,
                phases=phases,
            )
            for car in cars
        )
        if manager.guests_allowed:
            holders.append(Holder(id=GUEST_ID, name=None, provided=provided, current=current, phases=phases))
    if choice in (SESSION_AT_CHARGER, SESSION_AT_BOTH):
        holders.extend(
            Holder(
                id=charger.id,
                name=charger.name,
                charger=True,
                soc=any(car.has("soc") for car in cars),
                provided=charger.measures_energy,
                useful=any(car.measures_energy for car in cars),
                useful_power=any(car.has("battery_power", "energy_total") for car in cars),
                current=charger.controls_current,
                phases=charger.controls_phases,
            )
            for charger in chargers
        )
    return {holder.id: holder for holder in holders}


def session_of(manager: ChargingManager, holder_id: str) -> Session | None:
    """Return the running session of a car, a charger or the guest."""
    if holder_id in manager.cars:
        return manager.car_session(holder_id)
    if holder_id != GUEST_ID:
        return manager.sessions.get(holder_id)
    # Of more guests, the one that came first is shown until it ends, so that the values do not jump.
    return min(
        (session for session in manager.sessions.values() if manager.guests.is_guest(session)),
        key=lambda session: session.created,
        default=None,
    )


def shown_session_of(manager: ChargingManager, holder_id: str) -> Session | None:
    """Return the running session, or the one that has ended and waits for its last data."""
    return session_of(manager, holder_id) or next(
        (
            session
            for session in reversed(manager.closing.finishing)
            if holder_id in (session.charger_id, session.car_id)
            or (holder_id == GUEST_ID and manager.guests.is_guest(session))
        ),
        None,
    )


def guest_sessions(manager: ChargingManager) -> list[Session]:
    """Return sessions of guests: every car that is not recognized, where guests are allowed."""
    return [
        session
        for session in (*manager.sessions.values(), *manager.closing.finishing)
        if manager.guests.is_guest(session) and manager.closing.active(session.charger_id)
    ]


def guest_chargers(manager: ChargingManager) -> list[str]:
    """Return chargers with a guest, charging or only connected."""
    charging = {session.charger_id for session in guest_sessions(manager)}
    return [
        charger_id
        for charger_id in manager.chargers
        if charger_id in charging or manager.guests.connected_to(charger_id)
    ]


def holder_of(manager: ChargingManager, session: Session) -> Holder | None:
    """Return the holder that now shows a session, the car or the guest first."""
    for holder_id in (session.car_id or GUEST_ID, session.charger_id):
        if (holder := manager.holders.get(holder_id)) and shown_session_of(manager, holder_id) is session:
            return holder
    return None
