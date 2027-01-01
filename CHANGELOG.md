# Changelog

The newest version is at the top. Every change is written straight to the section of the version being prepared. The description of a release on GitHub is made from this file: a beta contains the changes since the last release, a full version all changes since the last full version.

The section `### Since the last full version` is a short summary for a full release. It is shown at the top, with the changes by version collapsed below it. A beta leaves it out.

So far the versions have only passed simulated tests, not operation with real devices.

## 0.22.0 (unreleased)

### Added

- **Automatic charging** of a car. Modes are added in **Change** at the car:
  - an interval, such as 00:00 to 06:00 on weekdays, for example for a cheap night tariff. Charging is tried at the beginning, when the cable is connected, and every hour,
  - a continuous mode, which keeps the smallest state of charge whenever the car is connected.

  Every mode has its days, a target as a value or an entity, and a reserve that prevents small top-ups. An interval also says whether charging is finished or stopped at its end. When more modes apply, the highest target is used.
- Old data of a car do not prevent an attempt. The car is asked first, and when it does not answer within its response time, at most 5 minutes, charging starts if the cable may be connected to the charger.
- **Charging targets**, entities that modes of any car can use: a fixed value, or a value by the day of the year. For the second one, a few days and their values are enough; the days between them are calculated and shown in a chart. A target changed by hand or by an automation is used at once. Without a value, its modes do not charge.
- The action `ev_charging.clear_target` leaves a target without a value.
- The switch **Automatic charging** and the sensor **Automatic charging status** of a car with modes. The sensor says what the car waits for.
- The reason `interval_end` for the end of a session, and `modes` in the record of a session, with the names of the modes that started it.
- The way back in the forms of a car, a charger and a target. **Change** of a car opens a menu, and nothing is stored until **Save**. Forms with one button have a choice of what to do after submitting: continue, or go back without changes.

### Changed

- The lowest target of a car and of a session is 5 % instead of 20 %.

## 0.21.0 (unreleased)

### Added

- **How often to refresh data**, a new section of a car with a list of situations: while charging, driving or in use, at home, not used, your own entity that is on, and a default. Every situation is one row with its interval. The first row from the top that applies is used, and the rows can be dragged to another order. 0 means that the car is not asked regularly. After the use of the car ends, the data are refreshed once more. This replaces own automations that press the refresh button.
- The interval of a situation can come from an entity with a number or a time. A change is used at once, without a restart. While the entity is not available, its last valid value is used. The shortest interval is a minute.
- **Driving and use detection** of a car: entities such as the car turned on, its lock, or a phone connected to it.
- A message in the form when a row cannot work, for example without an interval, with the same situation twice, or at home without a location of the car.

### Changed

- The interval between regular requests is set for every car instead of once for all cars in the main settings. The value used so far is moved to the row **While charging** of all cars. Without other rows nothing changes; a new car has 5 minutes while charging.
- The interval while charging is used also when the car reports charging without a session, for example at a public charger.
- A regular request is left out when the car has sent data by itself during the last interval, if the time of its telemetry is selected.

## 0.20.0 (2026-12-31)

### Changed

- Two phases can no longer be chosen for a charger, neither as a value nor as the meaning of a state, because chargers use one phase or three. A charger with two phases entered before is counted as three-phase. Cars keep the choice, some of them charge from two phases.

### Fixed

- A car that charges from two phases switched a charger with control of phases to one phase, which halved the power. The charger now stays on three phases for such a car.

## 0.19.0 (2026-12-31)

### Added

- **Refresh data** of a charger, an optional button, script or switch that makes the charger send fresh data, live for a while or once. It is used 20 seconds after the start of a session and of charging, after a change of the current or phases, and at the end. It is repeated every 2 minutes while the start of charging has not been reported, and at the end until the session is closed. A switch is turned on whatever state it shows, and turned off after 3 minutes, or after the session is closed, if it does not return to off or unknown by itself. A switch that was on before stays on. The entity that starts or stops charging is refused in this field.
- A message in Repairs when a charger reports clearly less energy for a session than the car has stored, which is not possible. It disappears after a session in which the values agree.

