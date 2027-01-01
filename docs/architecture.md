# Architecture

How the integration is built and where to look for what. What it does is described in [How it works](how-it-works.md), how to work on it in [Development](development.md).

## The idea

The integration talks to no device. It reads entities of other integrations, works out **which car is at which charger and what is happening there**, and controls the chargers and cars through the same entities.

Entities are late, disappear and contradict each other. That is why nothing is decided from a single event. Every change of a watched entity, and a timer every 10 seconds, starts one **pass** that compares the stored sessions with the present states and corrects the difference. A missed event, an outage or a restart is put right by the next pass.

Three kinds of data follow from this:

| Data | Where | After a restart |
| --- | --- | --- |
| Settings: cars, chargers, common options | config entry and its subentries, read into `Car` and `Charger` | kept |
| Stored data: sessions, history, totals, targets | `SessionStore` in `storage.py`, see [Stored data](#stored-data) | kept |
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
| `telemetry` | Asking cars and chargers for fresh data, not too often |
| **Who is where** | |
| `matcher` | Assigning cars to chargers, automatically and by hand |
| `guests` | Cars that are not recognized, refusing them where they are forbidden |
| **Sessions** | |
| `lifecycle` | Creating, following and ending sessions, reasons for the end |
| `closing` | From the command to stop to the record in the history |
| `leftover` | Chargers that keep reporting charging after the end, what proves new charging |
| `accounting` | Energy and time of a session |
| `targets` | Target state of charge |
| **Automatic charging** | |
| `automatic` | Modes of cars: where the car is, asking it, starting, following the targets, modes that wait |
| `goals` | Present values of charging targets |
| **Control** | |
| `actions` | Requests of the user: start, stop, allow |
| `commands` | Calls to entities, repeating a stop until it is confirmed |
| `power_limit` | Dividing the total power, suspending and resuming |
| `current` | The requested current and the one set in the charger |
| `phases` | The number of phases and its change |
| `breaks` | Interrupting charging for a change of phases and making it continue |
| **Output** | |
| `results` | Values of a session for entities, events and the history |
| `forecast` | Energy still needed, the expected end and the remaining time |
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
    settling --> [*]: last data came, or 10 minutes since the charger reported the end
```

- `preparing` lasts only until the car sends fresh data. It is not restored after a restart.
- `limited` means that the integration holds charging back. `waiting_for` in the session says what it waits for. A requested session passes through it as well, so that `power_limit` alone decides about turning on; without a limit it leaves it in the same pass.
- Ended sessions (`stopping`, `settling`) are moved from `store.sessions` to `store.settling`, so another session may begin at the charger. Energy is still added to them.
- A session in which nothing was charged is not written to the history.

The data of a session are in groups in `session.py`:

| Group | Contents | Changed mostly by |
| --- | --- | --- |
| the session itself | charger, car or guest, state, target, who started it | `lifecycle`, `actions`, `matcher` |
| `progress` | start, charging time, stopping, the end and its reason | `lifecycle`, `closing`, `accounting` |
| `energy` | energy provided and stored, outages of the counter | `accounting` |
| `battery` | state of charge at the start and at the end | `accounting`, `closing` |
| `estimate` | what has probably been provided since the last data | `forecast` |
| `interruption` | a break for a change of phases, the original current and phases | `breaks`, `current`, `phases` |
| `sent` | what the car, the charger and the user have already been told | `lifecycle`, `closing` |

Reasons, sides and origins are enumerations in `const.py`. Their values are stored and used in automations.

`Lifecycle._end_reason` lists the reasons why charging ended by itself, `Lifecycle._stop_reason` the reasons why the integration stops it.

## Stored data

There are two files in `.storage`, by how often they change:

| File | Contents | Written |
| --- | --- | --- |
| `ev_charging.state` | running and closing sessions, assignments, targets, counters at rest, attempts and waiting modes of automatic charging | 2 seconds after a change, and every 5 minutes while charging |
| `ev_charging.history` | up to 2000 finished sessions and the totals | when a session is finished |

A power cut may come between the two writes, so **a finished session must be found in at least one of them and counted only once**:

1. `add_history` puts the record also among `unwritten` in the state. It leaves it only after the history is written.
2. On loading, `unwritten` records that the history does not have are added to it.
3. A session of the state that is already in the history is dropped.

Damaged data are left out one by one and written to the log, the rest is used. Records of the history that cannot be read stay in the file under `unreadable`. `stored.py` converts dataclasses to stored data and back and checks the types of the values.

Before 0.17.0 there was one file, `ev_charging_runtime`. `storage_migration.py` reads it when the two files do not exist yet, and never changes it, so it remains as a backup.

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
| `models.py` | `Car` and `Charger` |
| `session.py` | `Session` and its groups |
| `metering.py` | Energy from a counter or from power, power from a counter |
| `runtime.py` | Volatile facts |
| `storage.py`, `stored.py` | Stored data, history and totals; conversion of objects |
| `const.py` | Keys, times and limits with the reasons for them |
| `errors.py` | Translated errors |
| **Reading** | |
| `readings.py` | Values of entities with units converted, age of data |
| `states.py`, `state_meanings.py` | Meaning of states of entities, its guess and its choice in the forms |
| **Pure functions** | |
| `matching.py`, `power.py` | Which car is at which charger |
| `limiter.py` | Dividing of the total power |
| `baseline.py` | The counter of a charger before charging was noticed |
| `modes.py` | A mode of automatic charging, its interval, and a target by the day of the year |
| `display.py` | Decimals of shown values |
| **Forms** | |
| `config_flow.py` | The first setup, entry points of the other forms |
| `device_flow.py`, `options_flow.py` | Forms of a car and a charger, common options |
| `mode_flow.py`, `goal_flow.py` | Forms of modes of automatic charging and of charging targets |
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
| `migration.py`, `storage_migration.py` | Settings and stored data of older versions |

## Compatibility

Installations are updated without a new setup. These things therefore must not change without a conversion:

- **Keys of settings** in subentries and options (`CONF_…` in `const.py`, `form_fields.py`). They are flat; sections exist only in the forms. A conversion belongs to `migration.py` together with a raised `MINOR_VERSION` in `config_flow.py`.
- **`unique_id` of entities** and identifiers of devices. They are made from the ID of the subentry and the key of the entity, see `entity.py`.
- **Names of actions, their fields, events and keys of a record** in the history (`Results.describe`). Automations use them.
- **Stored data** (`SessionStore`). A new field of a session needs a default value. A field that is no longer known is left out when a session is read. A renamed or moved field needs a conversion.

Code that seems unused may be a conversion of older data: `migration.py`, `storage_migration.py`, `SUBENTRY_SESSIONS` in `const.py`. `tests/test_upgrade.py` and `tests/test_storage.py` load data saved by older versions.
