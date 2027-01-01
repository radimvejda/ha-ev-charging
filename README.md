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
2. On the page of the integration, choose **Add car** and **Add charger**. What to select is described in [Assigning entities](docs/entities.md).

Settings and history from 0.1 and 0.2 are converted. Then open **Change** at every converted charger and fill in the states that mean "Disconnected" in the **Cable** part; older versions did not know them.

## What it does

- **Charging sessions:** finds out which car is at which charger, also when charging was started elsewhere, and follows it to the end. See [How it works](docs/how-it-works.md).
- **Targets:** stops charging at a state of charge or after an amount of energy.
- **Automatic charging:** in intervals, such as at night, or to keep the smallest state of charge, with targets that can change during the year. See [Automatic charging](docs/how-it-works.md#automatic-charging).
- **Energy:** from the charger and to the battery, with the efficiency, estimated end, history and totals by car and charger.
- **Total power:** divides a [limited power](docs/how-it-works.md#limiter-of-total-power) between chargers.
- **Guests:** charges a car that is not configured, or refuses it. See [Guests](docs/how-it-works.md#guests).
- **Faults and notifications:** see [Faults](docs/how-it-works.md#faults) and [Notifications](docs/automation.md#notifications).

## Documentation

| | |
|---|---|
| [Assigning entities](docs/entities.md) | which entities a car and a charger need, the meaning of their states, what happens when one is missing |
| [How it works](docs/how-it-works.md) | devices, matching, start and end, automatic charging, energy, faults, limits of the car and of total power |
| [Notifications, history and automation](docs/automation.md) | notifications, statistics, actions, events and control from outside |
| [Architecture](docs/architecture.md) | how the integration is built and how it decides, for developers |
| [Development](docs/development.md) | tests, where to change what, and releases |
| [Changelog](CHANGELOG.md) | changes by version |

## Languages

The integration contains both English and Czech, nothing has to be installed separately. Home Assistant selects the language:

- **Forms, actions and error messages** follow the language in the profile of the user.
- **Names of entities and devices, and notifications** follow the language of the system in **Settings → System → General**, because they are common to all users. Current values in the forms use it too.

For other languages, English is used. Existing entity IDs do not change with the language.

## Licence

Copyright (C) 2026 radimvejda

This program is free software. You can redistribute it and modify it under the terms of the [GNU General Public License](LICENSE), version 3 or, at your option, any later version. It is provided without any warranty.

By submitting a contribution you license it under GPL-3.0-or-later and agree that the owner of the project may in the future also release it as a part of this project under the MIT licence.