### Fixed

- The remaining time and the expected end were far too long when the charger reported less power than what reached the battery, for example because it counted one phase while the car used three. The power of the car is used then.
- After the current was lowered, the remaining time did not change until a new power was reported, if the car took less than the most possible for the set phases. It now changes by the ratio of the currents when the car uses all it can.
- A session waited 10 minutes for the last energy although the charger had reported the end at once with its final counter. It is now closed when the counter came together with the end, or was moving live until then, and has not changed for 2 minutes. A counter that comes once in several minutes is waited for as before.
- A short reading of power above what the charger can give, for example 15 kW at 16 A, made the remaining time jump and was added to energy counted from power. The last credible power is used instead for up to 2 minutes. The limiter of total power still uses what the charger reports.
- When the power of the charger was missing for a few seconds at the start of charging, the power calculated from a few steps of its counter was used, which could be far too high. The last power is now used for the first 2 minutes.

## 0.18.0 (2026-12-31)

### Added

- A car is asked for fresh data also when its charger reports that charging started or stopped, or a noticeably different power, so that the values of both agree. A change of power counts from 0.5 kW and 10 %, has to last 20 seconds, and the car is asked for it at most once in 2 minutes. With **Refresh car data while charging every** set to 0, changes of power are left out. A change of the set current asks the car too.

### Changed

- Energy still needed and the remaining time go down between two readings by the time and power, so the expected end stays where it is and does not move with the clock. They never reach zero before the target is really reached.
- The efficiency during charging compares both energies at the same moment, although the charger and the car never send data together: the energy of one side is calculated from its readings before and after a reading of the other one. Between readings the efficiency does not change. It is shown from 2 kWh, or from 10 kWh when only the state of charge is known. The record of a finished session has the ratio of the final totals as before.
- When the state of charge disappears during charging, its last value is shown and used in estimates for three intervals between requests for data from the car, at least 10 minutes. When the car is not asked, it is 30 minutes. The last power is used for 15 minutes, or for 5 when the whole charger is not available. Starts, stops and measured energy never use such values.

### Fixed

- After a change of the current, the remaining time and the expected end used the old power until the charger reported a new one, so with a higher current the time could even go up. The new power is now estimated at once from the change of the current, within the limits of the car, until the charger or the car reports it. A car that did not use the whole current before is not expected to take more.
- The remaining time was swinging by 5 minutes there and back.
- During short sessions, energy to the battery could switch between the power and the state of charge, because the counter of the charger was late.

## 0.17.1 (2026-12-31)

### Changed

- The car also confirms the end of charging by a drop of the power to its battery. It is asked for fresh data until the end is confirmed.
- When the switch of the charger is off and the charger still reports charging, the end of the session is the time the switch turned off. Time and old power after it are not counted.
- While the charger still reports charging after the end, the session waits for its data without a time limit, so that no energy is missing. Once the charger reports the end, its counter has 10 minutes to settle. When the charger is not available for 5 minutes, the session is closed with the last known data. New charging closes it at once.
- A charger that has not reported the end yet is asked for fresh data every minute. This helps only with integrations that can read them on request.

### Fixed

- A charger that kept reporting charging for more than 5 minutes after the end started another session. New charging now needs a proof: the charger has reported the end meanwhile, its switch was turned on again, the car or the power of the charger shows it, or the counter keeps growing. This also applies after a restart of Home Assistant.
- Energy reported late, after a session was closed, was added to the next session.

## 0.17.0 (2026-12-31)

Entities, settings, actions and records in the history stay the same. **Back up Home Assistant before the update.** Stored data are converted by themselves. The former file `ev_charging_runtime` is kept unchanged as a backup, so after a return to an older version the data are as they were at the update.

### Added

