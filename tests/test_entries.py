"""The integration inside Home Assistant: an entry and a device per camera, their video, and the
picture of each person they report. Adding and changing a camera is in test_flow.py, the sensors
on each device in test_sensors.py.

These need Home Assistant itself (conftest.py):

    uv sync
    uv run pytest

The cameras are stand-ins on localhost (fake_camera.py); no real camera is reached.
"""

import asyncio
import logging
from datetime import timedelta
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.config_entries import ConfigEntryDisabler, ConfigEntryState
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util import dt as dt_util

import custom_components.imou_local as integration
from custom_components.imou_local import camera as camera_platform, pictures, still

from .fake_camera import FIRMWARE, MAC, MODEL, OTHER_SERIAL, PASSWORD, SERIAL, USER, FakeCamera, jpeg
from .fake_device import FakeDevice

DOMAIN = "imou_local"
JPEG = b"\xff\xd8\xff\xe0 a picture \xff\xd9"


async def until(hass, condition, seconds=5.0):
    end = asyncio.get_running_loop().time() + seconds
    while not condition():
        assert asyncio.get_running_loop().time() < end, "it did not happen in time"
        await asyncio.sleep(0.02)
    await hass.async_block_till_done()


@pytest.fixture
async def dial(hass, port):
    cameras = []

    async def _dial(name="porch", **options):
        camera = await FakeCamera(port, **options).dial()
        cameras.append(camera)
        await until(hass, lambda: hass.data[DOMAIN].listener.status().get(name, {}).get("connected"))
        return camera

    yield _dial
    for camera in cameras:
        await camera.hang_up()


def entity(hass, entity_id):
    return hass.data["camera"].get_entity(entity_id)


def entry_of(hass, serial=SERIAL):
    return next(entry for entry in hass.config_entries.async_entries(DOMAIN) if entry.data["serial"] == serial)


def titles(hass):
    return [entry.title for entry in hass.config_entries.async_entries(DOMAIN)]


def device_of(hass, serial=SERIAL):
    """A camera's device is known by its entry, not by its serial: a camera can be replaced."""
    entry = entry_of(hass, serial)
    return dr.async_get(hass).async_get_device_by_identifier((DOMAIN, entry.entry_id), entry.entry_id)


# The entities of "Camera Porch": their ids come from the device's name, as Home Assistant makes them.
LOW, HIGH, PERSON = "camera.camera_porch_low", "camera.camera_porch_high", "image.camera_porch_person"


# ------------------------------------------------------------------ entries and devices

async def test_each_camera_has_a_device_two_videos_and_a_picture(hass, cameras, start):
    cameras.add("Camera Back Garden", OTHER_SERIAL)
    await start()

    assert {entry.title: entry.state for entry in hass.config_entries.async_entries(DOMAIN)} == {
        "Camera Porch": ConfigEntryState.LOADED, "Camera Back Garden": ConfigEntryState.LOADED}
    entry, device = entry_of(hass), device_of(hass)
    assert (device.name, device.manufacturer, device.serial_number) == ("Camera Porch", "Imou", SERIAL)
    assert device.config_entry_id == entry.entry_id

    registry = er.async_get(hass)
    low, high = registry.async_get(LOW), registry.async_get(HIGH)
    assert (low.unique_id, low.device_id, low.original_name) == (f"{entry.entry_id}_low", device.id, "Low")
    assert (high.unique_id, high.device_id, high.original_name) == (f"{entry.entry_id}_high", device.id, "High")
    assert registry.async_get("camera.camera_back_garden_low") and registry.async_get("camera.camera_back_garden_high")
    assert hass.states.get(LOW).name == "Camera Porch Low"
    person = registry.async_get(PERSON)
    assert (person.unique_id, person.device_id, person.original_name) == (f"{entry.entry_id}_person", device.id, "Person")
    assert registry.async_get("image.camera_back_garden_person")
    assert (hass.states.get(PERSON).name, hass.states.get(PERSON).state) == ("Camera Porch Person", "unknown")


