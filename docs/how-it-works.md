# How it works

## Devices

The charger and the car each show their own values, controls and totals. Values of the running session, calculated from both, are on a separate device right next to the car or the charger, for example **My car session**. It is permanent, because entities in Home Assistant cannot appear and disappear with every session. Its entities have values only while a session is running, including breaks in charging; otherwise they are unknown or unavailable. Finished sessions are in the history.

## Where to show the charging session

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

After a change, sessions that are no longer wanted disappear with their entities. When you change it back, they return with the same entity IDs. Entities at the car and at the charger have different IDs, so adjust dashboards and automations.

## Entity IDs

Home Assistant makes them from the name of the device and the entity, for example `sensor.my_car_session_delivered`, and puts the area first when the device has one. It never changes them by itself, not even after a new version brings other names. To have them made again, open the device, choose **Recreate entity IDs** in its menu and then correct dashboards and automations.

## Values and controls of the session

At the car, values appear once its charger is known. When charging is started from the car, this takes until the car reports it. The start, its state of charge and the energy are taken over from the beginning, but Home Assistant records the history of the sensor only from that moment. The whole course of the power is in **Charger power** of the charger itself. Until the car is recognized, its session is shown at the guest where guests are allowed. When several guests charge at once, the guest shows the session that began first, until it ends; to see all of them, show sessions at the charger.

The **Charging status** of the car changes right after the start, and it says **Charging** also when the car charges and its charger is not known. The power in its session is unknown then.

**Target charge** of the session changes the target of this session only. **Target charge** of the car shows the target that applies, so during such a session it shows the changed one and returns to its own value afterwards, which is in the attribute `car_target`. The target of the session is available while a car with a known state of charge is charging, and a value the car already has is refused. The session also shows what is done and what remains:

| | Done | Remaining to the target |
|---|---|---|
| Energy from the charger | **Delivered** | **Remaining to deliver** |
| Energy to the battery | **Stored** | **Remaining to store** |
| State of charge | **Added charge** | **Remaining charge** |
| Time | **Charging time**, without breaks | **Remaining time** |

What remains from the charger includes losses. They are taken from the last sessions of the same car and charger once there are at least three with 10 kWh or more; until then 90 % is expected to reach the battery. The remaining time and the expected end change in steps of five minutes and are known only while the car is charging. Each is rounded on its own, so they may differ by a few minutes. Between two readings, the time that has passed and the power are taken off, so the expected end does not move with the clock and nothing reaches zero before the target. After a change of the current, the new power is estimated from it at once, until the charger or the car reports a new value, for 15 minutes at most.

**End session** stops charging and closes the session, just like **Stop charging**. When neither the charger nor the car can be stopped from Home Assistant, a message says so and the session goes on together with charging.

While charging, a car can be selected only until the session has one; the state of charge at the start and the target are then taken from it. Once the session has its car, or a guest started on purpose, it cannot be changed until charging ends.

## Links between devices

The car, its charger and the running session are linked with each other. The page of each of them leads to the other two, one under **Connected devices** and one by the link **Connected via**; which is where follows from the choice of the session's place, because a device can be connected through only one other. The car is linked with the charger for as long as the two are paired, even without charging. With the session "At both", the car and the charger lead to each other and each to its own session. A guest is linked in the same way; with more guests at once, the one whose session is shown. The device that the entities come from is under **Linked devices** when you select it in the settings. The **Visit** button of **EV Charging** opens the running session, or the page of the integration when several sessions run.

**Link with the integration of the car or the charger.** In the settings of the car or the charger, select the **Device that the entities come from**. When you open **Change**, the device that most of the selected entities belong to is already filled in; it applies once you save the form. Both pages then show the other device in the card **Linked devices**, and the car or the charger takes over the manufacturer and model. Nothing is written to the device of the other integration. Clearing the field ends the link.

## Matching a car with a charger

A car is assigned automatically in three cases:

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

## Guests

**A guest** is every car the integration does not recognize, usually one that is not configured in it. It has no state of charge, capacity or target in percent, but it can have a target in kWh.

