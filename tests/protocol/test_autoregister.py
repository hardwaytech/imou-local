"""The cameras' auto-register setting, against a stand-in camera on localhost
(../fake_device.py). No real camera, no Home Assistant.

    python3 -m unittest discover -s tests/protocol -t .
"""

import asyncio
import importlib
import unittest

from ..fake_camera import OTHER_SERIAL, PASSWORD, SERIAL, USER  # also makes the package
from ..fake_device import FACTORY, FakeDevice

autoregister = importlib.import_module("imou_local.autoregister")
OFF = "off  0.0.0.0:7000  states no id"
ON = "on   192.0.2.10:{port}  states its serial"


async def until(condition, seconds=3.0):
    end = asyncio.get_running_loop().time() + seconds
    while not condition():
        if asyncio.get_running_loop().time() > end:
            raise AssertionError("it did not happen in time")
        await asyncio.sleep(0.01)


class Setting(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.arrived = []          # the DeviceIDs stated on the port the cameras are sent to

        async def arrived(reader, writer):
            hello = await reader.readexactly(96)
            self.arrived.append(hello[32:].split(b"\x00", 1)[0].decode())
            writer.close()

        server = await asyncio.start_server(arrived, "127.0.0.1", 0)
        self.addAsyncCleanup(self._close, server)
        self.home = server.sockets[0].getsockname()[1]

    @staticmethod
    async def _close(server):
        server.close()
        await server.wait_closed()

    async def device(self, **options):
        device = await FakeDevice(**options).start()
        self.addAsyncCleanup(device.stop)
        return device

    def login(self, device, **changed):
        return autoregister.logged_in("127.0.0.1", **{"serial": SERIAL, "user": USER, "password": PASSWORD, **changed},
                                      camera_port=device.port, timeout=2)

    async def test_on_sets_the_three_values_and_the_camera_connects(self):
        device = await self.device()
        async with self.login(device) as session:
            before, after = await autoregister.apply(session, "on", SERIAL, "192.0.2.10", self.home)
        self.assertEqual((before, after), (OFF, ON.format(port=self.home)))
        self.assertEqual(device.table["RegisterServer"], {
            "DeviceID": SERIAL, "Enable": True, "Servers": [{"Address": "192.0.2.10", "Port": self.home}]})
        self.assertEqual({k: v for k, v in device.table.items() if k != "RegisterServer"},
                         {k: v for k, v in FACTORY.items() if k != "RegisterServer"})
        self.assertEqual((device.logins, len(device.written)), (1, 1))
        self.assertEqual(device.sessions[0].requests[-1], "global.logout")
        await until(lambda: self.arrived)
        self.assertEqual(self.arrived, [SERIAL])

    async def test_a_setting_that_is_already_so_is_not_written(self):
        device = await self.device()
        async with self.login(device) as session:
            await autoregister.apply(session, "on", SERIAL, "192.0.2.10", self.home)
            again = await autoregister.apply(session, "on", SERIAL, "192.0.2.10", self.home)
            shown = await autoregister.apply(session, "show", SERIAL)
        self.assertEqual(again, (ON.format(port=self.home), None))
        self.assertEqual(shown, (ON.format(port=self.home), None))
        self.assertEqual(len(device.written), 1)

    async def test_off_only_turns_it_off(self):
        device = await self.device()
        async with self.login(device) as session:
            await autoregister.apply(session, "on", SERIAL, "192.0.2.10", self.home)
            _, after = await autoregister.apply(session, "off", SERIAL)
        self.assertEqual(after, f"off  192.0.2.10:{self.home}  states its serial")
        self.assertEqual(device.table["RegisterServer"], {
            "DeviceID": SERIAL, "Enable": False, "Servers": [{"Address": "192.0.2.10", "Port": self.home}]})

    async def test_a_refused_login_is_one_attempt_and_changes_nothing(self):
        device = await self.device()
        with self.assertRaises(autoregister.WrongLogin):
            async with self.login(device, password="not-the-password"):
                self.fail("a refused login gives no session")
        with self.assertRaises(autoregister.WrongLogin):
            async with self.login(device, user="operator"):
                self.fail("a refused login gives no session")
        self.assertEqual((device.logins, device.written), (2, []))
        self.assertEqual([session.requests for session in device.sessions], [[], []])

    async def test_another_camera_at_that_address_is_left_alone(self):
        device = await self.device()
        with self.assertRaises(autoregister.OtherCamera):
            async with self.login(device, serial=OTHER_SERIAL):
                self.fail("another camera gives no session")
        self.assertEqual(device.written, [])
        self.assertEqual(device.sessions[0].requests, ["magicBox.getSerialNo", "global.logout"])

    async def test_a_host_name_is_refused_by_the_camera_and_nothing_changes(self):
        device = await self.device()
        with self.assertRaisesRegex(autoregister.SettingRefused, "code 268959743"):
            async with self.login(device) as session:
                await autoregister.apply(session, "on", SERIAL, "homeassistant.example", self.home)
        self.assertEqual((device.table, device.written), (FACTORY, []))
        self.assertEqual(device.sessions[0].requests[-1], "global.logout")       # said goodbye all the same

    async def test_nothing_listens(self):
        device = await self.device()
        port = device.port
        await device.unplug()
        with self.assertRaises(autoregister.NoAnswer):
            async with autoregister.logged_in("127.0.0.1", SERIAL, USER, PASSWORD, camera_port=port, timeout=2):
                self.fail("nothing answered")

    async def test_a_camera_that_goes_silent_on_the_way_is_a_refusal_not_a_crash(self):
        device = await self.device()
        with self.assertRaisesRegex(autoregister.Refused, "the connection failed"):
            async with self.login(device) as session:
                await device.sessions[0].hang_up()
                await autoregister.apply(session, "on", SERIAL, "192.0.2.10", self.home)
        self.assertEqual(device.written, [])

    async def test_every_refusal_is_a_refused(self):
        for kind in (autoregister.NoAnswer, autoregister.WrongLogin, autoregister.OtherCamera,
                     autoregister.SettingRefused):
            self.assertTrue(issubclass(kind, autoregister.Refused))


if __name__ == "__main__":
    unittest.main()
