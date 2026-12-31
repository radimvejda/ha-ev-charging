# Architecture

How the integration is built and where to look for what. How to use it is described in the [README](../README.md), how to work on it in [Development](development.md).

## The idea

The integration talks to no device. It reads entities of other integrations, works out **which car is at which charger and what is happening there**, and controls the chargers and cars through the same entities.

Entities are late, disappear and contradict each other. That is why nothing is decided from a single event. Every change of a watched entity, and a timer every 10 seconds, starts one **pass** that compares the stored sessions with the present states and corrects the difference. A missed event, an outage or a restart is put right by the next pass.

Three kinds of data follow from this:

| Data | Where | After a restart |
| --- | --- | --- |
| Settings: cars, chargers, common options | config entry and its subentries, read into `Car` and `Charger` | kept |
| Stored data: sessions, history, totals, targets | `SessionStore` in `storage.py` | kept |
| Volatile facts: connected, charging since, last command | `ChargerRuntime` and `CarRuntime` in `runtime.py` | found out again |

When a new value is needed, the first question is which of the three it belongs to. What must not be lost during charging belongs to the stored data.

## Overview

```mermaid
flowchart TD
    states[Entities of cars and chargers] --> readings[readings.py, states.py]
    readings --> manager[manager.py: one pass]
    manager --> engine[engine/: parts with one task each]
    engine <--> store[storage.py: stored data]
    engine --> commands[engine/commands.py]
    commands --> devices[Actions of Home Assistant]
    manager -- signal after every pass --> entities[Entities of the integration]
    engine --> events[Events and notifications]
    user[Buttons, switches, actions] --> actions[engine/actions.py and other parts]
    actions --> manager
```

## One pass

`ChargingManager.evaluate` in `manager.py` runs a pass. The order matters, later steps use the results of the earlier ones:

1. **Observe** – `observer` reads cars and chargers and notes when something changed.
2. **Match** – `matcher` releases cars that have left and identifies those that have come.
3. **Follow sessions** – `lifecycle` starts, follows and ends sessions; `commands` repeats a stop that was not confirmed.
4. **Close** – `closing` waits for the last data of ended sessions and writes them to the history.
5. **Control** – `power_limit` finds out how much power is allowed, `current` and `phases` keep the set values in line, and `power_limit` divides the power, suspends and resumes.
6. **Announce** – `notifier` updates notifications, then a signal tells the entities to show new values.

Rules of a pass:

- It is **synchronous** and never waits. Commands to devices run in the background through `commands.run`; whether they worked is seen from the entities in a later pass.
- A command may change an entity immediately. Such a change does not start a pass inside a pass, it only asks for one more afterwards, five at most.
- `now` is passed as a parameter, so that one pass has one time.

## Parts of the engine

The manager holds the common data and creates the parts. Each part is a class derived from `Part` in its own module in `engine/`. A part reaches another one through the manager, for example `self.manager.phases.present(charger_id)`. A part may keep a volatile detail that nobody else needs, everything else belongs to the common data.

| Part | Task |
| --- | --- |
| **Input** | |
| `observer` | Facts from entities: connected, charging, turned on, the counter at rest |
| `faults` | Which fault prevents charging, faults retained until they are cleared |
| `telemetry` | Asking cars for fresh data, not too often |
| **Who is where** | |
| `matcher` | Assigning cars to chargers, automatically and by hand |
| `guests` | Cars that are not recognized, refusing them where they are forbidden |
| **Sessions** | |
| `lifecycle` | Creating, following and ending sessions, reasons for the end |
| `closing` | From the command to stop to the record in the history |
| `accounting` | Energy and time of a session |
| `targets` | Target state of charge |
| **Control** | |
| `actions` | Requests of the user: start, stop, allow |
| `commands` | Calls to entities, repeating a stop until it is confirmed |
| `power_limit` | Dividing the total power, suspending and resuming |
| `current` | The requested current and the one set in the charger |
| `phases` | The number of phases and its change |
| `breaks` | Interrupting charging for a change of phases and making it continue |
| **Output** | |
| `results` | Values of a session for entities, events and the history, the forecast |
| `status` | One status of a charger, a car and a guest |

`issues.py` reports problems to **Settings → Repairs**.

## A session

