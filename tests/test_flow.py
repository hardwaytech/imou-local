""""Add device" and "Reconfigure" on the integration's page, inside Home Assistant.

The camera is a whole stand-in on localhost (fake_device.py): it answers the search, takes one
login on its own port, keeps its settings and connects when its auto-register is turned on. No
real camera is reached, and the search is kept on localhost.

    uv run pytest tests/test_flow.py
"""

import asyncio
from ipaddress import IPv4Address
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components import network
from homeassistant.config_entries import SOURCE_RECONFIGURE, SOURCE_USER, ConfigEntryState
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er

import custom_components.imou_local as integration
from custom_components.imou_local import config_flow, discovery

from .fake_camera import FIRMWARE, MAC, MODEL, OTHER_SERIAL, PASSWORD, SERIAL, USER
from .fake_device import FACTORY, FakeDevice

DOMAIN = "imou_local"
LOCALHOST = ["127.0.0.1/32"]         # as allowed_networks: where the search goes


async def until(hass, condition, seconds=5.0):
    end = asyncio.get_running_loop().time() + seconds
    while not condition():
        assert asyncio.get_running_loop().time() < end, "it did not happen in time"
        await asyncio.sleep(0.02)
    await hass.async_block_till_done()


@pytest.fixture(autouse=True)
def _search_stays_here(monkeypatch):
    """No broadcast leaves this machine, and the waits are short."""
    monkeypatch.setattr(network, "async_get_ipv4_broadcast_addresses", AsyncMock(return_value=set()))
    monkeypatch.setattr(config_flow, "SEARCH_WAIT", 0.3)
    monkeypatch.setattr(config_flow, "CONNECT_WAIT", 3.0)


@pytest.fixture
async def device(monkeypatch):
    """One stand-in camera, as it left the factory. More with device.another()."""
    made = []

    async def make(**options):
        camera = await FakeDevice(**options).start()
        made.append(camera)
        return camera

    first = await make()
    first.another = make
    monkeypatch.setattr(discovery, "PORT", first.search_port)
    yield first
    for camera in made:
        await camera.stop()


async def add(hass, serial=SERIAL, user=USER, password=PASSWORD):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert (result["type"], result["step_id"]) == (FlowResultType.FORM, "user")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"serial": serial, "user": user, "password": password})
    await hass.async_block_till_done()
    return result


async def start_reconfigure(hass, entry):
    """What "Reconfigure" in the entry's menu does."""
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id})


async def reconfigure(hass, entry, serial, user=USER, password=None):
    result = await start_reconfigure(hass, entry)
    assert (result["type"], result["step_id"]) == (FlowResultType.FORM, "reconfigure")
    typed = {"serial": serial, "user": user}
    if password is not None:
        typed["password"] = password
    result = await hass.config_entries.flow.async_configure(result["flow_id"], typed)
    await hass.async_block_till_done()
    return result


def the_entry(hass):
    entry, = hass.config_entries.async_entries(DOMAIN)
    return entry


def register(device):
    return device.table["RegisterServer"]


# ------------------------------------------------------------------ "Add device"

async def test_the_form_asks_for_serial_user_and_password_with_admin_filled_in(hass, start):
    await start()
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert (result["type"], result["step_id"]) == (FlowResultType.FORM, "user")
    fields = {str(key): key for key in result["data_schema"].schema}
    assert list(fields) == ["serial", "user", "password"]
    assert fields["user"].default() == "admin"
    assert all(key.__class__.__name__ == "Required" for key in fields.values())


