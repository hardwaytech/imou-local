"""Imou Local: Imou cameras over the local network. The people they see, a picture of each, and
their video.

A camera is added on the integration's page (Settings > Devices & services > Imou Local, "Add
device") with its serial number, user and password: config_flow.py finds it on the network,
checks the login once and turns on its "auto-register" setting, which makes the camera connect to
Home Assistant by itself and send its events over that connection. "Reconfigure" on a camera's
entry changes the three. Each camera is one entry with one device.

A person fires the event `imou_local_event`:

    msgType    human while a person is seen (at the start, then every `repeat` seconds),
               humanStop when the camera says the person is gone
    deviceId   the camera's serial number
    device_id  the camera's device in Home Assistant
    camera     the camera's short name: see camera_name()
    code       the camera's own event: Intelligent (IPC-C32S) or SmartMotionHuman (IPC-C22S)
    action     Start, Repeat or Stop
    localTime  20261226T203815
    source     local

Each report of a person gets a picture: the one the camera took and sent by itself, where the
camera does that, else one the camera takes when asked. It is shown by the device's "Person"
image and announced by the event `imou_local_picture`: see pictures.py.

A camera's device has its two video streams, Low and High (camera.py), the picture of the last
person (image.py), whether a person is there and whether the camera is connected
(binary_sensor.py), and its address (sensor.py). Its serial number, model, firmware and MAC
address are the device's own details, which Home Assistant shows as "Device info".
The device is named after the entry, and the other way round: renaming either renames both.

`sensor.imou_local_cameras` counts the cameras connected, with one attribute per camera.

configuration.yaml, all of it optional:

    imou_local:
      port: 7070                  # where the cameras connect; the default
      repeat: 60                  # seconds between the reports of a person who stays; the default
      allowed_networks:           # connections from anywhere else are turned away, and "Add
        - 192.0.2.0/24            # device" looks for a camera at every address of these

An entry holds the camera's serial number, user and password, never its address.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import re
import time

import voluptuous as vol

from homeassistant.config_entries import SIGNAL_CONFIG_ENTRY_CHANGED, ConfigEntry, ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.helpers.discovery import async_load_platform
from homeassistant.helpers.dispatcher import async_dispatcher_connect, async_dispatcher_send
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import slugify

from . import autoregister
from .const import (
    CONF_PASSWORD,
    CONF_SERIAL,
    CONF_USER,
    DEFAULT_PORT,
    DEFAULT_REPEAT,
    DOMAIN,
    EVENT,
    GRACE,
    SIGNAL,
    SIGNAL_PERSON,
    camera_key,
)
from .dvrip import ProtocolError
from .listener import Camera, Listener, fingerprint
from .pictures import PersonPictures

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.BINARY_SENSOR, Platform.CAMERA, Platform.IMAGE, Platform.SENSOR]
MANUFACTURER = "Imou"

# A camera locks its account after a few wrong logins in a row. A login a camera refused while a
# camera was being added or reconfigured is not sent to it again for this long, and no more than
# this many refused logins are sent to one camera in that time.
REFUSAL_WINDOW = 1800.0
MAX_REFUSALS = 3

_CAMERA_WORD = re.compile(r"^\s*c[aâ]mera\b[\s:_-]*", re.IGNORECASE)


def _network(value) -> str:
    try:
        return str(ipaddress.ip_network(str(value)))
    except ValueError as error:
        raise vol.Invalid(f"not a network: {value}") from error


CONFIG_SCHEMA = vol.Schema({
    vol.Optional(DOMAIN): vol.All(lambda value: value or {}, vol.Schema({
        vol.Optional("port", default=DEFAULT_PORT): cv.port,
        vol.Optional("repeat", default=DEFAULT_REPEAT): vol.All(vol.Coerce(float), vol.Range(min=5, max=600)),
        vol.Optional("allowed_networks", default=list): vol.All(cv.ensure_list, [_network]),
    })),
}, extra=vol.ALLOW_EXTRA)


def default_title(name: str) -> str:
    """What a camera's entry and device are called until someone renames them."""
    return "Camera " + name.replace("_", " ").strip().title()


def camera_name(entry: ConfigEntry) -> str:
    """A camera's short name, for the events (`camera`), the attributes of
    `sensor.imou_local_cameras` and the log: the entry's title without "Camera", in small letters
    ("Camera Back Garden": back_garden). It follows a rename."""
    return slugify(_CAMERA_WORD.sub("", entry.title)) or slugify(entry.title) or "camera"


