# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""The step of the form of a car with modes of automatic charging, all in one list."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from homeassistant.config_entries import ConfigSubentryFlow, SubentryFlowResult
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import selector
import probatio as vol

from . import readings
from .const import CONF_MODES, CONF_SETTINGS, DOMAIN, SUBENTRY_GOALS, AtEnd, ModeKind
from .form_fields import (
    CONF_NAME,
    NUMBERS,
    number_field,
)
from .modes import DAYS, Mode
from .preview import async_texts

# Used when the field is empty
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


def modes_field(texts: Mapping[str, str]) -> selector.ObjectSelector:
    """Return the list of modes.

    A row shows chosen values as they are, without a translation, so the names themselves are the choices.
    """

    def choice(names: list[str], *, multiple: bool = False) -> selector.ObjectSelectorField:
        mode = selector.SelectSelectorMode.LIST
        config = selector.SelectSelectorConfig(options=names, multiple=multiple, mode=mode)
        return {"selector": selector.SelectSelector(config)}

    return selector.ObjectSelector(
        selector.ObjectSelectorConfig(
            multiple=True,
            translation_key="modes",
            fields={
                CONF_NAME: {"required": True, "selector": selector.TextSelector()},
                "kind": {"required": True, **choice([texts["mode_interval"], texts["mode_continuous"]])},
                "start": {"selector": selector.TimeSelector()},
                "end": {"selector": selector.TimeSelector()},
                "target": {"selector": number_field(5, 100, 1, "%")},
                "target_entity": {
                    "selector": selector.EntitySelector(selector.EntitySelectorConfig(domain=NUMBERS))
                },
                "days": choice([texts[f"day_{day}"] for day in DAYS], multiple=True),
                "reserve": {"selector": number_field(0, 50, 1, "%")},
                "at_end": choice([texts["mode_finish"], texts["mode_stop"]]),
            },
        )
    )


class ModeSteps(ConfigSubentryFlow):
    """A list of modes with a button that adds another one."""

    _draft: dict[str, Any] | None
    _entities: dict[str, str]

    if TYPE_CHECKING:

        async def async_step_menu(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
            """Return to the menu of the car."""

    @property
    def _modes(self) -> list[dict[str, Any]]:
        return list((self._draft or {}).get(CONF_SETTINGS, {}).get(CONF_MODES) or [])

    def _keep_modes(self, modes: list[dict[str, Any]]) -> None:
        draft = self._draft or {}
        self._draft = {**draft, CONF_SETTINGS: {**draft.get(CONF_SETTINGS, {}), CONF_MODES: modes}}

    def _more_steps(self) -> list[str]:
        return ["automatic"] if self._entities.get("soc") else []

    async def _menu_texts(self) -> dict[str, str]:
        """Return modes as they are, with the present values of their targets."""
        texts = await async_texts(self.hass, "common")
        lines = [
            f"- **{row[CONF_NAME]}:** {self._describe(Mode.from_stored(row), texts)}" for row in self._modes
        ]
        return {"modes": "\n\n" + "\n".join(lines) if lines else ""}

    def _row(self, mode: Mapping[str, Any], texts: Mapping[str, str]) -> dict[str, Any]:
        """Return a stored mode as a row of the list."""
        row = {
            CONF_NAME: mode[CONF_NAME],
            "kind": texts[f"mode_{mode['kind']}"],
            "start": mode.get("start"),
            "end": mode.get("end"),
            "days": [texts[f"day_{day}"] for day in mode.get("days") or []],
            "target_entity" if isinstance(mode["target"], str) else "target": mode["target"],
            "reserve": mode.get("reserve"),
            "at_end": texts["mode_stop"] if mode.get("at_end") == AtEnd.STOP else None,
        }
        return {key: value for key, value in row.items() if value not in (None, [])}

    def _from_row(self, row: Mapping[str, Any], texts: Mapping[str, str]) -> dict[str, Any]:
        """Return a mode from a row, with those values that its kind uses."""
        name = row[CONF_NAME].strip()
        timed = row["kind"] == texts["mode_interval"]
        kind = ModeKind.INTERVAL if timed else ModeKind.CONTINUOUS
        # The name tells which mode it was, rows can be moved and carry no ID.
        known = {mode[CONF_NAME].casefold(): mode["id"] for mode in self._modes}
        mode: dict[str, Any] = {
            "id": known.get(name.casefold()) or uuid4().hex,
            CONF_NAME: name,
            "kind": kind.value,
            "days": [day for day in DAYS if texts[f"day_{day}"] in (row.get("days") or [])],
            "target": row.get("target_entity") or row.get("target"),
            "reserve": RESERVE[kind] if row.get("reserve") is None else row["reserve"],
        }
        if timed:
            stop = row.get("at_end") == texts["mode_stop"]
            mode |= {
                "start": row.get("start"),
                "end": row.get("end"),
                "at_end": (AtEnd.STOP if stop else AtEnd.FINISH).value,
            }
        return mode

    def _check_mode(self, row: Mapping[str, Any], mode: Mapping[str, Any]) -> str | None:
        """Return why a mode could never charge."""
        target = mode["target"]
        if not mode[CONF_NAME]:
            return "mode_name_required"
        if mode["kind"] == ModeKind.INTERVAL:
            if not mode["start"] or not mode["end"]:
                return "mode_interval_required"
            if mode["start"] == mode["end"]:
                return "mode_interval_empty"
        if target is None:
            return "mode_target_required"
        if row.get("target_entity") and row.get("target") is not None:
            return "mode_target_twice"
        if isinstance(target, str):
            value = readings.number(self.hass, target)
            if readings.state_of(self.hass, target) and (value is None or not 0 <= value <= 100):
                return "mode_target_entity"
        elif target <= mode["reserve"]:
            return "mode_reserve_high"
        return None

    async def async_step_automatic(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Edit all modes."""
        texts = await async_texts(self.hass, "common")
        errors: dict[str, str] = {}
        wrong = ""
        rows = [self._row(mode, texts) for mode in self._modes]
        if user_input is not None:
            rows = user_input.get(CONF_MODES) or []
            modes = [self._from_row(row, texts) for row in rows]
            names: set[str] = set()
            for row, mode in zip(rows, modes, strict=True):
                name = mode[CONF_NAME].casefold()
                if error := "mode_name_twice" if name in names else self._check_mode(row, mode):
                    errors, wrong = {CONF_MODES: error}, mode[CONF_NAME]
                    break
                names.add(name)
            else:
                self._keep_modes(modes)
                return await self.async_step_menu()
        return self.async_show_form(
            step_id="automatic",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema({vol.Optional(CONF_MODES): modes_field(texts)}), {CONF_MODES: rows}
            ),
            last_step=False,
            errors=errors,
            description_placeholders={"mode": wrong},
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
