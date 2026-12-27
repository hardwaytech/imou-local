"""The cameras' own protocol (Dahua's, the one on TCP 37777), as much of it as the events need.

Nothing here knows Home Assistant. A Session works on a connection that is already open, in
either direction: the one a camera opened to us (auto-register), or one we opened to a
camera's port 37777 (autoregister.py does, to change the setting).

    session = Session(reader, writer)
    device_id = await session.read_hello()         # only on a connection the camera opened
    realm, random = await session.challenge()
    await session.login(user, password, realm, random)
    session.start()                                # from here on, answers and events arrive
    await session.call("eventManager.attach", {"codes": ["All"]})
    picture = await session.snapshot()             # a JPEG the camera takes now, or None
    event = await session.events.get()             # {"Code": ..., "Action": ..., "Data": {...}},
                                                   # a Picture, or None once the connection is gone

Every packet is a 32-byte header and a body whose length is in bytes 4 to 7:

    b4  the camera's hello after it dials in: 64 bytes, its DeviceID setting, padded with zeros
    a0  login, from us: first without a body (asks for the challenge), then "user&&hash"
    b0  the camera's answer to both: the challenge ("Realm:" and "Random:" lines), or the
        result (byte 8 is 0 when accepted, bytes 16 to 19 the session id)
    f6  a JSON-RPC message, in either direction, ending in "\\n\\0"
    11  from us, with 0a in byte 28 and a 40-byte body: take a picture now (byte 0 and byte 20 of
        the body are the channel, byte 24 is 1 for one picture)
    bc  the camera's answer to it, with 0a in bytes 24 and 28: the picture, a JPEG, in as many
        packets as it takes, then one more with no body

A long message comes in several packets of at most 32,768 bytes, all with the same request id
(bytes 8 to 11). Bytes 16 to 19 hold the length of the whole JSON text. A message can carry a
file after its text, which is how a camera sends the picture it took at an event
(`client.notifySnapFile`): bytes 20 to 23 then hold the file's length, and the file follows the
text directly, across as many packets as it takes.

The picture asked with packet 11 is the last one the camera's own snapshot encoder made, and it
makes one every half second to a second: on the IPC-C32S it comes 0.02 to 0.05 s after the
request, at 640x352, the only size that encoder has there. It is the picture the camera's HTTP
still gives, without the HTTP.

The password never travels: the hash is made from it and from the camera's challenge. Worked
out against the IPC-C32S (firmware 3.020) and the IPC-C22S (2.680) in December 2026.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import struct
from dataclasses import dataclass, field

HELLO = 0xB4
LOGIN = 0xA0
LOGIN_REPLY = 0xB0
RPC = 0xF6
SNAPSHOT = 0x11          # also what opens a video; byte 28 says which, and we only ask for pictures
MEDIA = 0xBC
SNAPSHOT_KIND = 0x0A

HEADER = 32
MAX_BODY = 1 << 20       # no packet of a camera comes near this; a larger length is not ours
MAX_MESSAGE = 8 << 20    # a whole message with its picture; the pictures are well under 1 MB
MAX_SNAPSHOT = 4 << 20   # a picture asked with packet 11
EVENT_METHOD = "client.notifyEventStream"
PICTURE_METHOD = "client.notifySnapFile"
_B62 = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"


class ProtocolError(Exception):
    """The other side did not answer as a camera does."""


class LoginRefused(ProtocolError):
    """The camera answered the login with a refusal."""


@dataclass(frozen=True)
class Picture:
    """A picture the camera took by itself and sent after the message that describes it."""
    info: dict                # the camera's words: Events, Time, Length, Resolution…
    data: bytes = field(repr=False)


# ---------------------------------------------------------------- packets

def _md5(text: str) -> str:
    return hashlib.md5(text.encode()).hexdigest().upper()


def _old_hash(password: str) -> str:
    digest = hashlib.md5(password.encode()).digest()
    return "".join(_B62[(digest[2 * i] + digest[2 * i + 1]) % 62] for i in range(8))


def login_token(user: str, password: str, realm: str, random: str) -> str:
    """What answers the challenge: two hashes, the second for the older password format."""
    first = _md5(f"{user}:{realm}:{password}")
    return _md5(f"{user}:{random}:{first}") + _md5(f"{user}:{random}:{_old_hash(password)}")


def challenge_request() -> bytes:
    packet = bytearray(HEADER)
    packet[0:4] = b"\xa0\x05\x00\x60"
    packet[24:32] = b"\x01\x02\x00\x01\x3c\x00\xa1\xaa"
    return bytes(packet)


def login_request(user: str, token: str) -> bytes:
    body = f"{user}&&{token}".encode()
    packet = bytearray(HEADER)
    packet[0:4] = b"\xa0\x05\x00\x60"
    struct.pack_into("<I", packet, 4, len(body))
    packet[24:32] = b"\x01\x02\x00\x08\x00\x00\xa1\xaa"
    return bytes(packet) + body


def rpc_frame(session_id: int, request_id: int, method: str, params, object_id: int | None = None) -> bytes:
    message = {"method": method, "params": params, "id": request_id, "session": session_id}
    if object_id is not None:              # the handle a service gave: snapManager's, for one
        message["object"] = object_id
    body = json.dumps(message, separators=(",", ":")).encode() + b"\n\x00"
    header = bytearray(HEADER)
    header[0] = RPC
    struct.pack_into("<I", header, 4, len(body))
    struct.pack_into("<I", header, 8, request_id)
    struct.pack_into("<I", header, 16, len(body))
    struct.pack_into("<I", header, 24, session_id)
    return bytes(header) + body


def snapshot_request(channel: int = 0) -> bytes:
    """Asks the camera for one picture of its own snapshot encoder, over this connection."""
    packet = bytearray(HEADER + 40)
    packet[0] = SNAPSHOT
    struct.pack_into("<I", packet, 4, 40)
    packet[28] = SNAPSHOT_KIND
    packet[HEADER] = packet[HEADER + 20] = channel
    packet[HEADER + 24] = 1
    return bytes(packet)


def hello_packet(device_id: str) -> bytes:
    """What a camera sends first after dialling in. Here for the tests' stand-in camera."""
    body = device_id.encode()[:64].ljust(64, b"\x00")
    header = bytearray(HEADER)
    header[0:4] = b"\xb4\x00\x00\x78"
    struct.pack_into("<I", header, 4, len(body))
    header[8] = 0x07
    return bytes(header) + body