async def test_an_entry_holds_the_login_and_no_address_and_no_state_shows_the_password(hass, cameras, start, dial):
    await start()
    await dial()
    entry = entry_of(hass)
    assert dict(entry.data) == {"serial": SERIAL, "user": USER, "password": PASSWORD}
    assert "127.0.0.1" not in repr(entry.as_dict())
    for state in hass.states.async_all():
        assert PASSWORD not in repr(state.as_dict()), state.entity_id


async def test_a_camera_that_never_connected_is_unavailable(hass, cameras, start):
    await start()
    assert hass.states.get(LOW).state == "unavailable"
    assert await entity(hass, LOW).stream_source() is None
    assert await entity(hass, LOW).async_camera_image() is None


async def test_a_camera_with_no_entry_is_turned_away_and_gets_none(hass, cameras, start):
    """Nothing makes an entry but "Add device": a camera that connects without one stays out."""
    await start()
    stranger = await FakeCamera(hass.data[DOMAIN].listener.port, device_id=OTHER_SERIAL, serial=OTHER_SERIAL).dial()
    await asyncio.sleep(0.2)
    await hass.async_block_till_done()
    assert titles(hass) == ["Camera Porch"]
    assert stranger.logins == 0                                  # it was not even asked to log in
    await stranger.hang_up()


def complaints(caplog):
    """What the integration logged as a warning or worse."""
    return [record.getMessage() for record in caplog.records
            if record.levelno >= logging.WARNING and record.name.startswith("custom_components.imou_local")]


async def test_a_deleted_entry_is_gone_and_its_camera_is_told_to_stop_connecting(hass, cameras, start, caplog):
    """The stand-in does what the IPC-C22S and the IPC-C32S do when they are told: it takes the
    setting and closes its connection instead of confirming. Nothing in the log calls that trouble."""
    caplog.set_level(logging.INFO)
    await start()
    device = await FakeDevice().start()
    try:
        device.table["RegisterServer"].update(Enable=True, DeviceID=SERIAL)
        connection = await device.dial(hass.data[DOMAIN].listener.port)
        await until(hass, lambda: hass.data[DOMAIN].listener.status()["porch"]["connected"])

        await hass.config_entries.async_remove(entry_of(hass).entry_id)
        await hass.async_block_till_done()
        assert titles(hass) == []
        assert hass.states.get(LOW) is None
        assert device.table["RegisterServer"]["Enable"] is False    # over the camera's own connection
        assert device.table["RegisterServer"]["DeviceID"] == SERIAL    # nothing else was written
        assert hass.data[DOMAIN].listener.status() == {}
        await until(hass, connection.closed.is_set)
        assert "was told to turn its auto-register off, and closed its connection" in caplog.text
        assert complaints(caplog) == []
        hass.data[DOMAIN].changed()                                 # and nothing brings the entry back
        await hass.async_block_till_done()
        assert titles(hass) == []
    finally:
        await device.stop()


async def test_a_camera_that_keeps_its_connection_when_it_is_told_to_stop_confirms_it(hass, cameras, start, caplog):
    caplog.set_level(logging.INFO)
    await start()
    device = await FakeDevice(hangs_up=False).start()
    try:
        device.table["RegisterServer"].update(Enable=True, DeviceID=SERIAL)
        await device.dial(hass.data[DOMAIN].listener.port)
        await until(hass, lambda: hass.data[DOMAIN].listener.status()["porch"]["connected"])

        await hass.config_entries.async_remove(entry_of(hass).entry_id)
        await hass.async_block_till_done()
        assert titles(hass) == []
        assert device.table["RegisterServer"]["Enable"] is False
        assert "The auto-register of the camera that was removed is off" in caplog.text
        assert complaints(caplog) == []
    finally:
        await device.stop()


