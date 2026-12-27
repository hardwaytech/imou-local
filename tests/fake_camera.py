"""A stand-in camera for the tests: it dials in as a camera with auto-register does, answers
the login and the requests the listener makes, and sends the events a test tells it to.

It checks the login the way a camera does (the hash made from its own challenge), so a test
with a wrong password is refused without the password ever being on the wire.

Everything about it is made up: its serial numbers, its login, its model, its firmware and its
MAC addresses, which are from the range kept for documentation.
"""

import asyncio
import importlib
import json
import os
import struct
import sys
import types

HERE = os.path.dirname(os.path.abspath(__file__))
COMPONENT = os.path.join(os.path.dirname(HERE), "custom_components", "imou_local")

# The integration's package without its __init__.py, which needs Home Assistant: dvrip.py,
# listener.py, discovery.py and autoregister.py need none of it, and import each other as
# members of the package. This is what lets tests/protocol run with Python alone.
if "imou_local" not in sys.modules:
    package = types.ModuleType("imou_local")
    package.__path__ = [COMPONENT]
    sys.modules["imou_local"] = package
dvrip = importlib.import_module("imou_local.dvrip")
listener = importlib.import_module("imou_local.listener")

SERIAL = "0A00TEST00CAM01"
OTHER_SERIAL = "0A00TEST00CAM02"
USER = "admin"
PASSWORD = "made-up-password-1"
REALM = "Login to 1AB2C3D456789012"
RANDOM = "1234567890"
MODEL = "IPC-TEST"
FIRMWARE = "9.900.0000000.1.R"
MAC = "00:00:5e:00:53:01"            # the documentation range: no real device has it
WIRED_MAC = "00:00:5e:00:53:02"      # the unused wired card every one of these cameras also lists
FACTS = ("magicBox.getDeviceType", "magicBox.getSoftwareVersion", "netApp.getNetInterfaces")
SNAP_HANDLE = 37200528               # what snapManager.factory.instance answers
PACKET = 32768                       # the most a camera puts in one packet


