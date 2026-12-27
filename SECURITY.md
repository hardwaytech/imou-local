# Security Policy

## Supported Versions

Security fixes go into the latest release. If you are on an older
version, update first: the problem may already be fixed.

| Version | Supported |
| ------- | --------- |
| latest release | :white_check_mark: |
| main branch HEAD | :white_check_mark: |
| older versions | :x: |

## Reporting a Vulnerability

Please report it privately, with the button below, and not as a public
issue.

### [![Report a vulnerability](https://img.shields.io/badge/Report_a_vulnerability-00cc00)](https://github.com/hardwaytech/imou-local/security/advisories/new)

This gives the maintainers a chance to fix the problem before it is
public, which protects everyone else who uses the integration.

What helps:

- what an attacker needs (to be on the same network, to know a
  camera's serial number, to be a Home Assistant user);
- what they gain;
- the version of Imou Local and of Home Assistant, and the camera's
  model and firmware.

Please leave out your cameras' serial numbers and passwords, and any
public address of yours.

## What to expect of the integration

How the integration is built with security in mind, what it exposes
and what it does not protect against is described in
[HOW_IT_WORKS.md](HOW_IT_WORKS.md#security-model). In short:

- it opens one port inside your network, for the cameras, and makes no
  connection to the internet;
- it does not encrypt what the cameras send, because the cameras do
  not;
- it stores each camera's password the way Home Assistant stores every
  integration's credentials.

A weakness in the cameras' own firmware or in Imou's service is
outside what this project can fix, but a report of how the integration
could handle it better is welcome.
