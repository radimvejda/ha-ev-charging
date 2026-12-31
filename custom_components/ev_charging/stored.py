# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Conversion of dataclasses to stored data and back, by the types of their fields."""

from __future__ import annotations

from dataclasses import MISSING, asdict, fields, is_dataclass
from datetime import datetime
from enum import Enum
from functools import cache
import math
from types import UnionType
from typing import Any, Union, get_args, get_origin, get_type_hints

from homeassistant.util import dt as dt_util


def to_stored(item: Any) -> dict[str, Any]:
    """Return a JSON serializable copy of a dataclass."""

    def convert(value: Any) -> Any:
        if isinstance(value, datetime):
            return value.isoformat()
        if isinstance(value, Enum):
            return value.value
        if isinstance(value, dict):
            return {key: convert(part) for key, part in value.items()}
        if isinstance(value, list):
            return [convert(part) for part in value]
        return value

    return convert(asdict(item))


def from_stored[T](cls: type[T], data: Any) -> T:
    """Restore a dataclass; raise ValueError when a value cannot be used.

    Unknown fields come from another version and are left out, missing ones get their default values.
    """
    if not isinstance(data, dict):
        raise ValueError(f"{cls.__name__}: not a dictionary")
    kinds = _kinds(cls)  # type: ignore[arg-type]
    values = {}
    for item in fields(cls):  # type: ignore[arg-type]
        if item.name in data:
            values[item.name] = _value(kinds[item.name], data[item.name], f"{cls.__name__}.{item.name}")
        elif item.default is MISSING and item.default_factory is MISSING:
            raise ValueError(f"{cls.__name__}.{item.name}: missing")
    return cls(**values)


@cache
def _kinds(cls: type) -> dict[str, Any]:
    return get_type_hints(cls)


def _value(kind: Any, value: Any, name: str) -> Any:
    if get_origin(kind) in (Union, UnionType):
        if value is None:
            return None
        kind = next(part for part in get_args(kind) if part is not type(None))
    if is_dataclass(kind):
        return from_stored(kind, value)  # type: ignore[arg-type]
    if get_origin(kind) is dict:
        if isinstance(value, dict):
            return {key: _value(get_args(kind)[1], part, f"{name}.{key}") for key, part in value.items()}
    elif get_origin(kind) is list:
        if isinstance(value, list):
            return [_value(get_args(kind)[0], part, name) for part in value]
    elif issubclass(kind, datetime):
        if isinstance(value, str) and (moment := dt_util.parse_datetime(value)) and moment.tzinfo:
            return moment
    elif kind is float:
        if isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value):
            return value
    elif issubclass(kind, Enum):
        return kind(value)
    elif type(value) is kind:
        return value
    elif kind is int and isinstance(value, float) and value.is_integer():
        return int(value)
    raise ValueError(f"{name}: unexpected value {value!r}")
