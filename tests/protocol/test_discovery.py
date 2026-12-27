"""The search for a camera by its serial number, against a stand-in on localhost
(../fake_device.py). No real camera, no Home Assistant.

    python3 -m unittest discover -s tests/protocol -t .
"""

import asyncio
import importlib
import json
import unittest

from ..fake_camera import FIRMWARE, MAC, MODEL, OTHER_SERIAL, SERIAL  # also makes the package
from ..fake_device import FakeDevice

discovery = importlib.import_module("imou_local.discovery")


class Packets(unittest.TestCase):
    def test_the_request_is_a_dhip_packet_with_the_search(self):
        request = discovery.request()
        self.assertEqual(request[4:8], b"DHIP")
        self.assertEqual(json.loads(request[32:])["method"], "DHDiscover.search")
        self.assertEqual(int.from_bytes(request[16:20], "little"), len(request) - 32)

    def test_an_answer_says_who_the_camera_is_and_where_it_answered_from(self):
        device = FakeDevice(serial=SERIAL.lower())
        device.port = 37777
        self.assertEqual(discovery.parse_reply(device.search_answer(), "192.0.2.7"), discovery.Found(
            serial=SERIAL, address="192.0.2.7", port=37777, model=MODEL, firmware=FIRMWARE, mac=MAC, name=None))

    def test_the_name_a_camera_holds_is_given_when_it_is_more_than_its_serial(self):
        device = FakeDevice(name="PORCH2")
        self.assertEqual(discovery.parse_reply(device.search_answer(), "192.0.2.7").name, "PORCH2")
        self.assertIsNone(discovery.parse_reply(FakeDevice(name=SERIAL.lower()).search_answer(), "192.0.2.7").name)

    def test_an_answer_with_little_in_it(self):
        data = b"\x20\x00\x00\x00DHIP" + b"\x00" * 24 + json.dumps(
            {"params": {"deviceInfo": {"SerialNo": "abc", "Port": "x", "DeviceType": 7}}}).encode()
        self.assertEqual(discovery.parse_reply(data, "192.0.2.7"),
                         discovery.Found(serial="ABC", address="192.0.2.7", port=37777))

    def test_our_own_request_and_garbage_are_not_answers(self):
        for data in (discovery.request(), b"\x00\x01garbage", b"{not json", b"[1, 2]",
                     b'{"params": {"deviceInfo": "x"}}', b'{"params": {"deviceInfo": {"SerialNo": " "}}}'):
            self.assertIsNone(discovery.parse_reply(data, "192.0.2.7"))


class Addresses(unittest.TestCase):
    def test_every_host_address_once(self):
        self.assertEqual(discovery.addresses_of(["192.0.2.0/30", "192.0.2.1/32", "192.0.2.0/30"]),
                         ["192.0.2.1", "192.0.2.2"])
        self.assertEqual(len(discovery.addresses_of(["198.51.100.0/24"])), 254)
        self.assertEqual(discovery.addresses_of([]), [])

    def test_a_network_that_is_too_large_is_refused(self):
        with self.assertRaisesRegex(ValueError, "too large"):
            discovery.addresses_of(["198.18.0.0/15"])
        with self.assertRaisesRegex(ValueError, "more than"):
            discovery.addresses_of(["198.18.0.0/21", "198.18.8.0/21", "198.18.16.0/21"])

    def test_an_ipv6_network_is_passed_over(self):
        self.assertEqual(discovery.addresses_of(["fd00::/120", "192.0.2.0/31"]), ["192.0.2.0", "192.0.2.1"])


class Search(unittest.IsolatedAsyncioTestCase):
    async def device(self, **options):
        device = await FakeDevice(**options).start()
        self.addAsyncCleanup(device.stop)
        return device

    async def test_a_camera_is_found_by_its_serial_without_waiting_out_the_time(self):
        device = await self.device()
        loop = asyncio.get_running_loop()
        started = loop.time()
        found = await discovery.search(["127.0.0.1"], serial=SERIAL.lower(), wait=5, port=device.search_port)
        self.assertLess(loop.time() - started, 1)
        self.assertEqual(found[SERIAL], discovery.Found(serial=SERIAL, address="127.0.0.1", port=device.port,
                                                        model=MODEL, firmware=FIRMWARE, mac=MAC, name=None))

    async def test_a_serial_nobody_has_takes_the_whole_time_and_shows_who_did_answer(self):
        device = await self.device()
        loop = asyncio.get_running_loop()
        started = loop.time()
        found = await discovery.search(["127.0.0.1"], serial=OTHER_SERIAL, wait=0.4, port=device.search_port)
        self.assertGreaterEqual(loop.time() - started, 0.35)
        self.assertEqual(set(found), {SERIAL})
        self.assertEqual(device.searches, discovery.SENDS)          # asked again: a request may get lost

    async def test_without_a_serial_everything_that_answers_is_collected(self):
        device = await self.device()
        found = await discovery.search(["127.0.0.1"], wait=0.3, port=device.search_port)
        self.assertEqual(set(found), {SERIAL})

    async def test_a_camera_that_is_off_is_not_found(self):
        device = await self.device(answers_search=False)
        self.assertEqual(await discovery.search(["127.0.0.1"], serial=SERIAL, wait=0.3, port=device.search_port), {})
        self.assertGreaterEqual(device.searches, 1)

    async def test_addresses_that_cannot_be_reached_do_not_stop_the_search(self):
        device = await self.device()
        found = await discovery.search(["0.0.0.0", "127.0.0.1", discovery.BROADCAST, "203.0.113.9"],
                                       serial=SERIAL, wait=2, port=device.search_port)
        self.assertIn(SERIAL, found)

    async def test_nothing_to_ask(self):
        self.assertEqual(await discovery.search([], serial=SERIAL, wait=0.1), {})


if __name__ == "__main__":
    unittest.main()
