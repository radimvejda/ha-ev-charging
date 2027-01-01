# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Simulated cars and chargers."""

from datetime import timedelta
from pathlib import Path

from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import ConfigSubentryData
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import section
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.ev_charging.form_sections import (
    CAR_SECTIONS,
    CHARGER_SECTIONS,
    OPTION_SECTIONS,
    section_of,
)

STATES = {
    "connection_disconnected": ["free"],
    "connection_connected": ["insert", "pause", "charging", "end"],
    "state_charging": ["charging"],
    "state_complete": ["end"],
    "state_fault": ["fault", "leak"],
}


@pytest.fixture
def hass_config_dir() -> str:
    """Load the integration from this repository."""
    return str(Path(__file__).parent.parent)


@pytest.fixture(autouse=True)
def _enable(enable_custom_integrations):
    return


def every(*rows, **minutes):
    """Return rows with how often a car is asked for data by its situation."""
    return [{"situation": situation, "minutes": value} for situation, value in minutes.items()] + list(rows)


def car(name="ONE", *, drop=(), capacity=40, **settings):
    """Return a car subentry."""
    n = name.lower()
    entities = {
        "soc": f"sensor.{n}_soc",
        "plugged_in": f"binary_sensor.{n}_plug",
        "charging": f"binary_sensor.{n}_charging",
        "fault": f"binary_sensor.{n}_fault",
        "force_poll": f"button.{n}_poll",
        "telemetry": f"sensor.{n}_time",
        "battery_power": f"sensor.{n}_power",
    }
    return ConfigSubentryData(
        subentry_type="car",
        title=name,
        unique_id=None,
        data={
            "entities": {k: v for k, v in entities.items() if k not in drop},
            "states": {
                "plugged_in_connected": ["on"],
                "plugged_in_disconnected": ["off"],
                "charging_charging": ["on"],
                "fault_fault": ["on"],
            },
            "settings": {
                "battery_capacity_kwh": capacity,
                "phases": 3,
                "intervals": every(charging=5),
                **settings,
            },
        },
    )


def charger(name="A", *, only=None, **settings):
    """Return a charger subentry."""
    n = name.lower()
    entities = {
        "switch": f"switch.{n}",
        # One entity answers both questions, as many chargers do.
        "connection": f"sensor.{n}_state",
        "state": f"sensor.{n}_state",
        "power": f"sensor.{n}_power",
        "energy_total": f"sensor.{n}_energy",
        "current_limit": f"number.{n}_limit",
    }
    return ConfigSubentryData(
        subentry_type="charger",
        title=name,
        unique_id=None,
        data={
            "entities": {k: v for k, v in entities.items() if only is None or k in only},
            "states": STATES,
            "settings": {"phases": 3, "max_current": 16, "current_control": True, **settings},
        },
    )