async def test_deleting_the_entry_of_a_camera_that_is_not_connected_just_forgets_it(hass, cameras, start):
    await start()
    await hass.config_entries.async_remove(entry_of(hass).entry_id)
    await hass.async_block_till_done()
    assert titles(hass) == [] and hass.data[DOMAIN].listener.status() == {}


async def test_renaming_the_entry_renames_its_device_and_entities(hass, cameras, start):
    await start()
    hass.config_entries.async_update_entry(entry_of(hass), title="Camera Front Porch")
    await hass.async_block_till_done()
    assert device_of(hass).name == "Camera Front Porch"
    assert hass.states.get(LOW).name == "Camera Front Porch Low"
    assert er.async_get(hass).async_get(LOW)                          # the id does not follow the name


async def test_naming_the_device_renames_its_entry_and_back(hass, cameras, start):
    """What the page that closes "Add device" does, and the device's own page."""
    await start()
    registry = dr.async_get(hass)
    registry.async_update_device(device_of(hass).id, name_by_user="Camera Side Gate")
    await hass.async_block_till_done()
    assert entry_of(hass).title == "Camera Side Gate"
    assert device_of(hass).name_by_user == "Camera Side Gate"

    hass.config_entries.async_update_entry(entry_of(hass), title="Camera Driveway")
    await hass.async_block_till_done()
    device = device_of(hass)
    assert (device.name, device.name_by_user) == ("Camera Driveway", None)    # one name, the entry's
    assert hass.states.get(LOW).name == "Camera Driveway Low"


async def test_the_short_name_in_the_events_follows_the_entrys_name(hass, cameras, start, dial):
    await start()
    hass.config_entries.async_update_entry(entry_of(hass), title="Camera Front Porch")
    await hass.async_block_till_done()
    seen = []
    hass.bus.async_listen("imou_local_event", lambda event: seen.append(dict(event.data)))
    camera = await dial("front_porch")
    await camera.event("SmartMotionHuman", "Start")
    await until(hass, lambda: seen)
    assert (seen[0]["camera"], seen[0]["device_id"]) == ("front_porch", device_of(hass).id)


@pytest.mark.parametrize(("title", "short"), [
    ("Camera Back Garden", "back_garden"), ("camera: Garage", "garage"), ("Driveway", "driveway"),
    ("Front door (camera)", "front_door_camera"), ("Camera", "camera"), ("", "camera")])
def test_the_short_name_is_the_title_without_the_word_camera(title, short):
    assert integration.camera_name(MockConfigEntry(domain=DOMAIN, title=title)) == short


async def test_two_cameras_with_one_name_get_two_short_names(hass, cameras, start):
    cameras.add("Camera Porch", OTHER_SERIAL)
    await start()
    assert sorted(hass.data[DOMAIN].listener.status()) == ["porch", "porch_2"]
    assert hass.data[DOMAIN].listener.by_serial(OTHER_SERIAL).name == "porch_2"


# ------------------------------------------------------------------ what the camera says about itself

async def test_the_device_gets_the_model_firmware_and_mac_the_camera_reports(hass, cameras, start, dial):
    await start()
    await dial()
    device = device_of(hass)
    assert (device.model, device.sw_version) == (MODEL, FIRMWARE)
    assert device.connections == {(dr.CONNECTION_NETWORK_MAC, MAC)}      # the Wi-Fi card, not the unused wired one


async def test_a_replaced_camera_leaves_no_old_mac_on_the_device(hass, cameras, start, dial):
    await start()
    first = await dial()
    await first.hang_up()
    await until(hass, lambda: not hass.data[DOMAIN].listener.status()["porch"]["connected"])
    await dial(mac="00:00:5e:00:53:99", model="IPC-NEWER")
    device = device_of(hass)
    assert device.connections == {(dr.CONNECTION_NETWORK_MAC, "00:00:5e:00:53:99")}
    assert device.model == "IPC-NEWER"


