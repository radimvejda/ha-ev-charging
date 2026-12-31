# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Notifications about faults and charging.

Every notification has a stable tag, so it is replaced or removed once it no longer applies.
Which ones should be visible follows from the current state; what was sent is stored, a restart
therefore neither repeats a notification nor leaves an obsolete one behind.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from datetime import datetime
import logging
from typing import TYPE_CHECKING, Any

from homeassistant.components import persistent_notification
from homeassistant.components.notify import NotifyEntityFeature
from homeassistant.const import ATTR_SUPPORTED_FEATURES, EVENT_CORE_CONFIG_UPDATE
from homeassistant.core import CALLBACK_TYPE, CoreState, Event, HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import readings
from .const import (
    CONF_NOTIFY,
    DOMAIN,
    FAULT_DELAY,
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
    EndReason,
)
from .models import Device
from .preview import async_texts
from .session import Session

if TYPE_CHECKING:
    from .manager import ChargingManager

_LOGGER = logging.getLogger(__name__)

MOBILE_APP = "mobile_app"


class Notifier:
    """Keep notifications in line with faults and sessions."""

    def __init__(
        self,
        hass: HomeAssistant,
        manager: ChargingManager,
        run: Callable[[Coroutine[Any, Any, None], str], None],
    ) -> None:
        """Read the options."""
        self.hass = hass
        self._manager = manager
        self._store = manager.store
        self._run = run
        options = manager.options.get(CONF_NOTIFY, {})
        self._targets: list[str] = list(options.get(NOTIFY_TARGETS, []))
        self._panel = bool(options.get(NOTIFY_PANEL))
        self._info = bool(options.get(NOTIFY_SESSION_INFO))
        self._events = set(options.get(NOTIFY_EVENTS, [])) if options.get(NOTIFY_ENABLED) else set()
        self._texts: dict[str, str] = {}
        self._finished: list[dict[str, Any]] = []
        self._panel_restored = False
        self._lock = asyncio.Lock()

    async def async_load(self) -> None:
        """Load texts in the language of the system, a notification has no user whose language could be used."""
        self._texts = await async_texts(self.hass, "common")

    def follow_language(self) -> CALLBACK_TYPE:
        """Load the texts again when the language of the system changes."""

        async def changed(event: Event) -> None:
            if "language" in event.data:
                await self.async_load()

        return self.hass.bus.async_listen(EVENT_CORE_CONFIG_UPDATE, changed)

    def finished(self, record: dict[str, Any]) -> None:
        """Remember a finished session for the next update."""
        if NOTIFY_END in self._events:
            self._finished.append(record)

    def update(self, now: datetime) -> None:
        """Send what is new and remove what no longer applies."""
        # Recipients are not ready while Home Assistant starts.
        if self.hass.state is not CoreState.running:
            return
        self._restore_panel()
        valid: set[str] = set()
        if NOTIFY_FAULT in self._events:
            for device in (*self._manager.cars.values(), *self._manager.chargers.values()):
                if self._update_fault(device, now):
                    valid.add(f"{DOMAIN}_fault_{device.id}")
        for record in self._finished:
            tag = f"{DOMAIN}_session_{record['charger_id']}"
            self._show(tag, f"{record['session_id']}:end", *self._end_text(record))
        self._finished.clear()
        for charger_id in self._manager.chargers:
            session = self._manager.sessions.get(charger_id)
            if self._update_session(charger_id, session, now):
                valid.add(f"{DOMAIN}_session_{charger_id}")
            if session is None:
                session = next(iter(self._manager.closing.stopping_at(charger_id)), None)
            if session and session.sent.stop_announced and NOTIFY_STOP_REQUIRED in self._events:
                tag = f"{DOMAIN}_stop_{charger_id}"
                self._show(tag, session.id, *self._stop_text(session))
                valid.add(tag)
            if session and session.interruption.restart_failed and NOTIFY_FAULT in self._events:
                tag = f"{DOMAIN}_restart_{charger_id}"
                title = self._text("restart_title")
                self._show(tag, session.id, title, self._text("restart", **self._names(session)))
                valid.add(tag)
            if NOTIFY_EXTERNAL in self._events and charger_id in self._store.refused:
                valid.add(self._refused(charger_id))
        for tag in set(self._store.notified) - valid:
            self._clear(tag)

    # ------------------------------------------------------------- conditions

    def _update_fault(self, device: Device, now: datetime) -> bool:
        """Report a fault; return whether its notification stays."""
        if not device.reports_faults:
            return False
        tag = f"{DOMAIN}_fault_{device.id}"
        faults = readings.fault_states(self.hass, device)
        held = self._store.held_faults.get(device.id)
        if faults is None and not held:
            return True  # an unavailable entity says nothing new
        if not faults and not held:
            if device.retains_faults and (past := self._store.past_faults.get(device.id)):
                if tag in self._store.notified:
                    names = sorted(set(past) - {"on", "off"})
                    key, (title, text) = ", ".join(names), self._fault_text(device, names)
                    text = self._join([text, self._text("fault_past")])
                    self._show(tag, f"{key}:past", title, text, key)
                    return True
            return False
        since = self._manager.faults.since(device.id) or now
        # A retained one is reported at once, it may end before the usual delay.
        if held or tag in self._store.notified or now - since >= FAULT_DELAY:
            # A switch-like entity says only that there is a fault, not which one.
            reported = held["names"] if held else {state.state for state in faults or []}
            names = sorted(set(reported) - {"on", "off"})
            title, text = self._fault_text(device, names)
            if held:
                text = self._join([text, self._text("fault_held")])
            self._show(tag, ", ".join(names) + (":held" if held else ""), title, text)
        return True

    def _update_session(self, charger_id: str, session: Session | None, now: datetime) -> bool:
        """Report a start; return whether the notification of the charger's session stays."""
        tag = f"{DOMAIN}_session_{charger_id}"
        if session and session.progress.charging_started:
            external = NOTIFY_EXTERNAL in self._events and self._manager.matcher.started_outside(session, now)
            if NOTIFY_START not in self._events and not external:
                return False
            # The car may be recognized later, the text is then replaced without a sound.
            self._show(
                tag,
                f"{session.id}:{session.car_id}:{external}",
                *self._start_text(session, external),
                session.id,
            )
            return True
        if (shown := self._store.notified.get(tag)) is None:
            return False
        session_id, _, rest = shown["key"].partition(":")
        if NOTIFY_END not in self._events:
            return False
        # Stays after the end, and between the end and the final readings.
        return rest == "end" or any(old.id == session_id for old in self._store.settling)

    def _refused(self, charger_id: str) -> str:
        """Report every start from outside that was stopped at once; return the tag."""
        tag = f"{DOMAIN}_refused_{charger_id}"
        if at := self._manager.charger_rt[charger_id].refused_at:
            text = self._text("refused", charger=self._manager.chargers[charger_id].name)
            self._show(tag, at.isoformat(), self._text("external_title"), text)
        return tag

    # ------------------------------------------------------------------ texts

    @property
    def guest_name(self) -> str:
        """Return the word for a guest."""
        return self._text("guest")

    def _text(self, key: str, **values: Any) -> str:
        text = self._texts.get(key, key)
        for name, value in values.items():
            text = text.replace(f"{{{name}}}", str(value))
        return text

    def _number(self, value: float, digits: int = 0) -> str:
        text = f"{value:.{digits}f}"
        return text.replace(".", ",") if self.hass.config.language == "cs" else text

    def _car(self, record: dict[str, Any]) -> str:
        if record["car"] or record["guest"]:
            return record["car"] or self._text("guest")
        return self._text("guest_forbidden" if record["end"] else "recognizing")

    def _fault_text(self, device: Device, names: list[str]) -> tuple[str, str]:
        parts = [self._text("fault_state", state=", ".join(names)) if names else self._text("fault")]
        ended = next(
            (
                s
                for s in self._store.settling
                if (s.progress.end_reason, device.id)
                in ((EndReason.FAULT, s.charger_id), (EndReason.CAR_FAULT, s.car_id))
                and s.progress.charging_started
            ),
            None,
        )
        if ended:
            record = self._manager.results.describe(ended)
            parts.append(self._text("interrupted", car=self._car(record)))
            if self._info:
                parts.append(self._energy(record))
        return self._text("fault_title", device=device.name), self._join(parts)

    def _names(self, session: Session) -> dict[str, str]:
        record = self._manager.results.describe(session)
        return {"car": self._car(record), "charger": record["charger"]}

    def _start_text(self, session: Session, external: bool) -> tuple[str, str]:
        record = self._manager.results.describe(session)
        recognizing = self._manager.matcher.recognizing(session)
        key = "start_recognizing" if recognizing else "start"
        parts = [self._text(key, car=self._car(record), charger=record["charger"])]
        if external:
            parts.append(self._text("external"))
            if session.car_id is None and not session.guest and not recognizing:
                parts.append(self._text("not_recognized"))
        if self._info:
            if record["start_soc"] is not None:
                parts.append(self._text("soc", soc=self._number(record["start_soc"])))
            if record["target_soc"] is not None:
                parts.append(self._text("target_soc", soc=self._number(record["target_soc"])))
            if session.target_energy:
                parts.append(self._text("target_energy", energy=self._number(session.target_energy, 1)))
        return self._text("external_title" if external else "start_title"), self._join(parts)

    def _end_text(self, record: dict[str, Any]) -> tuple[str, str]:
        parts = [self._text("end", car=self._car(record), charger=record["charger"])]
        if (reason := f"reason_{record['end_reason']}") in self._texts:
            parts.append(self._text(reason))
        if self._info:
            parts.append(self._energy(record))
            if record["start_soc"] is not None and record["end_soc"] is not None:
                parts.append(
                    self._text(
                        "soc_change",
                        start=self._number(record["start_soc"]),
                        end=self._number(record["end_soc"]),
                    )
                )
        return self._text("end_title"), self._join(parts)

    def _stop_text(self, session: Session) -> tuple[str, str]:
        record = self._manager.results.describe(session)
        parts = [self._text("stop", charger=record["charger"])]
        if session.sent.guest_refused:
            parts.append(self._text("reason_unidentified"))
        if self._info:
            parts.append(self._energy(record))
        return self._text("stop_title"), self._join(parts)

    def _energy(self, record: dict[str, Any]) -> str:
        minutes = self._number(record["charging_minutes"])
        if record["energy_provided"] is None:
            return self._text("duration", minutes=minutes)
        return self._text("energy", energy=self._number(record["energy_provided"], 1), minutes=minutes)

    @staticmethod
    def _join(parts: list[str]) -> str:
        return " ".join(parts)

    # --------------------------------------------------------------- delivery

    def _show(self, tag: str, key: str, title: str, message: str, quiet_for: str | None = None) -> None:
        """Send a notification unless the same one is already shown."""
        old = self._store.notified.get(tag)
        if old and old["key"] == key:
            return
        self._store.notified[tag] = {
            "key": key,
            "title": title,
            "message": message,
            "targets": self._targets,
            "panel": self._panel,
        }
        self._store.save()
        if self._panel:
            persistent_notification.async_create(self.hass, message, title, tag)
        data: dict[str, Any] = {"tag": tag, "group": DOMAIN}
        if old and quiet_for and old["key"].startswith(f"{quiet_for}:"):
            data["alert_once"] = True
        self._deliver(self._targets, title, message, data)
        if old and (removed := [target for target in old["targets"] if target not in self._targets]):
            self._deliver(removed, None, "clear_notification", {"tag": tag})

    def _clear(self, tag: str) -> None:
        """Remove a notification where it was sent."""
        old = self._store.notified.pop(tag)
        self._store.save()
        if old["panel"]:
            persistent_notification.async_dismiss(self.hass, tag)
        self._deliver(old["targets"], None, "clear_notification", {"tag": tag})

    def _restore_panel(self) -> None:
        """Home Assistant forgets its own notifications on restart."""
        if self._panel_restored:
            return
        self._panel_restored = True
        for tag, shown in self._store.notified.items():
            # A finished session is not news any more.
            if shown["panel"] and not shown["key"].endswith(":end"):
                persistent_notification.async_create(self.hass, shown["message"], shown["title"], tag)

    def _deliver(self, targets: list[str], title: str | None, message: str, data: dict[str, Any]) -> None:
        async def deliver() -> None:
            # In order: a removal must not overtake the notification it removes.
            async with self._lock:
                await asyncio.gather(*(self._send(target, title, message, data) for target in targets))

        if targets:
            self._run(deliver(), "send notifications")

    async def _send(self, target: str, title: str | None, message: str, data: dict[str, Any]) -> None:
        """Send to one recipient. A failure never affects the others."""
        try:
            if service := self._mobile_action(target):
                payload = {"message": message, "data": data} | ({"title": title} if title else {})
                await self.hass.services.async_call("notify", service, payload, blocking=True)
            elif title:
                # Other recipients know neither tags nor removal.
                payload = {"entity_id": target, "message": f"{title}: {message}"}
                state = self.hass.states.get(target)
                if state and state.attributes.get(ATTR_SUPPORTED_FEATURES, 0) & NotifyEntityFeature.TITLE:
                    payload |= {"message": message, "title": title}
                await self.hass.services.async_call("notify", "send_message", payload, blocking=True)
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Could not notify %s: %s", target, err)

    def _mobile_action(self, entity_id: str) -> str | None:
        """Return the action of the mobile app; unlike its entity it supports tags."""
        entity = er.async_get(self.hass).async_get(entity_id)
        if entity is None or entity.platform != MOBILE_APP or not entity.config_entry_id:
            return None
        entry = self.hass.config_entries.async_get_entry(entity.config_entry_id)
        if entry is None or MOBILE_APP not in self.hass.config.components:
            return None
        from homeassistant.components.mobile_app.util import get_notify_service  # noqa: PLC0415

        try:
            return get_notify_service(self.hass, entry.data["webhook_id"])
        except KeyError:
            return None
