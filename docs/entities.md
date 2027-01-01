# Assigning entities

For a car, only the name is required. A charger needs at least one of these: a switch, charging detection, power or current.

When you change a car that has been set up, a menu opens first: **Car and its entities**, **Meaning of states**, **Automatic charging** and **Save**. Nothing is stored until **Save**; closing the window drops all changes. Home Assistant gives a form only one button, so the way back is a choice at its end, **After submitting**. Values that you have filled in are kept when you return from the next step.

The forms are divided into collapsible sections. The basic ones are open; when something is wrong on saving, its section opens with a message.

Below each selected entity the form shows its current value, so you can see that it is the right one. The form cannot refresh a value when you select another entity; the new one is shown in the next step, or when you open **Change** again. For a button it shows when it was last pressed; the next step leaves buttons out.

## Car

| Field | What it is for | Example |
|---|---|---|
| State of charge | charging target, estimates | `sensor.car_battery_level` |
| Cable detection | only whether the cable is connected | `binary_sensor.car_plug` |
| Charging detection | only whether charging is in progress | `binary_sensor.car_charging` |
| Entity with a fault | optional; replaces faults of the cable and charging entities, see [Faults](how-it-works.md#faults) | `sensor.car_fault` |
| Driving and use detection | optional, more entities; for the intervals between requests for data | `binary_sensor.car_on`, `lock.car` |
| Battery power | power to the battery | `sensor.car_battery_power` |
| Counter of energy charged to the battery | energy to the battery | `sensor.car_charged_energy`; leave empty if the car does not have it |
| Time of last telemetry | recognizes outdated data | `sensor.car_last_updated` |
| Refresh telemetry | fresh data on connection, start and end, regularly by the situation of the car, and when the power of the charger changes | `button.car_refresh` |
| How often to refresh data | intervals by the situation of the car, see [Fresh data from the car](how-it-works.md#fresh-data-from-the-car) | 5 min while charging |
| Location | optional zone check, see below; also tells that the car is at home | leaving it empty is recommended |
| Start charging | optional, see [Start](how-it-works.md#start) | `button.car_start_charging` |
| Stop charging | optional, see [Start and stop at the car](how-it-works.md#start-and-stop-at-the-car) | `button.car_stop_charging` |
| Device that the entities come from | optional; links the pages of both devices | the device of the car in its own integration |
| Usable battery capacity | estimates and energy to the battery; a value, or an entity with the present capacity in kWh or Wh, or with the health of the battery in %. For the health, a field for the capacity of the new battery appears after submitting | 60 kWh, or `sensor.car_battery_capacity` |
| Phases the car can charge from | limits the phases of the charger; converting current to power | according to the specification of the car |
| Highest charging power | optional, recommended; limits the charger, see [limits of the car](how-it-works.md#limits-of-the-car) | 11 kW |
| Highest charging current | optional, recommended; per phase, limits the charger | 16 A |
| Suspend charging when phases change | see [external control](automation.md#interface-for-external-control) | on |

Modes of automatic charging are described in [Automatic charging](how-it-works.md#automatic-charging). They need the state of charge.

## Charger

| Field | What it is for | Example |
|---|---|---|
| Charger switch | start and stop; buttons can be used instead | `switch.wallbox` |
| Cable detection | only whether the cable is connected | `sensor.wallbox_connection` |
| Charging detection | only whether charging is in progress | `sensor.wallbox_state` |
| Entity with a fault | optional; replaces faults of the cable and charging entities, see [Faults](how-it-works.md#faults) | `sensor.wallbox_fault` |
| Power | power from the charger; can be left out when you have an energy counter | `sensor.wallbox_power` |
| Energy counter | total kWh or kWh per session; can be left out when you have power | `sensor.wallbox_energy` |
| Measured current | the current that flows now, for display; without charging detection and power, charging is recognized by it too | `sensor.wallbox_current` |
| Voltage | display only | `sensor.wallbox_voltage` |
| Refresh data | optional; a button, a script or a switch that makes the charger send fresh data, see [Fresh data from the charger](how-it-works.md#fresh-data-from-the-charger) | `button.wallbox_refresh` |
| Set current | an entity with the current that is set, or a fixed value; the range is read from the entity | `number.wallbox_current_limit` |
| Allow control of the current | the limiter and the **Requested current** change the entity | on when a change really works |
| Device that the entities come from | optional; links the pages of both devices | the device of the charger in its own integration |
| Phases | an entity with the number of phases, or how the charger is wired, one phase or three; converting current to power | 3 |
| Allow control of phases | the **Phases** selection changes the entity | off when phases cannot be switched |
| Suspend charging when phases change | see [external control](automation.md#interface-for-external-control) | on |

Power can be in W or kW, energy in Wh, kWh or other units known to Home Assistant. An entity without a unit is read as kW or kWh. Whatever the units of the source are, the integration shows power in whole watts, energy in kWh with one decimal, and state of charge and efficiency in whole percent. Only what is shown is rounded; calculations, totals and the stored history stay precise.

## Power and energy

One of these values is enough, the integration calculates the rest:

| You have | Calculated |
|---|---|
| instantaneous power | kWh per session and in total |
| total kWh | kWh per session and power |
| kWh per session, after which the counter resets | total kWh and power |

A measured value always takes precedence. Power from a counter is an average over roughly the last 5 minutes. It appears once the counter has changed at least twice after charging started, and the coarser the steps of the counter, the later and less accurate it is. If the power sensor shows nonsense, leave its field empty.

The start and end of charging cannot be recognized from the counter. Charging detection, power or current serve that purpose and, if they are missing, the switch.

The same applies to the power and energy going to the battery of the car.

## Cable and charging

In the next step you choose one meaning for every state of the selected entities, so no state can have two:

- **Cable:** connected or disconnected. **Says nothing** is for states that do not tell anything about the cable.
- **Charging:** the states in which charging is in progress. For a charger there is also **Complete**; the session then ends without waiting for a break.
- **Fault:** see [Faults](how-it-works.md#faults).

If a device reports both the cable and charging with one entity, select it in both fields. It then has one common part in the next step. Charging and complete mean a connected cable by themselves.

Common states, including those of Tuya chargers, are filled in. A missing value can be typed in under **another state**: after submitting it appears among the others and you choose its meaning.

The result comes from both answers of the charger together:

| Cable | Charging | Evaluation |
|---|---|---|
| connected | in progress | the car is charging |
| connected | not in progress | the car is connected and not charging |
| disconnected | not in progress | no car |
| disconnected or unknown | in progress | the car is charging, the cable information is late |
| unknown | not in progress | not known, the car is not assigned automatically |

A state that says nothing means "unknown", not "disconnected". It does not end a running session or cancel the assignment of a car.

**Other states** says what states that are not listed mean: a disconnected cable, or nothing. If the entity also reports transitional states, leave it on "Says nothing", otherwise such a state would end charging. An unavailable entity always means "unknown".

## What happens when an entity is missing

| Missing | Consequence |
|---|---|
| state of charge of the car | a target in percent and automatic charging cannot be used, a target in kWh remains |
| battery capacity | no estimated end; energy to the battery only from the counter or power of the car |
| both cable and charging state of the car | you select the car by hand; it is assigned automatically only when it is the only one and guests are forbidden |
| cable detection of the charger | the car is recognized only once it charges |
| refresh button | the data the car sends by itself are used; when it sends them rarely, a car charged from its own app is recognized late or not at all, and with guests forbidden its charging is then stopped |
| energy counter of the charger | energy is calculated from power |
| power of the charger | power is calculated from the energy counter |
| both counter and power of the charger | no energy from the charger |
| both switch and buttons of the charger | the integration only watches, unless the car has its own start and stop buttons; when a target is reached and charging cannot be stopped, it fires the event `ev_charging_stop_required` |
| allowed control of the current | the limiter can only turn on and off; it counts with the current from the entity or with the entered one |
| value of the entity with phases or a read-only current | the last known one applies; until the first one, phases are counted so that the limit is not exceeded |

Entities that would have nothing to show are not created.