def jpeg(width=1920, height=1080, size=400):
    """`size` bytes that start like a JPEG of that width and height."""
    head = (b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
            b"\xff\xc0\x00\x11\x08" + height.to_bytes(2, "big") + width.to_bytes(2, "big") +
            b"\x03\x01\x22\x00\x02\x11\x01\x03\x11\x01")
    filling = (bytes(range(256)) * (size // 256 + 1))[:max(0, size - len(head) - 2)]
    return head + filling + b"\xff\xd9"


class FakeCamera:
    def __init__(self, port, *, device_id=SERIAL, serial=SERIAL, user=USER, password=PASSWORD,
                 answer_keepalive=True, hello=True, model=MODEL, firmware=FIRMWARE, mac=MAC,
                 answer_facts=True, pictures=True, answer_pictures=True, snapshot=None):
        self.port = port
        self.device_id = device_id
        self.serial = serial
        self.user = user
        self.password = password
        self.answer_keepalive = answer_keepalive
        self.hello = hello
        self.model = model
        self.firmware = firmware
        self.mac = mac
        self.answer_facts = answer_facts   # False: the three questions about itself get no answer
        self.pictures = pictures           # False: the picture subscription is refused, as the IPC-C32S does
        self.answer_pictures = answer_pictures   # False: the picture service does not answer at all
        self.picture_id = None             # the request the pictures are sent under: the subscription's
        self.snapshot = snapshot           # what it sends when asked to take a picture; None: nothing
        self.snapshots = 0                 # how many times it was asked to
        self.calls = []                    # the requests in full, in order
        self.session_id = 0x2468ACE0
        self.logins = 0               # how many times a login hash arrived
        self.accepted = False
        self.requests = []            # the methods asked, in order
        self.attached = asyncio.Event()
        self.closed = asyncio.Event()
        self.reader = self.writer = self._task = None

    async def dial(self):
        self.reader, self.writer = await asyncio.open_connection("127.0.0.1", self.port)
        if self.hello:
            self.writer.write(dvrip.hello_packet(self.device_id))
            await self.writer.drain()
        self._task = asyncio.get_running_loop().create_task(self._serve())
        return self

    async def _serve(self):
        try:
            while True:
                header = await self.reader.readexactly(dvrip.HEADER)
                length = struct.unpack("<I", header[4:8])[0]
                body = await self.reader.readexactly(length) if length else b""
                if header[0] == dvrip.LOGIN and not body:
                    self._send(dvrip.LOGIN_REPLY, f"Realm:{REALM}\r\nRandom:{RANDOM}\r\n\r\n".encode())
                elif header[0] == dvrip.LOGIN:
                    self.logins += 1
                    user, _, token = body.decode().partition("&&")
                    self.accepted = (user == self.user and
                                     token == dvrip.login_token(self.user, self.password, REALM, RANDOM))
                    reply = bytearray(dvrip.HEADER)
                    reply[0] = dvrip.LOGIN_REPLY
                    reply[8] = 0 if self.accepted else 1
                    struct.pack_into("<I", reply, 16, self.session_id if self.accepted else 0)
                    self.writer.write(bytes(reply))
                elif header[0] == dvrip.RPC:
                    self._request(json.loads(body.rstrip(b"\x00\n").decode()))
                elif header[0] == dvrip.SNAPSHOT:
                    self._take(header, body)
                await self.writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError, OSError):
            pass
        finally:
            self.closed.set()

    def _send(self, kind, body):
        header = bytearray(dvrip.HEADER)
        header[0] = kind
        struct.pack_into("<I", header, 4, len(body))
        self.writer.write(bytes(header) + body)

    def _take(self, header, body):
        """Asked to take a picture: send it as the IPC-C32S does, in packets of at most PACKET
        bytes, then one with no body."""
        self.snapshots += 1
        asked_well = header[28] == dvrip.SNAPSHOT_KIND and len(body) == 40 and body[24] == 1
        if self.snapshot is None or not asked_well:
            return
        for start in range(0, len(self.snapshot), PACKET):
            part = self.snapshot[start:start + PACKET]
            packet = bytearray(dvrip.HEADER)
            packet[0:4] = b"\xbc\x00\x00\x78"
            struct.pack_into("<I", packet, 4, len(part))
            packet[24] = packet[28] = dvrip.SNAPSHOT_KIND
            self.writer.write(bytes(packet) + part)
        end = bytearray(dvrip.HEADER)
        end[0:4] = b"\xbc\x00\x00\x78"
        end[16] = end[24] = end[28] = dvrip.SNAPSHOT_KIND
        self.writer.write(bytes(end))

    def _rpc(self, message, request_id=0):
        body = json.dumps(message).encode() + b"\n\x00"
        header = bytearray(dvrip.HEADER)
        header[0] = dvrip.RPC
        struct.pack_into("<I", header, 4, len(body))
        struct.pack_into("<I", header, 8, request_id)
        struct.pack_into("<I", header, 16, len(body))
        struct.pack_into("<I", header, 24, self.session_id)
        self.writer.write(bytes(header) + body)

    def _request(self, request):
        method, request_id = request.get("method"), request.get("id")
        self.requests.append(method)
        self.calls.append(request)
        if request.get("session") != self.session_id:
            return
        if method == "magicBox.getSerialNo":
            self._rpc({"id": request_id, "params": {"sn": self.serial}, "result": True,
                       "session": self.session_id}, request_id)
        elif method == "eventManager.attach":
            self._rpc({"id": request_id, "params": {"SID": 1}, "result": True, "session": self.session_id},
                      request_id)
            self.attached.set()
        elif method in FACTS:
            if not self.answer_facts:
                return
            params = {
                "magicBox.getDeviceType": {"type": self.model},
                "magicBox.getSoftwareVersion": {"version": {"Version": self.firmware, "BuildDate": "2026-01-02"}},
                "netApp.getNetInterfaces": {"netInterface": [
                    {"Name": "eth0", "ConnStatus": "Disconn", "PhysicalAddress": WIRED_MAC},
                    {"Name": "wlan0", "ConnStatus": "Connected", "PhysicalAddress": self.mac.upper()}]},
            }[method]
            self._rpc({"id": request_id, "params": params, "result": True, "session": self.session_id},
                      request_id)
        elif method.startswith("snapManager."):
            if not self.answer_pictures:
                return
            if method == "snapManager.factory.instance":
                answer = {"result": SNAP_HANDLE, "params": None}
            else:
                wanted = (request.get("params") or {}).get("filter") or {}
                if (self.pictures and method == "snapManager.attachFileProc" and request.get("object") == SNAP_HANDLE
                        and wanted.get("Flags") and wanted.get("Events")):
                    self.picture_id = request_id
                    answer = {"result": True, "params": None}
                else:
                    answer = {"result": False, "error": "internal error"}
            self._rpc({"id": request_id, "session": self.session_id, **answer}, request_id)
        elif method == "global.keepAlive":
            if self.answer_keepalive:
                self._rpc({"id": request_id, "params": {"timeout": 60}, "result": True,
                           "session": self.session_id}, request_id)
        else:
            self._rpc({"id": request_id, "result": False, "error": {"code": 268632064},
                       "session": self.session_id}, request_id)

    async def event(self, code, action, data=None):
        """Push one event, as the camera does after a subscription."""
        data = {"LocaleTime": "2026-12-26 20:38:15", "UTC": 1798328295, **(data or {})}
        self._rpc({"method": dvrip.EVENT_METHOD, "session": self.session_id,
                   "params": {"SID": 1, "eventList": [{"Code": code, "Action": action, "Index": 0, "Data": data}]}})
        await self.writer.drain()

    async def picture(self, data, code="SmartMotionHuman", action="Start", pause=0.0):
        """Send a picture as the camera does for an event: the message, then the file after it,
        in packets of at most PACKET bytes that all carry both lengths."""
        info = {"Channel": 0, "Time": "2026-12-26 20:38:15", "Transfer": "Realtime", "Length": len(data),
                "Resolution": [1280, 1024], "Repeat": 0, "PictureType": 0, "SOF": 1, "EOF": 1,
                "Events": [{"Code": code, "Action": action, "Index": 0,
                            "Data": {"LocaleTime": "2026-12-26 20:38:15", "UTC": 1798328295, "Name": "IPC"}}]}
        text = json.dumps({"id": self.picture_id, "method": dvrip.PICTURE_METHOD, "params": {"info": info},
                           "session": self.session_id}).encode() + b"\n"
        whole = text + data
        for number, start in enumerate(range(0, len(whole), PACKET)):
            part = whole[start:start + PACKET]
            header = bytearray(dvrip.HEADER)
            header[0] = dvrip.RPC
            struct.pack_into("<I", header, 4, len(part))
            struct.pack_into("<I", header, 8, self.picture_id or 0)
            struct.pack_into("<I", header, 12, number)
            struct.pack_into("<I", header, 16, len(text))
            struct.pack_into("<I", header, 20, len(data))
            struct.pack_into("<I", header, 24, self.session_id)
            self.writer.write(bytes(header) + part)
            await self.writer.drain()
            if pause:
                await asyncio.sleep(pause)

    async def hang_up(self):
        if self._task:
            self._task.cancel()
        if self.writer:
            self.writer.close()
            try:
                await self.writer.wait_closed()
            except OSError:
                pass
