# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Forms for targets of automatic charging. All of them are in one group on the page of the integration."""

from __future__ import annotations

from base64 import b64encode
from collections.abc import Mapping
from functools import partialmethod
from typing import Any
from uuid import uuid4

from homeassistant.config_entries import (
    SOURCE_RECONFIGURE,
    ConfigEntryState,
    ConfigSubentry,
    ConfigSubentryFlow,
    SubentryFlowResult,
)
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import selector
from homeassistant.util import dt as dt_util
import probatio as vol

from .const import CONF_GOALS, CONF_MODES, CONF_SETTINGS, DOMAIN, SUBENTRY_CAR, SUBENTRY_GOALS, GoalKind
from .form_fields import AFTER, BACK, CONF_NAME, DELETE, after_field, number_field
from .modes import COMMON_YEAR, YEAR_DAYS, day_of_year, value_on
from .preview import async_texts

MOST_GOALS = 20
MONTHS = range(1, 13)


def chart(points: list[dict[str, Any]]) -> str:
    """Return a picture with the value during the year, as an address that a form can show."""
    width, left, top = 730, 50, 30

    def x(order: int) -> float:
        return left + (order - 1) * width / (YEAR_DAYS - 1)

    def y(value: float) -> float:
        return top + (100 - value) * 2.2

    parts = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="800" height="290" font-family="sans-serif" '
        'font-size="15" fill="#555"><rect width="800" height="290" fill="#fff"/>'
    ]
    for level in range(0, 101, 25):
        parts.append(
            f'<line x1="{left}" x2="{left + width}" y1="{y(level)}" y2="{y(level)}" stroke="#ddd"/>'
            f'<text x="{left - 8}" y="{y(level) + 5}" text-anchor="end">{level}</text>'
        )
    for month in MONTHS:
        parts.append(
            f'<text x="{x(day_of_year(15, month)):.0f}" y="278" text-anchor="middle">{month}.</text>'
        )
    # The line is straight between the entered days, so they and both ends of the year are enough.
    corners = {1: value_on(points, 1, 1), YEAR_DAYS: value_on(points, 31, 12)}
    marks = {day_of_year(int(p["day"]), int(p["month"])): float(p["value"]) for p in points}
    line = " ".join(f"{x(order):.1f},{y(value):.1f}" for order, value in sorted({**corners, **marks}.items()))
    parts.append(f'<polyline points="{line}" fill="none" stroke="#009ac7" stroke-width="4"/>')
    for order, value in marks.items():
        parts.append(
            f'<circle cx="{x(order):.1f}" cy="{y(value):.1f}" r="7" fill="#009ac7"/>'
            f'<text x="{x(order):.1f}" y="{y(value) - 14:.1f}" text-anchor="middle" fill="#111">{value:g} %</text>'
        )
    return "data:image/svg+xml;base64," + b64encode("".join([*parts, "</svg>"]).encode()).decode()


