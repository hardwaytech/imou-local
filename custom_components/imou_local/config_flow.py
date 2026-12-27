"""Adding a camera, and changing one, on the integration's page.

"Add device" asks for the camera's serial number, user and password. Then, in this order:

    1. the camera is looked for on the network by its serial number (discovery.py; no login):
       at every address of `allowed_networks`, and by broadcast on Home Assistant's own network;
    2. one login on the camera, which must then report that same serial number;
    3. its auto-register is turned on and pointed at this Home Assistant (autoregister.py), the
       only setting of the camera that is ever written;
    4. the camera connects, and its entry is made.

Home Assistant then asks for the device's name and area, as it does for every new device.

"Reconfigure", in an entry's menu, takes the same three values for a camera that is set up: a new
password, another user, or the serial number of the camera that replaced it. It goes through the
same four steps, so it also brings back a camera that stopped connecting (its auto-register was
turned off, or Home Assistant's address changed). The entry, its device and its entities stay.

A wrong login a few times in a row locks a camera's account, so a login is sent once: one that
the camera refused is not sent again for half an hour, whatever is typed, and after three
refused ones nothing is sent to that camera until the half hour is over.
"""

from __future__ import annotations

import logging
import re

import voluptuous as vol

from homeassistant.components import network
from homeassistant.config_entries import ConfigEntry, ConfigEntryState, ConfigFlow, ConfigFlowResult
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.selector import TextSelector, TextSelectorConfig, TextSelectorType
from homeassistant.setup import async_setup_component

from . import autoregister, default_title, discovery
from .const import CONF_PASSWORD, CONF_SERIAL, CONF_USER, DEFAULT_USER, DOMAIN, camera_key
from .listener import Camera

_LOGGER = logging.getLogger(__name__)

SEARCH_WAIT = 3.0        # seconds to wait for the camera's answer to the search
CONNECT_WAIT = 20.0      # seconds to wait for the camera's connection; it tries every 8 s
LOGIN_TIMEOUT = 10.0
SERIAL = re.compile(r"^[A-Z0-9]{6,40}$")
NEW = "new_camera"       # what a camera is called between its login and its entry

_PASSWORD = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="off"))
_TEXT = TextSelector(TextSelectorConfig(autocomplete="off"))


class _Problem(Exception):
    """Why the camera could not be set up: an error of translations/en.json, the field it
    belongs to, and what the message names."""

    def __init__(self, error: str, field: str = "base", **placeholders: str) -> None:
        super().__init__(error)
        self.error, self.field, self.placeholders = error, field, placeholders


async def _async_hub(hass: HomeAssistant):
    """The running integration. It is started here when no camera was ever set up and
    configuration.yaml has no line for it."""
    if DOMAIN not in hass.data:
        await async_setup_component(hass, DOMAIN, {})
    return hass.data.get(DOMAIN)


def title_of(found: discovery.Found) -> str:
    """What a new camera is called until its name is typed: after the name it holds, where it
    holds one (the name given in the Imou app), else after its model."""
    return default_title(found.name) if found.name else f"Camera {found.model or 'Imou'}"


class ImouLocalFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    # ------------------------------------------------------------ the two forms

    async def async_step_user(self, user_input: dict | None = None) -> ConfigFlowResult:
        errors, placeholders = {}, {}
        if user_input is not None:
            hub = await _async_hub(self.hass)
            if hub is None:
                return self.async_abort(reason="not_running")
            serial = str(user_input[CONF_SERIAL]).strip().upper()
            user, password = str(user_input[CONF_USER]).strip(), str(user_input[CONF_PASSWORD])
            try:
                found = await self._async_bring(hub, None, serial, user, password)
            except _Problem as problem:
                errors[problem.field], placeholders = problem.error, problem.placeholders
            else:
                await self.async_set_unique_id(serial)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=title_of(found), data={CONF_SERIAL: serial, CONF_USER: user, CONF_PASSWORD: password})
        schema = vol.Schema({
            vol.Required(CONF_SERIAL): _TEXT,
            vol.Required(CONF_USER, default=DEFAULT_USER): _TEXT,
            vol.Required(CONF_PASSWORD): _PASSWORD,
        })
        return self.async_show_form(step_id="user", errors=errors, description_placeholders=placeholders,
                                    data_schema=self.add_suggested_values_to_schema(schema, user_input or {}))

    async def async_step_reconfigure(self, user_input: dict | None = None) -> ConfigFlowResult:
        entry = self._get_reconfigure_entry()
        errors, placeholders = {}, {}
        if user_input is not None:
            hub = await _async_hub(self.hass)
            if hub is None:
                return self.async_abort(reason="not_running")
            old = entry.data[CONF_SERIAL]
            serial = str(user_input[CONF_SERIAL]).strip().upper()
            user = str(user_input[CONF_USER]).strip()
            password = str(user_input.get(CONF_PASSWORD) or entry.data[CONF_PASSWORD])    # empty: as it is
            try:
                await self._async_bring(hub, entry, serial, user, password)
            except _Problem as problem:
                errors[problem.field], placeholders = problem.error, problem.placeholders
            else:
                changes = {
                    "data_updates": {CONF_SERIAL: serial, CONF_USER: user, CONF_PASSWORD: password},
                    "unique_id": serial,
                }
                if entry.state is ConfigEntryState.LOADED:       # its update listener does the rest
                    result = self.async_update_and_abort(entry, **changes)
                else:                                            # it is not loaded: set it up now
                    result = self.async_update_reload_and_abort(entry, **changes)
                hub.expected_done(serial)
                hub.stills_refused.pop(camera_key(entry), None)
                if old != serial and hub.entry_of(old) is None:
                    await hub.release(old)                       # the camera that was replaced
                return result
        schema = vol.Schema({
            vol.Required(CONF_SERIAL): _TEXT,
            vol.Required(CONF_USER, default=DEFAULT_USER): _TEXT,
            vol.Optional(CONF_PASSWORD): _PASSWORD,
        })
        shown = user_input or {CONF_SERIAL: entry.data[CONF_SERIAL], CONF_USER: entry.data[CONF_USER]}
        return self.async_show_form(step_id="reconfigure", errors=errors,
                                    description_placeholders={"name": entry.title, **placeholders},
                                    data_schema=self.add_suggested_values_to_schema(schema, shown))

    # ------------------------------------------------------------ what both do with the camera

    async def _async_bring(self, hub, entry: ConfigEntry | None, serial: str, user: str,
                           password: str) -> discovery.Found:
        """Find the camera, log in to it once, and make it connect to this Home Assistant.
        `entry`: the one being reconfigured, None for a new camera. Raises _Problem."""
        if not SERIAL.match(serial):
            raise _Problem("invalid_serial", CONF_SERIAL)
        if not user:
            raise _Problem("user_needed", CONF_USER)
        async with hub.adding:
            other = hub.entry_of(serial, other_than=entry)
            if other is not None:
                raise _Problem("already_configured", CONF_SERIAL, name=other.title)
            wait = hub.refusal(serial, user, password)
            if wait is not None:
                raise _Problem(wait[0], CONF_PASSWORD if wait[0] == "already_refused" else "base",
                               minutes=str(wait[1]))
            found = await self._async_find(hub, serial)
            try:
                address = await network.async_get_source_ip(self.hass, target_ip=found.address)
            except HomeAssistantError as error:      # Home Assistant has no IPv4 address to give the camera
                raise _Problem("camera_failed", reason=str(error).rstrip(".")) from None
            port = hub.listener.port

            same = entry is not None and entry.data[CONF_SERIAL] == serial
            known = hub.listener.by_serial(serial) if same else None
            expected = Camera(known.name if known else NEW, serial, user, password,
                              key=camera_key(entry) if same else NEW)
            try:
                try:
                    async with autoregister.logged_in(found.address, serial, user, password,
                                                      found.port, LOGIN_TIMEOUT) as session:
                        # The camera took the login. From here on the listener takes this
                        # camera's connection with it: the next step makes the camera connect.
                        hub.expect(expected)
                        await autoregister.apply(session, "on", serial, address, port)
                except autoregister.WrongLogin:
                    hub.refused(serial, user, password)
                    raise _Problem("wrong_login", CONF_PASSWORD) from None
                except autoregister.OtherCamera:
                    raise _Problem("other_camera", CONF_SERIAL, address=found.address) from None
                except autoregister.NoAnswer:
                    raise _Problem("no_answer", address=found.address, port=str(found.port)) from None
                except autoregister.Refused as error:            # the setting, or the connection on the way
                    raise _Problem("camera_failed", reason=str(error)) from None
                hub.listener.accepted(expected)
                if not await hub.wait_connected(serial, CONNECT_WAIT):
                    raise _Problem("no_connection", address=address, port=str(port),
                                   seconds=str(round(CONNECT_WAIT)))
            except BaseException:
                await hub.unexpect(serial)
                raise
        return found

    async def _async_find(self, hub, serial: str) -> discovery.Found:
        """Where the camera with this serial number is. Raises _Problem when it is nowhere, or
        somewhere its connection would be turned away."""
        try:
            addresses = discovery.addresses_of(hub.allowed_networks)
        except ValueError as error:
            raise _Problem("camera_failed", reason=f"allowed_networks in configuration.yaml: {error}") from None
        addresses += [str(address) for address in await network.async_get_ipv4_broadcast_addresses(self.hass)]
        try:
            found = (await discovery.search(addresses, serial=serial, wait=SEARCH_WAIT, port=discovery.PORT)).get(serial)
        except OSError as error:
            raise _Problem("camera_failed", reason=f"the search failed ({type(error).__name__})") from None
        if found is None and (address := hub.listener.address(serial)):
            found = discovery.Found(serial, address, autoregister.CAMERA_PORT)     # it is connected: there it is
        if found is None and hub.allowed_networks:
            raise _Problem("not_found", CONF_SERIAL, networks=", ".join(hub.allowed_networks))
        if found is None:
            raise _Problem("not_found_nearby", CONF_SERIAL)
        if not hub.listener.allows(found.address):
            raise _Problem("outside_allowed", address=found.address, networks=", ".join(hub.allowed_networks))
        return found