async def test_a_camera_that_does_not_say_what_it_is_still_works(hass, cameras, start, dial):
    with patch("custom_components.imou_local.listener.FACTS_TIMEOUT", 0.2):
        await start()
        await dial(answer_facts=False)
    device = device_of(hass)
    assert (device.model, device.connections) == (None, set())
    assert hass.states.get(LOW).state == "idle"


async def test_another_integrations_device_with_the_same_mac_is_left_alone(hass, cameras, start, dial):
    """Home Assistant keeps one device per integration entry: the device another integration
    made of the same camera is neither taken over nor changed."""
    other = MockConfigEntry(domain="another_integration", title="Porch")
    other.add_to_hass(hass)
    registry = dr.async_get(hass)
    theirs = registry.async_get_or_create(config_entry_id=other.entry_id, name="Porch camera",
                                          identifiers={("another_integration", MAC)},
                                          connections={(dr.CONNECTION_NETWORK_MAC, MAC)})
    await start()
    await dial()
    ours = device_of(hass)
    assert ours.id != theirs.id
    assert ours.connections == {(dr.CONNECTION_NETWORK_MAC, MAC)}
    after = registry.async_get(theirs.id)
    assert (after.name, after.connections, after.config_entry_id) == (
        "Porch camera", {(dr.CONNECTION_NETWORK_MAC, MAC)}, other.entry_id)


# ------------------------------------------------------------------ video

async def test_the_video_comes_from_where_the_camera_connected_from(hass, cameras, start, dial):
    await start()
    await dial()
    assert hass.states.get(LOW).state == "idle"
    assert await entity(hass, LOW).stream_source() == (
        f"rtsp://{USER}:{PASSWORD}@127.0.0.1:554/cam/realmonitor?channel=1&subtype=1")
    assert await entity(hass, HIGH).stream_source() == (
        f"rtsp://{USER}:{PASSWORD}@127.0.0.1:554/cam/realmonitor?channel=1&subtype=0")
    assert entity(hass, LOW).stream_options == {"rtsp_transport": "tcp"}
    assert PASSWORD not in repr(hass.states.get(LOW).attributes)


async def test_a_login_with_special_characters_is_escaped_in_the_address(hass, no_cameras, start, dial):
    no_cameras.add(user="ad:min", password="p@ss/w:rd?#")
    await start()
    await dial(user="ad:min", password="p@ss/w:rd?#")
    assert await entity(hass, LOW).stream_source() == (
        "rtsp://ad%3Amin:p%40ss%2Fw%3Ard%3F%23@127.0.0.1:554/cam/realmonitor?channel=1&subtype=1")


async def test_a_camera_that_dropped_stays_available_for_a_while_then_is_not(hass, cameras, start, dial, monkeypatch):
    monkeypatch.setattr(integration, "GRACE", 0.3)
    monkeypatch.setattr(camera_platform, "GRACE", 0.3)
    monkeypatch.setattr(still, "GRACE", 0.3)
    await start()
    camera = await dial()
    await camera.hang_up()
    await until(hass, lambda: not hass.data[DOMAIN].listener.status()["porch"]["connected"])
    assert hass.states.get(LOW).state == "idle"                         # a reconnection does not blank it
    assert await entity(hass, LOW).stream_source() is not None

    await asyncio.sleep(0.4)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=5))
    await hass.async_block_till_done()
    assert hass.states.get(LOW).state == "unavailable"
    assert hass.states.get(HIGH).state == "unavailable"
    assert await entity(hass, LOW).stream_source() is None

    await dial()
    assert hass.states.get(LOW).state == "idle"


