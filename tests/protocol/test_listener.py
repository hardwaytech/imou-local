"""The listener against a stand-in camera on localhost (../fake_camera.py). No real camera, no
Home Assistant.

    python3 -m unittest discover -s tests/protocol -t .
"""

import asyncio
import json
import logging
import struct
import unittest

from ..fake_camera import (
    FIRMWARE,
    MAC,
    MODEL,
    OTHER_SERIAL,
    PASSWORD,
    RANDOM,
    REALM,
    SERIAL,
    SNAP_HANDLE,
    USER,
    WIRED_MAC,
    FakeCamera,
    dvrip,
    jpeg,
    listener,
)

Camera, Listener = listener.Camera, listener.Listener
logging.disable(logging.CRITICAL)      # the listener's own complaints are not the tests' output
HUMAN = {"event": "336700", "outputData": {}}


async def until(condition, seconds=3.0):
    """Wait for something that happens on the other side of a connection."""
    end = asyncio.get_running_loop().time() + seconds
    while not condition():
        if asyncio.get_running_loop().time() > end:
            raise AssertionError("it did not happen in time")
        await asyncio.sleep(0.01)


class ListenerCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.cameras = {SERIAL: Camera("porch", SERIAL, USER, PASSWORD)}
        self.asked = 0
        self.reports = []
        self.changes = 0
        self.dialled = []

    async def listen(self, **options):
        async def cameras():
            self.asked += 1
            return dict(self.cameras)

        options.setdefault("repeat", 60)
        options.setdefault("timeout", 1.0)
        self.listener = Listener(cameras, self.reports.append, **options)
        self.listener.on_change = self._change
        await self.listener.start(0, "127.0.0.1")
        self.addAsyncCleanup(self.listener.stop)
        return self.listener

    def _change(self):
        self.changes += 1

    async def dial(self, **options):
        camera = await FakeCamera(self.listener.port, **options).dial()
        self.dialled.append(camera)
        self.addAsyncCleanup(camera.hang_up)
        return camera

    async def connected(self, **options):
        camera = await self.dial(**options)
        await until(lambda: self.listener.status()["porch"]["connected"])
        return camera


class People(ListenerCase):
    async def test_a_person_on_the_ipc_c32s_is_reported_with_every_field(self):
        await self.listen()
        camera = await self.connected()
        await camera.event("Intelligent", "Start", HUMAN)
        await until(lambda: self.reports)
        self.assertEqual(self.reports, [{
            "msgType": "human", "deviceId": SERIAL, "camera": "porch", "code": "Intelligent",
            "action": "Start", "localTime": "20261226T203815", "source": "local"}])
        status = self.listener.status()["porch"]
        self.assertTrue(status["person"])
        self.assertIn("last_person", status)

    async def test_a_person_on_the_ipc_c22s(self):
        await self.listen()
        camera = await self.connected()
        await camera.event("SmartMotionHuman", "Start", {"Name": "IPC"})
        await until(lambda: self.reports)
        self.assertEqual((self.reports[0]["msgType"], self.reports[0]["code"]), ("human", "SmartMotionHuman"))

    async def test_motion_and_other_kinds_are_not_people(self):
        await self.listen()
        camera = await self.connected()
        await camera.event("VideoMotion", "Start", {"Name": "IPC"})
        await camera.event("Intelligent", "Start", {"event": "999999"})
        await camera.event("Intelligent", "Start", None)
        await camera.event("TimeChange", "Pulse")
        await camera.event("SmartMotionHuman", "Start")          # the one that counts, sent last
        await until(lambda: self.reports)
        self.assertEqual([report["code"] for report in self.reports], ["SmartMotionHuman"])

    async def test_a_person_who_stays_is_reported_again_until_the_stop(self):
        await self.listen(repeat=0.1)
        camera = await self.connected()
        await camera.event("Intelligent", "Start", HUMAN)
        await until(lambda: len(self.reports) >= 3)
        self.assertEqual([report["action"] for report in self.reports[:3]], ["Start", "Repeat", "Repeat"])
        self.assertEqual({report["msgType"] for report in self.reports}, {"human"})
        await camera.event("Intelligent", "Stop", HUMAN)
        await until(lambda: self.reports[-1]["action"] == "Stop")
        self.assertEqual(self.reports[-1]["msgType"], "humanStop")
        self.assertFalse(self.listener.status()["porch"]["person"])
        count = len(self.reports)
        await asyncio.sleep(0.35)
        self.assertEqual(len(self.reports), count)

    async def test_a_camera_that_hangs_up_stops_the_repeats(self):
        await self.listen(repeat=0.1)
        camera = await self.connected()
        await camera.event("SmartMotionHuman", "Start")
        await until(lambda: len(self.reports) >= 2)
        await camera.hang_up()
        await until(lambda: not self.listener.status()["porch"]["connected"])
        self.assertFalse(self.listener.status()["porch"]["person"])
        count = len(self.reports)
        await asyncio.sleep(0.35)
        self.assertEqual(len(self.reports), count)

    async def test_a_failing_report_does_not_end_the_connection(self):
        await self.listen()
        calls = []

        def broken(data):
            calls.append(data)
            raise RuntimeError("no")

        self.listener._on_person = broken
        camera = await self.connected()
        await camera.event("SmartMotionHuman", "Start")
        await until(lambda: calls)
        await camera.event("SmartMotionHuman", "Stop")
        await until(lambda: len(calls) == 2)
        self.assertTrue(self.listener.status()["porch"]["connected"])


