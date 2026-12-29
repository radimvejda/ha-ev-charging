# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Run pytest with a Home Assistant newer than the one its test plugin was released for."""

# Has to come first: Home Assistant replaces httpx, which the test plugin imports.
import homeassistant  # noqa: F401, I001
from homeassistant.components import logger
from homeassistant.components.logger import helpers
import pytest

if not hasattr(logger, "_clear_logger_overwrites"):
    # The plugin still imports it from its former place.
    logger._clear_logger_overwrites = helpers._clear_logger_overwrites

if __name__ == "__main__":
    raise SystemExit(pytest.main())
