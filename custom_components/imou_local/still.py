"""Where a camera's video is, and its still image: what camera.py and pictures.py both need.

Home Assistant fetches these from the camera. The address is the one the camera's own connection
came from, and the login the one the camera accepted for that connection (listener.access), so
nothing here holds an address and a camera that moved is followed at its next connection.

A login the camera refuses for the still is not tried again until it changes: the camera would
lock the account.
"""

from __future__ import annotations

import logging
from urllib.parse import quote

import httpx

from homeassistant.core import HomeAssistant
from homeassistant.helpers.httpx_client import get_async_client

from .const import GRACE, RTSP_PORT

_LOGGER = logging.getLogger(__name__)

STILL_TIMEOUT = 10.0


def _host(address: str) -> str:
    return f"[{address}]" if ":" in address else address


def video_source(hub, camera: str, subtype: int) -> str | None:
    """The RTSP address of a stream (subtype 0: main, 1: sub) of the camera with this key, or
    None while it cannot be reached."""
    access = hub.listener.access(camera, GRACE)
    if access is None:
        return None
    address, login = access
    return (f"rtsp://{quote(login.user, safe='')}:{quote(login.password, safe='')}@{_host(address)}:{RTSP_PORT}"
            f"/cam/realmonitor?channel=1&subtype={subtype}")


async def async_still(hass: HomeAssistant, hub, camera: str, subtype: int,
                      timeout: float = STILL_TIMEOUT) -> bytes | None:
    """The own still image (HTTP) of the camera with this key, or None."""
    access = hub.listener.access(camera, GRACE)
    if access is None:
        return None
    address, login = access
    if hub.stills_refused.get(camera) == login.fingerprint():
        return None
    url = f"http://{_host(address)}/onvifsnapshot/media_service/snapshot?channel=1&subtype={subtype}"
    try:
        response = await get_async_client(hass, verify_ssl=False).get(
            url, auth=httpx.DigestAuth(login.user, login.password), timeout=timeout)
    except httpx.HTTPError as error:
        _LOGGER.debug("No still image from camera %s: %s", login.name, type(error).__name__)
        return None
    if response.status_code in (401, 403):
        hub.stills_refused[camera] = login.fingerprint()
        _LOGGER.warning("Camera %s refused its login for the still image. It is not asked again "
                        "until the camera connects with another login", login.name)
        return None
    if response.status_code == 200 and response.content.startswith(b"\xff\xd8"):
        return response.content
    _LOGGER.debug("No still image from camera %s: HTTP %s", login.name, response.status_code)
    return None