async def test_adding_a_camera_finds_it_logs_in_once_turns_its_auto_register_on_and_makes_its_entry(
        hass, start, device, port):
    hub = await start(allowed_networks=LOCALHOST)
    result = await add(hass)

    assert (result["type"], result["title"]) == (FlowResultType.CREATE_ENTRY, f"Camera {MODEL}")
    entry = the_entry(hass)
    assert dict(entry.data) == {"serial": SERIAL, "user": USER, "password": PASSWORD}       # and no address
    assert (entry.unique_id, entry.state, entry.version) == (SERIAL, ConfigEntryState.LOADED, 1)

    assert device.logins == 1                                    # one login on the camera's own port
    here = await network.async_get_source_ip(hass, target_ip="127.0.0.1")
    assert register(device) == {"DeviceID": SERIAL, "Enable": True, "Servers": [{"Address": here, "Port": port}]}
    assert len(device.written) == 1                              # one write, and of nothing else:
    assert {key: value for key, value in device.table.items() if key != "RegisterServer"} == {
        key: value for key, value in FACTORY.items() if key != "RegisterServer"}

    assert len(device.dialled) == 1                              # the camera connected, and stays
    assert hub.listener.address(SERIAL) == "127.0.0.1"
    assert hass.states.get("sensor.imou_local_cameras").state == "1"
    assert "new_camera" not in hass.states.get("sensor.imou_local_cameras").attributes


async def test_the_new_camera_has_its_device_ready_for_the_name_and_area_page(hass, start, device):
    """Home Assistant's own closing page lists the devices of the entry just made: the device has
    to be there when the entry is. What that page does next is renaming the device."""
    await start(allowed_networks=LOCALHOST)
    result = await add(hass)
    entry = result["result"]
    made, = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert (made.name, made.manufacturer, made.serial_number) == (f"Camera {MODEL}", "Imou", SERIAL)
    assert (made.model, made.sw_version) == (MODEL, FIRMWARE)
    assert made.connections == {(dr.CONNECTION_NETWORK_MAC, MAC)}
    assert made.identifiers == {(DOMAIN, entry.entry_id)}        # not the serial: a camera can be replaced

    registry = er.async_get(hass)
    entities = {item.unique_id: item.entity_id for item in er.async_entries_for_device(registry, made.id)}
    slug = "camera_ipc_test"                                     # from the device's name, as Home Assistant makes them
    assert entities == {
        f"{entry.entry_id}_low": f"camera.{slug}_low", f"{entry.entry_id}_high": f"camera.{slug}_high",
        f"{entry.entry_id}_person": f"image.{slug}_person",
        f"{entry.entry_id}_presence": f"binary_sensor.{slug}_presence",
        f"{entry.entry_id}_online": f"binary_sensor.{slug}_online",
        f"{entry.entry_id}_ip": f"sensor.{slug}_ip",
    }
    assert hass.states.get(f"camera.{slug}_low").state == "idle"
    assert await hass.data["camera"].get_entity(f"camera.{slug}_low").stream_source() == (
        f"rtsp://{USER}:{PASSWORD}@127.0.0.1:554/cam/realmonitor?channel=1&subtype=1")

    area = ar.async_get(hass).async_create("Garage")
    dr.async_get(hass).async_update_device(made.id, name_by_user="Camera Back Garage", area_id=area.id)
    await hass.async_block_till_done()
    assert entry.title == "Camera Back Garage"                   # the list of cameras shows the name typed
    assert hass.states.get(f"camera.{slug}_low").name == "Camera Back Garage Low"
    assert list(hass.states.get("sensor.imou_local_cameras").attributes)[0] == "back_garage"


async def test_a_person_seen_by_an_added_camera_is_reported_with_its_device_and_its_name(hass, start, device):
    await start(allowed_networks=LOCALHOST)
    entry = (await add(hass))["result"]
    hass.config_entries.async_update_entry(entry, title="Camera Garage")
    await hass.async_block_till_done()
    made, = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    people, pictures = [], []
    hass.bus.async_listen("imou_local_event", lambda event: people.append(dict(event.data)))
    hass.bus.async_listen("imou_local_picture", lambda event: pictures.append(dict(event.data)))

    camera, = device.dialled
    await camera.event("SmartMotionHuman", "Start")
    await camera.picture(b"\xff\xd8\xff\xe0 a picture \xff\xd9")
    await until(hass, lambda: people and pictures)
    assert (people[0]["camera"], people[0]["deviceId"], people[0]["device_id"]) == ("garage", SERIAL, made.id)
    assert (pictures[0]["camera"], pictures[0]["device_id"], pictures[0]["entity_id"]) == (
        "garage", made.id, "image.camera_ipc_test_person")
    assert hass.states.get("binary_sensor.camera_ipc_test_presence").state == "on"