Start it with the **Charge a guest** button of the charger, or with the action `start_charging` and `guest: true`. An ordinary start charges it too, but a match with a configured car is still being looked for. The guest mark lasts until the cable is disconnected.

Guests are allowed in the main settings of the integration, by default they are on. They can be forbidden for a particular charger.

- Guests allowed: charging started from anywhere is valid at once. Until a configured car is recognized, it belongs to the guest, and it is written to the history as such. A **Guest** device is created with the number of sessions, energy from the chargers, charging time and the last session. It is shown among cars on the page of the integration, but it cannot be edited there and comes back when deleted. The progress is on the **Guest session** device, or at the charger, depending on where sessions are shown. When you forbid guests, the device disappears and the totals stay stored.
- Guests forbidden: charging is valid only with a known car, either paired already or recognized after the start. The guest button and option are not shown. The time for recognizing the car is 5 minutes, or the longest response time if it is longer. It is 10 minutes when the power of a car is just being compared, or when a car that may be the one has sent no data since the start. Then charging is stopped and the session ends.
  - When another integration starts it again, charging is stopped at once for one hour; after the hour there is new time for recognizing the car. After the third such start a problem is reported in **Settings → Repairs**. Selecting the car, a start from this integration or disconnecting the cable cancels this. A charger without an entity for the cable always gets the full time, because it cannot tell that another car has come.
  - When the charger cannot be turned off from Home Assistant, the problem is reported in **Settings → Repairs**, the event `ev_charging_stop_required` is fired, and the session goes on.

**Charging started elsewhere**, by another integration, an application, the car or the charger itself, is always noticed and gets a session by the same rules.

## Location

**Location** is not a condition for charging or matching. If you fill it in for a car, a car outside the zone of the charger is not assigned automatically. The zone is selected at the charger, the default is home. Exactly its radius applies, with nothing added. If the GPS in the garage points elsewhere, create a larger zone. It is mainly useful when you also charge the car elsewhere, and for the match in power where guests are allowed. An outdated location can delay the assignment, so leave it empty to begin with.

## Start

By a button or an action, by turning the charger on outside the integration, or from the car. Charging started by the car itself is recognized from the charger, and the car is assigned to it by the match in time or, if that does not decide, in power. Until then the session runs without a car and measures only values of the charger.

## Start and stop at the car

The car and the charger are two equal ways to start and stop charging. The other side only helps:

- **Start at the car** presses the start button of the car. A charger that is turned off is turned on first. When charging does not begin within 45 s, a charger with its own start button is started too.
- **Start at the charger**, also from the running session and by the action, turns the charger on. When the car does not begin by itself within 45 s, its start button is pressed.
- **Stop at the car** presses the stop button of the car. When charging does not stop within 45 s, the charger is turned off. A charger that the integration turned on is turned off after the car stops, one that was on before stays on.
- **Stop at the charger**, a reached target and other reasons of the integration turn the charger off. The button of the car is used when the charger cannot be turned off.

Without the buttons of the car, everything goes through the charger. If the charger cannot be started from Home Assistant and charging does not begin within 5 minutes, or within the longest response time if it is longer, the attempt ends. When it is not clear which charger the car is at and one of them may already supply power, it is found by the start of charging.

A start from the integration waits at most 5 s for fresh data from the car before it turns the charger on. Data that come later are not lost: the state of charge at the start is corrected by the first fresh value within 5 minutes and 0.5 kWh.

## Automatic charging

A car with a state of charge can have modes that start charging by themselves. Choose **Change** at the car, then **Automatic charging**. **Add** creates a mode, the pencil changes it and the bin deletes it. There are two kinds:

- **Interval**, such as 00:00 to 06:00 from Monday to Friday. An end earlier than the start means the next day; the chosen days are those when the interval begins.
- **Continuous**, which applies all the time, or all day on the chosen days. It keeps the smallest state of charge.

