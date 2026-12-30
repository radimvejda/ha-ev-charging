<img src="custom_components/ev_charging/brand/icon.png" width="96" height="96" alt="Icon of the integration">

# EV Charging Session Manager

An integration for Home Assistant that connects a car with a charger, starts and stops charging, follows its progress and keeps the history. It does not talk to cars or chargers directly. It works only with the entities you assign to it in the UI, so the brand does not matter.

Verified by automated tests in Home Assistant 2026.12.3 with simulated cars and chargers. **It has not been tested on real devices yet**, so watch the first charging.

The integration is in English and Czech, see [Languages](#languages).

## Installation

Back up Home Assistant before the first installation and before every update.

After an update and a restart, reload the page in the browser (Ctrl+F5) or close and reopen the mobile app. A page left open keeps the old texts and shows names such as `notify_panel` instead of new ones.

### Marketplace

The Marketplace has been a part of Home Assistant since version 2026.11 and replaces HACS.

1. Open **Settings → Marketplace → Add from link** and paste `https://github.com/radimvejda/ha-ev-charging`.
2. Install the integration and restart Home Assistant.

Test versions (pre-releases) are offered only after you turn on the **Pre-release** entity of this repository. The entity is disabled by default, so enable it first.

### Manually

1. Copy the folder `custom_components/ev_charging` to `/config/custom_components/`. When updating, delete the old folder first.
2. Restart Home Assistant.

Use only one of the two ways.

### First setup

1. If you do not have the integration yet, add it in **Settings → Devices & services → Add integration → EV Charging Session Manager**.
2. On the page of the integration, choose **Add car** and **Add charger**.

Settings and history from 0.1 and 0.2 are converted. Then open **Change** at every converted charger and fill in the states that mean "Disconnected" in the **Cable** part; older versions did not know them.

## Assigning entities

For a car, only the name is required. A charger needs at least one of these: a switch, charging detection, power or current.

The forms are divided into collapsible sections. The basic ones are open; when something is wrong on saving, its section opens with a message.

Below each selected entity the form shows its current value, so you can see that it is the right one. The form cannot refresh a value when you select another entity; the new one is shown in the next step, or when you open **Change** again. For a button it shows when it was last pressed; the next step leaves buttons out.

### Car

| Field | What it is for | Example |
|---|---|---|
| State of charge | charging target, estimates | `sensor.car_battery_level` |
| Cable detection | only whether the cable is connected | `binary_sensor.car_plug` |
| Charging detection | only whether charging is in progress | `binary_sensor.car_charging` |
| Entity with a fault | optional; replaces faults of the cable and charging entities, see [Faults](#faults) | `sensor.car_fault` |
| Battery power | power to the battery | `sensor.car_battery_power` |
| Counter of energy charged to the battery | energy to the battery | `sensor.car_charged_energy`; leave empty if the car does not have it |
| Time of last telemetry | recognizes outdated data | `sensor.car_last_updated` |
| Refresh telemetry | fresh data on connection, start and end | `button.car_refresh` |
| Location | optional zone check, see below | leaving it empty is recommended |
| Start charging | optional, see [Start](#how-it-works) | `button.car_start_charging` |
| Stop charging | optional, see [Start and stop at the car](#how-it-works) | `button.car_stop_charging` |
| Device that the entities come from | optional; links the pages of both devices | the device of the car in its own integration |
| Usable battery capacity | estimates and energy to the battery; a value, or an entity with the present capacity in kWh or Wh, or with the health of the battery in %. For the health, a field for the capacity of the new battery appears after submitting | 60 kWh, or `sensor.car_battery_capacity` |
| Phases the car can charge from | limits the phases of the charger; converting current to power | according to the specification of the car |
| Highest charging power | optional, recommended; limits the charger, see [limits of the car](#limits-of-the-car) | 11 kW |
| Highest charging current | optional, recommended; per phase, limits the charger | 16 A |
| Suspend charging when phases change | see [external control](#interface-for-external-control) | on |

### Charger

| Field | What it is for | Example |
|---|---|---|
| Charger switch | start and stop; buttons can be used instead | `switch.wallbox` |
| Cable detection | only whether the cable is connected | `sensor.wallbox_connection` |
| Charging detection | only whether charging is in progress | `sensor.wallbox_state` |
| Entity with a fault | optional; replaces faults of the cable and charging entities, see [Faults](#faults) | `sensor.wallbox_fault` |
| Power | power from the charger; can be left out when you have an energy counter | `sensor.wallbox_power` |
| Energy counter | total kWh or kWh per session; can be left out when you have power | `sensor.wallbox_energy` |
| Measured current | the current that flows now, for display; without charging detection and power, charging is recognized by it too | `sensor.wallbox_current` |
| Voltage | display only | `sensor.wallbox_voltage` |
| Set current | an entity with the current that is set, or a fixed value; the range is read from the entity | `number.wallbox_current_limit` |
| Allow control of the current | the limiter and the **Requested current** change the entity | on when a change really works |
| Device that the entities come from | optional; links the pages of both devices | the device of the charger in its own integration |
| Phases | an entity with the number of phases, or how the charger is wired; converting current to power | 3 |
| Allow control of phases | the **Phases** selection changes the entity | off when phases cannot be switched |
| Suspend charging when phases change | see [external control](#interface-for-external-control) | on |

Power can be in W or kW, energy in Wh, kWh or other units known to Home Assistant. An entity without a unit is read as kW or kWh. Whatever the units of the source are, the integration shows power in whole watts, energy in kWh with one decimal, and state of charge and efficiency in whole percent. Only what is shown is rounded; calculations, totals and the stored history stay precise.

### Power and energy

One of these values is enough, the integration calculates the rest:

| You have | Calculated |
|---|---|
| instantaneous power | kWh per session and in total |
| total kWh | kWh per session and power |
| kWh per session, after which the counter resets | total kWh and power |

A measured value always takes precedence. Power from a counter is an average over roughly the last 5 minutes. It appears once the counter has changed at least twice after charging started, and the coarser the steps of the counter, the later and less accurate it is. If the power sensor shows nonsense, leave its field empty.

The start and end of charging cannot be recognized from the counter. Charging detection, power or current serve that purpose and, if they are missing, the switch.

The same applies to the power and energy going to the battery of the car.

### Cable and charging

In the next step you choose one meaning for every state of the selected entities, so no state can have two:

- **Cable:** connected or disconnected. **Says nothing** is for states that do not tell anything about the cable.
- **Charging:** the states in which charging is in progress. For a charger there is also **Complete**; the session then ends without waiting for a break.
- **Fault:** see [Faults](#faults).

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

### What happens when an entity is missing

| Missing | Consequence |
|---|---|
| state of charge of the car | a target in percent cannot be used, a target in kWh remains |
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

## How it works

**Devices.** The charger and the car each show their own values, controls and totals. Values of the running session, calculated from both, are on a separate device right next to the car or the charger, for example **My car session**. It is permanent, because entities in Home Assistant cannot appear and disappear with every session. Its entities have values only while a session is running, including breaks in charging; otherwise they are unknown or unavailable. Finished sessions are in the history.

**Where to show the charging session** is chosen in the main settings:

| Choice | Devices | Good for |
|---|---|---|
| **At the car** (default) | every car has its session, and so does the **Guest** where guests are allowed | a dashboard of the car: it does not matter which charger the car is on |
| **At the charger** | every charger has its session, whoever is charging; it also shows the car, its current state of charge and its power to the battery | a dashboard of the charger |
| **At both** | all of the above | both, but every sensor exists twice and the database stores it twice |

Both sides offer the same values, their own or those of the session. The differences:

- The session at the car or the guest shows the **Charger**, the session at the charger the **Car**.
- The session at the car leaves out what the car already reports by itself: the current state of charge and, when it is selected for the car, the power to the battery.
- The guest has no state of charge, target or energy to the battery.
- The status is at the car, the charger and the guest themselves, not in the session.
- So is the diagnostic sensor **Active session**. It is on from the start of a session until charging really stops and the charger confirms that it is off, also in breaks. While the session only waits for the last data, the status is still **Finishing**, but the sensor is off. A car that charges elsewhere, without a session, has it off.

**Entity IDs.** Home Assistant makes them from the name of the device and the entity, for example `sensor.my_car_session_delivered`, and puts the area first when the device has one. It never changes them by itself, not even after a new version brings other names. To have them made again, open the device, choose **Recreate entity IDs** in its menu and then correct dashboards and automations.

After a change, sessions that are no longer wanted disappear with their entities. When you change it back, they return with the same entity IDs. Entities at the car and at the charger have different IDs, so adjust dashboards and automations.

At the car, values appear once its charger is known. When charging is started from the car, this takes until the car reports it. The start, its state of charge and the energy are taken over from the beginning, but Home Assistant records the history of the sensor only from that moment. The whole course of the power is in **Charger power** of the charger itself. Until the car is recognized, its session is shown at the guest where guests are allowed. When several guests charge at once, the guest shows the session that began first, until it ends; to see all of them, show sessions at the charger.

The **Charging status** of the car changes right after the start, and it says **Charging** also when the car charges and its charger is not known. The power in its session is unknown then.

**Target charge** of the session changes the target of this session only. **Target charge** of the car shows the target that applies, so during such a session it shows the changed one and returns to its own value afterwards, which is in the attribute `car_target`. The target of the session is available while a car with a known state of charge is charging, and a value the car already has is refused. The session also shows what is done and what remains:

| | Done | Remaining to the target |
|---|---|---|
| Energy from the charger | **Delivered** | **Remaining to deliver** |
| Energy to the battery | **Stored** | **Remaining to store** |
| State of charge | **Added charge** | **Remaining charge** |
| Time | **Charging time**, without breaks | **Remaining time** |

What remains from the charger includes losses. They are taken from the last sessions of the same car and charger once there are at least three with 10 kWh or more; until then 90 % is expected to reach the battery. The remaining time and the expected end change in steps of five minutes and are known only while the car is charging.

**End session** stops charging and closes the session, just like **Stop charging**. When neither the charger nor the car can be stopped from Home Assistant, a message says so and the session goes on together with charging.

While charging, a car can be selected only until the session has one; the state of charge at the start and the target are then taken from it. Once the session has its car, or a guest started on purpose, it cannot be changed until charging ends.

The car, its charger and the running session are linked with each other. The page of each of them leads to the other two, one under **Connected devices** and one by the link **Connected via**; which is where follows from the choice of the session's place, because a device can be connected through only one other. The car is linked with the charger for as long as the two are paired, even without charging. With the session "At both", the car and the charger lead to each other and each to its own session. A guest is linked in the same way; with more guests at once, the one whose session is shown. The device that the entities come from is under **Linked devices** when you select it in the settings. The **Visit** button of **EV Charging** opens the running session, or the page of the integration when several sessions run.

**Link with the integration of the car or the charger.** In the settings of the car or the charger, select the **Device that the entities come from**. When you open **Change**, the device that most of the selected entities belong to is already filled in; it applies once you save the form. Both pages then show the other device in the card **Linked devices**, and the car or the charger takes over the manufacturer and model. Nothing is written to the device of the other integration. Clearing the field ends the link.

**Matching a car with a charger.** A car is assigned automatically in three cases:

1. **Match in time.** The car and the charger both report a connection, or a start of charging, within the longest response time. The match must be unambiguous.
2. **Last remaining pair.** One connected car and one occupied charger remain. This is used only for a charger with guests forbidden, and only when the state of all the others is known.
3. **Match in power.** It is used only while charging and only when the first two do not decide. The power of the charger is compared with the power stored in the battery of each car, which is usually about 90 % of it.

For the last remaining pair, charging is checked as well. A car that charges while the charger has not been charging for longer than the longest response time is connected elsewhere and is ruled out. The opposite difference may be just a late message from the car, so the assignment waits. The exception is the only configured car, which is assigned at once.

For the match in power:

- The car needs an entity with battery power or an energy counter, the charger with power or an energy counter.
- Readings of the first minute, and of a minute after a change of the current, are left out. At least three readings of power that agree within 10 % are needed, or two minutes of a counter. A counter with coarse steps takes longer.
- 78 to 102 % of the charger's power is accepted. After three sessions of the same car and charger with at least 10 kWh, their usual efficiency narrows the range to ±5 percentage points.
- Every other car and charger must be clearly ruled out. Two cars with similar power are not told apart.
- Where guests are allowed, the car must also be in the zone of the charger according to its location. Without a location a guest could be taken for a car that charges elsewhere with the same power.

Otherwise nothing is guessed and you select the car in the **Car selection** entity of the charger, or the charger in **Charger selection** of the car. The choice lasts until the cable is disconnected and cannot be changed while charging.

The same can be done from the car. **Charger selection** lets you select the charger. Both selections show only what you have chosen: "Automatic" stays there also when a pair has been matched. The present pair is in the sensors **Connected car** of the charger and **Charger** of the car. A choice made on one side shows on the other, and switching either one to "Automatic" cancels it on both. While charging, it cancels only the choice and the car stays in the session. A charger that reports a disconnected cable cannot be selected. **Start charging** of the car uses the assigned charger. When the car is not assigned, it uses a charger only if it is the only possible one; otherwise it asks you to select one, apart from the case described under Start.

**Longest response time** is set separately for the car and the charger, the default is 180 s. The longer of the two applies. What is compared is the time when the change appeared in Home Assistant, not the timestamp from the car. Set it according to the slowest usual message. A longer response time makes it more likely that two events close to each other are not told apart and the car has to be selected by hand.

**A guest** is every car the integration does not recognize, usually one that is not configured in it. It has no state of charge, capacity or target in percent, but it can have a target in kWh.

Start it with the **Charge a guest** button of the charger, or with the action `start_charging` and `guest: true`. An ordinary start charges it too, but a match with a configured car is still being looked for. The guest mark lasts until the cable is disconnected.

Guests are allowed in the main settings of the integration, by default they are on. They can be forbidden for a particular charger.

- Guests allowed: charging started from anywhere is valid at once. Until a configured car is recognized, it belongs to the guest, and it is written to the history as such. A **Guest** device is created with the number of sessions, energy from the chargers, charging time and the last session. It is shown among cars on the page of the integration, but it cannot be edited there and comes back when deleted. The progress is on the **Guest session** device, or at the charger, depending on where sessions are shown. When you forbid guests, the device disappears and the totals stay stored.
- Guests forbidden: charging is valid only with a known car, either paired already or recognized after the start. The guest button and option are not shown. The time for recognizing the car is 5 minutes, or the longest response time if it is longer. It is 10 minutes when the power of a car is just being compared, or when a car that may be the one has sent no data since the start. Then charging is stopped and the session ends.
  - When another integration starts it again, charging is stopped at once for one hour; after the hour there is new time for recognizing the car. After the third such start a problem is reported in **Settings → Repairs**. Selecting the car, a start from this integration or disconnecting the cable cancels this. A charger without an entity for the cable always gets the full time, because it cannot tell that another car has come.
  - When the charger cannot be turned off from Home Assistant, the problem is reported in **Settings → Repairs**, the event `ev_charging_stop_required` is fired, and the session goes on.

**Charging started elsewhere**, by another integration, an application, the car or the charger itself, is always noticed and gets a session by the same rules.

**Location** is not a condition for charging or matching. If you fill it in for a car, a car outside the zone of the charger is not assigned automatically. The zone is selected at the charger, the default is home. Exactly its radius applies, with nothing added. If the GPS in the garage points elsewhere, create a larger zone. It is mainly useful when you also charge the car elsewhere, and for the match in power where guests are allowed. An outdated location can delay the assignment, so leave it empty to begin with.

**Start.** By a button or an action, by turning the charger on outside the integration, or from the car. Charging started by the car itself is recognized from the charger, and the car is assigned to it by the match in time or, if that does not decide, in power. Until then the session runs without a car and measures only values of the charger.

**Start and stop at the car.** The car and the charger are two equal ways to start and stop charging. The other side only helps:

- **Start at the car** presses the start button of the car. A charger that is turned off is turned on first. When charging does not begin within 45 s, a charger with its own start button is started too.
- **Start at the charger**, also from the running session and by the action, turns the charger on. When the car does not begin by itself within 45 s, its start button is pressed.
- **Stop at the car** presses the stop button of the car. When charging does not stop within 45 s, the charger is turned off. A charger that the integration turned on is turned off after the car stops, one that was on before stays on.
- **Stop at the charger**, a reached target and other reasons of the integration turn the charger off. The button of the car is used when the charger cannot be turned off.

Without the buttons of the car, everything goes through the charger. If the charger cannot be started from Home Assistant and charging does not begin within 5 minutes, or within the longest response time if it is longer, the attempt ends. When it is not clear which charger the car is at and one of them may already supply power, it is found by the start of charging.

A start from the integration waits at most 5 s for fresh data from the car before it turns the charger on. Data that come later are not lost: the state of charge at the start is corrected by the first fresh value within 5 minutes and 0.5 kWh.

**End.** Reached target, stop, the switch turned off, a disconnected cable, completed charging, or a break longer than the set time (30 minutes by default). When the car stops sending data, the state of charge is estimated from the provided energy, so that charging does not stop late or not at all. A charger that reports the end while the integration itself suspends charging, for example to change phases, does not end the session.

The end has steps, and the status is **Finishing** until the last one:

1. The target is reached or somebody presses stop. The integration turns charging off, energy is still counted.
2. The charger or the car reports that charging has stopped, whichever comes first. This is the end time of the session. When neither confirms it, turning off is repeated and the session stays open.
3. The session is closed once both the car and the charger have sent new data, 10 minutes after charging stopped at the latest. Only then it goes to the history and the notification is sent. Many chargers report their counter only once in several minutes, so energy that comes late is not lost.

When the data do not come in time, the last known ones are used and `energy_provided_verified` in the record is `false`. New charging closes the previous session at once and is always a new session, except for breaks made by the integration itself, for example to change phases.

**Start from outside.** The integration remembers the counter of every charger at rest. When the counter grew before the charger reported charging, that energy and time belong to the session, if charging follows within 10 minutes and the charger could deliver that much. When there is no value of its own, for example right after the charger was added, it looks into the history of Home Assistant, if *Recorder* is in use, up to 24 hours back and never before the end of the previous session.

**A charger that disappears.** A charger can be disconnected and used elsewhere, beyond the reach of Home Assistant:

- Without a session the remembered counter is dropped and the present value applies after the return. What the charger delivered elsewhere is not counted.
- During a session, energy from an outage longer than 5 minutes is counted only when the charger is still charging after the return, or when the car confirms that it has stayed connected. Otherwise the session ends with the energy known before the outage and is marked as not verified. Nobody can confirm it for a guest.

**Target charge** is set at the car and applies to each of its sessions, including those started directly at the charger. The value 100 % means that the car controls the end.

**Start charging** is not available while the car has reached its target, at 100 % too. At the charger this applies only when a car is matched. The button stays available when the state of charge is not known, or when it is older than 30 minutes and from before the car was connected. If fresh data show after pressing it that the target is reached, charging does not start. The action `start_charging` reports an error instead; a target entered in it applies instead of the target of the car, and an amount of energy can be charged up to 100 %. A running session and its continuation after a break are not affected.

**Turning off** is repeated until the switch confirms it. After three failures a message appears in Repairs.

**Energy from the charger and to the battery.** What the charger has provided is always more than what reaches the battery. Energy to the battery comes from the counter of the car; if it is missing, the power to the battery is added up. What the charger provided while the car did not send its power is added with the efficiency measured in the rest of the session. Without the power, or when more than half of it is missing or it makes no sense, the difference in the state of charge and the capacity is used. The method used is in the `source` attribute. When more energy would be stored than provided, the efficiency is not shown and does not enter the usual efficiency for estimates. With the state of charge in whole percents, the accuracy for a 60 kWh battery is roughly ±0.6 kWh, so for short sessions without the power of the car the efficiency is only indicative.

## Faults

| Fault of | What happens |
|---|---|
| a charger | charging ends, and until the fault clears no new one can be started and no car assigned |
| a car | the same, but only for this car |

For a car, select only the states that prevent charging. General faults of the car do not belong in the integration.

Charging is ended only by a fault that lasts at least 10 seconds. New charging is blocked from the very beginning of the fault. When the entity with the fault is unavailable, the last known state applies.

**A separate entity with faults.** When you select it, faults are taken only from it and are no longer offered at the cable and charging. It has a part of its own in the next step. **Other states** can mean a fault, which is useful for codes that have not appeared yet.

**Retain a fault** is for entities that reset themselves after a fault. Even a short fault then applies and is reported at once. It ends when you press **Clear fault** at the car or charger, disconnect the cable, or when the entity becomes unavailable and comes back, for example after the power of the charger was cut. A fault that the entity still reports applies further. A restart of Home Assistant does not end it. After an outage the notification stays until the next session, so that the fault is not overlooked.

A charger turned on by the integration is also turned off by a fault, so that charging does not resume without supervision once the fault clears. Start charging again afterwards.

A fault takes precedence over other states. The integration does not replace the protection in the charger or in the car.

## Notifications

They are turned on in the settings of the integration. A fault, the start and end of charging and the need to stop charging by hand can be reported, optionally with energy, duration and state of charge.

- **Session started externally** reports every charging that was not started by the controls of this integration, including a repeated start that is stopped because guests are forbidden. Continuing after a change of phases or a power limit and a restart of Home Assistant are not such a start. With the start of charging turned on too, only one message comes. It says when the car is not recognized; once it is, the message is replaced silently.
- **Recipients** are `notify` entities, one or more. The Notifications panel in Home Assistant can be turned on as well.
- **Mobile app and Notifications panel:** every notification has a stable ID, so a new one replaces the old one. A fault disappears when it clears. The start of charging is replaced by its end, and if you do not have the end reported, the notification disappears. The end stays until the next session.
- **Other recipients**, such as Telegram, get an ordinary message. `notify` entities in Home Assistant do not support replacing or removing.
- The end is reported after the final data of the car and the charger are read, within 10 minutes after charging stopped.

The IDs have the form `ev_charging_fault_…`, `ev_charging_session_…` and `ev_charging_stop_…`, ending with the ID of the car or charger.

## Limiter of total power

Optional, in **Configure** on the page of the integration:

- **Fixed value:** the sum of all chargers does not exceed the given kW.
- **By an entity:** the entity tells how many kW or W can still be taken. The default option assumes that the value already accounts for charging, for example a limit minus the measurement at the house supply. The integration then adds the power of the chargers back.

Power is divided evenly. Current is lowered at once and raised after a minute. If there is not enough even for the lowest current, charging is suspended and continues in the same session after two minutes of sufficient power. For an 8–16 A charger on three phases the minimum is about **5.5 kW**. When the entity with the power fails, running chargers drop to the minimum and new ones do not start.

The limiter does not replace a circuit breaker or the protection in the charger. It reacts with the delay of measurements and commands.

## History and statistics

- The device of every car and charger has the total number of sessions, energy and time. Home Assistant keeps long-term statistics of them, so the *Statistics graph* card shows days, months and years. **Total delivered** grows during charging; a car that is recognized later gets the whole amount from the start of the session. Other totals change at the end of a session. Energy outside sessions is not added.
- **Last charging** has the whole record in its attributes: car, charger, state of charge, energy, duration, efficiency and the reason for the end.
- The action `ev_charging.get_history` returns records and summaries by car and charger for the selected period. The values are rounded in the same way, sums are made from the precise ones. Events carry precise values. The last 2000 sessions are stored, totals are never deleted.

After charging stops, a record waits at most 10 minutes for the final data of the car and the charger. In a record, `energy_provided_verified` says whether the charger reported its counter after the end.

Progress of a car with [interval-slider-card](https://github.com/radimvejda/interval-slider-card), whichever charger the car is on:

```yaml
type: custom:interval-slider-card
min: 0
start: sensor.my_car_session_initial_charge
current: sensor.car_battery_level          # the entity of the car itself
target: number.my_car_target_charge        # shows the target of the session too
max: 100
graph:
  intensity: sensor.my_car_session_charger_power
  start_time: sensor.my_car_session_start
  end_time: sensor.my_car_session_estimated_end
```

A card with the last sessions. Check the entity ID in your installation, it depends on the language Home Assistant had when the entity was created:

```yaml
type: markdown
content: |
  | Start | Car | Charger | kWh | SOC |
  |---|---|---|--:|---|
  {% for s in state_attr('sensor.ev_charging_running_sessions', 'sessions') or [] -%}
  | {{ as_local(as_datetime(s.start)).strftime('%Y-%m-%d %H:%M') }} | {{ s.car or 'unknown' }} | {{ s.charger }} | {{ s.energy_provided }} | {{ s.start_soc }} → {{ s.end_soc }} % |
  {% endfor %}
```

## Actions and events

A car and a charger can be given by name, which keeps YAML readable and portable.

```yaml
action: ev_charging.start_charging
data:
  car: My car
  target_soc: 80          # optional, only for this session
  target_energy: 20       # optional, kWh from the charger
```

The charger is found by the car: the one it is matched with, otherwise the only free one where it can be. A charger that reports a connected cable has priority over those that cannot tell. When more of them are possible, the action reports an error and nothing starts. You can also enter `charger: Wallbox`, with or without a car. For a guest, enter the charger and `guest: true`.

| Action | Purpose |
|---|---|
| `start_charging`, `stop_charging` | start and stop |
| `set_target` | change the target of the running session |
| `assign_car` | `mode: manual` with a car, `auto` or `guest` |
| `get_history` | history and summaries |

Events: `ev_charging_session_started`, `ev_charging_session_finished`, `ev_charging_stop_required`.

Your own rules and differently worded notifications belong in packages; there is an example in [English](packages/ev_charging_example.yaml) and in [Czech](packages/ev_charging_example_cs.yaml). Use only one of them. Do not turn on the same notifications in both the package and the integration, they would arrive twice.

## Limits of the car

The phases, the highest charging power and the highest charging current of a car limit the charger while the car is in its session. The lower one of the highest current and the highest power divided by voltage and phases applies. Makers round the power, so 11 kW on three phases still means 16 A.

- Where control of the current is allowed, a higher current is lowered before the start, and also when a car is recognized during charging. The **Requested current** cannot be set above the limit in the session.
- Where control of phases is allowed, phases the car does not have are lowered before the start. Charging that is already running is not interrupted for it, because such a car takes no more anyway. It is interrupted only when even the lowest current on the present phases is above the highest power.
- When the limit is below the lowest current of the charger, the lowest one is set and the car limits itself.
- After the session the original current and phases return, unless you have changed them yourself meanwhile. Phases return only when nothing is charging.
- Without control, the limits are used in calculations and in the total limit only. They do not apply to a guest.

Empty fields do not limit anything. It is still recommended to fill them in: without them the integration counts with what the charger offers, and with a slower car it reserves more of the total limit than needed.

## Interface for external control

For a separate module for solar power and spot prices. The integration does not depend on it in any way.

- the **Charging allowed** switch: turning it off suspends charging, but the session goes on; it continues after turning it on,
- the **Requested current** number: the current set in the charger, within the range of the control entity. It is written at once, and a change made directly in the charger is taken over. If the charger does not accept the value within a minute, the actual one returns. While charging with the limiter it is an upper bound, also when the current is changed directly in the charger, and the actual current is in the `charger_current` attribute.
- the **Phases** selection: the number of phases of the charger, when their control is allowed.

The power limiter always takes precedence over the requested current. It does not switch phases by itself.

**Current and phases during a session.** Both controls are also on the device with the running session, as long as the charger allows them. They change the setting of the charger, so it stays after the session. If the charger does not confirm the phases within a minute, charging continues with those it reports.

**Suspending charging when phases change** is set at the car, at the charger and, for the guest, in the main settings. It is on by default and one side having it on is enough. While guests are forbidden and the car is still being recognized, charging is suspended too. Turn it off only when the manufacturers of both the car and the charger allow a change of phases during charging.

1. Charging is suspended at the side that asks for it: the car by its buttons, the charger by its switch. When both ask for it, the charger is turned off. When the side cannot stop and start charging, the integration interrupts it by the other one. The session goes on.
2. After charging has stopped there is a pause of 10 seconds, the phases are switched and after another 10 seconds charging continues. If the car does not stop in three minutes, or in its response time when it is longer, the charger is turned off; when that is not possible, the phases are switched anyway.
3. A charger that was turned off is turned on again. Charging stopped by the car is started by the car when the charger stayed turned on, otherwise from the side that started the session, if it can be. When charging was started outside the integration, the side is derived from the time when the charger was turned on; when even that does not tell, the car begins.
4. When charging does not continue, it is started again every 45 seconds, alternately from both sides if possible, at most six times. After two minutes, or after the response time of a slower charger, a problem is reported in **Settings → Repairs** and, with faults turned on, by a notification. After ten minutes it is an ordinary break.

When neither side can stop charging and start it again, the phases are switched at once.

## Languages

The integration contains both English and Czech, nothing has to be installed separately. Home Assistant selects the language:

- **Forms, actions and error messages** follow the language in the profile of the user.
- **Names of entities and devices, and notifications** follow the language of the system in **Settings → System → General**, because they are common to all users. Current values in the forms use it too.

For other languages, English is used. Existing entity IDs do not change with the language.

An overview of changes is in [CHANGELOG.md](CHANGELOG.md).

## Development and releases

Changes are prepared in the `dev` branch, full versions come from `main`. The version number is in `manifest.json`, the description of changes in `CHANGELOG.md`.

1. **Beta:** in **Actions → Prepare release → Run workflow** select the `dev` branch and the type `beta`. This creates, for example, the pre-release `v0.4.1-beta`.
2. **Full version:** merge `dev` into `main` and run the same workflow from the `main` branch with the type `full`. This creates `v0.4.1`.

The workflow runs all checks first. When they pass, it publishes the release with its tag, title and description. The version number has to be raised for the next beta.

Tests are run like this; they are not needed for using the integration:

```bash
uv venv --python 3.14
uv pip install --no-deps -r tests/requirements.txt
.venv/bin/python tests/run.py
```

## Licence

Copyright (C) 2026 radimvejda

This program is free software. You can redistribute it and modify it under the terms of the [GNU General Public License](LICENSE), version 3 or, at your option, any later version. It is provided without any warranty.

By submitting a contribution you license it under GPL-3.0-or-later and agree that the owner of the project may in the future also release it as a part of this project under the MIT licence.
