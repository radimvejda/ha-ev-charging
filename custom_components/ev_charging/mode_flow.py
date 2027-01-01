# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Steps of the form of a car with modes of automatic charging, all in one list."""

from __future__ import annotations

from collections.abc import Mapping
from functools import partialmethod
from typing import Any
from uuid import uuid4

from homeassistant.config_entries import ConfigSubentryFlow, SubentryFlowResult
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import selector
import probatio as vol

from . import readings
from .const import CONF_MODES, CONF_SETTINGS, DOMAIN, SUBENTRY_GOALS, AtEnd, ModeKind
from .form_fields import (
    AFTER,
    BACK,
    CONF_NAME,
    DELETE,
    NUMBERS,
    after_field,
    entity_or,
    is_entity,
    number_field,
)
from .modes import DAYS, Mode
from .preview import async_texts

# Every mode in the menu is a step, and steps have to be known in advance.
MOST_MODES = 10
RESERVE = {ModeKind.INTERVAL: 0, ModeKind.CONTINUOUS: 5}


def shown_days(days: tuple[str, ...], texts: Mapping[str, str]) -> str:
    """Return days as text, three and more in a row as a range."""
    chosen = [day in days for day in DAYS]
    if not any(chosen) or all(chosen):
        return texts["every_day"]
    runs: list[list[str]] = []
    for index, day in enumerate(DAYS):
        if not chosen[index]:
            continue
        if index and chosen[index - 1]:
            runs[-1].append(texts[f"day_{day}"])
        else:
            runs.append([texts[f"day_{day}"]])
    return ", ".join(f"{run[0]}–{run[-1]}" if len(run) > 2 else ", ".join(run) for run in runs)


