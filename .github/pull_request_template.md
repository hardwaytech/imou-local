Please say in a few plain sentences what this changes and why.

- A change in behaviour comes with a test. The cameras in `tests/` are stand-ins on localhost:
  nothing in the suite reaches a real camera.
- No real serial number, MAC address, password or address in code, tests, docs or the
  description of this pull request. Use made-up serials, MAC addresses from
  `00:00:5E:00:53:xx` and addresses from `192.0.2.0/24`.
- A camera model that was tried on real hardware goes into `DEVICES.md`, with what was tried
  and on which firmware.
- If this changes what a user sees or sets, the README or the document that describes it
  changes with it.
- If you used an AI assistant, you understand what it wrote and have run the tests yourself.