- Running sessions are saved every 5 minutes. A power cut loses at most 5 minutes of the charging time, and of the energy where the charger has no counter. Until now it was everything since the last change.
- Damaged stored data no longer prevent the integration from starting. What cannot be read is left out and written to the log, the rest is used.

### Changed

- The history and totals are in a file of their own, written only when a session is finished. Everything else writes only the small file with the present state. A session that ends right before a power cut is neither lost nor counted twice.
- The data of a session are divided into groups in the code and in the stored state. Diagnostics show the same groups.
- The README is shorter, the details are in the folder `docs`.

### Development

- Types are checked by mypy, and random scenarios with power cuts are a part of the tests.
- The validations by Home Assistant and HACS run for every change, but no longer when a release is made.

## 0.16.1 (2026-12-31)

Internal changes only. The behaviour, entities, settings, actions and stored data stay the same.

### Added

- Documentation for developers in the folder `docs`: the architecture, tests, where to change what, and releases.

### Changed

- The code is divided into parts with one task each: following of sessions, matching of cars, energy, current, phases, the limit of total power and others. The forms, conversions of older settings and the clean-up of entities have modules of their own.

## 0.16.0 (2026-12-30)

### Added

- The action `start_charging` works without a charger, only with a car and optionally a target. It starts at the charger the car is matched with, otherwise at the only one where it can be, so an automation does not depend on which charger is used. When more chargers are possible, it reports an error and nothing starts. Calls with a charger work as before.
- The status **Finishing** lasts from the command to stop until the last data come. Energy is counted until the charger or the car reports that charging has stopped, and the session is closed after both of them have sent new data, or 10 minutes after charging stopped.
- `energy_provided_verified` in a record says whether the charger reported its counter after the end of charging.
- A new reason for the end: the charger was not available for a long time.

### Changed

- **Total delivered** of a charger, a car and the guest grows during charging, not only at its end. A car recognized later gets the whole amount from the start. Energy outside sessions is still not added.
- The record in the history, the event and the notification about the end can come up to 10 minutes after charging stopped, instead of 3. New charging closes the previous session at once.
- The values of a session stay visible while it is finishing.

- When a car is not matched yet and just one free charger reports a connected cable, a start of the car uses it, even if other chargers cannot tell whether a cable is connected. This also applies to the button of the car.
- The fields of a charger with the current have clearer names: **Measured current** for what flows now and **Set current** for what is set and controlled. Stored settings are kept.
- When a car cannot be started because its charger is not known, the message says whether no charger or more of them are possible.

### Fixed

- Energy was missing in a session when the charger reported its counter only after the session was closed.
- Energy delivered before the charger reported charging started from outside is counted, and the start of the session is moved accordingly.
- Energy a charger delivered elsewhere while it was not available to Home Assistant is not added to a session, unless it is still charging or the car confirms that it stayed connected.
- A charger that became unavailable while charging could open another session when the car was disconnected.

Sessions already stored in the history and the totals are not recalculated.

## 0.15.0 (2026-12-30)

### Added

- **Retain a fault** for a separate entity with faults that resets itself. Even a short fault applies and is reported, until it is cleared by the new **Clear fault** button, by disconnecting the cable, or by the device becoming unavailable and coming back. A restart of Home Assistant does not end it.
- What states that are not listed mean can be chosen, for the cable and for a separate entity with faults.

### Changed

- The meaning of states is chosen the other way round: every state of an entity has one field with its meaning, so it cannot have two. An entity used for both the cable and charging has one common part. Stored settings are kept.
- A separate entity with faults replaces the faults of the cable and charging entities, which are then not offered.
- The capacity of the battery is one field for a value or an entity. For the health of the battery in percent, a field for the capacity of the new battery appears.
- Start and stop at the car use the buttons of the car, if it has them, and the charger only helps. A charger that is turned off is turned on first. So far the buttons of the car were only a fallback.
- The last known capacity from an entity applies also after a restart.
- **Start charging** is not available when the car has reached its target. At the charger this applies only with a matched car whose state of charge can be verified. The action `start_charging` reports an error in that case, unless a higher target or an amount of energy is entered in it.

