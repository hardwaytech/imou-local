"""The "Person" image of a camera's device: the picture of the last person the camera reported.

Always a picture the camera itself takes: the one it sends of the moment when it sends one, else
one it takes when asked as its report arrives. pictures.py says which and when. The state is the
time the picture got here; the attributes say where it came from:

    source        camera (taken and sent by the camera by itself), snapshot (taken by the camera
                  when asked over its own connection) or still (its still image, over HTTP)
    action        Start (the person was first seen) or Repeat (the person is still there)
    width, height the picture's size
    camera_time   the camera's own time for the picture, when it sent it

The picture is kept in memory: after a Home Assistant restart the entity is unknown until the
next person. `image.snapshot` saves it to a file.
"""

from __future__ import annotations

from homeassistant.components.image import ImageEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, SIGNAL_PICTURE, camera_key
from .pictures import unique_id


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    async_add_entities([PersonImage(hass, hass.data[DOMAIN], entry)])


class PersonImage(ImageEntity):
    _attr_has_entity_name = True
    _attr_name = "Person"
    _attr_icon = "mdi:account-box"
    _attr_content_type = "image/jpeg"

    def __init__(self, hass: HomeAssistant, hub, entry: ConfigEntry) -> None:
        super().__init__(hass)
        self._pictures = hub.pictures
        self._camera = camera = camera_key(entry)
        self._attr_unique_id = unique_id(camera)
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, camera)})
        self._show()

    def _show(self) -> None:
        picture = self._pictures.latest(self._camera)
        self._attr_image_last_updated = picture.taken if picture else None

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL_PICTURE.format(self._camera), self._changed))

    @callback
    def _changed(self) -> None:
        self._show()
        self.async_write_ha_state()

    async def async_image(self) -> bytes | None:
        picture = self._pictures.latest(self._camera)
        return picture.data if picture else None

    @property
    def extra_state_attributes(self) -> dict:
        picture = self._pictures.latest(self._camera)
        if picture is None:
            return {}
        return {"source": picture.source, "action": picture.action, "width": picture.width,
                "height": picture.height, "camera_time": picture.camera_time}
