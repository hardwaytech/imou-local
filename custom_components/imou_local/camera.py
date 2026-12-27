"""Each camera's video: two entities on its device, "Low" and "High".

    Low    the camera's sub stream: H.264, 640 pixels wide. The one for dashboards.
    High   its main stream: H.265, full size (1920x1080 on the IPC-C22S, 2304x1296 on the
           IPC-C32S). A browser that cannot play H.265 shows nothing for it.

The events come to Home Assistant by themselves, the video does not: Home Assistant fetches it
from the camera (RTSP, port 554) when someone looks. The address is the one the camera's own
connection came from, and the login the one the camera accepted for that connection, so
nothing here holds an address and a camera that moved is followed at its next connection.

An entity is available while its camera is connected (and for a short while after it dropped:
const.GRACE). A camera that is off shows as unavailable instead of as a video that never loads.

The still image is the camera's own (HTTP, with the same login); when that fails for another
reason than the login, a frame of the video is taken instead. A login the camera refuses for
the still is not tried again until it changes: the camera would lock the account. Both the
address of the video and the still are made in still.py.
"""

from __future__ import annotations

from homeassistant.components import ffmpeg
from homeassistant.components.camera import Camera, CameraEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, GRACE, SIGNAL, camera_key
from .still import async_still, video_source

STREAMS = {"low": (1, "Low"), "high": (0, "High")}      # the camera's "subtype", and the entity's name


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    hub = hass.data[DOMAIN]
    async_add_entities([ImouCamera(hub, entry, stream) for stream in STREAMS])


class ImouCamera(Camera):
    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_supported_features = CameraEntityFeature.STREAM
    _attr_brand = "Imou"

    def __init__(self, hub, entry: ConfigEntry, stream: str) -> None:
        super().__init__()
        self._hub = hub
        self._camera = camera = camera_key(entry)
        self._subtype, self._attr_name = STREAMS[stream]
        self._attr_unique_id = f"{camera}_{stream}"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, camera)})
        self.stream_options["rtsp_transport"] = "tcp"
        self._last_source: str | None = None

    # ------------------------------------------------------------ where the camera is

    def _access(self):
        return self._hub.listener.access(self._camera, GRACE)

    def _source(self) -> str | None:
        return video_source(self._hub, self._camera, self._subtype)

    @property
    def available(self) -> bool:
        return super().available and self._access() is not None

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._last_source = self._source()
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL, self._changed))

    @callback
    def _changed(self) -> None:
        source = self._source()
        if source is not None and source != self._last_source:
            self._last_source = source
            self.hass.async_create_task(self._moved(source))
        self.async_write_ha_state()

    async def _moved(self, source: str) -> None:
        """The camera connected for the first time, from another address or with another login."""
        if self.stream is not None:
            self.stream.update_source(source)
        await self.async_refresh_providers()

    # ------------------------------------------------------------ video and still

    async def stream_source(self) -> str | None:
        return self._source()

    async def async_camera_image(self, width: int | None = None, height: int | None = None) -> bytes | None:
        access = self._access()
        if access is None:
            return None
        still = await async_still(self.hass, self._hub, self._camera, self._subtype)
        if still is not None:
            return still
        if self._hub.stills_refused.get(self._camera) == access[1].fingerprint():
            return None                    # the login is not the camera's any more: the video would fail too
        return await ffmpeg.async_get_image(self.hass, self._source() or "", width=width, height=height)