### Fixed

- Power sensors created before 0.9.0 were still shown in kW after an update, because Home Assistant keeps the previous unit of a registered sensor. They are in W now. A unit you have chosen at the entity stays. Entity IDs and long-term statistics are kept.
- Energy to the battery is added up from the power of the car when it is available, instead of being estimated from the state of charge in whole percents. The estimate could be the same as the energy provided, or higher. Missing data of the car are filled in.
- Efficiency over 100 % is not shown and does not enter the estimates of the energy still needed. Sessions already stored in the history and the totals are not recalculated.
- When the integration suspended charging and the charger reported the end meanwhile, the session could end right after charging was allowed again.

## 0.14.0 (2026-12-30)

### Added

- The notification **Session started externally**: every charging noticed from the entities of a car or charger that was not started by the controls of this integration. It has to be selected in the main settings.
- The number of phases of a charger can be read from an entity: a number, a selection, a switch or a sensor. What its states mean is chosen in the next step. While the entity is not available, its last known value applies, also after a restart.
- Phases can be changed from the charger and from the running session. By default the integration suspends charging, waits until it really stops, switches the phases and continues in the same session.
- The setting **Suspend charging when phases change** of a car, a charger and the guest, on by default. One side having it on is enough. Charging is suspended at the side that asks for it, by the buttons of the car or by the charger; when that side cannot do it, the other one interrupts charging.
- When the charger cannot be turned off and on again, charging is interrupted for a change of phases by the car and the session goes on. It is started again from the side that started the session, and then from the other one. When charging does not continue, the start is repeated and reported. A change is never refused: when neither side can stop charging and start it again, the phases change at once.
- Limits of a car: **Highest charging power** and **Highest charging current**, both optional but recommended. Together with the phases of the car they lower the current of the charger in a session, and its phases when the lowest current is still too much. The original current and phases return after the session. Where control is not allowed, the limits are used in calculations only.
- The diagnostic sensor **Active session** at every car, charger and the guest. It is on from the start of a session until the charger confirms that it is off, including breaks and waiting for power. Unlike the status of a car, charging elsewhere without a session does not turn it on.
- The current can be changed from the running session too, by the **Requested current** number. It is the same value as at the charger and it stays after the session.

### Changed

- A car that is not recognized is a guest from the start of charging, where guests are allowed. There is no separate unknown car any more, in sensors, notifications and settings. A connected car that is not recognized is shown at the guest too.
- With guests forbidden, charging started from outside is valid only with a known car. A car that has sent no data since the start gets up to 10 minutes instead of 5 to be recognized. After charging was stopped, further starts from outside are stopped at once for an hour, unless the car becomes known or the cable is disconnected. Repeated starts, and a charger that cannot be turned off, are reported in repairs.
- The forms of a car and a charger and the main settings are divided into collapsible sections. The basic ones are open, the others are collapsed; a section with an error opens on saving. Saved settings are not changed.
- A charger does not use more phases in a session than its car. Where control of phases is allowed, they are lowered before the start.
- The current and the phases of a charger each have one field for an entity or an entered value, and a switch that allows control below it. Without it the value is only used in calculations and no controls are created. Chargers with an entity for the current keep control turned on; for new ones it has to be turned on.
- An entity that only reports the set current, such as a sensor, can be selected too.

### Fixed

- A warning about a deprecated way of suggesting an area, which would stop working in Home Assistant 2027.12.

## 0.13.1 (2026-12-30)

### Fixed

- Every state of an entity has just one meaning, in the settings of a car and a charger alike. An entity used for both the cable and charging could have one state as disconnected and complete, or as connected and charging at once. A charging or complete state now means a connected cable by itself and is not repeated among the connected ones. Settings already stored are corrected during the update; the meaning that applied so far remains.
- The step with the meaning of states no longer shows when buttons were last pressed. Data are refreshed in other ways too, so what matters is the time of the last telemetry, which stays there.