class Pictures(ListenerCase):
    """The pictures a camera takes by itself at its events and sends after them."""

    async def listen(self, **options):
        await super().listen(**options)
        self.pictures = []
        self.listener.on_picture = lambda name, picture, event: self.pictures.append((name, picture, event))
        return self.listener

    async def test_a_camera_is_asked_for_its_pictures_of_people(self):
        await self.listen()
        camera = await self.connected()
        self.assertTrue(self.listener.status()["porch"]["pictures"])
        self.assertTrue(self.listener.sends_pictures("porch"))
        made, asked = [call for call in camera.calls if call["method"].startswith("snapManager.")]
        self.assertEqual((made["method"], made["params"]), ("snapManager.factory.instance", {"channel": 0}))
        self.assertEqual((asked["method"], asked["object"]), ("snapManager.attachFileProc", SNAP_HANDLE))
        self.assertEqual(asked["params"], {"proc": camera.session_id, "filter": {
            "Flags": ["Event"], "Events": ["Intelligent", "SmartMotionHuman"]}})
        self.assertLess(camera.requests.index("eventManager.attach"),
                        camera.requests.index("snapManager.factory.instance"))   # the events come first

    async def test_the_picture_of_a_person_arrives_whole_from_its_many_packets(self):
        await self.listen()
        camera = await self.connected()
        data = jpeg(size=100_000)                                    # four packets
        await camera.event("SmartMotionHuman", "Start")
        await camera.picture(data)
        await until(lambda: self.pictures)
        name, picture, event = self.pictures[0]
        self.assertEqual((name, picture.data, picture.info["Time"]), ("porch", data, "2026-12-26 20:38:15"))
        self.assertEqual((event["Code"], event["Action"]), ("SmartMotionHuman", "Start"))
        self.assertEqual([report["action"] for report in self.reports], ["Start"])

    async def test_an_event_between_the_packets_of_a_picture_is_not_lost_and_does_not_break_it(self):
        await self.listen()
        camera = await self.connected()
        data = jpeg(size=150_000)
        sending = asyncio.get_running_loop().create_task(camera.picture(data, pause=0.03))
        await asyncio.sleep(0.05)                                    # the picture is on its way
        await camera.event("SmartMotionHuman", "Start")
        await sending
        await until(lambda: self.pictures and self.reports)
        self.assertEqual(self.pictures[0][1].data, data)
        self.assertEqual(self.reports[0]["msgType"], "human")

    async def test_a_picture_of_plain_motion_or_of_a_person_leaving_is_dropped(self):
        await self.listen()
        camera = await self.connected()
        await camera.picture(jpeg(size=500), code="VideoMotion")
        await camera.picture(jpeg(size=600), action="Stop")
        await camera.picture(b"not a picture at all " * 20)
        await camera.picture(jpeg(size=700))                         # the one that counts, sent last
        await until(lambda: self.pictures)
        self.assertEqual([len(picture.data) for _name, picture, _event in self.pictures], [700])

    async def test_a_camera_that_refuses_its_pictures_is_served_all_the_same(self):
        await self.listen()
        camera = await self.connected(pictures=False)                # the IPC-C32S: "internal error"
        self.assertFalse(self.listener.status()["porch"]["pictures"])
        self.assertFalse(self.listener.sends_pictures("porch"))
        await camera.event("Intelligent", "Start", HUMAN)
        await until(lambda: self.reports)

    async def test_a_camera_whose_picture_service_is_silent_is_served_all_the_same(self):
        listener.FACTS_TIMEOUT, before = 0.2, listener.FACTS_TIMEOUT
        self.addCleanup(setattr, listener, "FACTS_TIMEOUT", before)
        await self.listen()
        camera = await self.connected(answer_pictures=False)
        self.assertFalse(self.listener.sends_pictures("porch"))
        self.assertEqual(self.listener.facts("porch")["model"], MODEL)    # what it did answer is kept
        await camera.event("SmartMotionHuman", "Start")
        await until(lambda: self.reports)

    async def test_a_camera_that_dropped_sends_no_pictures(self):
        await self.listen()
        camera = await self.connected()
        await camera.hang_up()
        await until(lambda: not self.listener.status()["porch"]["connected"])
        self.assertFalse(self.listener.sends_pictures("porch"))
        self.assertFalse(self.listener.sends_pictures("no_such_camera"))

    async def test_a_failing_receiver_of_pictures_does_not_end_the_connection(self):
        await self.listen()
        self.listener.on_picture = lambda *_: 1 / 0
        camera = await self.connected()
        await camera.picture(jpeg())
        await camera.event("SmartMotionHuman", "Start")
        await until(lambda: self.reports)
        self.assertTrue(self.listener.status()["porch"]["connected"])