async def test_a_password_put_in_the_entry_is_not_used_until_the_camera_accepted_it(hass, cameras, start, dial):
    """Reconfigure checks a login on the camera before the entry gets it (test_flow.py). One that
    reaches the entry some other way is not used for the video before a connection took it."""
    await start()
    await dial()
    entry = entry_of(hass)
    hass.config_entries.async_update_entry(entry, data={**entry.data, "password": "a-typo"})
    await hass.async_block_till_done()
    assert hass.data[DOMAIN].listener.camera(entry.entry_id).password == "a-typo"
    assert f":{PASSWORD}@" in await entity(hass, LOW).stream_source()


# ------------------------------------------------------------------ still image

class Client:
    """In place of Home Assistant's HTTP client: answers every request the same way."""

    def __init__(self, status=200, content=JPEG, error=None):
        self.status, self.content, self.error, self.requests = status, content, error, []

    async def get(self, url, auth=None, timeout=None):
        self.requests.append((url, auth))
        if self.error:
            raise self.error
        return httpx.Response(self.status, content=self.content)


async def test_the_still_image_is_the_cameras_own(hass, cameras, start, dial):
    await start()
    await dial()
    client = Client()
    with patch.object(still, "get_async_client", return_value=client):
        assert await entity(hass, LOW).async_camera_image() == JPEG
    (url, auth), = client.requests
    assert url == "http://127.0.0.1/onvifsnapshot/media_service/snapshot?channel=1&subtype=1"
    assert isinstance(auth, httpx.DigestAuth)


async def test_a_refused_login_for_the_still_is_not_tried_again(hass, cameras, start, dial):
    await start()
    await dial()
    client = Client(status=401, content=b"")
    frame = AsyncMock(return_value=JPEG)
    with patch.object(still, "get_async_client", return_value=client), \
            patch.object(camera_platform.ffmpeg, "async_get_image", frame):
        assert await entity(hass, LOW).async_camera_image() is None
        assert await entity(hass, LOW).async_camera_image() is None
        assert await entity(hass, HIGH).async_camera_image() is None
    assert len(client.requests) == 1
    frame.assert_not_called()                                # the video would be the same login again


@pytest.mark.parametrize("client", [Client(status=500, content=b"busy"), Client(content=b"<html>not a picture</html>"),
                                    Client(error=httpx.ConnectTimeout("no answer"))])
async def test_a_still_that_fails_otherwise_is_taken_from_the_video(hass, cameras, start, dial, client):
    await start()
    await dial()
    frame = AsyncMock(return_value=JPEG)
    with patch.object(still, "get_async_client", return_value=client), \
            patch.object(camera_platform.ffmpeg, "async_get_image", frame):
        assert await entity(hass, LOW).async_camera_image(width=320, height=180) == JPEG
    frame.assert_awaited_once_with(
        hass, f"rtsp://{USER}:{PASSWORD}@127.0.0.1:554/cam/realmonitor?channel=1&subtype=1", width=320, height=180)


# ------------------------------------------------------------------ the picture of a person

def pictures_announced(hass):
    seen = []
    hass.bus.async_listen("imou_local_picture", lambda event: seen.append(dict(event.data)))
    return seen


async def test_the_cameras_own_picture_of_a_person_is_kept_and_announced(hass, cameras, start, dial, tmp_path):
    await start()
    seen = pictures_announced(hass)
    camera = await dial()
    assert hass.states.get("sensor.imou_local_cameras").attributes["porch"]["pictures"] is True
    data, client = jpeg(1920, 1080, 90_000), Client()
    with patch.object(still, "get_async_client", return_value=client):
        await camera.event("SmartMotionHuman", "Start")
        await camera.picture(data)
        await until(hass, lambda: seen)
    assert seen == [{"camera": "porch", "deviceId": SERIAL, "device_id": device_of(hass).id,
                     "entity_id": PERSON, "code": "SmartMotionHuman",
                     "action": "Start", "localTime": "20261226T203815", "source": "camera",
                     "width": 1920, "height": 1080, "size": 90_000}]
    assert client.requests == []                             # the camera was not asked for a still
    state = hass.states.get(PERSON)
    assert state.state not in ("unknown", "unavailable")
    assert {key: state.attributes[key] for key in ("source", "action", "width", "height", "camera_time")} == {
        "source": "camera", "action": "Start", "width": 1920, "height": 1080, "camera_time": "2026-12-26 20:38:15"}

    hass.config.allowlist_external_dirs = {str(tmp_path)}    # image.snapshot is how an automation saves it
    target = tmp_path / "people" / "porch.jpg"
    await hass.services.async_call("image", "snapshot", {"entity_id": PERSON, "filename": str(target)}, blocking=True)
    assert target.read_bytes() == data