## 0.13.0 (2026-12-30)

### Added

- The usable capacity of the battery can be read from an entity, so that the wear of the battery is taken into account. It can be in kWh or Wh, or it can be the health of the battery in %, which is multiplied by the entered capacity. While the entity is not available, its last value applies.

### Fixed

- When one entity reports both the cable and charging, its faults could be chosen only in the Charging part. The field is now in the Cable part too, and both parts stay the same. This applies to chargers and cars.

## 0.12.0 (2026-12-30)

### Changed

- Shorter names of entities. They replace the names from 0.7.1; those you have set yourself stay.
  - Session: **Charger** or **Car**; **Delivered** and **Remaining to deliver** for energy from the charger, **Stored** and **Remaining to store** for energy in the battery; **Efficiency**; **Charger power** and **Battery power**; **Initial**, **Current**, **Target**, **Added** and **Remaining charge**; **Start**, **Estimated end**, **Charging time** and **Remaining time**
  - Car and charger: **Total delivered**, **Total stored**, **Charger power**
- Czech texts use the word "vozidlo" for a car everywhere.
- Entity IDs do not change by themselves. To get IDs made from the new names, open the device and choose **Recreate entity IDs** in its menu. Dashboards and automations have to be corrected then.

## 0.10.0 (2026-12-30)

### Changed

- The car, its charger and the running session are linked with each other: the page of each leads to the other two, under connected devices or by the link **Connected via**. The car and the charger are linked for as long as they are paired, even without charging, and the session joins them while it runs. The same holds for a guest.

### Removed

- The **Visit** button of cars, chargers and the guest, which the links replace. It stays at the **EV Charging** device.

## 0.9.0 (2026-12-30)

### Changed

- The same units and decimals everywhere, whatever the units of the source entities are: power in whole watts, energy in kWh with one decimal, state of charge and efficiency in whole percent, times in whole minutes and total charging time in hours with one decimal. This also applies to the attributes with records, the action `get_history` and the present values in the forms. Only what is shown is rounded; charging stops by the precise state of charge, and totals, the stored history and events stay precise.
- **Power sensors and Power available for charging are in W instead of kW.** Entity IDs do not change, Home Assistant converts long-term statistics by itself, and a unit you have chosen at the entity stays. Check your own automations, templates and helpers that compare or integrate the power, and multiply their limits by 1000. The history graph shows the older values in kW separately until they are deleted.

## 0.8.0 (2026-12-30)

### Added

- **Device that the entities come from** in the settings of a car and a charger. The pages of both devices then link to each other in the card **Linked devices**, and the manufacturer and model are taken over. The device is suggested from the selected entities when you open **Change**. Nothing is written to the device of the other integration.

## 0.7.2 (2026-12-30)

### Added

- While charging, the car, the charger or the guest without a session of its own is connected to the running session. Its page has the link **Connected via** with the name of the session, and the session shows it under connected devices. The connection ends with the session.

## 0.7.1 (2026-12-30)

### Added

- The session at the car and at the guest shows **Current charger**, just as the session at the charger shows the car.
- The **Guest** device has **Charging status**, the same as a car.

### Changed

- Without a running session, its entities have no values. The power in the session is unknown then instead of 0; **Power from the charger** at the charger itself still shows 0. If an automation waits for the power in the session to drop to 0, use the one at the charger or the status.
- Entities of the session are named so that Home Assistant, which sorts them by name, shows the present values near the top and the remaining ones at the end. Existing entity IDs do not change:
  - **Car**, **Power from the charger** and **Power to the battery** begin with **Current**,
  - **Start** is **Beginning** and **Charge at start** is **Beginning charge**,
  - **Charged from the charger**, **Charged to the battery** and **Added charge** begin with **Delivered**,
  - **Charging time** is **Duration of charging**.

### Fixed

- **Charger** of the guest also shows a charger with an unrecognized car, whose session the guest has.

