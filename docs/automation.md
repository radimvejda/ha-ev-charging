# Notifications, history and automation

How to get data out of the integration and how to control it from elsewhere.

## Notifications

They are turned on in the settings of the integration. A fault, the start and end of charging and the need to stop charging by hand can be reported, optionally with energy, duration and state of charge.

- **Session started externally** reports every charging that was not started by the controls of this integration, including a repeated start that is stopped because guests are forbidden. Continuing after a change of phases or a power limit and a restart of Home Assistant are not such a start. With the start of charging turned on too, only one message comes. It says when the car is not recognized; once it is, the message is replaced silently.
- **Recipients** are `notify` entities, one or more. The Notifications panel in Home Assistant can be turned on as well.
- **Mobile app and Notifications panel:** every notification has a stable ID, so a new one replaces the old one. A fault disappears when it clears. The start of charging is replaced by its end, and if you do not have the end reported, the notification disappears. The end stays until the next session.
- **Other recipients**, such as Telegram, get an ordinary message. `notify` entities in Home Assistant do not support replacing or removing.
- The end is reported after the final data of the car and the charger are read, within 10 minutes after the charger reported the end.

The IDs have the form `ev_charging_fault_…`, `ev_charging_session_…` and `ev_charging_stop_…`, ending with the ID of the car or charger.

## History and statistics

- The device of every car and charger has the total number of sessions, energy and time. Home Assistant keeps long-term statistics of them, so the *Statistics graph* card shows days, months and years. **Total delivered** grows during charging; a car that is recognized later gets the whole amount from the start of the session. Other totals change at the end of a session. Energy outside sessions is not added.
- **Last charging** has the whole record in its attributes: car, charger, state of charge, energy, duration, efficiency and the reason for the end.
- The action `ev_charging.get_history` returns records and summaries by car and charger for the selected period. The values are rounded in the same way, sums are made from the precise ones. Events carry precise values. The last 2000 sessions are stored, totals are never deleted.

After charging stops, a record waits for the final data of the car and the charger, at most 10 minutes since the charger reported the end. In a record, `energy_provided_verified` says whether the charger reported its counter after the end.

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
| `clear_target` | leave a [charging target](how-it-works.md#charging-targets) without a value, so its modes do not charge |
| `assign_car` | `mode: manual` with a car, `auto` or `guest` |
| `get_history` | history and summaries |

Events: `ev_charging_session_started`, `ev_charging_session_finished`, `ev_charging_stop_required`.

A session started by automatic charging has `modes` in its record and events, a list of the names of its modes. When it was ended because its interval was over, the reason is `interval_end`.

A [charging target](how-it-works.md#charging-targets) is an ordinary `number`, so an automation changes it by `number.set_value`:

```yaml
action: number.set_value
target:
  entity_id: number.daily_target_target_charge   # depends on the name of the target
data:
  value: 60
```

Your own rules and differently worded notifications belong in packages; there is an example in [English](../packages/ev_charging_example.yaml) and in [Czech](../packages/ev_charging_example_cs.yaml). Use only one of them. Do not turn on the same notifications in both the package and the integration, they would arrive twice.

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