REPEAT = {"msgType": "human", "deviceId": SERIAL, "camera": "porch", "code": "SmartMotionHuman",
          "action": "Repeat", "localTime": "20261226T203917", "source": "local"}


async def test_a_camera_that_sends_no_pictures_takes_one_when_it_reports(hass, cameras, start, dial):
    await start()
    seen = pictures_announced(hass)
    data = jpeg(640, 352, 15_000)
    camera = await dial(pictures=False, snapshot=data)       # the IPC-C32S
    assert hass.states.get("sensor.imou_local_cameras").attributes["porch"]["pictures"] is False
    client, frame = Client(), AsyncMock(return_value=JPEG)
    with patch.object(still, "get_async_client", return_value=client), \
            patch.object(pictures.ffmpeg, "async_get_image", frame):
        await camera.event("Intelligent", "Start", {"event": "336700", "outputData": {}})
        await until(hass, lambda: seen)
        hass.data[DOMAIN].person({**REPEAT, "code": "Intelligent"})        # the person stays: one more
        await until(hass, lambda: len(seen) == 2)
    assert {key: seen[0][key] for key in ("code", "action", "source", "width", "height", "size")} == {
        "code": "Intelligent", "action": "Start", "source": "snapshot", "width": 640, "height": 352, "size": 15_000}
    assert (seen[1]["action"], seen[1]["source"]) == ("Repeat", "snapshot")
    assert camera.snapshots == 2                             # asked over the camera's own connection
    assert client.requests == []                             # not over HTTP
    frame.assert_not_called()                                # and its video was not opened
    assert await hass.data["image"].get_entity(PERSON).async_image() == data
    assert hass.states.get(PERSON).attributes["source"] == "snapshot"
    assert hass.states.get(PERSON).attributes["camera_time"] is None


async def test_a_snapshot_that_does_not_come_is_replaced_by_the_still(hass, cameras, start, dial, monkeypatch):
    monkeypatch.setattr(pictures, "SNAPSHOT_TIMEOUT", 0.1)
    await start()
    seen = pictures_announced(hass)
    camera = await dial(pictures=False)                      # asked to take a picture, it sends nothing
    data = jpeg(640, 352, 15_000)
    client = Client(content=data)
    with patch.object(still, "get_async_client", return_value=client):
        await camera.event("Intelligent", "Start", {"event": "336700", "outputData": {}})
        await until(hass, lambda: seen)
    assert camera.snapshots == 1
    assert {key: seen[0][key] for key in ("code", "action", "source", "width", "height", "size")} == {
        "code": "Intelligent", "action": "Start", "source": "still", "width": 640, "height": 352, "size": 15_000}
    (url, _auth), = client.requests
    assert url == "http://127.0.0.1/onvifsnapshot/media_service/snapshot?channel=1&subtype=1"
    assert await hass.data["image"].get_entity(PERSON).async_image() == data