## 0.7.0 (2026-12-30)

### Added

- The charging session shows **Remaining to the battery** in kWh, **Added charge**, **Remaining charge** to the target and **Remaining time** to the expected end, in steps of five minutes.
- **Where to show the charging session** in the main settings: at the car (default), at the charger, or at both. "At both" creates every sensor twice.
- The session at the charger shows **Current charge** of the car. The session at the car leaves out this value and the measured power to the battery, because the car has them already.
- **Guest session**: where sessions are shown at the car, the guest has one too. When several guests charge at once, it shows the one that began first.
- A car can be recognized by its **power** when the time of events does not decide, for example when two cars start charging at the same moment. Steady power of the charger is compared with the power stored in the battery, with the usual efficiency of the car and the charger taken from history. Cars with similar power are still not guessed, and a manual selection always wins. Where guests are allowed, the location of the car is needed as well.

### Changed

- Names tell which side a value belongs to. Entity IDs and history are kept:
  - **Session provided energy** is **Charged from the charger**,
  - **Session useful energy** is **Charged to the battery**,
  - **Energy needed to target** is **Remaining from the charger**,
  - **Provided power** is **Power from the charger**,
  - **Useful power** is **Power to the battery**.
- The remaining energy and the expected end use the usual efficiency of the car and the charger from history instead of a fixed 90 %, once there are at least three sessions with 10 kWh or more.
- The charging session is a device right next to its car or charger, for example **My car session**, and the group **Charging sessions** is gone. The default is at the car, so the sessions at chargers and their entities disappear after the update. To keep them under the same entity IDs, choose "At the charger" or "At both"; they return with their IDs.
- Values of the session that 0.6.1 showed directly at the car have moved to its session. Entity IDs and history are kept. **Energy from the charger** is now **Charged from the charger**.
- Names of session entities no longer repeat the word session, because the device already has it. Existing entity IDs do not change.
- The **Visit** button is at the device that has no session of its own.
- Session entities that have nothing to show, for example after the energy counter was unset, are removed instead of staying unavailable.
- With guests forbidden, unidentified charging may run up to 10 minutes instead of 5 when the power of a car is just being compared.

### Fixed

- Useful energy of a car with an energy counter includes the time before the car was assigned to a running session.

## 0.6.2 (2026-12-30)

### Fixed

- **Charger selection** of the car shows only what you have chosen, the same as **Car selection** of the charger. After an automatic match both show **Automatic**; the present pair is in the sensors **Connected car** and **Charger**. Previously the selection of the car jumped from **Automatic** back to the charger.
- **Automatic** can be selected while a known car is charging. It cancels your choice and the car stays in the session. Previously it ended with an error.

## 0.6.1 (2026-12-29)

### Added

- The form of a car and a charger shows the current value of every selected entity below its field, so you can see that it is the right one. The value of a newly selected entity is shown in the next step. No new sensors are created.
- The car shows its own progress on whichever charger it is: **Charging status**, **Power from the charger**, **Energy from the charger**, the state of charge at the start, the start and the expected end. The status changes right after the start. The README has an example for interval-slider-card.
- The target can be changed directly at the charging session by **Session target charge**, for this session only. It replaces the sensor of the same name, so check dashboards and automations that used `sensor.…`; the new entity starts with `number.`. **Target charge** of the car shows the target that applies to the running session and returns to its own value afterwards.
- The charging session has the button **End session** and shows **Provided power** too, measured or calculated from the energy counter.
- The charging session shows its **Car**, or that it is a guest.
- While charging, the pages of the car, the guest and of EV Charging have the **Visit** button that opens the running session. The page of the charger shows its session under connected devices.
- The setting **Show in the Notifications panel too** has a description.

### Changed

