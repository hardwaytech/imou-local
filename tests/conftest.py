"""Home Assistant itself for the tests that need it (pytest-homeassistant), with this
repository's custom_components. The cameras are made-up ones: an entry each, as "Add device"
makes it, and stand-ins on localhost that connect as a camera does.

    uv sync
    uv run pytest

The tests of tests/protocol need none of this: they run with Python alone.
"""

import random
import socket

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.setup import async_setup_component

from .fake_camera import PASSWORD, SERIAL, USER

DOMAIN = "imou_local"


@pytest.fixture(autouse=True)
def _real_sockets(socket_enabled):
    """Real sockets: the stand-in cameras dial in over localhost."""
    yield


class Cameras:
    """The cameras that are set up before a test starts the integration."""

    def __init__(self, hass):
        self.hass = hass

    def add(self, title="Camera Porch", serial=SERIAL, user=USER, password=PASSWORD):
        """An entry as "Add device" leaves it, once its camera was given a name."""
        entry = MockConfigEntry(domain=DOMAIN, title=title, unique_id=serial, version=1,
                                data={"serial": serial, "user": user, "password": password})
        entry.add_to_hass(self.hass)
        return entry


@pytest.fixture
def cameras(hass):
    """One camera, "Camera Porch", is set up. More with cameras.add()."""
    made = Cameras(hass)
    made.add()
    return made


@pytest.fixture
def no_cameras(hass):
    return Cameras(hass)


@pytest.fixture
def port():
    """A free port for the listener, below the ones the system hands out by itself: a test starts
    its stand-in cameras, which take such ports, before the listener takes this one."""
    while True:
        number = random.randint(20000, 32000)
        with socket.socket() as probe:
            try:
                probe.bind(("0.0.0.0", number))
            except OSError:
                continue
        return number


@pytest.fixture
async def start(hass, port):
    """Set the integration up, as configuration.yaml does, and wait for the entries."""
    async def _start(**options):
        assert await async_setup_component(hass, DOMAIN, {DOMAIN: {"port": port, **options}})
        await hass.async_block_till_done()
        return hass.data[DOMAIN]

    yield _start
    hub = hass.data.get(DOMAIN)
    if hub is not None:
        hub.stop()
        await hub.listener.stop()