class ModeSteps(ConfigSubentryFlow):
    """A menu with modes, and a form for each kind of them."""

    _draft: dict[str, Any] | None
    _entities: dict[str, str]
    _mode: int | None = None
    _kind = ModeKind.INTERVAL

    @property
    def _modes(self) -> list[dict[str, Any]]:
        return list((self._draft or {}).get(CONF_SETTINGS, {}).get(CONF_MODES) or [])

    def _keep_modes(self, modes: list[dict[str, Any]]) -> None:
        draft = self._draft or {}
        self._draft = {**draft, CONF_SETTINGS: {**draft.get(CONF_SETTINGS, {}), CONF_MODES: modes}}

    def _more_steps(self) -> list[str]:
        return ["automatic"] if self._entities.get("soc") else []

    def _menu_texts(self) -> dict[str, str]:
        return {"modes": ", ".join(mode[CONF_NAME] for mode in self._modes) or "–"}

    async def async_step_automatic(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Show all modes and offer another one."""
        texts = await async_texts(self.hass, "common")
        modes = self._modes
        placeholders: dict[str, str] = {}
        for index, row in enumerate(modes):
            placeholders[f"name_{index}"] = row[CONF_NAME]
            placeholders[f"text_{index}"] = self._describe(Mode.from_stored(row), texts)
        add = ["add_interval", "add_continuous"] if len(modes) < MOST_MODES else []
        return self.async_show_menu(
            step_id="automatic",
            menu_options=[*(f"mode_{index}" for index in range(len(modes))), *add, "menu"],
            description_placeholders=placeholders,
        )

    def _describe(self, mode: Mode, texts: Mapping[str, str]) -> str:
        """Return a mode on one line."""
        if entity_id := mode.target_entity:
            state = self.hass.states.get(entity_id)
            entry = er.async_get(self.hass).async_get(entity_id)
            own = entry and entry.platform == DOMAIN and self._goal_names().get(entry.unique_id)
            goal = own or (state.name if state else entity_id)
            if (value := readings.number(self.hass, entity_id)) is not None:
                goal = texts["mode_target_now"].format(name=goal, value=f"{value:g}")
            else:
                goal = texts["mode_target_none"].format(name=goal)
        else:
            goal = f"{float(mode.target):g} %"
        return " · ".join(
            (
                f"{mode.start:%H:%M}–{mode.end:%H:%M}" if mode.timed else texts["mode_continuous"],
                texts["mode_reserve"].format(value=f"{mode.reserve:g}"),
                shown_days(mode.days, texts),
                texts["mode_target"].format(target=goal),
            )
        )

    def _goal_names(self) -> dict[str, str]:
        """Return names of own targets by unique ID of their entities."""
        return {
            f"{goal_id}_goal": goal[CONF_NAME]
            for subentry in self._get_entry().subentries.values()
            if subentry.subentry_type == SUBENTRY_GOALS
            for goal_id, goal in subentry.data["targets"].items()
        }

    async def _open_mode(self, index: int, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Open a mode from the list."""
        self._mode = index
        return await self._mode_form(ModeKind(self._modes[index]["kind"]), None)

    async def async_step_add_interval(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Add a mode with an interval."""
        self._mode = None
        return await self._mode_form(ModeKind.INTERVAL, None)

    async def async_step_add_continuous(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Add a mode that applies all day."""
        self._mode = None
        return await self._mode_form(ModeKind.CONTINUOUS, None)

    async def async_step_interval(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Edit a mode with an interval."""
        return await self._mode_form(ModeKind.INTERVAL, user_input)

    async def async_step_continuous(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Edit a mode that applies all day."""
        return await self._mode_form(ModeKind.CONTINUOUS, user_input)

    def _check_mode(self, kind: ModeKind, values: dict[str, Any]) -> dict[str, str]:
        """Refuse a mode that could never charge."""
        target = values.get("target")
        if not values[CONF_NAME].strip():
            return {CONF_NAME: "name_required"}
        if kind is ModeKind.INTERVAL and values["start"] == values["end"]:
            return {"end": "mode_interval_empty"}
        if target is None:
            return {"target": "mode_target_required"}
        if is_entity(target):
            value = readings.number(self.hass, target)
            if readings.state_of(self.hass, target) and (value is None or not 0 <= value <= 100):
                return {"target": "mode_target_entity"}
        elif float(target) <= values["reserve"]:
            return {"reserve": "mode_reserve_high"}
        return {}

    async def _mode_form(self, kind: ModeKind, user_input: dict[str, Any] | None) -> SubentryFlowResult:
        modes, index = self._modes, self._mode
        errors: dict[str, str] = {}
        if user_input is not None:
            values = dict(user_input)
            after = values.pop(AFTER, None)
            if after == BACK:
                return await self.async_step_automatic()
            if after == DELETE and index is not None:
                modes.pop(index)
            elif not (errors := self._check_mode(kind, values)):
                mode = {
                    **values,
                    CONF_NAME: values[CONF_NAME].strip(),
                    "kind": kind.value,
                    "id": uuid4().hex if index is None else modes[index]["id"],
                }
                if index is None:
                    modes.append(mode)
                else:
                    modes[index] = mode
            if not errors:
                self._keep_modes(modes)
                return await self.async_step_automatic()
        if user_input is not None:
            filled = user_input
        elif index is not None:
            filled = modes[index]
        else:
            filled = await self._new_mode(kind)
        target = entity_or(NUMBERS, number_field(5, 100, 1, "%"))
        if not isinstance(filled.get("target"), int | float):
            target = target.starting_with("entity")
        timed = kind is ModeKind.INTERVAL
        schema: dict[Any, Any] = {vol.Required(CONF_NAME): selector.TextSelector()}
        if timed:
            schema |= {
                vol.Required("start", default="00:00:00"): selector.TimeSelector(),
                vol.Required("end", default="06:00:00"): selector.TimeSelector(),
            }
        schema |= {
            vol.Optional("days"): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=list(DAYS),
                    multiple=True,
                    translation_key="days",
                    mode=selector.SelectSelectorMode.LIST,
                )
            ),
            # Checked here, so that the form can be left also without it
            vol.Optional("target"): target,
            vol.Required("reserve", default=RESERVE[kind]): number_field(0, 50, 1, "%"),
        }
        if timed:
            schema[vol.Required("at_end", default=AtEnd.FINISH.value)] = selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[item.value for item in AtEnd],
                    translation_key="at_end",
                    mode=selector.SelectSelectorMode.LIST,
                )
            )
        return self.async_show_form(
            step_id=kind.value,
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema({**schema, **after_field(delete=index is not None)}), filled
            ),
            last_step=False,
            errors=errors,
        )

    async def _new_mode(self, kind: ModeKind) -> dict[str, Any]:
        """Return values offered for a new mode."""
        texts = await async_texts(self.hass, "common")
        values: dict[str, Any] = {CONF_NAME: texts[f"mode_name_{kind.value}"]}
        registry = er.async_get(self.hass)
        goals = [registry.async_get_entity_id("number", DOMAIN, key) for key in self._goal_names()]
        if kind is ModeKind.INTERVAL and len(goals) == 1 and goals[0]:
            values["target"] = goals[0]
        return values


for _index in range(MOST_MODES):
    setattr(ModeSteps, f"async_step_mode_{_index}", partialmethod(ModeSteps._open_mode, _index))