- Devices with values of the running session are named **charging session** and have their own group **Charging sessions** on the page of the integration. Entity IDs and history are kept.
- **Guest** is shown among cars on the page of the integration. It is still turned on in the main settings and never counts as a configured car when a car is matched. Entity IDs, history and totals are kept.
- While charging, a car can be selected at the charger or at the car only when it is unknown. A known car, or a guest started on purpose, stays until charging ends. This applies to the action `assign_car` too.
- **Last charging** is named **End of the last charging**, because it changes only when charging ends.
- A start waits at most 5 s for fresh data from the car instead of 30 s. Data that come later are still used: the state of charge at the start is corrected by the first fresh value within 5 minutes and 0.5 kWh.
- The README and the changelog are in English. The example of rules in `packages` is available in both English and Czech.
- The README describes how Home Assistant selects the language of the integration.

### Fixed

- **Requested current** takes over a change made elsewhere at once. Previously it waited up to a minute after a change made in the integration, and ignored such changes while charging with the limiter.
- Notifications follow a change of the system language at once. Previously they kept the old language until the integration was reloaded.

## 0.6.0 (2026-12-29)

After the update, open **Change** at both the car and the charger and confirm the fault states; faults are not watched until then. Other settings, entity IDs and history are kept.

### Added

- Guests are allowed in the main settings of the integration. Turning this on creates a **Guest** device with the number of sessions, energy, charging time, the last session and the charger the guest is on. The values come from the chargers, and the totals include the existing history.
- The car has its own controls: **Start charging**, **Stop charging** and **Charger selection**. The selection shows the charger the car is currently assigned to.
- Charging can also be started by the car. When the charger cannot be started from Home Assistant, the start button of the car is used. When it is not clear which charger the car is at and one of them may already supply power, the car is started and the charger is found by the start of charging.
- Charger faults based on selected states. After 10 seconds a fault ends charging, and until it clears it prevents new charging and assigning a car. The status of the charger has a new value, "Fault".
- Car faults that prevent charging. They work like charger faults, but only for the given car. The integration does not watch general faults of the car.
- Notifications about a fault, the start and end of charging, and the need to stop it manually. They are turned on in the settings of the integration, there can be several recipients, and session details are optional.
- Notifications in the mobile app and in the Notifications panel have a stable ID. They are replaced, and disappear once they no longer apply.

### Changed

- Values of the running session have their own device for each charger, named after it, for example **Garage charging**: start, duration, state of charge, target, energy, efficiency, useful power and expected end. Entity IDs and history are kept. Adjust automations that target the whole charger device.
- The guest option of a charger is an exception for that one charger. It is shown only when guests are allowed in the main settings. Existing settings of chargers still apply.
- The **Disconnected** field is optional. When it is left empty, every state other than connected, charging, complete and fault means disconnected.
- The meaning of states shows the entity only once, above the group.
- While charging, the limiter does not exceed the requested current, and returns it to the charger afterwards.
- When one entity reports both the cable and charging, charging states are selected only in the Charging part. The integration works out the connected cable itself.

### Fixed

- **Requested current** is written to the charger immediately, even when nothing is charging. Previously it was written only during charging.
- **Requested current** shows the current set in the charger; previously it showed the charger's maximum. A change made in the charger's app is taken over. When the limiter lowers the current, the actual value is in the `charger_current` attribute.

## 0.4.3 (2026-12-29)

### Added

- The meaning of states has separate parts for the cable and for charging. Below each selection of states is the name of the entity it concerns, its current state and its ID.

### Changed

- The settings show only the fields that make sense for the selected option. The limiter follows its mode: no limit has no other fields, a fixed limit only the power, and a limit by an entity the entity, a reserve and an optional maximum.
- For a charger, the start and stop buttons are hidden when a switch is selected, and the fixed current when current control is selected.
- Values of hidden fields are removed on saving.
- The same state can no longer be in two fields, for example both connected and disconnected cable. When you add it to the second field, it is removed from the original one on saving.

## 0.4.2 (2026-12-29)

### Added

