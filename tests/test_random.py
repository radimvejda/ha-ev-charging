# Copyright (C) 2026 radimvejda
# SPDX-License-Identifier: GPL-3.0-or-later
"""Random events at two cars and two chargers. After each of them the rules below have to apply.

A failed scenario is repeated by its number: tests/run.py "tests/test_random.py::test_rules[7]".
"""

from copy import deepcopy
import random

from homeassistant.core import callback
from homeassistant.exceptions import ServiceValidationError
import pytest

from custom_components.ev_charging.const import EVENT_SESSION_FINISHED, SessionState
from custom_components.ev_charging.engine import actions

from .conftest import car, charger

SCENARIOS, STEPS = 12, 40


class Scenario:
    """Random events and what must always apply."""

    def __init__(self, hass, storage, world, seed):
        """Start with the cars free."""
        self.hass, self.storage, self.world = hass, storage, world
        self.random = random.Random(seed)
        self.energy = {"a": 100.0, "b": 100.0}
        self.provided: dict[str, float] = {}
        self.finished: list[str] = []
        self.log: list[str] = []

    async def step(self):
        """Do one random thing."""
        name = self.random.choice(
            ["plug"] * 4 + ["charge"] * 6 + ["wait"] * 8 + ["start"] * 4 + ["pause"] * 3 + ["stop"] * 2
            + ["leave", "leave", "switch", "outage", "limit", "select", "restart", "power_cut"]
        )  # fmt: skip
        car_name, charger_name = self.random.choice(["one", "two"]), self.random.choice("ab")
        self.log.append(f"{name} {car_name} {charger_name}")
        try:
            await getattr(self, name)(car_name, charger_name)
        except ServiceValidationError:
            self.log[-1] += " refused"
        await self.world.settle()

    async def plug(self, car_name, name):
        """Connect a car."""
        await self.world.plug(car_name, name)

    async def charge(self, car_name, name):
        """Let the car take power."""
        await self.world.charge(car_name, name, self.random.choice([3700, 7400, 11000]))

    async def pause(self, car_name, name):
        """Stop taking power."""
        await self.world.pause(car_name, name, self.random.choice(["pause", "end"]))

    async def leave(self, car_name, name):
        """Disconnect the cable."""
        await self.world.pause(car_name, name, "free")
        self.world.set(f"binary_sensor.{car_name}_plug", "off")

    async def wait(self, car_name, name):
        """Let time pass; chargers that charge deliver energy."""
        seconds = self.random.choice([20, 60, 130, 310, 660])
        for key in self.energy:
            if self.hass.states.get(f"sensor.{key}_state").state == "charging":
                self.energy[key] = round(self.energy[key] + 7 * seconds / 3600, 2)
        await self.world.wait(seconds)
        for key, value in self.energy.items():
            self.world.set(f"sensor.{key}_energy", value, unit_of_measurement="kWh")

    async def start(self, car_name, name):
        """Ask for charging."""
        data = {"car": car_name.upper()} if self.random.random() < 0.5 else {}
        await self.world.act("start_charging", charger=name.upper(), **data)

    async def stop(self, car_name, name):
        """Ask for the end."""
        await self.world.act("stop_charging", charger=name.upper())

    async def select(self, car_name, name):
        """Choose the car by hand."""
        await self.world.act("assign_car", charger=name.upper(), mode="manual", car=car_name.upper())

    async def switch(self, car_name, name):
        """Use the charger directly."""
        self.world.set(f"switch.{name}", self.random.choice(["on", "off"]))

    async def outage(self, car_name, name):
        """Lose an entity."""
        lost = [f"sensor.{name}_state", f"switch.{name}", f"sensor.{name}_energy", f"sensor.{car_name}_soc"]
        self.world.set(self.random.choice(lost), "unavailable")

    async def limit(self, car_name, name):
        """Change the power that is left for charging."""
        self.world.set("sensor.grid", self.random.choice([1000, 6000, 15000]), unit_of_measurement="W")

    async def restart(self, car_name, name):
        """Load the integration again."""
        await self._load(None)

    async def power_cut(self, car_name, name):
        """Load the integration with the files that are now on the disk."""
        await self._load(deepcopy(self.storage))
        self.provided.clear()

    async def _load(self, files):
        entry_id = self.world.entry.entry_id
        await self.hass.config_entries.async_unload(entry_id)
        if files is not None:
            self.storage.clear()
            self.storage.update(files)
        assert await self.hass.config_entries.async_setup(entry_id)
        for service in self.world._services:
            self.hass.services.async_register(*service)

    def check(self):
        """Compare the present state with the rules."""
        manager = self.world.manager
        store = manager.store
        # A car is at one charger at most.
        cars = [car_id for key in manager.chargers if (car_id := manager.assigned_car(key))]
        assert len(cars) == len(set(cars))
        for charger_id, session in store.sessions.items():
            assert session.charger_id == charger_id
            assert session.state not in (SessionState.STOPPING, SessionState.SETTLING)
            assert session.car_id is None or session.car_id == manager.assigned_car(charger_id)
        # Energy and time only grow.
        for session in (*store.sessions.values(), *store.settling):
            now = session.energy.provided.counter
            assert now >= self.provided.get(session.id, 0) and session.progress.charging_seconds >= 0
            self.provided[session.id] = now
        # Every session is in the history once, the totals agree with it, and nothing is lost.
        ids = [record["session_id"] for record in store.history]
        assert len(ids) == len(set(ids)) and set(self.finished) <= set(ids)
        assert not set(ids) & {session.id for session in (*store.sessions.values(), *store.settling)}
        for charger_id in manager.chargers:
            records = [record for record in store.history if record["charger_id"] == charger_id]
            totals = store.totals.get(charger_id, {"sessions": 0, "energy_provided": 0})
            assert totals["sessions"] == len(records)
            assert totals["energy_provided"] == pytest.approx(sum(r["energy_provided"] or 0 for r in records))


@pytest.mark.parametrize("seed", range(SCENARIOS))
async def test_rules(hass, hass_storage, world, monkeypatch, caplog, seed):
    monkeypatch.setattr(actions, "TELEMETRY_START_WAIT", 0)  # the clock stands still
    scenario = Scenario(hass, hass_storage, world, seed)
    world.set("sensor.grid", 15000, unit_of_measurement="W")
    limit = {"limit_mode": "entity", "limit_entity": "sensor.grid"} if seed % 2 else {}
    # Automatic charging joins in a half of the scenarios.
    modes = (
        [{"id": "m", "name": "M", "kind": "continuous", "target": 90, "reserve": 5}] if seed % 4 > 1 else []
    )
    await world.setup(
        car(modes=modes), car("TWO", modes=modes), charger(), charger("B"), allow_guest=seed % 3 > 0, **limit
    )

    @callback
    def finished(event):
        scenario.finished.append(event.data["session_id"])

    unsub = hass.bus.async_listen(EVENT_SESSION_FINISHED, finished)
    try:
        for _ in range(STEPS):
            await scenario.step()
            scenario.check()
    except AssertionError:
        pytest.fail(f"Broken rule after:\n{'\n'.join(scenario.log)}\n", pytrace=True)
    finally:
        unsub()
    assert not [record for record in caplog.records if record.exc_info]
