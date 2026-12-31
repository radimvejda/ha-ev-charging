# Development

First read [Architecture](architecture.md), above all how one pass works.

## Setup and checks

Python 3.14 and [uv](https://docs.astral.sh/uv/) are needed. Versions in `tests/requirements.txt` are exact, for one version of Home Assistant.

```bash
uv venv --python 3.14
uv pip install --no-deps -r tests/requirements.txt

.venv/bin/python tests/run.py                          # all tests
.venv/bin/python tests/run.py tests/test_limiter.py    # one file
.venv/bin/ruff format custom_components tests
.venv/bin/ruff check custom_components tests
.venv/bin/mypy                                         # types
```

Run the tests with `tests/run.py`, not with `pytest` directly: it adapts the test plugin to a newer Home Assistant. GitHub runs the same checks, plus the validation by Home Assistant (hassfest) and HACS, for every push to `dev` and `main` and for pull requests. The two validations always use the newest rules, so they are not a part of making a release: before one, check that **Validate** passed for the branch.

## Tests

Tests use a real Home Assistant with simulated devices. The `world` fixture in `tests/conftest.py` holds them: it creates entities of cars and chargers, reacts to commands and moves the time.

```python
async def test_session_is_stopped(hass, world):
    await world.setup(car("ONE"), charger("A"))
    await world.plug()
    await world.act("start_charging", charger="A")
    await world.charge()
    await world.wait(60)
    await world.act("stop_charging", charger="A")
    await world.pause()
    await world.finish()
    assert world.manager.store.history[-1]["car"] == "ONE"
```

- `car(drop=…)` and `charger(only=…)` create devices without some entities. Most mistakes come from missing or slow entities, so try a change with them as well.
- `world.wait` moves the time in steps, because the integration depends on a pass every 10 seconds.
- `tests/test_random.py` does random things, including power cuts, and checks rules that must always apply. When it fails, it prints the steps. After a bigger change, raise `SCENARIOS` for one run.
- `tests/test_storage.py` simulates a power cut by loading files as they were at another moment.
- Simulated tests cannot prove that a real charger behaves the same.

## Where to change what

**A new entity:** its description or class in the module of the platform, the value in the part of the engine it belongs to, the name and states in `translations/en.json` and `cs.json`, the icon in `icons.json`. When it depends on settings, check that `registry.py` removes it when it is no longer needed.

**A new setting of a car or charger:** the field in `form_fields.py`, its section in `form_sections.py`, texts in both translations, reading in a property of `Car` or `Charger` in `models.py` with a default value for devices saved earlier.

**A new mapped entity:** its domains in `CAR_ENTITIES` or `CHARGER_ENTITIES` in `form_fields.py`, its section, texts, reading in `readings.py`. All entities are optional, so decide what happens without it. It is watched automatically.

**A new reason for the end of charging:** `EndReason` in `const.py`, `_end_reason` or `_stop_reason` in `engine/lifecycle.py`, and its text `reason_…` in both translations; without it the notification does not say why charging ended.

**A new value of a session:** the group in `session.py` it belongs to, with a default value. It is stored by itself. When nothing else saves the state at that moment, call `self.store.save()`.

**A new action:** `services.py`, `services.yaml`, `icons.json` and both translations. The work itself belongs to `engine/actions.py`.

**A new time or limit:** `const.py`, with a comment that says why it has this value.

## Conventions

- One part, one task. When a part needs a decision of another one, it asks it and does not repeat the condition.
- Decisions that can be made without Home Assistant are pure functions in a module of their own.
- An unknown value is `None`, never zero. The integration does not guess; what is estimated is marked as such.
- A method that begins with `async_` in the engine and is not a coroutine is called from the event loop on a request of the user, as is usual in Home Assistant.
- Comments say why, not what. Code, comments and documentation are in English.
- Both translations have the same keys.
- Descriptions of behaviour for users are in `how-it-works.md`, `entities.md` and `automation.md`; change them together with the code.
- Read [Compatibility](architecture.md#compatibility) before renaming a key or an ID.

## Changelog and releases

Changes are prepared in the `dev` branch, full versions come from `main`. The version number is in `manifest.json`. Every change is written straight to the section of the version being prepared in `CHANGELOG.md`, because the description of a release is made from it.

1. **Beta:** in **Actions → Prepare release → Run workflow** select the `dev` branch and the type `beta`. This creates, for example, the pre-release `v0.4.1-beta`.
2. **Full version:** merge `dev` into `main` and run the same workflow from the `main` branch with the type `full`. This creates `v0.4.1`.

The workflow runs all checks first. When they pass, it publishes the release with its tag, title and description. The version number has to be raised for the next beta.