async def test_the_video_is_never_opened_for_the_picture_of_a_camera_that_sends_none(hass, cameras, start, dial,
                                                                                      monkeypatch):
    monkeypatch.setattr(pictures, "SNAPSHOT_TIMEOUT", 0.1)
    await start()
    seen = pictures_announced(hass)
    camera = await dial(pictures=False)
    client, frame = Client(status=500, content=b"busy"), AsyncMock(return_value=JPEG)
    with patch.object(still, "get_async_client", return_value=client), \
            patch.object(pictures.ffmpeg, "async_get_image", frame):
        await camera.event("Intelligent", "Start", {"event": "336700", "outputData": {}})
        await until(hass, lambda: client.requests)
        await asyncio.sleep(0.1)
        await hass.async_block_till_done()
    assert (camera.snapshots, len(client.requests), seen) == (1, 1, [])
    frame.assert_not_called()
    assert hass.states.get(PERSON).state == "unknown"


async def test_a_person_who_stays_gets_the_still_at_each_repeat(hass, cameras, start, dial):
    await start()
    seen = pictures_announced(hass)
    await dial()                                             # a camera that does send its own pictures
    client = Client(content=jpeg(1920, 1080, 2_000))
    with patch.object(still, "get_async_client", return_value=client):
        hass.data[DOMAIN].person(dict(REPEAT))
        await until(hass, lambda: seen)
    assert (seen[0]["source"], seen[0]["action"], seen[0]["localTime"]) == ("still", "Repeat", "20261226T203917")
    assert len(client.requests) == 1


async def test_a_picture_the_camera_did_not_send_is_replaced_by_its_still(hass, cameras, start, dial, monkeypatch):
    monkeypatch.setattr(pictures, "PICTURE_WAIT", 0.2)
    await start()
    seen = pictures_announced(hass)
    camera = await dial()
    client = Client(content=jpeg(1920, 1080, 2_000))
    with patch.object(still, "get_async_client", return_value=client):
        await camera.event("SmartMotionHuman", "Start")
        await asyncio.sleep(0.1)
        assert seen == [] and client.requests == []          # still waiting for the camera's own
        await until(hass, lambda: seen)
        await asyncio.sleep(0.3)
    assert [(picture["source"], picture["action"]) for picture in seen] == [("still", "Start")]


async def test_a_picture_that_comes_before_its_report_is_the_only_one(hass, cameras, start, dial, monkeypatch):
    monkeypatch.setattr(pictures, "PICTURE_WAIT", 0.3)
    await start()
    seen = pictures_announced(hass)
    camera = await dial()
    client = Client()
    with patch.object(still, "get_async_client", return_value=client):
        await camera.picture(jpeg(1920, 1080, 3_000))
        await until(hass, lambda: seen)
        await camera.event("SmartMotionHuman", "Start")
        await asyncio.sleep(0.6)
        await hass.async_block_till_done()
    assert [(picture["source"], picture["deviceId"]) for picture in seen] == [("camera", SERIAL)]
    assert client.requests == []


async def test_a_person_leaving_asks_for_no_picture(hass, cameras, start, dial):
    await start()
    seen = pictures_announced(hass)
    camera = await dial(pictures=False)
    reports = []
    hass.bus.async_listen("imou_local_event", lambda event: reports.append(event.data["msgType"]))
    client = Client()
    with patch.object(still, "get_async_client", return_value=client):
        await camera.event("SmartMotionHuman", "Stop")
        await until(hass, lambda: reports)
    assert (reports, seen, client.requests, camera.snapshots) == (["humanStop"], [], [], 0)


async def test_a_still_that_fails_is_taken_from_the_video_on_a_camera_that_sends_its_own_pictures(
        hass, cameras, start, dial):
    await start()
    seen = pictures_announced(hass)
    camera = await dial()
    frame = AsyncMock(return_value=jpeg(640, 352, 9_000))
    with patch.object(still, "get_async_client", return_value=Client(status=500, content=b"busy")), \
            patch.object(pictures.ffmpeg, "async_get_image", frame):
        hass.data[DOMAIN].person(dict(REPEAT))
        await until(hass, lambda: seen)
    assert (seen[0]["source"], seen[0]["size"], camera.snapshots) == ("still", 9_000, 0)
    frame.assert_awaited_once_with(hass, f"rtsp://{USER}:{PASSWORD}@127.0.0.1:554/cam/realmonitor?channel=1&subtype=1")