There is at most one running session at a charger. It begins with a request (`origin` is `manual`) or when charging started elsewhere is noticed (`external`).

```mermaid
stateDiagram-v2
    [*] --> preparing: request
    [*] --> starting: noticed from outside
    preparing --> limited: waits for the limiter
    limited --> starting: may charge
    starting --> charging
    charging --> paused: the car or charger paused
    paused --> charging
    charging --> limited: limit, not allowed, change of phases
    charging --> stopping: asked to stop
    charging --> settling: ended by itself
    paused --> settling
    stopping --> settling: the end is confirmed
    settling --> [*]: last data came, or 10 minutes passed
```

- `preparing` lasts only until the car sends fresh data. It is not restored after a restart.
- `limited` means that the integration holds charging back. `waiting_for` in the session says what it waits for. A requested session passes through it as well, so that `power_limit` alone decides about turning on; without a limit it leaves it in the same pass.
- Ended sessions (`stopping`, `settling`) are moved from `store.sessions` to `store.settling`, so another session may begin at the charger. Energy is still added to them.
- A session in which nothing was charged is not written to the history.

`Lifecycle._end_reason` lists the reasons why charging ended by itself, `Lifecycle._stop_reason` the reasons why the integration stops it.

## Matching of cars

`engine/matcher.py` prepares evidence and carries the result out. The decision itself is made by pure functions:

1. `matching.py` compares **when** cars and chargers were connected and started charging, and leaves out pairs that contradict each other.
2. `power.py` compares the **power** of the car and of the charger, only when time does not decide.

When more pairs remain possible, nothing is assigned. A wrong car in the history is worse than none. A choice made by hand has priority.

## Modules outside the engine

| Module | Task |
| --- | --- |
| `__init__.py` | Setup and unloading |
| `manager.py` | Common data, the pass, simple lookups |
| `models.py` | `Car`, `Charger`, `Session`, counting of energy |
| `runtime.py` | Volatile facts |
| `storage.py` | Stored data, history and totals |
| `const.py` | Keys, times and limits with the reasons for them |
| `errors.py` | Translated errors |
| **Reading** | |
| `readings.py` | Values of entities with units converted, age of data |
| `states.py`, `state_meanings.py` | Meaning of states of entities, its guess and its choice in the forms |
| **Pure functions** | |
| `matching.py`, `power.py` | Which car is at which charger |
| `limiter.py` | Dividing of the total power |
| `baseline.py` | The counter of a charger before charging was noticed |
| `display.py` | Decimals of shown values |
| **Forms** | |
| `config_flow.py` | The first setup, entry points of the other forms |
| `device_flow.py`, `options_flow.py` | Forms of a car and a charger, common options |
| `form_fields.py`, `form_sections.py` | Fields and the sections they are in |
| `preview.py` | Present values of the selected entities |
| **Entities** | |
| `entity.py` | Common base |
| `sensor.py`, `binary_sensor.py`, `button.py`, `number.py`, `select.py`, `switch.py` | Entities by platform; they only show values and pass on requests |
| `holders.py` | Whose device shows the running session |
| `links.py` | Links between devices |
| `registry.py` | Removing entities and devices that the settings no longer need |
| **Interface** | |
| `services.py` | Actions |
| `notifications.py` | Notifications to phones and the panel |
| `diagnostics.py` | Diagnostics without identifying data |
| `migration.py` | Settings of older versions |

## Compatibility

Installations are updated without a new setup. These things therefore must not change without a conversion:

- **Keys of settings** in subentries and options (`CONF_…` in `const.py`, `form_fields.py`). They are flat; sections exist only in the forms. A conversion belongs to `migration.py` together with a raised `MINOR_VERSION` in `config_flow.py`.
- **`unique_id` of entities** and identifiers of devices. They are made from the ID of the subentry and the key of the entity, see `entity.py`.
- **Names of actions, their fields, events and keys of a record** in the history (`Results.describe`). Automations use them.
- **Stored data** (`SessionStore._as_dict`). A new field needs a default value, both in `Session` and in `async_load`. A field that is no longer known is left out when a session is read.

Code that seems unused may be a conversion of older data: `migration.py`, `_import_legacy` in `storage.py`, `SUBENTRY_SESSIONS` in `const.py`. `tests/test_upgrade.py` loads data saved by an older version.