def parse_challenge(body: bytes) -> tuple[str, str]:
    realm = random = ""
    for line in body.decode("utf-8", "replace").splitlines():
        key, _, value = line.partition(":")
        if key == "Realm":
            realm = value.strip()
        elif key == "Random":
            random = value.strip()
    if not realm or not random:
        raise ProtocolError("the challenge has no Realm or no Random")
    return realm, random


# ---------------------------------------------------------------- one connection

class Session:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, timeout: float = 10.0):
        self.reader = reader
        self.writer = writer
        self.timeout = timeout
        self.session_id = 0
        self.events: asyncio.Queue = asyncio.Queue()
        self.last_received = 0.0          # loop time of the last packet, for the silence check
        self._sequence = 1
        self._pending: dict[int, asyncio.Future] = {}
        self._parts: dict[int, bytearray] = {}
        self._snapshot: asyncio.Future | None = None      # who waits for the picture asked last
        self._snapshot_data = bytearray()
        self._snapshot_lock = asyncio.Lock()               # the answers carry no number: one at a time
        self._task: asyncio.Task | None = None
        self.closed = asyncio.Event()

    async def _packet(self, timeout: float | None) -> tuple[bytes, bytes]:
        async def read():
            header = await self.reader.readexactly(HEADER)
            length = struct.unpack("<I", header[4:8])[0]
            if length > MAX_BODY:
                raise ProtocolError(f"a packet claims {length} bytes")
            return header, (await self.reader.readexactly(length) if length else b"")
        try:
            packet = await asyncio.wait_for(read(), timeout)
        except asyncio.IncompleteReadError as error:
            raise ConnectionError("closed by the camera") from error
        self.last_received = asyncio.get_running_loop().time()
        return packet

    async def read_hello(self, wait: float = 5.0) -> str:
        """The DeviceID a camera states after dialling in ('' when the field is empty)."""
        header, body = await self._packet(wait)
        if header[0] != HELLO:
            raise ProtocolError(f"expected the hello of a camera, got packet type {header[0]:#04x}")
        return body.split(b"\x00", 1)[0].decode("utf-8", "replace").strip()

    async def challenge(self) -> tuple[str, str]:
        self.writer.write(challenge_request())
        await self.writer.drain()
        header, body = await self._packet(self.timeout)
        if header[0] != LOGIN_REPLY:
            raise ProtocolError(f"expected the login challenge, got packet type {header[0]:#04x}")
        return parse_challenge(body)

    async def login(self, user: str, password: str, realm: str, random: str) -> None:
        self.writer.write(login_request(user, login_token(user, password, realm, random)))
        await self.writer.drain()
        header, _ = await self._packet(self.timeout)
        session_id = struct.unpack("<I", header[16:20])[0]
        if header[0] != LOGIN_REPLY or header[8] != 0 or not session_id:
            raise LoginRefused(f"login refused (code {header[8]})")
        self.session_id = session_id

    def start(self) -> None:
        """Read what arrives from now on: answers go to their callers, events and the
        cameras' pictures to `events`, in the order they came."""
        self._task = asyncio.get_running_loop().create_task(self._read())

    async def _read(self) -> None:
        try:
            while True:
                header, body = await self._packet(None)
                if header[0] == MEDIA:
                    self._media(header, body)
                    continue
                if header[0] != RPC:
                    continue
                request_id = struct.unpack("<I", header[8:12])[0]
                text_length, file_length = struct.unpack("<2I", header[16:24])
                if text_length + file_length > MAX_MESSAGE:
                    raise ProtocolError(f"a message claims {text_length + file_length} bytes")
                parts = self._parts.setdefault(request_id, bytearray())
                parts.extend(body)
                if len(parts) < text_length + file_length:
                    continue                      # a long message comes in several packets
                del self._parts[request_id]
                text = bytes(parts[:text_length]) if file_length else bytes(parts)
                try:
                    message = json.loads(text.rstrip(b"\x00\r\n").decode("utf-8", "replace"))
                except ValueError:
                    continue
                if not isinstance(message, dict):
                    continue
                if message.get("method") == EVENT_METHOD:
                    for event in (message.get("params") or {}).get("eventList") or []:
                        self.events.put_nowait(event)
                    continue
                if message.get("method") == PICTURE_METHOD:
                    info = (message.get("params") or {}).get("info")
                    data = bytes(parts[text_length:text_length + file_length])
                    if data:
                        self.events.put_nowait(Picture(info if isinstance(info, dict) else {}, data))
                    continue
                waiting = self._pending.pop(message.get("id"), None)
                if waiting and not waiting.done():
                    waiting.set_result(message)
        except (ConnectionError, OSError, ProtocolError, asyncio.CancelledError):
            pass
        finally:
            self.closed.set()
            self.events.put_nowait(None)          # wakes whoever waits for an event
            for waiting in self._pending.values():
                if not waiting.done():
                    waiting.set_exception(ConnectionError("closed by the camera"))
            self._pending.clear()
            if self._snapshot and not self._snapshot.done():
                self._snapshot.set_result(None)

    def _media(self, header: bytes, body: bytes) -> None:
        """A packet of the picture asked with snapshot(). The picture is whole when it ends as a
        JPEG ends; the empty packet the camera sends after it then finds nobody waiting."""
        waiting = self._snapshot
        if waiting is None or waiting.done() or header[24] != SNAPSHOT_KIND:
            return
        data = self._snapshot_data
        if not body:                              # the end of a picture
            if data:                              # of one that never became whole
                waiting.set_result(None)
            return
        data.extend(body)
        if not data.startswith(b"\xff\xd8") or len(data) > MAX_SNAPSHOT:
            waiting.set_result(None)
        elif data.endswith(b"\xff\xd9"):
            waiting.set_result(bytes(data))

    async def snapshot(self, channel: int = 0, timeout: float | None = None) -> bytes | None:
        """A picture the camera takes now, with its own snapshot encoder, sent over this
        connection: a JPEG, or None when the camera sends none in time. Needs start()."""
        if self.closed.is_set():
            raise ConnectionError("closed by the camera")
        async with self._snapshot_lock:
            waiting = asyncio.get_running_loop().create_future()
            self._snapshot, self._snapshot_data = waiting, bytearray()
            try:
                self.writer.write(snapshot_request(channel))
                await self.writer.drain()
                return await asyncio.wait_for(waiting, timeout or self.timeout)
            except asyncio.TimeoutError:
                return None
            finally:
                self._snapshot = None

    def send(self, method: str, params=None, object_id: int | None = None) -> int:
        request_id = self._sequence << 8
        self._sequence += 1
        self.writer.write(rpc_frame(self.session_id, request_id, method, params, object_id))
        return request_id

    async def call(self, method: str, params=None, timeout: float | None = None,
                   object_id: int | None = None) -> dict:
        """One request and its answer. Needs start()."""
        if self.closed.is_set():
            raise ConnectionError("closed by the camera")
        waiting = asyncio.get_running_loop().create_future()
        request_id = self.send(method, params, object_id)
        self._pending[request_id] = waiting
        try:
            await self.writer.drain()
            return await asyncio.wait_for(waiting, timeout or self.timeout)
        finally:
            self._pending.pop(request_id, None)

    async def close(self) -> None:
        if self._task:
            self._task.cancel()
        try:
            self.writer.close()
            await asyncio.wait_for(self.writer.wait_closed(), 2)
        except (OSError, asyncio.TimeoutError, asyncio.CancelledError):
            pass
        self.closed.set()