async def test_a_camera_that_holds_a_name_is_called_by_it(hass, start, device):
    """The IPC-C32S holds the name given in the Imou app; the IPC-C22S only its serial."""
    named = await device.another(serial=OTHER_SERIAL, name="SIDE_GATE")
    with patch.object(discovery, "PORT", named.search_port):
        await start(allowed_networks=LOCALHOST)
        result = await add(hass, OTHER_SERIAL)
    assert (result["type"], result["title"]) == (FlowResultType.CREATE_ENTRY, "Camera Side Gate")


async def test_the_serial_can_be_typed_in_small_letters_with_spaces_around(hass, start, device):
    await start(allowed_networks=LOCALHOST)
    result = await add(hass, f"  {SERIAL.lower()} ")
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert the_entry(hass).data["serial"] == SERIAL


async def test_a_serial_that_is_no_serial_is_not_even_looked_for(hass, start, device):
    await start(allowed_networks=LOCALHOST)
    result = await add(hass, "not a serial!")
    assert (result["type"], result["errors"]) == (FlowResultType.FORM, {"serial": "invalid_serial"})
    assert (device.searches, device.logins) == (0, 0)


async def test_no_camera_with_that_serial_says_so_and_touches_nothing(hass, start, device):
    await start(allowed_networks=LOCALHOST)
    result = await add(hass, OTHER_SERIAL)
    assert (result["type"], result["errors"]) == (FlowResultType.FORM, {"serial": "not_found"})
    assert result["description_placeholders"]["networks"] == "127.0.0.1/32"
    assert device.searches > 0 and device.logins == 0 and device.written == []
    assert hass.config_entries.async_entries(DOMAIN) == []


async def test_with_no_network_listed_the_message_says_where_it_looked(hass, start, device):
    await start()                                                # no allowed_networks, and nothing answers a broadcast
    result = await add(hass)
    assert (result["type"], result["errors"]) == (FlowResultType.FORM, {"serial": "not_found_nearby"})
    assert device.logins == 0


async def test_a_camera_found_by_broadcast_on_home_assistants_own_network(hass, start, device, monkeypatch):
    monkeypatch.setattr(network, "async_get_ipv4_broadcast_addresses",
                        AsyncMock(return_value={IPv4Address("127.0.0.1")}))
    await start()                                                # no allowed_networks: any address may connect
    assert (await add(hass))["type"] is FlowResultType.CREATE_ENTRY


async def test_a_camera_outside_allowed_networks_is_not_set_up(hass, start, device, monkeypatch):
    monkeypatch.setattr(network, "async_get_ipv4_broadcast_addresses",
                        AsyncMock(return_value={IPv4Address("127.0.0.1")}))
    await start(allowed_networks=["192.0.2.0/24"])
    result = await add(hass)
    assert (result["type"], result["errors"]) == (FlowResultType.FORM, {"base": "outside_allowed"})
    assert result["description_placeholders"] == {"address": "127.0.0.1", "networks": "192.0.2.0/24"}
    assert device.logins == 0 and device.written == []


async def test_a_wrong_password_is_tried_once_and_the_same_one_never_again(hass, start, device):
    await start(allowed_networks=LOCALHOST)
    result = await add(hass, password="a-typo")
    assert (result["type"], result["errors"]) == (FlowResultType.FORM, {"password": "wrong_login"})
    assert device.logins == 1 and device.written == [] and device.dialled == []
    assert hass.config_entries.async_entries(DOMAIN) == []

    result = await add(hass, password="a-typo")                  # typed again, in a new dialog
    assert result["errors"] == {"password": "already_refused"}
    assert device.logins == 1                                    # the camera never saw the second one

    assert (await add(hass))["type"] is FlowResultType.CREATE_ENTRY      # the right one goes through
    assert device.logins == 2


