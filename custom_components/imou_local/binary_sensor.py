"""Two sensors on each camera's device.

Presence   on while the camera sees a person: from the camera's report of a person until its
           report that the person is gone, and for `MIN_PRESENCE` seconds at least, so that a
           person who only walks past is still there to be seen on a dashboard. Off when the
           camera's connection ends, and when a person the camera never reported as gone has not
           been reported again for a while.
Online     on while the camera holds its connection to Home Assistant.

Nothing is polled: the listener says when a person was reported and when a connection changed.
"""

from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_call_later

from .const import DOMAIN, MIN_PRESENCE, SIGNAL, SIGNAL_PERSON, camera_key

SILENCES = 2.5        # how many times `repeat` a person may go unreported before being taken as gone


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    hub = hass.data[DOMAIN]
    async_add_entities([Presence(hub, entry), Online(hub, entry)])


class _OfCamera(BinarySensorEntity):
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, hub, entry: ConfigEntry, what: str) -> None:
        self._listener = hub.listener
        self._camera = camera_key(entry)
        self._attr_unique_id = f"{self._camera}_{what}"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, self._camera)})


class Online(_OfCamera):
    _attr_name = "Online"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, hub, entry: ConfigEntry) -> None:
        super().__init__(hub, entry, "online")

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL, self._changed))

    @callback
    def _changed(self) -> None:
        self.async_write_ha_state()

    @property
    def is_on(self) -> bool:
        return bool(self._listener.state(self._camera).get("connected"))


class Presence(_OfCamera):
    _attr_name = "Presence"
    _attr_device_class = BinarySensorDeviceClass.MOTION

    def __init__(self, hub, entry: ConfigEntry) -> None:
        super().__init__(hub, entry, "presence")
        self._attr_is_on = False
        self._since = 0.0             # when it went on, by the loop's clock
        self._timer = None            # turns it off
        self._repeat = hub.listener.repeat

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL_PERSON.format(self._camera), self._reported))
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL, self._changed))
        self.async_on_remove(self._cancel)

    @callback
    def _cancel(self) -> None:
        if self._timer is not None:
            self._timer()
            self._timer = None

    @callback
    def _off_in(self, seconds: float) -> None:
        self._cancel()
        if seconds <= 0:
            self._off()
        else:
            self._timer = async_call_later(self.hass, seconds, self._off)

    @callback
    def _off(self, _now=None) -> None:
        self._timer = None
        if self._attr_is_on:
            self._attr_is_on = False
            self.async_write_ha_state()

    @callback
    def _gone(self) -> None:
        """The person left: off now, or when the sensor has been on for MIN_PRESENCE seconds."""
        self._off_in(MIN_PRESENCE - (self.hass.loop.time() - self._since))

    @callback
    def _reported(self, report: dict) -> None:
        if report.get("msgType") == "human":
            if not self._attr_is_on:
                self._attr_is_on = True
                self._since = self.hass.loop.time()
                self.async_write_ha_state()
            # While the camera sees the person it is reported again every `repeat` seconds. With
            # no report for SILENCES of those, the person is taken as gone.
            self._off_in(max(MIN_PRESENCE, SILENCES * self._repeat))
        elif self._attr_is_on:
            self._gone()

    @callback
    def _changed(self) -> None:
        if self._attr_is_on and not self._listener.state(self._camera).get("connected"):
            self._gone()               # nobody will say that the person left
