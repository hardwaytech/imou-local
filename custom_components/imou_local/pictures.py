"""The picture of each person a camera reports: always one the camera itself takes.

Every report of a person (`imou_local_event`, msgType human) gets one picture:

    camera    the picture the camera took by itself when the person was first seen, sent over its
              own connection about half a second after the report. Only the IPC-C22S sends one,
              and only for the start of a person, not for the repeats while the person stays.
    snapshot  for the cameras that send none (IPC-C32S): the picture the camera takes when it is
              asked over its own connection, the moment its report arrives (dvrip.py, packet 11).
              It comes in a few hundredths of a second, at 640x352, the only size that camera's
              snapshot encoder has. Never a frame of its video.
    still     the camera's still image, fetched from it over HTTP. For the repeats and the late
              pictures of the cameras that send their own, and for an IPC-C32S whose snapshot
              has not come `SNAPSHOT_TIMEOUT` seconds after it was asked.

The picture is kept in memory, one per camera, and shown by the "Person" image of the camera's
device (image.py). When it is there, the event `imou_local_picture` is fired:

    camera     the camera's short name, as in `imou_local_event`
    deviceId   its serial number
    device_id  its device in Home Assistant
    entity_id  the image entity that holds the picture (image.snapshot saves it to a file)
    code       the camera's own event: Intelligent (IPC-C32S) or SmartMotionHuman (IPC-C22S)
    action     Start or Repeat
    localTime  as in the person's report
    source     camera, snapshot or still
    width, height, size   of the picture, in pixels and bytes

Nothing is written to disk here: an automation decides what to do with the picture.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime

from homeassistant.components import ffmpeg
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_call_later
from homeassistant.util import dt as dt_util

from .const import DOMAIN, EVENT_PICTURE, PICTURE_WAIT, SIGNAL_PICTURE
from .listener import local_time
from .still import async_still, video_source

_LOGGER = logging.getLogger(__name__)

STILL_SUBTYPE = 1            # the stream the dashboards show; the still is the same size on both
STILL_TIMEOUT = 5.0          # a still that takes longer is no picture of that moment
SNAPSHOT_TIMEOUT = 2.0       # the camera answers in 0.02 s; after this long its still is fetched
_SIZE_MARKERS = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}


def unique_id(camera: str) -> str:
    return f"{camera}_person"


def jpeg_size(data: bytes) -> tuple[int | None, int | None]:
    """(width, height) of a JPEG, read from its header; (None, None) when it has none."""
    position = 2
    while position + 9 <= len(data) and data[position] == 0xFF:
        marker = data[position + 1]
        if marker == 0xFF:                             # a fill byte
            position += 1
        elif marker == 0x01 or 0xD0 <= marker <= 0xD9:  # markers without a length
            position += 2
        elif marker in _SIZE_MARKERS:
            return (int.from_bytes(data[position + 7:position + 9], "big"),
                    int.from_bytes(data[position + 5:position + 7], "big"))
        else:
            position += 2 + int.from_bytes(data[position + 2:position + 4], "big")
    return None, None


@dataclass(frozen=True)
class PersonPicture:
    data: bytes = field(repr=False)
    taken: datetime               # when it got here
    source: str                   # camera, snapshot or still
    action: str                   # Start or Repeat: the report it belongs to
    width: int | None
    height: int | None
    camera_time: str | None       # the camera's own time for the picture, when it sent it


class PersonPictures:
    def __init__(self, hass: HomeAssistant, hub) -> None:
        self.hass = hass
        self._hub = hub
        # All by the camera's key (const.camera_key), which a rename does not change.
        self._latest: dict[str, PersonPicture] = {}
        self._waiting: dict[str, tuple[dict, object]] = {}     # camera: (its report, the timer)
        self._early: dict[str, float] = {}                     # camera: when its picture came before its report

    def latest(self, camera: str) -> PersonPicture | None:
        return self._latest.get(camera)

    @callback
    def stop(self) -> None:
        for _report, cancel in self._waiting.values():
            cancel()
        self._waiting.clear()

    # ------------------------------------------------------------ what the listener says

    @callback
    def reported(self, camera: str, report: dict) -> None:
        """A camera reported a person: wait for its own picture, or ask for its still."""
        if report.get("msgType") != "human":
            return
        self._forget(camera)
        early = self._early.pop(camera, None)
        if report.get("action") != "Repeat" and self._hub.listener.sends_pictures(camera):
            if early is not None and self.hass.loop.time() - early < PICTURE_WAIT:
                return                                 # its picture is already here
            @callback
            def late(_now) -> None:
                self._waiting.pop(camera, None)
                _LOGGER.debug("Camera %s sent no picture of the person it reported", report.get("camera"))
                self.hass.async_create_task(self._still(camera, report))

            self._waiting[camera] = (report, async_call_later(self.hass, PICTURE_WAIT, late))
        else:
            self.hass.async_create_task(self._still(camera, report))

    @callback
    def sent(self, camera: str, picture, event: dict) -> None:
        """The camera sent its picture of a person."""
        waiting = self._forget(camera)
        report = waiting or self._report_of(camera, event)
        if waiting is None:
            self._early[camera] = self.hass.loop.time()
        if report is not None:
            self._keep(camera, picture.data, "camera", report, picture.info.get("Time"))

    def _forget(self, camera: str) -> dict | None:
        report, cancel = self._waiting.pop(camera, (None, None))
        if cancel:
            cancel()
        return report

    def _report_of(self, camera: str, event: dict) -> dict | None:
        """The report a picture belongs to, when the picture came with none waiting for it."""
        known = self._hub.listener.camera(camera)
        if known is None:
            return None
        return {"msgType": "human", "deviceId": known.serial, "camera": known.name, "code": event.get("Code"),
                "action": event.get("Action") or "Start", "localTime": local_time(event), "source": "local"}

    # ------------------------------------------------------------ the picture

    async def _still(self, camera: str, report: dict) -> None:
        """The picture of a report the camera sent none for, asked from the camera."""
        if self._hub.listener.sends_pictures(camera):
            data, source = await self._http_still(camera, video=True), "still"
        else:
            # A camera that takes no picture by itself takes one when asked, over the connection
            # it already holds. Its video is never opened for this.
            data, source = await self._hub.listener.snapshot(camera, SNAPSHOT_TIMEOUT), "snapshot"
            if data is None:
                _LOGGER.debug("Camera %s sent no snapshot when asked", report.get("camera"))
                data, source = await self._http_still(camera, video=False), "still"
        if data:
            self._keep(camera, data, source, report, None)
        else:
            _LOGGER.debug("No picture of the person camera %s reported", report.get("camera"))

    async def _http_still(self, camera: str, video: bool) -> bytes | None:
        """The camera's still image over HTTP; with `video`, a frame of its video when that
        gives none (unless the camera refused the login: the video would send it again)."""
        data = await async_still(self.hass, self._hub, camera, STILL_SUBTYPE, STILL_TIMEOUT)
        if data is None and video:
            source = video_source(self._hub, camera, STILL_SUBTYPE)
            access = self._hub.listener.access(camera)
            refused = access is not None and self._hub.stills_refused.get(camera) == access[1].fingerprint()
            if source and not refused:
                data = await ffmpeg.async_get_image(self.hass, source)
        return data

    @callback
    def _keep(self, camera: str, data: bytes, source: str, report: dict, camera_time) -> None:
        width, height = jpeg_size(data)
        self._latest[camera] = PersonPicture(data, dt_util.utcnow(), source, report.get("action") or "Start",
                                             width, height, str(camera_time) if camera_time else None)
        async_dispatcher_send(self.hass, SIGNAL_PICTURE.format(camera))
        device = self._hub.device(camera)
        self.hass.bus.async_fire(EVENT_PICTURE, {
            "camera": report.get("camera"),
            "deviceId": report.get("deviceId"),
            "device_id": device.id if device else None,
            "entity_id": er.async_get(self.hass).async_get_entity_id("image", DOMAIN, unique_id(camera)),
            "code": report.get("code"),
            "action": report.get("action"),
            "localTime": report.get("localTime"),
            "source": source,
            "width": width,
            "height": height,
            "size": len(data),
        })