- The integration has its own icon, shown in Home Assistant, in the Marketplace and in the README.
- One value is enough for power and energy: instantaneous power, total kWh, or kWh per session. The rest is calculated, for both the charger and the car. The settings and the README say so.
- Power calculated from a counter is also used to estimate the end. The `source` attribute of the power entity tells whether the value is measured (`power`) or calculated (`counter`).

### Fixed

- Stopping a paused session could be written to the history and totals twice.

## 0.4.1 (2026-12-29)

### Repository

- Versions are released by the **Prepare release** workflow: a beta from the `dev` branch, a full version from `main`. All checks run before publishing.
- Every change is checked automatically: formatting, tests, and the rules of Home Assistant and HACS.
- The version number of the integration is the same for a beta and a full version; only the release tag differs.

## 0.4.0 (2026-12-28)

### Changed

- Cable detection and charging detection are separate, for both the car and the charger. The cable entity determines only the cable, the charging entity only charging. Connection and charging are evaluated from the combination of both.
- If the charger reports both with one entity, select it in both fields.
- A state that is not marked as charging means that charging is not running.
- When the last remaining pair is assigned automatically, the charging data of the car and the charger are checked for contradictions.

### Repository

- The release notes were renamed to `CHANGELOG.md`.
- A draft release with a tag, a title and a description from this file is prepared automatically for a new version.

**After the update:** the settings are converted automatically. At the charger, open **Change** and check on the second page that the cable states also include those reported while charging.

## 0.3.5 (2026-12-28)

First public test version.

### Added

- Public repository under the GPL-3.0-or-later licence, installation through the Marketplace.

### Changed

- The README uses generic examples of entities.

Charging and matching have not changed since 0.3.3.

## 0.3.4 (2026-12-28)

### Added

- The `hacs.json` file for installation through the Marketplace.

### Fixed

- The documentation link in the integration leads to its repository instead of a general Home Assistant page.

## 0.3.3 (2026-12-28)

### Changed

- The location check uses exactly the selected zone. The extra 500 m and the added GPS inaccuracy were removed.

**After the update:** if you use the location of a car, check that the zone also covers the place where the car appears to be when it is in the garage.

## 0.3.2 (2026-12-28)

### Added

- A **Charge a guest** button for every charger that allows guests and can be started.
- The `start_charging` action has a `guest` option.
- A zone for checking the location of the car can be selected for the charger; the default is home.

### Changed

- The location is compared with the zone of the charger and takes GPS inaccuracy into account. Nothing is checked when no location is set.
- When guests are forbidden, the Guest option is not offered and the action rejects it.

### Fixed

- At a charger without connection information, the guest mark also stayed for the next charging.

**After the update:** nothing has to be changed. If a car has a location set and you do not need it, you can remove it.

## 0.3.1 (2026-12-28)

### Added

- The longest response time is set for both the car and the charger (10 to 1800 s, default 180 s).

### Changed

- When guests are allowed, the last remaining pair is not assigned automatically.
- When guests are allowed, unidentified charging is written to the history as a guest.

## 0.3.0 (2026-12-28)

### Added

- Cars and chargers are separate devices with their own entities, added and edited in the UI.
- Missing entities turn off only the features that need them.
- Provided and useful power and energy, efficiency, estimated end.
- History and statistics by car and by charger, the `get_history` action.
- Optional limiter of total power, fixed or based on an entity.
- The **Charging allowed** switch and the **Requested current** number for control from outside.

### Fixed

- All critical bugs from the review of 0.2.0, for example turning the charger on after a stop, a lost target state of charge, and charging a second car under the first one.

### Breaking changes

- Actions use `charger` and `car` instead of `charger_id` and `car_id`.
- `pair` and `unpair` are replaced by `assign_car`, `set_target_soc` is replaced by `set_target`, and `start_from_vehicle` was removed.
- The sensors `ev_pairs`, `ev_sessions` and `ev_statistics` are removed.
- The car lock and the climate indicator are no longer used.

**After updating from 0.2.0:** settings and history are converted. At each charger, open **Change** and fill in the states that mean "no car".

## 0.2.0

The original prototype.