async def test_no_picture_at_all_announces_nothing(hass, cameras, start, dial):
    await start()
    seen = pictures_announced(hass)
    await dial()
    frame = AsyncMock(return_value=None)
    with patch.object(still, "get_async_client", return_value=Client(error=httpx.ConnectTimeout("no answer"))), \
            patch.object(pictures.ffmpeg, "async_get_image", frame):
        hass.data[DOMAIN].person(dict(REPEAT))
        await until(hass, lambda: frame.await_count)
    assert seen == []
    assert hass.states.get(PERSON).state == "unknown"


async def test_a_refused_login_for_the_still_asks_neither_again_nor_the_video(hass, cameras, start, dial):
    await start()
    seen = pictures_announced(hass)
    await dial()
    client, frame = Client(status=401, content=b""), AsyncMock(return_value=JPEG)
    with patch.object(still, "get_async_client", return_value=client), \
            patch.object(pictures.ffmpeg, "async_get_image", frame):
        hass.data[DOMAIN].person(dict(REPEAT))
        await until(hass, lambda: client.requests)
        hass.data[DOMAIN].person(dict(REPEAT))
        await asyncio.sleep(0.1)
        await hass.async_block_till_done()
    assert (len(client.requests), seen) == (1, [])
    frame.assert_not_called()


def test_the_size_of_a_picture_is_read_from_its_header():
    assert pictures.jpeg_size(jpeg(2304, 1296, 500)) == (2304, 1296)
    assert pictures.jpeg_size(JPEG) == (None, None)
    assert pictures.jpeg_size(b"") == (None, None)
    assert pictures.jpeg_size(b"\xff\xd8\xff\xe0\xff\xff") == (None, None)       # cut short


# ------------------------------------------------------------------ the event, the overview and the options

async def test_a_person_fires_the_event_and_the_overview_sensor_counts(hass, cameras, start, dial):
    await start()
    seen = []
    hass.bus.async_listen("imou_local_event", lambda event: seen.append(dict(event.data)))
    assert hass.states.get("sensor.imou_local_cameras").state == "0"
    camera = await dial()
    assert hass.states.get("sensor.imou_local_cameras").state == "1"
    await camera.event("SmartMotionHuman", "Start")
    await until(hass, lambda: seen)
    assert (seen[0]["msgType"], seen[0]["deviceId"], seen[0]["camera"]) == ("human", SERIAL, "porch")
    assert hass.states.get("sensor.imou_local_cameras").attributes["porch"]["person"] is True


def test_the_line_in_configuration_yaml_is_optional():
    assert integration.CONFIG_SCHEMA({}) == {}
    assert integration.CONFIG_SCHEMA({DOMAIN: None})[DOMAIN] == {"port": 7070, "repeat": 60.0, "allowed_networks": []}


async def test_a_disabled_entry_lets_its_camera_go_and_takes_it_back_when_enabled(hass, cameras, start, dial):
    await start()
    camera = await dial()
    entry = entry_of(hass)
    await hass.config_entries.async_set_disabled_by(entry.entry_id, ConfigEntryDisabler.USER)
    await until(hass, lambda: camera.writer.is_closing() or hass.data[DOMAIN].listener.live(SERIAL) is None)
    assert hass.data[DOMAIN].listener.status() == {}
    assert hass.states.get("sensor.imou_local_cameras").state == "0"

    turned_away = await FakeCamera(hass.data[DOMAIN].listener.port).dial()
    await asyncio.sleep(0.2)
    assert turned_away.logins == 0
    await turned_away.hang_up()

    await hass.config_entries.async_set_disabled_by(entry.entry_id, None)
    await hass.async_block_till_done()
    await dial()
    assert hass.states.get(LOW).state == "idle"