async def test_after_three_refused_logins_nothing_more_is_sent_to_the_camera(hass, start, device):
    await start(allowed_networks=LOCALHOST)
    for number in (1, 2, 3):
        assert (await add(hass, password=f"typo-{number}"))["errors"] == {"password": "wrong_login"}
    assert device.logins == 3
    result = await add(hass)                                     # even the right one waits now
    assert result["errors"] == {"base": "too_many_refusals"}
    assert result["description_placeholders"]["minutes"] == "30"
    assert device.logins == 3
    assert hass.config_entries.async_entries(DOMAIN) == []


async def test_the_refusals_are_forgotten_after_half_an_hour(hass, start, device, monkeypatch):
    hub = await start(allowed_networks=LOCALHOST)
    for number in (1, 2, 3):
        await add(hass, password=f"typo-{number}")
    monkeypatch.setattr(integration, "REFUSAL_WINDOW", 0.0)
    assert hub.refusal(SERIAL, USER, "typo-1") is None
    assert (await add(hass))["type"] is FlowResultType.CREATE_ENTRY


async def test_a_camera_that_is_already_set_up_is_not_added_twice(hass, cameras, start, device):
    await start(allowed_networks=LOCALHOST)
    result = await add(hass)
    assert (result["type"], result["errors"]) == (FlowResultType.FORM, {"serial": "already_configured"})
    assert result["description_placeholders"] == {"name": "Camera Porch"}
    assert (device.searches, device.logins) == (0, 0)
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1


async def test_a_device_that_reports_another_serial_after_the_login_is_left_alone(hass, start, device):
    other = await device.another(serial=OTHER_SERIAL, reports="0A00SOMETHINGELSE")
    with patch.object(discovery, "PORT", other.search_port):
        await start(allowed_networks=LOCALHOST)
        result = await add(hass, OTHER_SERIAL)
    assert (result["type"], result["errors"]) == (FlowResultType.FORM, {"serial": "other_camera"})
    assert other.written == [] and other.dialled == []


async def test_a_camera_that_refuses_the_setting_says_why(hass, start, device):
    stubborn = await device.another(serial=OTHER_SERIAL, takes_settings=False)
    with patch.object(discovery, "PORT", stubborn.search_port):
        await start(allowed_networks=LOCALHOST)
        result = await add(hass, OTHER_SERIAL)
    assert (result["type"], result["errors"]) == (FlowResultType.FORM, {"base": "camera_failed"})
    assert "refused the setting" in result["description_placeholders"]["reason"]
    assert hass.config_entries.async_entries(DOMAIN) == []
    assert hass.data[DOMAIN].listener.status() == {}             # and it is not waited for any more


async def test_a_camera_whose_port_does_not_answer_says_so(hass, start, device):
    await start(allowed_networks=LOCALHOST)
    device._server.close()                                       # it still answers the search
    await device._server.wait_closed()
    result = await add(hass)
    assert (result["type"], result["errors"]) == (FlowResultType.FORM, {"base": "no_answer"})
    assert result["description_placeholders"] == {"address": "127.0.0.1", "port": str(device.port)}


async def test_a_camera_that_takes_the_setting_and_never_connects_gets_no_entry(hass, start, device, monkeypatch):
    monkeypatch.setattr(config_flow, "CONNECT_WAIT", 0.3)
    silent = await device.another(serial=OTHER_SERIAL, dials=False)
    with patch.object(discovery, "PORT", silent.search_port):
        hub = await start(allowed_networks=LOCALHOST)
        result = await add(hass, OTHER_SERIAL)
        assert (result["type"], result["errors"]) == (FlowResultType.FORM, {"base": "no_connection"})
        assert result["description_placeholders"]["port"] == str(hub.listener.port)
        assert register(silent)["Enable"] is True                # the setting stays: the message says so
        assert hass.config_entries.async_entries(DOMAIN) == []
        assert hub.listener.status() == {}

        silent.dials = True                                      # it reaches Home Assistant now
        connecting = asyncio.create_task(silent.dial())          # as a camera does, by itself, every 8 s
        result = await add(hass, OTHER_SERIAL)
        await connecting
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert len(silent.written) == 1                              # the setting was right: not written again