class Snapshots(ListenerCase):
    """The picture a camera takes when it is asked to, over the connection it holds: what the
    cameras that send no pictures by themselves (IPC-C32S) are asked at each person."""

    async def test_a_camera_takes_a_picture_when_asked_over_its_connection(self):
        await self.listen()
        data = jpeg(640, 352, 16_000)
        camera = await self.connected(pictures=False, snapshot=data)
        self.assertEqual(await self.listener.snapshot("porch", 1.0), data)
        self.assertEqual(camera.snapshots, 1)

    async def test_a_picture_larger_than_a_packet_arrives_whole(self):
        await self.listen()
        data = jpeg(1920, 1080, 100_000)                             # four packets
        await self.connected(snapshot=data)
        self.assertEqual(await self.listener.snapshot("porch", 1.0), data)

    async def test_pictures_asked_at_the_same_time_are_taken_one_after_the_other(self):
        await self.listen()
        data = jpeg(640, 352, 16_000)
        camera = await self.connected(pictures=False, snapshot=data)
        both = await asyncio.gather(self.listener.snapshot("porch", 1.0), self.listener.snapshot("porch", 1.0))
        self.assertEqual(both, [data, data])
        self.assertEqual(await self.listener.snapshot("porch", 1.0), data)   # after the first two's empty packets
        self.assertEqual(camera.snapshots, 3)

    async def test_a_camera_that_sends_none_gives_none_and_stays_connected(self):
        await self.listen()
        camera = await self.connected(pictures=False)                # it does not answer the request
        self.assertIsNone(await self.listener.snapshot("porch", 0.1))
        self.assertEqual(camera.snapshots, 1)
        await camera.event("Intelligent", "Start", HUMAN)
        await until(lambda: self.reports)
        camera.snapshot = jpeg(640, 352, 9_000)                      # and the next one is not mixed up
        self.assertEqual(await self.listener.snapshot("porch", 1.0), camera.snapshot)

    async def test_what_is_not_a_whole_picture_gives_none_at_once(self):
        await self.listen()
        camera = await self.connected(pictures=False, snapshot=b"not a picture at all")
        self.assertIsNone(await self.listener.snapshot("porch", 5.0))
        camera.snapshot = jpeg(640, 352, 9_000)[:-2]                 # cut short: it never ends as a JPEG ends
        self.assertIsNone(await self.listener.snapshot("porch", 5.0))
        self.assertTrue(self.listener.status()["porch"]["connected"])

    async def test_an_event_that_comes_with_the_picture_is_not_lost(self):
        await self.listen()
        data = jpeg(640, 352, 16_000)
        camera = await self.connected(pictures=False, snapshot=data)
        asking = asyncio.get_running_loop().create_task(self.listener.snapshot("porch", 1.0))
        await camera.event("Intelligent", "Start", HUMAN)
        self.assertEqual(await asking, data)
        await until(lambda: self.reports)

    async def test_a_camera_that_is_not_connected_gives_none(self):
        await self.listen()
        self.assertIsNone(await self.listener.snapshot("porch", 0.1))
        self.assertIsNone(await self.listener.snapshot("no_such_camera", 0.1))
        camera = await self.connected(snapshot=jpeg())
        await camera.hang_up()
        await until(lambda: not self.listener.status()["porch"]["connected"])
        self.assertIsNone(await self.listener.snapshot("porch", 0.1))

    async def test_a_camera_that_hangs_up_while_asked_gives_none(self):
        await self.listen()
        camera = await self.connected(pictures=False)
        asking = asyncio.get_running_loop().create_task(self.listener.snapshot("porch", 5.0))
        await until(lambda: camera.snapshots)
        await camera.hang_up()
        self.assertIsNone(await asyncio.wait_for(asking, 2.0))


