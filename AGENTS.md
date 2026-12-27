# Instructions for contributors and autonomous agents

## Development environment

- This project is a Home Assistant custom integration, installed
  through the Home Assistant Marketplace.
- The source languages are Python, JSON and YAML.
- The integration has no requirements beyond Home Assistant itself.
  Do not add one without a strong reason: the protocol code is plain
  `asyncio`.
- Package management for development uses `uv`. Use `uv run ...` to
  run commands on the project.

## Layout

- `custom_components/imou_local/` is the integration, and everything
  that is installed. `dvrip.py`, `listener.py`, `discovery.py` and
  `autoregister.py` must not import Home Assistant: they are tested
  with Python alone.
- `custom_components/imou_local/translations/en.json` holds every
  text a dialog shows.
- `custom_components/imou_local/brand/` holds the icon. `draw.py`
  there draws it; it is not part of the running integration.
- `tests/protocol/` tests the four modules above with `unittest` and
  nothing else. `tests/test_*.py` test the rest inside Home Assistant.
- `tests/fake_camera.py` and `tests/fake_device.py` are the stand-in
  camera every test talks to.
- The documentation is the Markdown at the top level: `README.md`,
  `DEVICES.md`, `DEVICE_DETAILS.md`, `ENTITIES.md`, `HOW_IT_WORKS.md`.

## Rules that are not negotiable

- **No real identifiers, anywhere.** No real serial number, MAC
  address, password, address or host name in code, tests, docs,
  commit messages, issues or pull requests. Use serials that are
  plainly made up (`0A00TEST00CAM01`), MAC addresses from
  `00:00:5E:00:53:xx`, and addresses from `192.0.2.0/24`,
  `198.51.100.0/24` or `203.0.113.0/24`.
- **No test reaches a real camera or leaves the machine.** The
  stand-ins listen on localhost, and the search is kept there.
- **One login per attempt.** A camera locks its account after a few
  wrong logins in a row. Nothing may retry a login the camera refused,
  and no change may add a path that sends a login the camera has not
  been given by the user. `config_flow.py` and `listener.py` explain
  the rules; the tests named `..._once_...` and `..._refused_...`
  hold them.
- **One setting is written to a camera**: its auto-register. A change
  that writes anything else to a camera needs a discussion first.
- **The password is in no state, attribute, event or log line.** There
  are tests for it; keep them passing and extend them with new
  outputs.
- **Never send a camera a request to see what happens** in code that
  ships. `HOW_IT_WORKS.md` records one that restarted a camera.

## Coding standards

- Python is checked with `uv run ruff check .` and
  `uv run ruff check --select I .` for the order of imports.
- The code is formatted by hand, with lines up to 120 characters and
  comments that say why. It is not run through a formatter: do not
  reformat a file you are changing a few lines of.
- Entity and device names follow the Home Assistant naming guidelines.
- A text a user sees says what happened and what to do next, in plain
  words. Look at the existing ones in `translations/en.json` before
  writing a new one.

## Testing instructions

```sh
python3 -m unittest discover -s tests/protocol -t .
uv run pytest
```

- A change in behaviour comes with a test that fails without it.
- A new camera model that was tried on real hardware is added to
  `DEVICES.md` with its firmware and with what was tried. What was not
  tried is said too.

## Documentation

- Document what the code does, and say "untested" where it is.
- A change to an entity, an event field, an option or a dialog changes
  `README.md` or `ENTITIES.md` in the same pull request.
- The vocabulary is Home Assistant's own: integration, entry, device,
  entity, Marketplace, **Add device**, **Reconfigure**.

## Releases

- The version is `version` in
  `custom_components/imou_local/manifest.json`. A release is a GitHub
  release whose tag is that same version.
- `hacs.json` names the oldest Home Assistant version the integration
  is tested with.