async def test_home_assistant_with_no_address_to_give_the_camera_says_so(hass, start, device, monkeypatch):
    await start(allowed_networks=LOCALHOST)
    monkeypatch.setattr(network, "async_get_source_ip",
                        AsyncMock(side_effect=HomeAssistantError("No address to reach the camera from.")))
    result = await add(hass)
    assert (result["type"], result["errors"]) == (FlowResultType.FORM, {"base": "camera_failed"})
    assert result["description_placeholders"] == {"reason": "No address to reach the camera from"}
    assert device.logins == 0 and device.written == []          # the camera was found, and left as it is
    assert hass.config_entries.async_entries(DOMAIN) == []


async def test_add_device_says_when_the_integration_cannot_run(hass):
    with patch.object(config_flow, "async_setup_component", AsyncMock(return_value=False)):
        result = await add(hass)
    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "not_running")


async def test_the_password_is_in_no_log_line_and_no_state(hass, start, device, caplog):
    caplog.set_level("DEBUG")
    await start(allowed_networks=LOCALHOST)
    await add(hass, password="a-typo-nobody-should-read")
    await add(hass)
    assert PASSWORD not in caplog.text and "a-typo-nobody-should-read" not in caplog.text
    for state in hass.states.async_all():
        assert PASSWORD not in repr(state.as_dict()), state.entity_id


# ------------------------------------------------------------------ "Reconfigure"

@pytest.fixture
async def added(hass, start, device):
    """A camera added through the form, connected."""
    await start(allowed_networks=LOCALHOST)
    return (await add(hass))["result"]


async def test_reconfigure_shows_the_serial_and_the_user_and_never_the_password(hass, added):
    result = await start_reconfigure(hass, added)
    assert (result["type"], result["step_id"]) == (FlowResultType.FORM, "reconfigure")
    assert result["description_placeholders"] == {"name": f"Camera {MODEL}"}
    shown = {str(key): (key.description or {}).get("suggested_value") for key in result["data_schema"].schema}
    assert shown == {"serial": SERIAL, "user": USER, "password": None}
    assert PASSWORD not in repr(result)


async def test_reconfigure_with_nothing_changed_checks_the_camera_and_keeps_everything(hass, added, device):
    before = (dict(added.data), added.title, added.unique_id, len(device.written), len(device.dialled))
    result = await reconfigure(hass, added, SERIAL)
    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "reconfigure_successful")
    assert (dict(added.data), added.title, added.unique_id, len(device.written), len(device.dialled)) == before
    assert device.logins == 2                                    # the one of "Add device", and this one
    assert added.state is ConfigEntryState.LOADED


async def test_reconfigure_takes_a_new_password_once_the_camera_accepted_it(hass, added, device):
    device.password = "the-new-password"                         # changed in the Imou app
    result = await reconfigure(hass, added, SERIAL, password="the-new-password")
    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "reconfigure_successful")
    assert added.data["password"] == "the-new-password"
    source = await hass.data["camera"].get_entity("camera.camera_ipc_test_low").stream_source()
    assert source.startswith(f"rtsp://{USER}:the-new-password@127.0.0.1:554/")     # at once, no reconnection needed
    assert hass.states.get("camera.camera_ipc_test_low").state == "idle"


async def test_reconfigure_with_a_wrong_password_changes_nothing(hass, added, device):
    result = await reconfigure(hass, added, SERIAL, password="a-typo")
    assert (result["type"], result["errors"]) == (FlowResultType.FORM, {"password": "wrong_login"})
    assert added.data["password"] == PASSWORD
    source = await hass.data["camera"].get_entity("camera.camera_ipc_test_low").stream_source()
    assert f":{PASSWORD}@" in source
    assert hass.data[DOMAIN].listener.address(SERIAL) == "127.0.0.1"     # the camera stays connected