class Hub:
    """What the entries share: the listener, and what follows when it reports a change."""

    def __init__(self, hass: HomeAssistant, listener: Listener, allowed_networks: list[str]) -> None:
        self.hass = hass
        self.listener = listener
        self.allowed_networks = list(allowed_networks)
        self.pictures = PersonPictures(hass, self)
        self.stills_refused: dict[str, str] = {}       # camera key: the login its still image refused
        self.adding = asyncio.Lock()                   # one camera is added or reconfigured at a time
        self._expected: dict[str, Camera] = {}         # serial: a camera being added or changed, see expect()
        self._expiry: dict[str, object] = {}           # serial: the timer that ends that
        self._refusals: dict[str, list[tuple[float, str]]] = {}   # serial: when a login was refused, and which
        self._described: dict[str, tuple] = {}         # entry id: what its device was last given
        self._waiting: list[asyncio.Future] = []       # woken at every change
        self._recheck = None

    # ------------------------------------------------------------ the cameras that are set up

    @callback
    def cameras(self) -> dict[str, Camera]:
        """{SERIAL: Camera} for the listener: every entry that is not disabled, and the camera
        that is being added or changed, as the form has it. Two cameras never share a short
        name: the later one gets a number."""
        known: dict[str, Camera] = {}
        names: set[str] = set()
        for entry in self.hass.config_entries.async_entries(DOMAIN):
            if entry.disabled_by:
                continue
            name, number = camera_name(entry), 1
            while name in names:
                number += 1
                name = f"{camera_name(entry)}_{number}"
            names.add(name)
            data = entry.data
            known[data[CONF_SERIAL]] = Camera(name, data[CONF_SERIAL], str(data[CONF_USER]),
                                              str(data[CONF_PASSWORD]), key=camera_key(entry))
        known.update(self._expected)
        return known

    def entry_of(self, serial: str, other_than: ConfigEntry | None = None) -> ConfigEntry | None:
        """The entry of the camera with this serial number, if it is set up."""
        return next((entry for entry in self.hass.config_entries.async_entries(DOMAIN)
                     if entry.data.get(CONF_SERIAL) == serial
                     and (other_than is None or entry.entry_id != other_than.entry_id)), None)

    # ------------------------------------------------------------ what the listener says

    @callback
    def person(self, report: dict) -> None:
        """A camera reported a person, or that the person is gone."""
        camera = self.listener.by_serial(str(report.get("deviceId")))
        device = self.device(camera.key) if camera else None
        if device is not None:
            report = {**report, "device_id": device.id}
        self.hass.bus.async_fire(EVENT, report)
        if camera is not None:
            self.pictures.reported(camera.key, report)
            async_dispatcher_send(self.hass, SIGNAL_PERSON.format(camera.key), report)

    @callback
    def changed(self) -> None:
        """A camera connected, dropped, or saw a person."""
        async_dispatcher_send(self.hass, SIGNAL)
        for entry in self.hass.config_entries.async_entries(DOMAIN):
            if entry.state is ConfigEntryState.LOADED:
                self.describe(entry)
        for waiting in self._waiting:
            if not waiting.done():
                waiting.set_result(None)
        # A camera that dropped stays available for GRACE seconds: look again when they are over.
        if self._recheck is None and self.listener.connected() < len(self.listener.names()):
            self._recheck = async_call_later(self.hass, GRACE + 1, self._rechecked)

    @callback
    def _rechecked(self, _now) -> None:
        self._recheck = None
        async_dispatcher_send(self.hass, SIGNAL)

    @callback
    def stop(self) -> None:
        self.pictures.stop()
        for serial in list(self._expiry):
            self.expected_done(serial)
        if self._recheck is not None:
            self._recheck()
            self._recheck = None

    # ------------------------------------------------------------ a camera's device

    def device(self, key: str) -> dr.DeviceEntry | None:
        """The device of the camera with this key."""
        for entry in self.hass.config_entries.async_entries(DOMAIN):
            if camera_key(entry) == key:
                return dr.async_get(self.hass).async_get_device_by_identifier((DOMAIN, key), entry.entry_id)
        return None

    @callback
    def describe(self, entry: ConfigEntry) -> None:
        """The entry's device: named after the entry, with what the camera said about itself."""
        key = camera_key(entry)
        facts = self.listener.facts(key)
        described = (entry.title, entry.data.get(CONF_SERIAL), tuple(sorted(facts.items())))
        if self._described.get(entry.entry_id) == described:
            return
        details = {"name": entry.title, "manufacturer": MANUFACTURER}
        if entry.data.get(CONF_SERIAL):
            details["serial_number"] = entry.data[CONF_SERIAL]
        if facts.get("model"):
            details["model"] = facts["model"]
        if facts.get("firmware"):
            details["sw_version"] = facts["firmware"]
        registry = dr.async_get(self.hass)
        device = registry.async_get_or_create(config_entry_id=entry.entry_id,
                                              identifiers={(DOMAIN, key)}, **details)
        if device.name_by_user and device.name_by_user != entry.title:
            # The entry was renamed after the device had been given a name of its own, which
            # would hide the new one: the two stay one name.
            registry.async_update_device(device.id, name_by_user=None)
        if facts.get("mac"):
            # Replaced, not added to: a camera swapped for another leaves no old address behind.
            connections = {(dr.CONNECTION_NETWORK_MAC, dr.format_mac(facts["mac"]))}
            if device.connections != connections:
                registry.async_update_device(device.id, new_connections=connections)
        self._described[entry.entry_id] = described

    @callback
    def forget(self, entry: ConfigEntry) -> None:
        self._described.pop(entry.entry_id, None)

    @callback
    def entry_changed(self, _change, entry: ConfigEntry) -> None:
        """An entry that was disabled: its camera is not served any more. Its connection is
        ended, and the next ones are turned away until the entry is enabled again."""
        serial = entry.data.get(CONF_SERIAL)
        if entry.domain == DOMAIN and entry.disabled_by and serial and self.listener.live(serial):
            async def let_go() -> None:
                await self.listener.refresh()
                if self.listener.by_serial(serial) is None:
                    await self.listener.drop(serial)

            self.hass.async_create_task(let_go())

    @callback
    def device_renamed(self, event: Event) -> None:
        """A camera's device was given a name (on the page that closes "Add device", or on the
        device's own page): its entry takes it, so the list of cameras shows the same name."""
        if event.data.get("action") != "update" or "name_by_user" not in (event.data.get("changes") or {}):
            return
        device = dr.async_get(self.hass).async_get(event.data["device_id"])
        if device is None or not device.name_by_user:
            return
        entry = self.hass.config_entries.async_get_entry(device.config_entry_id)
        if entry is not None and entry.domain == DOMAIN and entry.title != device.name_by_user:
            self.hass.config_entries.async_update_entry(entry, title=device.name_by_user)

    # ------------------------------------------------------------ adding and changing a camera

    def refusal(self, serial: str, user: str, password: str) -> tuple[str, int] | None:
        """Why this login must not be sent to the camera now, as (reason, minutes to wait), or
        None when it may: `already_refused` (the camera refused this very login a short while
        ago) or `too_many_refusals`."""
        now, login = time.monotonic(), fingerprint(user, password)
        recent = [(when, which) for when, which in self._refusals.get(serial, ()) if now - when < REFUSAL_WINDOW]
        self._refusals[serial] = recent

        def minutes(since: float) -> int:
            return max(1, int((REFUSAL_WINDOW - (now - since)) // 60) + 1)

        same = [when for when, which in recent if which == login]
        if same:
            return "already_refused", minutes(same[-1])
        if self.listener.refused(serial) == login:
            return "already_refused", 0
        if len(recent) >= MAX_REFUSALS:
            return "too_many_refusals", minutes(recent[0][0])
        return None

    def refused(self, serial: str, user: str, password: str) -> None:
        """The camera refused this login just now."""
        self._refusals.setdefault(serial, []).append((time.monotonic(), fingerprint(user, password)))

    def expect(self, camera: Camera, lasts: float = 120.0) -> None:
        """A camera that is being added or changed: until its entry says the same, the listener
        takes its connection with this login. Ended by expected_done() or unexpect(), and by
        itself after `lasts` seconds if neither came."""
        self.expected_done(camera.serial)
        self._expected[camera.serial] = camera

        @callback
        def over(_now) -> None:
            self._expiry.pop(camera.serial, None)
            self.hass.async_create_task(self.unexpect(camera.serial))

        self._expiry[camera.serial] = async_call_later(self.hass, lasts, over)

    @callback
    def expected_done(self, serial: str) -> None:
        """The camera's entry holds what was expected."""
        self._expected.pop(serial, None)
        cancel = self._expiry.pop(serial, None)
        if cancel:
            cancel()

    async def unexpect(self, serial: str) -> None:
        """The camera was not added or changed after all. One with no entry is let go."""
        self.expected_done(serial)
        await self.listener.refresh()
        if self.entry_of(serial) is None:
            await self.listener.drop(serial)

    async def wait_connected(self, serial: str, timeout: float) -> bool:
        """Wait until the camera with this serial number holds a connection. False: it did not."""
        loop = self.hass.loop
        end = loop.time() + timeout

        def connected() -> bool:
            return self.listener.address(serial) is not None

        await self.listener.refresh()
        while not connected():
            left = end - loop.time()
            if left <= 0:
                return False
            waiting = loop.create_future()
            self._waiting.append(waiting)
            try:
                await asyncio.wait_for(waiting, left)
            except asyncio.TimeoutError:
                pass
            finally:
                self._waiting.remove(waiting)
        return True

    async def release(self, serial: str) -> None:
        """A camera that is no longer set up. While it is connected it is told to stop connecting
        (its auto-register is turned off, over its own connection); then it is forgotten."""
        session = self.listener.live(serial)
        if session is None:
            _LOGGER.info("A camera was removed while it was not connected: its auto-register stays "
                         "on, and it is turned away when it connects again")
        else:
            self.listener.leaving(serial)
            try:
                await asyncio.wait_for(autoregister.apply(session, "off", serial), 15)
                _LOGGER.info("The auto-register of the camera that was removed is off")
            except autoregister.HungUp:
                # What the IPC-C22S and the IPC-C32S do, and the setting was off on each one that
                # was read afterwards. One that kept it on is turned away, which the log shows.
                _LOGGER.info("The camera that was removed was told to turn its auto-register off, and "
                             "closed its connection")
            except (autoregister.Refused, ProtocolError, ConnectionError, OSError, asyncio.TimeoutError) as error:
                _LOGGER.warning("The camera that was removed did not confirm that its auto-register is "
                                "off (%s). If it is still on, the camera keeps connecting and is turned "
                                "away", error or type(error).__name__)
        await self.listener.refresh()
        await self.listener.drop(serial)
        self._refusals.pop(serial, None)
        async_dispatcher_send(self.hass, SIGNAL)


# ---------------------------------------------------------------- set up

async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    options = config.get(DOMAIN)
    if options is None:                    # entries only, no line in configuration.yaml: the defaults
        options = CONFIG_SCHEMA({DOMAIN: {}})[DOMAIN]

    async def cameras() -> dict[str, Camera]:
        return hub.cameras()

    listener = Listener(cameras, lambda report: hub.person(report),
                        repeat=options["repeat"], allowed_networks=options["allowed_networks"])
    hub = Hub(hass, listener, options["allowed_networks"])
    listener.on_change = hub.changed
    listener.on_picture = hub.pictures.sent
    try:
        await listener.start(options["port"])
    except OSError as error:
        _LOGGER.error("Could not listen on port %s: %s", options["port"], error)
        return False
    hass.data[DOMAIN] = hub
    renamed = hass.bus.async_listen(dr.EVENT_DEVICE_REGISTRY_UPDATED, hub.device_renamed)
    changed = async_dispatcher_connect(hass, SIGNAL_CONFIG_ENTRY_CHANGED, hub.entry_changed)

    async def stop(_event) -> None:
        renamed()
        changed()
        hub.stop()
        await listener.stop()

    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, stop)
    hass.async_create_task(async_load_platform(hass, "sensor", DOMAIN, {}, config))
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    hub: Hub = hass.data[DOMAIN]
    hub.expected_done(entry.data[CONF_SERIAL])           # "Add device" was waiting for this
    await hub.listener.refresh()
    hub.describe(entry)
    entry.async_on_unload(entry.add_update_listener(_async_entry_updated))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    async_dispatcher_send(hass, SIGNAL)                  # the overview sensor lists it under its name now
    return True


async def _async_entry_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """The entry was renamed, or its camera reconfigured: its device and the listener follow."""
    hub: Hub = hass.data[DOMAIN]
    await hub.listener.refresh()
    hub.describe(entry)
    async_dispatcher_send(hass, SIGNAL)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    hass.data[DOMAIN].forget(entry)
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """The camera's entry was deleted: the camera is told to stop connecting here."""
    hub: Hub | None = hass.data.get(DOMAIN)
    serial = entry.data.get(CONF_SERIAL)
    if hub is not None and serial and hub.entry_of(serial, other_than=entry) is None:
        await hub.release(serial)
