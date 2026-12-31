# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""What the states of the selected entities mean: the second step of the form of a car or a charger.

Every state of an entity has one meaning. An entity that answers more questions, for example about the
cable and about charging, has one common part of the form. The stored shape is ``{key}_{meaning}: [states]``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers import selector
import probatio as vol

from .const import CONF_ENTITIES, CONF_STATES
from .form_fields import PHASE_COUNTS, choice_field, is_binary
from .states import (
    CHARGING,
    COMPLETE,
    CONNECTED,
    DISCONNECTED,
    FAULT,
    IGNORED,
    NO_FAULT,
    NOT_CHARGING,
    OTHER,
    guess,
    guess_phases,
    is_fault,
    vocabulary,
)


class StateMeanings:
    """Offer, guess and store meanings of states."""

    def __init__(
        self,
        hass: HomeAssistant,
        state_keys: Mapping[str, list[str]],
        entities: Mapping[str, str],
        old: Mapping[str, Any],
    ) -> None:
        """Take the selected entities, what they can mean, and the stored settings of the device."""
        self._hass = hass
        self._state_keys = state_keys
        self._entities = entities
        self._old = old

    def explained(self) -> dict[str, list[str]]:
        """Return selected entities whose states need a meaning, with what they can mean."""
        return {
            key: meanings
            for key, meanings in self._state_keys.items()
            if key in self._entities and not (key == "phases" and self._numeric(self._entities[key]))
        }

    def _numeric(self, entity_id: str) -> bool:
        """Return whether an entity reports a number, which needs no explanation."""
        if entity_id.split(".", 1)[0] in ("number", "input_number"):
            return True
        state = self._hass.states.get(entity_id)
        if state is None or not entity_id.startswith("sensor.") or state.attributes.get("options"):
            return False
        try:
            float(state.state)
        except ValueError:
            return False
        return True

    def parts(self) -> dict[str, list[str]]:
        """Return parts of the form, one for every entity, with the questions that the entity answers."""
        groups: dict[tuple[str, bool], list[str]] = {}
        for key in self.explained():
            groups.setdefault((self._entities[key], key == "phases"), []).append(key)
        return {
            "both" if self._cable(keys) and self._activity(keys) else keys[0]: keys
            for keys in groups.values()
        }

    @staticmethod
    def _cable(keys: list[str]) -> str | None:
        """Return the question about the cable, if the entity answers it."""
        return next((key for key in keys if key in ("connection", "plugged_in")), None)

    @staticmethod
    def _activity(keys: list[str]) -> str | None:
        """Return the question about charging, if the entity answers it."""
        return next((key for key in keys if key in ("state", "charging")), None)

    def _meanings(self, keys: list[str]) -> list[str]:
        """Return what a state of an entity can mean. A separate entity with faults replaces the others."""
        offered = {meaning for key in keys for meaning in self._state_keys[key]}
        if "fault" in self._entities and "fault" not in keys:
            offered.discard(FAULT)
        order = [DISCONNECTED, CONNECTED, CHARGING, COMPLETE, FAULT, *PHASE_COUNTS]
        return [meaning for meaning in order if meaning in offered]

    def _neutral(self, keys: list[str]) -> str:
        """Return the choice for a state that has none of the meanings."""
        if keys == ["fault"]:
            return NO_FAULT
        return IGNORED if self._cable(keys) or not self._activity(keys) else NOT_CHARGING

    def _guess_meaning(self, entity_id: str, keys: list[str], value: str) -> str:
        """Guess what a state of an entity means."""
        meanings, neutral = self._meanings(keys), self._neutral(keys)
        if keys == ["phases"]:
            if is_binary(entity_id):
                return {"off": "1", "on": "3"}.get(value, neutral)
            count = str(guess_phases(value))
            return count if count in meanings else neutral
        if is_binary(entity_id):
            if value == "off":
                return DISCONNECTED if DISCONNECTED in meanings else neutral
            return next((m for m in (CHARGING, CONNECTED, FAULT) if m in meanings), neutral)
        if is_fault(value):
            return FAULT if FAULT in meanings else neutral
        guessed = guess(value)
        if guessed in (CHARGING, COMPLETE) and guessed not in meanings and CONNECTED in meanings:
            return CONNECTED  # these prove a cable too
        return guessed if guessed in meanings else neutral

    def _known_states(self, entity_id: str) -> list[str]:
        """Return states of an entity worth offering."""
        if is_binary(entity_id):
            return ["off", "on"]
        state = self._hass.states.get(entity_id)
        raw = state.attributes.get("options") if state else None
        known = [str(value) for value in raw] if isinstance(raw, (list, tuple)) else []
        return vocabulary(state.state if state else None, known)

    def suggested(self, parts: Mapping[str, list[str]]) -> dict[str, dict[str, str]]:
        """Return the stored meaning of every state, or a guess for new entities."""
        stored, old_entities = self._old.get(CONF_STATES, {}), self._old.get(CONF_ENTITIES, {})
        result: dict[str, dict[str, str]] = {}
        for name, keys in parts.items():
            entity_id = self._entities[keys[0]]
            meanings, neutral = self._meanings(keys), self._neutral(keys)
            same = [key for key in keys if old_entities.get(key) == entity_id]
            fresh = {meaning for key in keys if key not in same for meaning in self._state_keys[key]}
            kept: dict[str, str] = {}
            # The strongest meaning is the last one.
            for meaning in (IGNORED, *PHASE_COUNTS, DISCONNECTED, CONNECTED, COMPLETE, CHARGING, FAULT):
                for key in same:
                    kept |= dict.fromkeys(stored.get(f"{key}_{meaning}", []), meaning)
            cable = self._cable(keys)
            rest = cable or ("fault" if keys == ["fault"] else None)
            others = neutral
            if rest in same:
                explicit = stored.get(f"{rest}_{OTHER}")
                if explicit is None and cable and stored.get(f"{cable}_{CONNECTED}"):
                    # Without states chosen as disconnected, every other one meant it.
                    explicit = [] if stored.get(f"{cable}_{DISCONNECTED}") else [DISCONNECTED]
                others = next(iter(explicit or []), neutral)
            row: dict[str, str] = {}
            for value in dict.fromkeys([*self._known_states(entity_id), *kept]):
                guessed = self._guess_meaning(entity_id, keys, value)
                if not same or (guessed in fresh and kept.get(value) not in (*fresh, FAULT)):
                    row[value] = guessed
                elif value in kept:
                    row[value] = kept[value] if kept[value] in meanings else neutral
                else:
                    row[value] = others
            if not same and cable and DISCONNECTED not in row.values():
                others = DISCONNECTED
            if rest and not is_binary(entity_id):
                row[f"{name}_{OTHER}"] = others
            result[name] = row
        return result

    def stored(
        self, parts: Mapping[str, list[str]], chosen: Mapping[str, Mapping[str, str]]
    ) -> dict[str, list[str]]:
        """Return meanings in the shape in which they are stored."""
        states: dict[str, list[str]] = {}
        for name, keys in parts.items():
            other = f"{name}_{OTHER}"
            for meaning in (*self._meanings(keys), IGNORED):
                if meaning in (CONNECTED, DISCONNECTED):
                    owner = self._cable(keys)
                elif meaning in (CHARGING, COMPLETE):
                    owner = self._activity(keys)
                else:
                    owner = "fault" if meaning == FAULT and "fault" in keys else keys[0]
                states[f"{owner}_{meaning}"] = [
                    value
                    for value, selected in sorted(chosen[name].items())
                    if value != other
                    and (IGNORED if selected in (NOT_CHARGING, NO_FAULT) else selected) == meaning
                ]
            if other in chosen[name]:
                rest = chosen[name][other]
                owner = self._cable(keys) or keys[0]
                states[f"{owner}_{OTHER}"] = [rest] if rest in (DISCONNECTED, FAULT) else []
        return states

    def fields(self, name: str, keys: list[str], chosen: Mapping[str, str]) -> dict[Any, Any]:
        """Return fields of one part of the form, one for every state."""
        entity_id = self._entities[keys[0]]
        # Shown only, never stored.
        part: dict[Any, Any] = {
            vol.Optional(f"{name}_id"): selector.ConstantSelector(
                selector.ConstantSelectorConfig(value=entity_id)
            )
        }
        other = f"{name}_other"
        meanings = [*self._meanings(keys), self._neutral(keys)]
        for value in sorted(set(chosen) - {other}):
            part[vol.Required(value, default=chosen[value])] = choice_field(meanings, "state_meaning")
        if not is_binary(entity_id):
            if other in chosen:
                rest = DISCONNECTED if self._cable(keys) else FAULT
                part[vol.Required(other, default=chosen[other])] = choice_field(
                    [rest, self._neutral(keys)], "state_meaning"
                )
            part[vol.Optional(f"{name}_add")] = selector.TextSelector(
                selector.TextSelectorConfig(multiple=True)
            )
        return part

    def take(
        self, parts: Mapping[str, list[str]], chosen: dict[str, dict[str, str]], sent: Mapping[str, Any]
    ) -> bool:
        """Put submitted values into the chosen meanings. Return whether states were typed in."""
        added = False
        for name, keys in parts.items():
            values = dict(sent.get(name, {}))
            values.pop(f"{name}_id", None)
            typed = [text for value in values.pop(f"{name}_add", []) if (text := value.strip())]
            chosen[name] |= values
            for value in typed:
                if value not in chosen[name]:
                    added = True
                    chosen[name][value] = self._guess_meaning(self._entities[keys[0]], keys, value)
        return added