| Field | Meaning |
|---|---|
| Target | a value, or in the other field any entity with a number from 0 to 100, for example a [charging target](#charging-targets). While the entity has no value, the mode does not charge |
| Reserve | charging starts only below the target less the reserve, and then goes up to the target. With a target of 30 % and a reserve of 5 % it starts below 25 %. It prevents many small top-ups. Empty means 0 % for an interval and 5 % for a continuous mode |
| When the interval ends earlier than charging | finish charging up to the target, or stop it |

**When charging starts.** In an interval it is tried at the beginning, when the cable is connected, and then every hour. A continuous mode tries it once the state of charge falls below its limit. When more modes apply, the highest of their targets is used, and a mode that begins to apply during such charging joins it.

**Old data of the car do not matter.** When the last data are older than 30 minutes, the car is asked for fresh ones and given its longest response time, at most 5 minutes. For a continuous mode, data that a connected car sent in the last 6 hours are enough, so that the car is not woken up all the time. When the car does not answer, charging starts anyway if its charger says that the cable is connected, or if it cannot tell. The state of charge and the location that come later correct it. If the car never sends anything, the end can be only estimated from the last known state of charge, and without one it is up to the car.

**Which charger.** The one that the car is matched with. Otherwise the only possible one, when the car is the only configured one or reports a connected cable itself. When it is not clear, nothing starts and the status says so. A guest is never charged automatically.

**When it does not start again:**

| What happened | Tried again |
|---|---|
| charging did not begin, or ended with a fault | in an hour |
| you stopped charging or turned the charger off | in the next interval; for a continuous mode after the cable is disconnected and connected |
| the car ended charging by itself below the target | after the cable is disconnected and connected, or in the next interval |
| the target of an interval was reached | in the next interval |

When you change the target of a session, or when charging was started in another way, automatic charging leaves it alone. Charging that has not begun by the end of its interval is ended.

The car has the switch **Automatic charging**. Turning it off lets charging in progress finish; turning it on also forgets why modes were waiting. The sensor **Automatic charging status** says what the car waits for. Its attributes are the modes with their present targets and the time of the next attempt.

Do not let another automation start charging of the same car at the same time. When you replace one, turn it off before you save the modes.

### Charging targets

**Add charging target** on the page of the integration creates a `number` entity that modes of any car can use:

- **Fixed value**, from 5 to 100 %, which you or an automation change. It can be left empty, then it has no value.
- **By the day of the year.** Enter a few days with their values, for example 15 January 70 % and 15 April 40 %. The values between them are on a straight line, also over the end of the year. One day means the same value all year. A chart shows the result before it is saved. A value set by hand lasts until midnight.

The action `ev_charging.clear_target` leaves a target without a value, which turns off its modes. Charging in progress keeps the last valid target.

## Missing data

When the state of charge disappears during charging, its last value is shown and used in estimates for three intervals between requests for data from the car (15 minutes by default), at least for 10 minutes. When the car is not asked, it is 30 minutes. The last power is used for 15 minutes, or for 5 when the whole charger is not available. These values never start or stop charging and are not added to the measured energy.

A power above the highest current of the charger on three phases, with a tolerance of 15 %, is left out when it lasts less than 2 minutes, and the last credible one is used. When it lasts longer, it is believed. The limiter of total power always uses what the charger reports.

More power cannot reach the battery than the charger provides. When a new value from the car says so, the charger is wrong or late, and the remaining time and the expected end are calculated from the power of the car. Power and energy of the charger are still shown as it reports them. When the car has stored clearly more energy in a whole session than the charger reports, a message appears in **Settings → Repairs**. A usual cause is a charger that calculates power from a wrong number of phases.

## Fresh data from the car

Many cars send their data rarely, so the integration presses their refresh button: on connection, at the start and at the end, regularly by the situation of the car, and when the charger reports a start, an end or a noticeably different power. A change of power counts from 0.5 kW and 10 %, has to last 20 seconds, and the car is asked for it at most once in 2 minutes. When the car is not asked regularly while charging, changes of power are left out too.

How often a car is asked regularly is set at the car in **How often to refresh data**. Every situation is one row of a list, and the first row from the top that applies is used. Drag the rows to change their order; the default one is always the last.

| Situation | Applies |
|---|---|
| While charging | while the car or its charger reports charging, with a session or without it |
| Driving or in use | while any entity in **Driving and use detection** is on, or a lock is unlocked |
| At home | while **Location** of the car is in the zone of any charger, or in the home zone when there is no charger |
| Not used | while none of the entities of use is active; an unavailable one does not count as not used |
| Own entity | while the entity selected in the row is on, for example a helper or a schedule; there can be more such rows |
| Default | always |

0 means that the car is not asked regularly in that situation and the rows below are not considered. When no row applies, the integration does not ask, and data come only as the integration of the car sends them. After the use ends, the car is asked once more, unless the interval that applies then is 0.

The interval is a number of minutes, or an entity: a number in minutes, seconds, hours or another unit of time, a number without a unit, which means minutes, or a time without a date, such as 00:30 for half an hour. The shortest interval is a minute. A new value is used at once. While the entity is not available or its value is not valid, the last valid one is used; a row whose entity has not told any yet is skipped.

**Location** also decides which charger a car can be assigned to, see [Location](#location).

A regular request is sent only when neither the last request nor the last data, if the time of telemetry is selected, are younger than the interval. So the car is not asked more often when it sends nothing new, or when it is used again and again. Remove your own automations that press the same button, otherwise the car is asked twice. Some cars are woken up by a request, so use long intervals for a parked car.

The values of the car and of the charger still need not be from the same moment. Some chargers send their data through a cloud many minutes late.

## Fresh data from the charger

Some chargers send live data for a while after they are asked, others send the present values once. When such a button, script or switch is selected in **Refresh data** of the charger, the integration uses it 20 seconds after a session starts, charging starts, the set current or the number of phases changes, and charging ends, so that the new values have time to show. It is repeated every 2 minutes only while the charger has not reported the start of charging, and at the end until the session is closed, so that the last energy is not missed. During charging, what the charger sends by itself is enough. A switch is turned on whatever state it shows. Many such switches return to off or unknown by themselves. One that stays on for 3 minutes is turned off, at the end only after the session is closed, also when Home Assistant was restarted meanwhile. A switch that was on before the integration used it stays on. Without a session the charger is not asked.

## End

Reached target, stop, the switch turned off, a disconnected cable, completed charging, or a break longer than the set time (30 minutes by default). When the car stops sending data, the state of charge is estimated from the provided energy, so that charging does not stop late or not at all. A charger that reports the end while the integration itself suspends charging, for example to change phases, does not end the session.

The end has steps, and the status is **Finishing** until the last one:

1. The target is reached or somebody presses stop. The integration turns charging off, energy is still counted.
2. The charger or the car reports that charging has stopped, whichever comes first. The power to the battery dropping to zero counts too. This is the end time of the session; if the charger still reports charging then although its switch is off, the end is the time the switch turned off. After 5 minutes, the switch being off is enough. When neither confirms it, turning off is repeated and the session stays open.
3. The session is closed once both the car and the charger have sent new data, 10 minutes after charging stopped at the latest. While the charger still reports charging, its data are old and the session waits for the new ones without a limit; the 10 minutes begin when the charger reports the end. When the charger is not available for 5 minutes, the session is closed with the last known data. Only then it goes to the history and the notification is sent. Many chargers report their counter only once in several minutes, so energy that comes late is not lost. When the charger reports the end at once and its counter came with it, or was moving live until then, that value is the last one, and the session is closed after 2 minutes without a change.

When the data do not come in time, the last known ones are used and `energy_provided_verified` in the record is `false`. New charging closes the previous session at once and is always a new session, except for breaks made by the integration itself, for example to change phases.

A charger that keeps reporting charging after the end does not start another session. New charging has to be proved: the charger has reported the end meanwhile, its switch was turned on again, the car or the power of the charger shows it, or the counter keeps growing.

## Start from outside

The integration remembers the counter of every charger at rest. When the counter grew before the charger reported charging, that energy and time belong to the session, if charging follows within 10 minutes and the charger could deliver that much. When there is no value of its own, for example right after the charger was added, it looks into the history of Home Assistant, if *Recorder* is in use, up to 24 hours back and never before the end of the previous session.

## A charger that disappears

A charger can be disconnected and used elsewhere, beyond the reach of Home Assistant:

- Without a session the remembered counter is dropped and the present value applies after the return. What the charger delivered elsewhere is not counted.
- During a session, energy from an outage longer than 5 minutes is counted only when the charger is still charging after the return, or when the car confirms that it has stayed connected. Otherwise the session ends with the energy known before the outage and is marked as not verified. Nobody can confirm it for a guest.

## Target

**Target charge** is set at the car and applies to each of its sessions, including those started directly at the charger. The value 100 % means that the car controls the end.

**Start charging** is not available while the car has reached its target, at 100 % too. At the charger this applies only when a car is matched. The button stays available when the state of charge is not known, or when it is older than 30 minutes and from before the car was connected. If fresh data show after pressing it that the target is reached, charging does not start. The action `start_charging` reports an error instead; a target entered in it applies instead of the target of the car, and an amount of energy can be charged up to 100 %. A running session and its continuation after a break are not affected.

**Turning off** is repeated until the switch confirms it. After three failures a message appears in Repairs.

## Energy from the charger and to the battery

What the charger has provided is always more than what reaches the battery. Energy to the battery comes from the counter of the car; if it is missing, the power to the battery is added up. What the charger provided while the car did not send its power is added with the efficiency measured in the rest of the session. Without the power, or when more than half of it is missing or it makes no sense, the difference in the state of charge and the capacity is used. The method used is in the `source` attribute. During charging, the efficiency is compared at a moment when one side sent a reading; the energy of the other side is calculated from its readings before and after, by the time between them. It therefore changes only after both sides have sent new data. A steady delay of the charger does not matter. A delay that changes cannot be recognized, but it matters less with more energy. It appears from 2 kWh, or from 10 kWh when only the state of charge is known. The record of a finished session has the ratio of the final totals. When more energy would be stored than provided, the efficiency is not shown and does not enter the usual efficiency for estimates. With the state of charge in whole percents, the accuracy for a 60 kWh battery is roughly ±0.6 kWh, so for short sessions without the power of the car the efficiency is only indicative.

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

## Limits of the car

The phases, the highest charging power and the highest charging current of a car limit the charger while the car is in its session. The lower one of the highest current and the highest power divided by voltage and phases applies. Makers round the power, so 11 kW on three phases still means 16 A.

- Where control of the current is allowed, a higher current is lowered before the start, and also when a car is recognized during charging. The **Requested current** cannot be set above the limit in the session.
- Where control of phases is allowed, phases the car does not have are lowered before the start. A car with two phases keeps three at the charger, because one would halve its power. Charging that is already running is not interrupted for it, because such a car takes no more anyway. It is interrupted only when even the lowest current on the present phases is above the highest power.
- When the limit is below the lowest current of the charger, the lowest one is set and the car limits itself.
- After the session the original current and phases return, unless you have changed them yourself meanwhile. Phases return only when nothing is charging.
- Without control, the limits are used in calculations and in the total limit only. They do not apply to a guest.

Empty fields do not limit anything. It is still recommended to fill them in: without them the integration counts with what the charger offers, and with a slower car it reserves more of the total limit than needed.

## Limiter of total power

Optional, in **Configure** on the page of the integration:

- **Fixed value:** the sum of all chargers does not exceed the given kW.
- **By an entity:** the entity tells how many kW or W can still be taken. The default option assumes that the value already accounts for charging, for example a limit minus the measurement at the house supply. The integration then adds the power of the chargers back.

Power is divided evenly. Current is lowered at once and raised after a minute. If there is not enough even for the lowest current, charging is suspended and continues in the same session after two minutes of sufficient power. For an 8–16 A charger on three phases the minimum is about **5.5 kW**. When the entity with the power fails, running chargers drop to the minimum and new ones do not start.

The limiter does not replace a circuit breaker or the protection in the charger. It reacts with the delay of measurements and commands.