class GoalFlow(ConfigSubentryFlow):
    """Add a target to the group, or change targets in it."""

    def __init__(self) -> None:
        """Prepare values carried between steps."""
        self._goals: dict[str, dict[str, Any]] = {}
        self._goal_id: str | None = None
        self._entered: dict[str, Any] = {}
        self._months: list[str] = []

    def _group(self) -> ConfigSubentry | None:
        return next(
            (s for s in self._get_entry().subentries.values() if s.subentry_type == SUBENTRY_GOALS), None
        )

    def _load(self) -> None:
        group = self._group()
        self._goals = dict(group.data[CONF_GOALS]) if group else {}

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Choose the kind of a new target."""
        self._load()
        return self._kinds()

    def _kinds(self) -> SubentryFlowResult:
        if len(self._goals) >= MOST_GOALS:
            return self.async_abort(reason="too_many_targets")
        self._goal_id, self._entered = None, {}
        return self.async_show_menu(step_id="user", menu_options=["fixed", "year"])

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Change targets of the group."""
        self._load()
        return await self.async_step_menu()

    async def async_step_menu(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Show all targets, or the kinds when only one is being added."""
        if self.source != SOURCE_RECONFIGURE:
            return self._kinds()
        self._goal_id, self._entered = None, {}
        texts = await async_texts(self.hass, "common")
        placeholders = {}
        for index, (goal_id, goal) in enumerate(self._goals.items()):
            value = self._present(goal_id)
            shown = texts["goal_none"] if value is None else f"{value:g} %"
            placeholders[f"name_{index}"] = goal[CONF_NAME]
            placeholders[f"text_{index}"] = texts[f"goal_{goal['kind']}"].format(value=shown)
        add = ["fixed", "year"] if len(self._goals) < MOST_GOALS else []
        return self.async_show_menu(
            step_id="menu",
            menu_options=[*(f"target_{index}" for index in range(len(self._goals))), *add, "save"],
            description_placeholders=placeholders,
        )

    async def _open(self, index: int, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Open a target from the list."""
        self._goal_id = list(self._goals)[index]
        goal = self._goals[self._goal_id]
        self._entered = dict(goal)
        return await (self.async_step_year() if goal["kind"] == GoalKind.YEAR else self.async_step_fixed())

    def _name_error(self, values: Mapping[str, Any]) -> dict[str, str]:
        name = values[CONF_NAME].strip()
        if not name:
            return {CONF_NAME: "name_required"}
        if any(
            goal[CONF_NAME].casefold() == name.casefold()
            for goal_id, goal in self._goals.items()
            if goal_id != self._goal_id
        ):
            return {CONF_NAME: "name_exists"}
        return {}

    def _present(self, goal_id: str) -> float | None:
        """Return the value of a target, the one from its entity unless it was changed in this form."""
        goal, entry = self._goals[goal_id], self._get_entry()
        if entry.state is ConfigEntryState.LOADED:
            goals = entry.runtime_data.goals_config
            if goal_id in goals and goals[goal_id]["saved"] == goal["saved"]:
                return entry.runtime_data.goals.value(goal_id)
        today = dt_util.now()
        if goal["kind"] == GoalKind.YEAR:
            return value_on(goal["points"], today.day, today.month)
        return goal.get("value")

    def _used(self) -> bool:
        """Return whether a mode of a car takes its target from this one."""
        entity_id = er.async_get(self.hass).async_get_entity_id("number", DOMAIN, f"{self._goal_id}_goal")
        return entity_id is not None and any(
            mode["target"] == entity_id
            for subentry in self._get_entry().subentries.values()
            if subentry.subentry_type == SUBENTRY_CAR
            for mode in subentry.data.get(CONF_SETTINGS, {}).get(CONF_MODES) or []
        )

    async def _after(self, values: dict[str, Any]) -> tuple[SubentryFlowResult | None, dict[str, str]]:
        """Return the step to which the choice under a form leads, or why it cannot."""
        after = values.pop(AFTER, None)
        if after == BACK:
            return await self.async_step_menu(), {}
        if after == DELETE and self._goal_id:
            if self._used():
                return None, {AFTER: "target_used"}
            del self._goals[self._goal_id]
            return await self.async_step_menu(), {}
        return None, self._name_error(values)

    async def _keep(self, kind: GoalKind, values: dict[str, Any]) -> SubentryFlowResult:
        """Put a target into the group; one that is being added is stored at once."""
        self._goals[self._goal_id or uuid4().hex] = {
            **values,
            CONF_NAME: values[CONF_NAME].strip(),
            "kind": kind.value,
            # A value set in the entity applies only until the target is saved again.
            "saved": dt_util.utcnow().isoformat(),
        }
        if self.source == SOURCE_RECONFIGURE:
            return await self.async_step_menu()
        return await self.async_step_save()

    async def async_step_save(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Store the group."""
        data = {CONF_GOALS: self._goals}
        entry, group = self._get_entry(), self._group()
        if self.source == SOURCE_RECONFIGURE:
            return self.async_update_and_abort(entry, self._get_reconfigure_subentry(), data=data)
        if group:
            self.hass.config_entries.async_update_subentry(entry, group, data=data)
            return self.async_abort(reason="target_added")
        texts = await async_texts(self.hass, "common")
        return self.async_create_entry(title=texts["goals"], data=data, unique_id=SUBENTRY_GOALS)

    async def async_step_fixed(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Edit a target with a value that changes only by hand or by an automation."""
        errors: dict[str, str] = {}
        if user_input is not None:
            self._entered = values = dict(user_input)
            result, errors = await self._after(values)
            if result:
                return result
            if not errors:
                return await self._keep(GoalKind.FIXED, values)
        elif self._goal_id:
            # The present value, so that saving the form does not return an old one
            self._entered["value"] = self._present(self._goal_id)
        return self._form(
            "fixed", {vol.Optional("value"): number_field(5, 100, 1, "%")}, self._entered, errors
        )

    def _form(
        self, step_id: str, fields: dict[Any, Any], values: dict[str, Any], errors: dict[str, str]
    ) -> SubentryFlowResult:
        schema = {
            vol.Required(CONF_NAME, default=""): selector.TextSelector(),
            **fields,
            **after_field(delete=self._goal_id is not None),
        }
        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(vol.Schema(schema), values),
            last_step=False,
            errors=errors,
        )

    def _check_points(self, points: list[dict[str, Any]]) -> str | None:
        """Return why the entered days cannot be used."""
        if not points:
            return "points_required"
        orders = []
        for point in points:
            try:
                orders.append(day_of_year(int(point["day"]), int(point["month"])))
            except ValueError:
                return "point_not_in_month"
        return "point_twice" if len(set(orders)) < len(orders) else None

    async def async_step_year(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Edit a target that changes during the year, by entered days."""
        if not self._months:
            texts = await async_texts(self.hass, "selector")
            self._months = [texts[f"month.options.{month}"] for month in MONTHS]
        errors: dict[str, str] = {}
        if user_input is not None:
            # The list shows a chosen month as it is, so the names themselves are the choices.
            points = [
                {**point, "month": self._months.index(point["month"]) + 1}
                for point in user_input.get("points") or []
            ]
            self._entered = values = {**user_input, "points": points}
            result, errors = await self._after(values)
            if result:
                return result
            if not errors and (error := self._check_points(points)):
                errors = {"points": error}
            if not errors:
                return await self.async_step_preview()
        points = [
            {**point, "month": self._months[int(point["month"]) - 1]}
            for point in self._entered.get("points") or []
        ]
        field = selector.ObjectSelector(
            selector.ObjectSelectorConfig(
                multiple=True,
                translation_key="points",
                fields={
                    "day": {"required": True, "selector": number_field(1, 31, 1, "")},
                    "month": {
                        "required": True,
                        "selector": selector.SelectSelector(
                            selector.SelectSelectorConfig(
                                options=self._months, mode=selector.SelectSelectorMode.DROPDOWN
                            )
                        ),
                    },
                    "value": {"required": True, "selector": number_field(5, 100, 1, "%")},
                },
            )
        )
        return self._form(
            "year", {vol.Optional("points"): field}, {**self._entered, "points": points}, errors
        )

    async def async_step_preview(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Show the value during the year before it is used."""
        points, today = self._entered["points"], dt_util.now()
        header = " | ".join(f"{month}." for month in MONTHS)
        row = " | ".join(str(value_on(points, 15, month)) for month in MONTHS)
        return self.async_show_menu(
            step_id="preview",
            menu_options=["keep", "year"],
            description_placeholders={
                "chart": f"![{COMMON_YEAR}]({chart(points)})",
                "table": f"| {header} |\n|{'--:|' * 12}\n| {row} |",
                "today": str(value_on(points, today.day, today.month)),
            },
        )

    async def async_step_keep(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Use the target that was shown."""
        return await self._keep(GoalKind.YEAR, self._entered)


for _index in range(MOST_GOALS):
    setattr(GoalFlow, f"async_step_target_{_index}", partialmethod(GoalFlow._open, _index))
