"""The sensors on each camera's device: a person is there, the camera is connected, and its address.
Its serial number, model, firmware and MAC are the device's own details, not sensors.

    uv run pytest tests/test_sensors.py
"""

import asyncio

import pytest

from homeassistant.const import EntityCategory
from homeassistant.helpers import device_registry as dr, entity_registry as er

from custom_components.imou_local import binary_sensor

from .fake_camera import FIRMWARE, MAC, MODEL, OTHER_SERIAL, SERIAL, FakeCamera

DOMAIN = "imou_local"
PRESENCE, ONLINE, IP = ("binary_sensor.camera_porch_presence", "binary_sensor.camera_porch_online",
                       "sensor.camera_porch_ip")


async def until(hass, condition, seconds=5.0):
    end = asyncio.get_running_loop().time() + seconds
    while not condition():
        assert asyncio.get_running_loop().time() < end, "it did not happen in time"
        await asyncio.sleep(0.02)
    await hass.async_block_till_done()


@pytest.fixture
async def dial(hass, port):
    cameras = []

    async def _dial(**options):
        camera = await FakeCamera(port, **options).dial()
        cameras.append(camera)
        await until(hass, lambda: hass.states.get(ONLINE).state == "on")
        return camera

    yield _dial
    for camera in cameras:
        await camera.hang_up()


def state(hass, entity_id):
    return hass.states.get(entity_id).state


async def test_every_camera_has_the_three_on_its_device(hass, cameras, start):
    await start()
    registry = er.async_get(hass)
    entry, = hass.config_entries.async_entries(DOMAIN)
    device, = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    found = {item.unique_id: (item.entity_id, item.original_name, item.entity_category)
             for item in er.async_entries_for_device(registry, device.id) if item.domain in ("binary_sensor", "sensor")}
    diagnostic = EntityCategory.DIAGNOSTIC
    assert found == {
        f"{entry.entry_id}_presence": (PRESENCE, "Presence", None),
        f"{entry.entry_id}_online": (ONLINE, "Online", diagnostic),
        f"{entry.entry_id}_ip": (IP, "IP", diagnostic),
    }
    assert hass.states.get(PRESENCE).attributes["device_class"] == "motion"
    assert hass.states.get(ONLINE).attributes["device_class"] == "connectivity"
    assert hass.states.get(PRESENCE).name == "Camera Porch Presence"


async def test_online_and_the_address_follow_the_cameras_connection(hass, cameras, start, dial):
    await start()
    assert (state(hass, ONLINE), state(hass, IP)) == ("off", "unknown")
    camera = await dial()
    assert (state(hass, ONLINE), state(hass, IP)) == ("on", "127.0.0.1")
    await camera.hang_up()
    await until(hass, lambda: state(hass, ONLINE) == "off")
    assert state(hass, IP) == "unknown"


async def test_the_details_are_on_the_device_and_not_sensors(hass, cameras, start, dial):
    await start()
    await dial()
    device, = dr.async_entries_for_config_entry(dr.async_get(hass), hass.config_entries.async_entries(DOMAIN)[0].entry_id)
    assert (device.serial_number, device.model, device.sw_version) == (SERIAL, MODEL, FIRMWARE)
    assert device.connections == {(dr.CONNECTION_NETWORK_MAC, MAC)}
    assert [hass.states.get(f"sensor.camera_porch_{what}") for what in ("serial", "model", "firmware", "mac")] == [None] * 4


# ------------------------------------------------------------------ presence

async def test_a_person_who_walks_past_keeps_it_on_for_the_minimum(hass, cameras, start, dial, monkeypatch):
    monkeypatch.setattr(binary_sensor, "MIN_PRESENCE", 0.4)
    await start()
    camera = await dial()
    assert state(hass, PRESENCE) == "off"
    await camera.event("SmartMotionHuman", "Start")
    await until(hass, lambda: state(hass, PRESENCE) == "on")
    await camera.event("SmartMotionHuman", "Stop")               # gone at once
    await asyncio.sleep(0.15)
    await hass.async_block_till_done()
    assert state(hass, PRESENCE) == "on"                         # still on: the minimum is not over
    await until(hass, lambda: state(hass, PRESENCE) == "off", seconds=2)


async def test_a_person_who_stays_keeps_it_on_without_a_break_until_they_leave(hass, cameras, start, dial, monkeypatch):
    monkeypatch.setattr(binary_sensor, "MIN_PRESENCE", 0.2)
    hub = await start(repeat=5)
    changes = []
    hass.bus.async_listen("state_changed", lambda event: event.data["entity_id"] == PRESENCE
                          and changes.append(event.data["new_state"].state))
    camera = await dial()
    await camera.event("Intelligent", "Start", {"event": "336700", "outputData": {}})
    await until(hass, lambda: state(hass, PRESENCE) == "on")
    for _ in range(3):                                           # the reports while the person stays
        hub.person({"msgType": "human", "deviceId": SERIAL, "camera": "porch", "code": "Intelligent",
                    "action": "Repeat", "localTime": "20261226T203917", "source": "local"})
        await asyncio.sleep(0.15)
    await hass.async_block_till_done()
    assert state(hass, PRESENCE) == "on"                         # well past the minimum
    await camera.event("Intelligent", "Stop", {"event": "336700", "outputData": {}})
    await until(hass, lambda: state(hass, PRESENCE) == "off", seconds=2)
    assert changes == ["on", "off"]                              # no blip in between


async def test_it_goes_off_when_the_camera_drops_while_a_person_is_there(hass, cameras, start, dial, monkeypatch):
    monkeypatch.setattr(binary_sensor, "MIN_PRESENCE", 0.1)
    await start()
    camera = await dial()
    await camera.event("SmartMotionHuman", "Start")
    await until(hass, lambda: state(hass, PRESENCE) == "on")
    await asyncio.sleep(0.15)
    await camera.hang_up()                                       # nobody will report the person as gone
    await until(hass, lambda: state(hass, PRESENCE) == "off", seconds=2)


async def test_it_goes_off_when_the_reports_stop_coming_without_a_goodbye(hass, cameras, no_repeat, start, dial):
    await start(repeat=5)
    camera = await dial()
    await camera.event("SmartMotionHuman", "Start")
    await until(hass, lambda: state(hass, PRESENCE) == "on")
    await until(hass, lambda: state(hass, PRESENCE) == "off", seconds=2)


@pytest.fixture
def no_repeat(monkeypatch):
    """A person is taken as gone after a very short silence."""
    monkeypatch.setattr(binary_sensor, "MIN_PRESENCE", 0.2)
    monkeypatch.setattr(binary_sensor, "SILENCES", 0.04)         # of `repeat`: 0.2 s with repeat 5


async def test_presence_of_one_camera_does_not_touch_another(hass, cameras, start, dial):
    cameras.add("Camera Kitchen", OTHER_SERIAL)
    await start()
    camera = await dial()
    await camera.event("SmartMotionHuman", "Start")
    await until(hass, lambda: state(hass, PRESENCE) == "on")
    assert state(hass, "binary_sensor.camera_kitchen_presence") == "off"