async def test_reconfigure_to_the_camera_that_replaced_it_keeps_the_device_and_its_entities(hass, added, device):
    registry = dr.async_get(hass)
    before, = dr.async_entries_for_config_entry(registry, added.entry_id)
    entities = sorted(item.entity_id for item in er.async_entries_for_device(er.async_get(hass), before.id))
    new = await device.another(serial=OTHER_SERIAL, password="its-own-password", mac="00:00:5e:00:53:77",
                               model="IPC-NEWER")
    with patch.object(discovery, "PORT", new.search_port):
        result = await reconfigure(hass, added, OTHER_SERIAL, password="its-own-password")
    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "reconfigure_successful")
    await until(hass, lambda: dr.async_get(hass).async_get(before.id).model == "IPC-NEWER")

    assert dict(added.data) == {"serial": OTHER_SERIAL, "user": USER, "password": "its-own-password"}
    assert added.unique_id == OTHER_SERIAL
    after, = dr.async_entries_for_config_entry(registry, added.entry_id)
    assert (after.id, after.serial_number) == (before.id, OTHER_SERIAL)
    assert after.connections == {(dr.CONNECTION_NETWORK_MAC, "00:00:5e:00:53:77")}
    assert sorted(item.entity_id for item in er.async_entries_for_device(er.async_get(hass), after.id)) == entities
    assert hass.states.get("camera.camera_ipc_test_low").state == "idle"

    assert register(new)["Enable"] is True and len(new.dialled) == 1
    assert register(device)["Enable"] is False                   # the old camera was told to stop connecting
    assert hass.data[DOMAIN].listener.address(SERIAL) is None
    assert hass.states.get("sensor.imou_local_cameras").state == "1"


async def test_reconfigure_to_the_serial_of_another_camera_that_is_set_up_is_refused(hass, added, device):
    other = MockConfigEntry(domain=DOMAIN, title="Camera Kitchen", unique_id=OTHER_SERIAL, version=1,
                            data={"serial": OTHER_SERIAL, "user": USER, "password": PASSWORD})
    other.add_to_hass(hass)
    result = await reconfigure(hass, added, OTHER_SERIAL)
    assert (result["type"], result["errors"]) == (FlowResultType.FORM, {"serial": "already_configured"})
    assert result["description_placeholders"] == {"name": "Camera Kitchen"}
    assert added.data["serial"] == SERIAL


async def test_reconfigure_brings_back_a_camera_whose_auto_register_was_turned_off(hass, added, device):
    register(device)["Enable"] = False                           # by someone, on the camera
    camera, = device.dialled
    await camera.hang_up()
    await until(hass, lambda: hass.data[DOMAIN].listener.address(SERIAL) is None)

    result = await reconfigure(hass, added, SERIAL)
    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "reconfigure_successful")
    assert register(device)["Enable"] is True
    assert hass.data[DOMAIN].listener.address(SERIAL) == "127.0.0.1"
    assert hass.states.get("binary_sensor.camera_ipc_test_online").state == "on"


async def test_a_renamed_camera_keeps_its_name_and_its_entities_through_reconfigure(hass, added, device):
    hass.config_entries.async_update_entry(added, title="Camera Garage")
    await hass.async_block_till_done()
    device.password = "the-new-password"
    result = await reconfigure(hass, added, SERIAL, password="the-new-password")
    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "reconfigure_successful")
    assert (added.title, added.unique_id) == ("Camera Garage", SERIAL)
    assert dict(added.data) == {"serial": SERIAL, "user": USER, "password": "the-new-password"}
    assert hass.states.get("camera.camera_ipc_test_low").state == "idle"
    assert list(hass.states.get("sensor.imou_local_cameras").attributes)[0] == "garage"


async def test_reconfigure_sets_up_an_entry_that_is_not_loaded(hass, start, device):
    await start(allowed_networks=LOCALHOST)
    entry = MockConfigEntry(domain=DOMAIN, title="Camera Shed", unique_id=SERIAL, version=1,
                            data={"serial": SERIAL, "user": USER, "password": "an-old-password"})
    entry.add_to_hass(hass)                                      # there, and not set up
    assert entry.state is ConfigEntryState.NOT_LOADED

    result = await reconfigure(hass, entry, SERIAL, password=PASSWORD)
    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "reconfigure_successful")
    await until(hass, lambda: entry.state is ConfigEntryState.LOADED)
    assert dict(entry.data) == {"serial": SERIAL, "user": USER, "password": PASSWORD}
    assert hass.states.get("camera.camera_shed_low").state == "idle"