class WhoMayConnect(ListenerCase):
    async def test_the_status_lists_every_camera_before_any_connects(self):
        self.cameras[OTHER_SERIAL] = Camera("kitchen", OTHER_SERIAL, USER, PASSWORD)
        await self.listen()
        self.assertEqual(self.listener.status(), {"kitchen": {"connected": False}, "porch": {"connected": False}})
        self.assertEqual(self.listener.connected(), 0)
        await self.connected()
        self.assertEqual(self.listener.connected(), 1)
        status = self.listener.status()["porch"]
        self.assertEqual((status["connected"], status["address"], status["person"]), (True, "127.0.0.1", False))
        self.assertIn("since", status)
        self.assertGreaterEqual(self.changes, 1)

    async def test_a_device_id_that_is_no_camera_is_turned_away_without_a_login(self):
        await self.listen()
        camera = await self.dial(device_id="none")
        await asyncio.wait_for(camera.closed.wait(), 3)
        self.assertEqual((camera.logins, camera.requests), (0, []))
        self.assertFalse(self.listener.status()["porch"]["connected"])

    async def test_the_device_id_is_matched_whatever_its_case(self):
        await self.listen()
        await self.connected(device_id=SERIAL.lower())

    async def test_a_refused_login_is_not_tried_again_until_the_password_changes(self):
        self.cameras[SERIAL] = Camera("porch", SERIAL, USER, "a-wrong-password")
        await self.listen()
        first = await self.dial()
        await asyncio.wait_for(first.closed.wait(), 3)
        self.assertEqual((first.logins, first.accepted), (1, False))

        second = await self.dial()                      # the camera dials again 8 seconds later
        await asyncio.wait_for(second.closed.wait(), 3)
        self.assertEqual(second.logins, 0)

        self.cameras[SERIAL] = Camera("porch", SERIAL, USER, PASSWORD)
        third = await self.connected()
        self.assertEqual((third.logins, third.accepted), (1, True))

    async def test_a_camera_that_reports_another_serial_is_turned_away(self):
        await self.listen()
        camera = await self.dial(serial=OTHER_SERIAL)
        await asyncio.wait_for(camera.closed.wait(), 3)
        self.assertNotIn("eventManager.attach", camera.requests)
        self.assertFalse(self.listener.status()["porch"]["connected"])

    async def test_a_connection_from_outside_the_allowed_networks_is_turned_away(self):
        await self.listen(allowed_networks=["198.51.100.0/24"])
        camera = await self.dial()
        await asyncio.wait_for(camera.closed.wait(), 3)
        self.assertEqual(camera.logins, 0)

    async def test_a_connection_from_inside_the_allowed_networks_is_served(self):
        await self.listen(allowed_networks=["198.51.100.0/24", "127.0.0.0/8"])
        await self.connected()

    async def test_something_that_is_not_a_camera_is_dropped(self):
        await self.listen(timeout=0.3)
        silent = await self.dial(hello=False)           # connects and says nothing
        await asyncio.wait_for(silent.closed.wait(), 3)
        reader, writer = await asyncio.open_connection("127.0.0.1", self.listener.port)
        writer.write(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n" + b"\x00" * 16)
        await writer.drain()
        self.assertEqual(await asyncio.wait_for(reader.read(), 3), b"")
        writer.close()
        await writer.wait_closed()
        self.assertEqual(self.reports, [])

    async def test_the_cameras_are_asked_again_at_every_connection(self):
        await self.listen()
        asked = self.asked
        self.cameras[OTHER_SERIAL] = Camera("kitchen", OTHER_SERIAL, USER, PASSWORD)   # added on the integration's page
        await self.dial(device_id=OTHER_SERIAL, serial=OTHER_SERIAL)
        await until(lambda: self.listener.status().get("kitchen", {}).get("connected"))
        self.assertGreater(self.asked, asked)


class Connections(ListenerCase):
    async def test_a_second_connection_of_a_camera_replaces_the_first(self):
        await self.listen()
        first = await self.connected()
        second = await self.dial()
        await asyncio.wait_for(second.attached.wait(), 3)
        await asyncio.wait_for(first.closed.wait(), 3)
        self.assertTrue(self.listener.status()["porch"]["connected"])
        await second.event("SmartMotionHuman", "Start")
        await until(lambda: self.reports)
        await second.hang_up()
        await until(lambda: not self.listener.status()["porch"]["connected"])

    async def test_keep_alives_are_sent_and_an_answering_camera_stays(self):
        await self.listen(keepalive=0.05, silence=0.4)
        camera = await self.connected()
        await asyncio.sleep(0.9)
        self.assertGreater(camera.requests.count("global.keepAlive"), 3)
        self.assertTrue(self.listener.status()["porch"]["connected"])

    async def test_a_camera_that_went_silent_is_dropped(self):
        await self.listen(keepalive=0.05, silence=0.3)
        camera = await self.connected(answer_keepalive=False)
        await asyncio.wait_for(camera.closed.wait(), 3)
        await until(lambda: not self.listener.status()["porch"]["connected"])

    async def test_stopping_closes_the_cameras_connections(self):
        await self.listen()
        camera = await self.connected()
        await self.listener.stop()
        await asyncio.wait_for(camera.closed.wait(), 3)
        with self.assertRaises(OSError):
            await asyncio.open_connection("127.0.0.1", self.listener.port)


class WhereAndWhatTheCameraIs(ListenerCase):
    """What the video entities need: the camera's address, a login it accepted, what it is."""

    async def test_a_camera_that_never_connected_cannot_be_reached(self):
        await self.listen()
        self.assertEqual(self.listener.names(), ["porch"])
        self.assertEqual(self.listener.camera("porch").serial, SERIAL)
        self.assertIsNone(self.listener.camera("nowhere"))
        self.assertIsNone(self.listener.access("porch"))
        self.assertIsNone(self.listener.access("porch", grace=3600))
        self.assertIsNone(self.listener.access("nowhere"))
        self.assertEqual(self.listener.facts("porch"), {})

    async def test_a_connected_camera_is_reached_where_it_dialled_from_with_the_login_it_accepted(self):
        await self.listen()
        await self.connected()
        address, login = self.listener.access("porch")
        self.assertEqual((address, login.user, login.password), ("127.0.0.1", USER, PASSWORD))

    async def test_a_password_changed_in_its_entry_is_not_handed_out_before_the_camera_accepted_it(self):
        await self.listen()
        await self.connected()
        self.cameras[SERIAL] = Camera("porch", SERIAL, USER, "a-typo")
        await self.listener.refresh()
        self.assertEqual(self.listener.camera("porch").password, "a-typo")
        self.assertEqual(self.listener.access("porch")[1].password, PASSWORD)

    async def test_a_camera_that_dropped_is_still_reached_for_the_grace_only(self):
        await self.listen()
        camera = await self.connected()
        await camera.hang_up()
        await until(lambda: not self.listener.status()["porch"]["connected"])
        self.assertIsNone(self.listener.access("porch"))
        self.assertEqual(self.listener.access("porch", grace=60)[0], "127.0.0.1")
        await asyncio.sleep(0.05)
        self.assertIsNone(self.listener.access("porch", grace=0.01))
        await self.connected()
        self.assertIsNotNone(self.listener.access("porch"))

    async def test_a_camera_that_is_no_longer_set_up_is_not_reached_any_more(self):
        await self.listen()
        await self.connected()
        self.cameras.clear()
        await self.listener.refresh()
        self.assertEqual(self.listener.names(), [])
        self.assertIsNone(self.listener.access("porch", grace=60))

    async def test_the_camera_says_its_model_firmware_and_the_mac_of_the_card_in_use(self):
        await self.listen()
        camera = await self.connected()
        self.assertEqual(self.listener.facts("porch"), {"model": MODEL, "firmware": FIRMWARE, "mac": MAC})
        self.assertNotIn(MAC, repr(self.listener.status()))          # the sensor's attributes stay as they were
        self.assertLess(camera.requests.index("eventManager.attach"),
                        camera.requests.index("magicBox.getDeviceType"))   # the events are not kept waiting

    async def test_a_camera_that_says_nothing_about_itself_is_served_all_the_same(self):
        listener.FACTS_TIMEOUT, before = 0.2, listener.FACTS_TIMEOUT
        self.addCleanup(setattr, listener, "FACTS_TIMEOUT", before)
        await self.listen()
        camera = await self.connected(answer_facts=False)
        self.assertEqual(self.listener.facts("porch"), {})
        await camera.event("SmartMotionHuman", "Start")
        await until(lambda: self.reports)

    async def test_a_person_seen_while_the_camera_is_asked_what_it_is_is_not_lost(self):
        listener.FACTS_TIMEOUT, before = 0.3, listener.FACTS_TIMEOUT
        self.addCleanup(setattr, listener, "FACTS_TIMEOUT", before)
        await self.listen()
        camera = await self.dial(answer_facts=False)
        await camera.attached.wait()
        await camera.event("SmartMotionHuman", "Start")              # before the questions time out
        await until(lambda: self.reports)
        self.assertEqual(self.reports[0]["action"], "Start")

    def test_what_the_answers_say(self):
        facts_of = listener.facts_of
        ok = lambda params: {"result": True, "params": params}
        cards = ok({"netInterface": [{"ConnStatus": "Disconn", "PhysicalAddress": WIRED_MAC},
                                     {"ConnStatus": "Connected", "PhysicalAddress": "00-00-5E-00-53-01"}]})
        self.assertEqual(facts_of(ok({"type": " IPC-X "}), ok({"version": {"Version": "1.2.R"}}), cards),
                         {"model": "IPC-X", "firmware": "1.2.R", "mac": MAC})
        only_wired = ok({"netInterface": [{"ConnStatus": "Disconn", "PhysicalAddress": WIRED_MAC}]})
        self.assertEqual(facts_of(None, None, only_wired), {"mac": WIRED_MAC})
        for nothing in (None, {}, {"result": False, "error": {"code": 268632064}}, ok(None), ok([]), ok({"type": 7}),
                        ok({"version": "1.2"}), ok({"netInterface": "eth0"}),
                        ok({"netInterface": [{"PhysicalAddress": "not-a-mac"}, {"PhysicalAddress": "00:00:00:00:00:00"}, 5]})):
            self.assertEqual(facts_of(nothing, nothing, nothing), {})


class Times(unittest.TestCase):
    def test_the_time_of_an_event_is_the_cameras_own_else_ours(self):
        self.assertEqual(listener.local_time({"Data": {"LocaleTime": "2026-12-26 20:38:15"}}), "20261226T203815")
        self.assertRegex(listener.local_time({"Data": {"LocaleTime": "?"}}), r"^\d{8}T\d{6}$")
        self.assertRegex(listener.local_time(None), r"^\d{8}T\d{6}$")


class Protocol(unittest.IsolatedAsyncioTestCase):
    def test_the_login_hash(self):
        """The value the code that logged in to both models makes for this input: it must stay."""
        self.assertEqual(dvrip.login_token(USER, PASSWORD, REALM, RANDOM),
                         "E90DFA9A71BE1DE476EA1D2B3BE81D061C8B896D0150E86733589ED9F6BDE08B")

    def test_the_challenge(self):
        self.assertEqual(dvrip.parse_challenge(b"Realm:Login to 1AB2\r\nRandom:77\r\n\r\n"), ("Login to 1AB2", "77"))
        with self.assertRaises(dvrip.ProtocolError):
            dvrip.parse_challenge(b"Realm:Login to 1AB2\r\n")

    def test_the_packets(self):
        self.assertEqual(len(dvrip.challenge_request()), 32)
        login = dvrip.login_request("admin", "ABC")
        self.assertEqual((login[0], struct.unpack("<I", login[4:8])[0], login[32:]), (0xA0, 10, b"admin&&ABC"))
        frame = dvrip.rpc_frame(0x11223344, 0x200, "global.keepAlive", {"timeout": 60})
        body = frame[32:]
        self.assertEqual((frame[0], struct.unpack("<I", frame[4:8])[0], struct.unpack("<I", frame[8:12])[0],
                          struct.unpack("<I", frame[16:20])[0], struct.unpack("<I", frame[24:28])[0]),
                         (0xF6, len(body), 0x200, len(body), 0x11223344))
        self.assertTrue(body.endswith(b"\n\x00"))
        hello = dvrip.hello_packet("0A00TEST00CAM01")
        self.assertEqual((len(hello), hello[:4]), (96, b"\xb4\x00\x00\x78"))
        asked = dvrip.snapshot_request()
        self.assertEqual((len(asked), asked[0], struct.unpack("<I", asked[4:8])[0], asked[28]), (72, 0x11, 40, 0x0A))
        self.assertEqual({index: byte for index, byte in enumerate(asked) if byte and index not in (0, 4, 28)},
                         {32 + 24: 1})                               # channel 0, one picture, nothing else

    async def test_an_answer_that_comes_in_two_packets(self):
        got = {}

        async def camera(reader, writer):
            header = await reader.readexactly(32)
            await reader.readexactly(struct.unpack("<I", header[4:8])[0])
            request_id = struct.unpack("<I", header[8:12])[0]
            body = b'{"id":%d,"params":{"table":{"long":"%s"}},"result":true}\n\x00' % (request_id, b"x" * 300)
            for part in (body[:150], body[150:]):
                head = bytearray(32)
                head[0] = 0xF6
                struct.pack_into("<I", head, 4, len(part))
                struct.pack_into("<I", head, 8, request_id)
                struct.pack_into("<I", head, 16, len(body))
                writer.write(bytes(head) + part)
                await writer.drain()
                await asyncio.sleep(0.05)
            got["served"] = True
            await reader.read()                    # until the client hangs up
            writer.close()
            await writer.wait_closed()

        server = await asyncio.start_server(camera, "127.0.0.1", 0)
        reader, writer = await asyncio.open_connection("127.0.0.1", server.sockets[0].getsockname()[1])
        session = dvrip.Session(reader, writer, timeout=2)
        session.start()
        answer = await session.call("configManager.getConfig", {"name": "DVRIP"})
        self.assertEqual(len(answer["params"]["table"]["long"]), 300)
        await session.close()
        server.close()
        await server.wait_closed()

    def test_a_request_can_name_the_handle_a_service_gave(self):
        read = lambda frame: json.loads(frame[32:].rstrip(b"\x00\n"))
        self.assertEqual(read(dvrip.rpc_frame(7, 512, "snapManager.attachFileProc", {"proc": 7}, 99))["object"], 99)
        self.assertNotIn("object", read(dvrip.rpc_frame(7, 512, "global.keepAlive", None)))

    async def test_a_message_that_claims_to_be_huge_ends_the_connection(self):
        async def camera(reader, writer):
            head = bytearray(32)
            head[0] = 0xF6
            struct.pack_into("<I", head, 4, 4)
            struct.pack_into("<I", head, 16, 300)
            struct.pack_into("<I", head, 20, dvrip.MAX_MESSAGE)       # a file nobody would keep in memory
            writer.write(bytes(head) + b"{}\n\x00")
            await writer.drain()
            await reader.read()
            writer.close()

        server = await asyncio.start_server(camera, "127.0.0.1", 0)
        reader, writer = await asyncio.open_connection("127.0.0.1", server.sockets[0].getsockname()[1])
        session = dvrip.Session(reader, writer, timeout=2)
        session.start()
        await asyncio.wait_for(session.closed.wait(), 2)
        self.assertIsNone(await session.events.get())                 # whoever waits for an event is told
        await session.close()
        server.close()
        await server.wait_closed()

    async def test_a_call_on_a_connection_that_closes_fails_at_once(self):
        async def camera(reader, writer):
            await reader.readexactly(32)
            writer.close()
            await writer.wait_closed()

        server = await asyncio.start_server(camera, "127.0.0.1", 0)
        reader, writer = await asyncio.open_connection("127.0.0.1", server.sockets[0].getsockname()[1])
        session = dvrip.Session(reader, writer, timeout=5)
        session.start()
        with self.assertRaises(ConnectionError):
            await session.call("magicBox.getSerialNo")
        self.assertIsNone(await asyncio.wait_for(session.events.get(), 1))
        await session.close()
        server.close()
        await server.wait_closed()


class KnownByAKeyCalledByAName(ListenerCase):
    """A camera added on the integration's page is known by its entry (the key), which never
    changes, and called by its name, which follows a rename."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.cameras = {SERIAL: Camera("garage", SERIAL, USER, PASSWORD, key="entry-1")}

    async def garage(self, **options):
        camera = await self.dial(**options)
        await until(lambda: self.listener.state("entry-1").get("connected"))
        return camera

    async def test_without_a_key_the_name_is_the_key(self):
        self.assertEqual(Camera("porch", SERIAL, USER, PASSWORD).key, "porch")
        self.assertNotIn(PASSWORD, repr(Camera("porch", SERIAL, USER, PASSWORD, key="entry-1")))

    async def test_it_is_asked_for_by_its_key_and_shown_under_its_name(self):
        await self.listen()
        await self.garage()
        self.assertEqual(self.listener.camera("entry-1").name, "garage")
        self.assertIsNone(self.listener.camera("garage"))
        self.assertEqual(self.listener.access("entry-1")[0], "127.0.0.1")
        self.assertEqual(self.listener.facts("entry-1")["model"], MODEL)
        self.assertTrue(self.listener.sends_pictures("entry-1"))
        self.assertEqual(list(self.listener.status()), ["garage"])
        self.assertEqual(self.listener.by_serial(SERIAL).key, "entry-1")
        self.assertEqual(self.listener.address(SERIAL), "127.0.0.1")
        self.assertEqual(self.listener.state("no-such-entry"), {"connected": False})

    async def test_a_rename_while_it_is_connected_shows_in_its_next_report(self):
        await self.listen()
        camera = await self.garage()
        self.cameras[SERIAL] = Camera("garage_back", SERIAL, USER, PASSWORD, key="entry-1")
        await self.listener.refresh()
        await camera.event("SmartMotionHuman", "Start")
        await until(lambda: self.reports)
        self.assertEqual((self.reports[0]["camera"], self.reports[0]["deviceId"]), ("garage_back", SERIAL))
        self.assertEqual(list(self.listener.status()), ["garage_back"])
        self.assertTrue(self.listener.status()["garage_back"]["connected"])

    async def test_its_picture_is_handed_on_under_the_key_it_has_now(self):
        pictures = []
        await self.listen()
        self.listener.on_picture = lambda key, picture, event: pictures.append(key)
        camera = await self.garage()
        self.cameras[SERIAL] = Camera("garage", SERIAL, USER, PASSWORD, key="entry-2")    # as after "Add device"
        await self.listener.refresh()
        await camera.picture(jpeg())
        await until(lambda: pictures)
        self.assertEqual(pictures, ["entry-2"])

    async def test_dropping_a_camera_ends_its_connection_and_forgets_it(self):
        await self.listen()
        camera = await self.garage()
        self.cameras.clear()
        await self.listener.refresh()
        changes = self.changes
        await self.listener.drop(SERIAL)
        await asyncio.wait_for(camera.closed.wait(), 3)
        self.assertEqual(self.listener.status(), {})
        self.assertIsNone(self.listener.live(SERIAL))
        self.assertIsNone(self.listener.address(SERIAL))
        self.assertGreater(self.changes, changes)
        await asyncio.sleep(0.05)                                    # the end of its handler changes nothing more
        self.assertEqual(self.listener.connected(), 0)
        await self.listener.drop(SERIAL)                             # twice is fine

    async def test_a_dropped_camera_that_dials_again_is_turned_away(self):
        await self.listen()
        await self.garage()
        self.cameras.clear()
        await self.listener.drop(SERIAL)
        again = await self.dial()
        await asyncio.wait_for(again.closed.wait(), 3)
        self.assertEqual(again.logins, 0)

    async def test_something_can_be_asked_over_the_connection_a_camera_holds(self):
        await self.listen()
        await self.garage()
        answer = await self.listener.live(SERIAL).call("magicBox.getSerialNo")
        self.assertEqual(answer["params"]["sn"], SERIAL)
        self.assertIsNone(self.listener.live(OTHER_SERIAL))

    async def test_a_login_accepted_elsewhere_is_used_for_the_video_at_once(self):
        await self.listen()
        await self.garage()
        new = Camera("garage", SERIAL, USER, "changed-on-the-camera", key="entry-1")
        self.listener.accepted(new)
        self.assertEqual(self.listener.access("entry-1")[1].password, "changed-on-the-camera")

    async def test_a_login_accepted_elsewhere_gives_no_access_to_a_camera_that_never_connected(self):
        await self.listen()
        self.listener.accepted(Camera("garage", SERIAL, USER, PASSWORD, key="entry-1"))
        self.assertIsNone(self.listener.access("entry-1", grace=60))

    async def test_a_login_accepted_elsewhere_clears_the_one_that_was_refused(self):
        self.cameras[SERIAL] = Camera("garage", SERIAL, USER, "a-wrong-password", key="entry-1")
        await self.listen()
        refused = await self.dial()
        await asyncio.wait_for(refused.closed.wait(), 3)
        self.assertEqual(self.listener.refused(SERIAL), self.cameras[SERIAL].fingerprint())
        self.assertEqual(listener.fingerprint(USER, "a-wrong-password"), self.cameras[SERIAL].fingerprint())
        self.cameras[SERIAL] = Camera("garage", SERIAL, USER, PASSWORD, key="entry-1")
        self.listener.accepted(self.cameras[SERIAL])
        self.assertIsNone(self.listener.refused(SERIAL))

    async def test_allows_says_whether_an_address_may_connect(self):
        await self.listen(allowed_networks=["192.0.2.0/24"])
        self.assertTrue(self.listener.allows("192.0.2.34"))
        self.assertFalse(self.listener.allows("127.0.0.1"))
        self.assertFalse(self.listener.allows("not an address"))
        self.assertTrue(Listener(None, None).allows("127.0.0.1"))    # no network named: any


if __name__ == "__main__":
    unittest.main()