class World:
    """Physical world behind the entities."""

    def __init__(self, hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
        """Register services of the simulated devices."""
        self.hass, self.freezer = hass, freezer
        self.calls: list[tuple[str, object]] = []
        self.broken: set[str] = set()
        self.silent: set[str] = set()
        self.polls = 0

        async def switch(call):
            entity_id = call.data["entity_id"]
            self.calls.append((call.service, entity_id))
            if entity_id not in self.silent:
                self.set(entity_id, "on" if call.service == "turn_on" else "off")

        async def press(call):
            entity_id = call.data["entity_id"]
            self.polls += 1
            self.calls.append(("press", entity_id))
            if entity_id in self.broken:
                raise RuntimeError("cloud is down")
            if entity_id.endswith("_poll") and entity_id not in self.silent:
                self.fresh(entity_id[7:-5])

        async def set_value(call):
            entity_id = call.data["entity_id"]
            self.calls.append(("set", call.data["value"]))
            self.set(entity_id, call.data["value"], min=8, max=16, step=1)

        self._services = (
            ("switch", "turn_on", switch),
            ("switch", "turn_off", switch),
            ("button", "press", press),
            ("number", "set_value", set_value),
        )

    def set(self, entity_id, state, **attributes):
        """Set a state."""
        self.hass.states.async_set(entity_id, str(state), attributes)

    def fresh(self, name):
        """Deliver telemetry."""
        self.set(f"sensor.{name}_time", dt_util.utcnow().isoformat())

    def add_car(self, name, soc=50, plug="off", charging="off"):
        """Create entities of a car."""
        self.set(f"sensor.{name}_soc", soc)
        self.set(f"binary_sensor.{name}_plug", plug)
        self.set(f"binary_sensor.{name}_charging", charging)
        self.set(f"sensor.{name}_power", 0, unit_of_measurement="W")
        self.fresh(name)

    def add_charger(self, name, state="free", switch="off", energy=100):
        """Create entities of a charger."""
        self.set(f"switch.{name}", switch)
        self.set(f"sensor.{name}_state", state)
        self.set(f"sensor.{name}_power", 0, unit_of_measurement="W")
        self.set(f"sensor.{name}_energy", energy, unit_of_measurement="kWh")
        self.set(f"number.{name}_limit", 16, min=8, max=16, step=1)

    async def setup(self, *subentries, **options):
        """Load the integration."""
        self.entry = MockConfigEntry(
            domain="ev_charging",
            version=2,
            minor_version=5,
            options=options,
            subentries_data=list(subentries),
        )
        self.entry.add_to_hass(self.hass)
        assert await self.hass.config_entries.async_setup(self.entry.entry_id)
        # Loading our platforms registers real actions; replace them by the simulation.
        for service in self._services:
            self.hass.services.async_register(*service)
        await self.settle()
        return self.manager

    @property
    def manager(self):
        """Return the running manager."""
        return self.entry.runtime_data

    def id(self, name):
        """Return ID of a device."""
        return next(s.subentry_id for s in self.entry.subentries.values() if s.title == name)

    def session(self, name="A"):
        """Return running session."""
        return self.manager.sessions.get(self.id(name))

    async def settle(self):
        """Let everything finish."""
        await self.hass.async_block_till_done(wait_background_tasks=True)

    async def wait(self, seconds, step=10):
        """Move time in steps of the manager's tick, or in longer ones when nothing happens meanwhile."""
        while seconds > 0:
            self.freezer.tick(timedelta(seconds=min(step, seconds)))
            seconds -= step
            async_fire_time_changed(self.hass)
            await self.settle()

    async def finish(self):
        """Wait until an ended session is in the history even when no more data come."""
        await self.wait(620)

    async def act(self, action, **data):
        """Call an action of the integration."""
        await self.hass.services.async_call(
            "ev_charging", action, data, blocking=True, return_response=action == "get_history"
        )
        await self.settle()

    async def plug(self, car_name="one", name="a"):
        """Connect a cable."""
        self.set(f"sensor.{name}_state", "insert")
        if car_name:
            self.set(f"binary_sensor.{car_name}_plug", "on")
        await self.settle()

    async def charge(self, car_name="one", name="a", watts=11000):
        """Start taking power."""
        self.set(f"sensor.{name}_state", "charging")
        self.set(f"sensor.{name}_power", watts, unit_of_measurement="W")
        if car_name:
            self.set(f"binary_sensor.{car_name}_charging", "on")
        await self.settle()

    async def pause(self, car_name="one", name="a", state="pause"):
        """Stop taking power."""
        self.set(f"sensor.{name}_state", state)
        self.set(f"sensor.{name}_power", 0, unit_of_measurement="W")
        if car_name:
            self.set(f"binary_sensor.{car_name}_charging", "off")
        await self.settle()


@pytest.fixture
async def world(hass, freezer):
    """Return the simulated world."""
    result = World(hass, freezer)
    for name in ("one", "two"):
        result.add_car(name)
    for name in ("a", "b"):
        result.add_charger(name)
    yield result
    if hasattr(result, "entry") and result.entry.state.value == "loaded":
        await hass.config_entries.async_unload(result.entry.entry_id)


SECTIONS = {"car": CAR_SECTIONS, "charger": CHARGER_SECTIONS, "options": OPTION_SECTIONS}


def offered(schema):
    """Return what the form of states offers, in the shape in which it is sent back."""
    return {
        str(name): {
            str(key): key.default() for key in part.schema.schema if not str(key).endswith(("_id", "_add"))
        }
        for name, part in schema.schema.items()
        if isinstance(part, section)
    }


async def open_form(flows, *args, **kwargs):
    """Open the form with entities; that of an existing device is a step of its menu."""
    flow = await flows.async_init(*args, **kwargs)
    if flow["type"] == "menu":
        flow = await flows.async_configure(flow["flow_id"], {"next_step_id": "device"})
    return flow


async def send(flows, flow_id, data):
    """Send a form, and store the device once its menu is reached."""
    result = await flows.async_configure(flow_id, data)
    if result["type"] == "menu":
        result = await flows.async_configure(flow_id, {"next_step_id": "save"})
    return result


def nest(sections, values):
    """Return flat values in the shape in which the form sends them."""
    result = {key: value for key, value in values.items() if not section_of(sections, key)}
    return result | {
        name: {key: values[key] for key in names if key in values} for name, names in sections.items()
    }


def filled(kind, **values):
    """Return values of the first step of a form in its sections."""
    return nest(SECTIONS[kind], values)


def fields_of(schema):
    """Return fields of a form by name, without its sections."""
    result = {}
    for key, value in schema.schema.items():
        if isinstance(value, section):
            result |= fields_of(value.schema)
        else:
            result[str(key)] = (key, value)
    return result
