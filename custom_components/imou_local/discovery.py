"""Finds a camera on the network by its serial number, to add it ("Add device") or to reach it
again (Reconfigure).

Nothing here knows Home Assistant. It is Dahua's own discovery request (`DHDiscover.search`
over UDP 37810, the one the Imou app uses; no login): a camera answers with its serial number,
model, firmware, MAC address and the name it holds.

    found = await search(addresses_of(["192.0.2.0/24"]) + [BROADCAST], serial="…")
    camera = found.get("…")          # a Found, or None when no camera with that serial answered

A broadcast does not reach a camera on another subnet than Home Assistant's, so the request
goes to every address of the networks given. It is also sent to the broadcast address, for a
camera on Home Assistant's own subnet. It is UDP and may get lost: it goes out SENDS times
while the answers are collected.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import socket
import struct
from dataclasses import dataclass

PORT = 37810
WAIT = 3.0             # seconds listening for answers
SENDS = 3              # how many times the request goes out while listening
MAX_ADDRESSES = 4096   # all networks together; a typo like /8 would flood the network
BROADCAST = "255.255.255.255"
CAMERA_PORT = 37777    # the camera's own port, when its answer does not name one


@dataclass(frozen=True)
class Found:
    serial: str               # in capitals
    address: str              # where the answer came from
    port: int                 # the camera's own port, for a login (37777)
    model: str | None = None
    firmware: str | None = None
    mac: str | None = None
    name: str | None = None   # the name the camera holds, when it is more than its serial


def request() -> bytes:
    body = json.dumps({"method": "DHDiscover.search", "params": {"mac": "", "uni": 1}}).encode()
    return struct.pack("<I4sIIIIII", 0x20, b"DHIP", 0, 0, len(body), 0, len(body), 0) + body


def _text(value) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


def parse_reply(data: bytes, sender: str) -> Found | None:
    """A camera's answer, or None for anything else (our own request included)."""
    start = data.find(b"{")
    if start < 0:
        return None
    try:
        message = json.loads(data[start:].rstrip(b"\x00\n").decode("utf-8", "replace"))
        info = (message.get("params") or {}).get("deviceInfo")
    except (ValueError, AttributeError):
        return None
    if not isinstance(info, dict):
        return None
    serial = str(info.get("SerialNo") or "").strip().upper()
    if not serial:
        return None
    port = info.get("Port")
    name = _text(info.get("MachineName"))
    return Found(
        serial=serial,
        address=sender,
        port=port if isinstance(port, int) and not isinstance(port, bool) and 0 < port < 65536 else CAMERA_PORT,
        model=_text(info.get("DeviceType")),
        firmware=_text(info.get("Version")),
        mac=_text(message.get("mac")) or _text(info.get("mac")),
        name=None if name is None or name.upper() == serial else name,
    )


def addresses_of(nets) -> list[str]:
    """Every host address of the networks, in order, each one once."""
    addresses, seen = [], set()
    for net in nets:
        network = ipaddress.ip_network(str(net), strict=False)
        if network.version != 4:
            continue                               # the request is an IPv4 one
        if network.num_addresses > MAX_ADDRESSES:
            raise ValueError(f"{net} is too large (more than {MAX_ADDRESSES} addresses)")
        for host in network.hosts():
            text = str(host)
            if text not in seen:
                seen.add(text)
                addresses.append(text)
    if len(addresses) > MAX_ADDRESSES:
        raise ValueError(f"more than {MAX_ADDRESSES} addresses to ask")
    return addresses


class _Answers(asyncio.DatagramProtocol):
    def __init__(self, wanted: str | None) -> None:
        self.wanted = wanted
        self.found: dict[str, Found] = {}
        self.enough = asyncio.Event()

    def datagram_received(self, data: bytes, addr) -> None:
        reply = parse_reply(data, addr[0])
        if reply is not None:
            self.found[reply.serial] = reply
            if reply.serial == self.wanted:
                self.enough.set()

    def error_received(self, exc: Exception) -> None:
        """No route to one of the addresses, or broadcast not allowed: the rest is still asked."""


async def search(addresses, *, serial: str | None = None, wait: float = WAIT, port: int = PORT) -> dict[str, Found]:
    """Ask every address and collect the answers: {SERIAL: Found}.

    Listens for `wait` seconds, or, when `serial` is given, until that camera answered."""
    wanted = serial.strip().upper() if serial else None
    loop = asyncio.get_running_loop()
    transport, answers = await loop.create_datagram_endpoint(
        lambda: _Answers(wanted), local_addr=("0.0.0.0", 0), family=socket.AF_INET, allow_broadcast=True)
    packet = request()
    try:
        end = loop.time() + wait
        for sent in range(SENDS):
            for address in addresses:
                transport.sendto(packet, (address, port))
            # the next round after a part of the time; after the last one, the rest of it
            pause = wait / (SENDS + 1) if sent < SENDS - 1 else end - loop.time()
            try:
                await asyncio.wait_for(answers.enough.wait(), max(0.0, pause))
                break
            except asyncio.TimeoutError:
                pass
    finally:
        transport.close()
    return dict(answers.found)
