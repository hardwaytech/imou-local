"""`sensor.imou_local_cameras`: how many cameras are connected, and one attribute per camera:

    connected     true while the camera holds its connection
    address       where it connected from
    since         when that connection started
    person        true between the camera's Start and Stop of a person
    last_person   the last time a person was reported
    pictures      true when the camera sends the pictures it takes of the people it sees

Nothing is polled: the listener says when any of it changed. Each camera also has its own entry
and device; this one sensor is the overview of them all.

On each camera's device, one sensor: "IP", where the camera is connected from (unknown while it
is not connected).

The camera's serial number, model, firmware and MAC address are on the device itself ("Device
info"), not sensors.
"""

from __future__ import annotations

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType

from .const import DOMAIN, SIGNAL, camera_key


async def async_setup_platform(hass: HomeAssistant, config: ConfigType, async_add_entities: AddEntitiesCallback,
                               discovery_info: DiscoveryInfoType | None = None) -> None:
    if discovery_info is not None:
        async_add_entities([CamerasSensor(hass.data[DOMAIN].listener)])


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    async_add_entities([Address(hass.data[DOMAIN], entry)])


class Address(SensorEntity):
    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_name = "IP"
    _attr_icon = "mdi:ip-network"

    def __init__(self, hub, entry: ConfigEntry) -> None:
        self._listener = hub.listener
        self._camera = camera_key(entry)
        self._attr_unique_id = f"{self._camera}_ip"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, self._camera)})

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL, self._changed))

    @callback
    def _changed(self) -> None:
        self.async_write_ha_state()

    @property
    def native_value(self) -> str | None:
        state = self._listener.state(self._camera)
        return state.get("address") if state.get("connected") else None


class CamerasSensor(SensorEntity):
    _attr_should_poll = False
    _attr_name = "Imou local cameras"
    _attr_unique_id = "imou_local_cameras"
    _attr_icon = "mdi:cctv"

    def __init__(self, listener) -> None:
        self._listener = listener

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL, self._changed))

    @callback
    def _changed(self) -> None:
        self.async_write_ha_state()

    @property
    def native_value(self) -> int:
        return self._listener.connected()

    @property
    def extra_state_attributes(self) -> dict:
        return self._listener.status()
