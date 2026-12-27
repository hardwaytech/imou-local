"""A whole stand-in camera, for the tests of "Add device" and Reconfigure: it answers the search
for cameras (UDP), takes a login on its own port, keeps its settings, and connects to the
listener when its auto-register is turned on, as a camera does. fake_camera.py is the half of
it that dials in; this file adds the rest.

    device = await FakeDevice().start()
    device.search_port      where it answers the search (a camera: UDP 37810)
    device.port             its own port (a camera: TCP 37777)
    device.table            its DVRIP settings, RegisterServer among them
    device.dialled          the connections it opened after its auto-register was turned on
    await device.stop()
"""

import asyncio
import copy
import json

from .fake_camera import FIRMWARE, MAC, MODEL, PASSWORD, SERIAL, USER, FakeCamera

FACTORY = {"TCPPort": 37777, "UDPPort": 37778, "MaxConnections": 10, "StreamPolicy": "None",
           "RegisterServer": {"DeviceID": "none", "Enable": False, "Servers": [{"Address": "0.0.0.0", "Port": 7000}]}}
NOT_AN_ADDRESS = 268959743           # what a camera answers when the server is a host name


class _Connection(FakeCamera):
    """One connection of the stand-in, in either direction: what fake_camera.py answers, and
    the DVRIP settings."""

    def __init__(self, device, port=0, **options):
        super().__init__(port, device_id=device.table["RegisterServer"]["DeviceID"], serial=device.reports,
                         user=device.user, password=device.password, model=device.model,
                         firmware=device.firmware, mac=device.mac, **options)
        self.device = device

    def _request(self, request):
        method, request_id = request.get("method"), request.get("id")
        params = request.get("params") or {}
        settings = method in ("configManager.getConfig", "configManager.setConfig") and params.get("name") == "DVRIP"
        if request.get("session") != self.session_id or not (settings or method == "global.logout"):
            return super()._request(request)
        self.requests.append(method)
        answer = {"id": request_id, "result": True, "session": self.session_id}
        if method == "configManager.getConfig":
            answer["params"] = {"table": copy.deepcopy(self.device.table)}
        elif method == "configManager.setConfig":
            if not self.device.write(params.get("table")):
                answer = {"id": request_id, "result": False, "error": {"code": NOT_AN_ADDRESS},
                          "session": self.session_id}
            elif self.writer.is_closing():       # this was the connection its auto-register held
                return
        self._rpc(answer, request_id)


class FakeDevice:
    def __init__(self, *, serial=SERIAL, user=USER, password=PASSWORD, model=MODEL, firmware=FIRMWARE,
                 mac=MAC, name=None, answers_search=True, dials=True, reports=None, takes_settings=True,
                 hangs_up=True, **dial_options):
        self.serial, self.user, self.password = serial, user, password
        self.reports = reports or serial       # the serial it states after a login; the search says `serial`
        self.takes_settings = takes_settings   # False: it refuses every change of its settings
        self.model, self.firmware, self.mac = model, firmware, mac
        self.name = name                       # its MachineName; None: its serial, as the IPC-C22S has it
        self.answers_search = answers_search   # False: it is not on the network
        self.dials = dials                     # False: it takes the setting and never connects
        self.hangs_up = hangs_up               # its auto-register turned off, it closes the connections it
                                               # opened without a word, as the IPC-C22S and the IPC-C32S
                                               # do; False: it keeps them, and confirms over them
        self.dial_options = dial_options       # for the connections it opens: see FakeCamera
        self.table = copy.deepcopy(FACTORY)
        self.searches = 0                      # how many search requests reached it
        self.sessions = []                     # the connections made to its own port
        self.written = []                      # every settings table it was given and took
        self.dialled = []                      # the connections it opened itself
        self.port = self.search_port = 0
        self._server = self._search = None
        self._tasks = set()

    @property
    def logins(self):
        """How many login hashes arrived on its own port: the attempts a real camera counts."""
        return sum(session.logins for session in self.sessions)

    # ------------------------------------------------------------ start and stop

    async def start(self):
        loop = asyncio.get_running_loop()
        self._search, _ = await loop.create_datagram_endpoint(lambda: _Search(self), local_addr=("127.0.0.1", 0))
        self.search_port = self._search.get_extra_info("sockname")[1]
        self._server = await asyncio.start_server(self._accepted, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def stop(self):
        for task in list(self._tasks):
            task.cancel()
        for connection in self.dialled + self.sessions:
            await connection.hang_up()
        if self._search:
            self._search.close()
        if self._server:
            self._server.close()
            await self._server.wait_closed()

    async def unplug(self):
        """Off the network: no answer to the search, nothing on its port, its connections gone."""
        self.answers_search = False
        for connection in self.dialled + self.sessions:
            await connection.hang_up()
        if self._server:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    # ------------------------------------------------------------ the search

    def search_answer(self):
        body = json.dumps({
            "mac": self.mac, "method": "client.notifyDevInfo",
            "params": {"deviceInfo": {
                "DeviceType": self.model, "SerialNo": self.serial, "Version": self.firmware,
                "MachineName": self.name or self.serial, "Port": self.port, "HttpPort": 80,
                "IPv4Address": {"IPAddress": "192.0.2.34", "DhcpEnable": True},
            }},
        }).encode() + b"\n\x00"
        return b"\x20\x00\x00\x00DHIP" + b"\x00" * 24 + body

    # ------------------------------------------------------------ its own port

    async def _accepted(self, reader, writer):
        connection = _Connection(self, hello=False)
        connection.reader, connection.writer = reader, writer
        self.sessions.append(connection)
        try:
            await connection._serve()
        finally:
            writer.close()

    def write(self, table):
        """Take a new settings table, as configManager.setConfig gives it. False: refused."""
        try:
            register = table["RegisterServer"]
            address, port = register["Servers"][0]["Address"], register["Servers"][0]["Port"]
        except (KeyError, IndexError, TypeError):
            return False
        if not self.takes_settings or not str(address).replace(".", "").isdigit():
            return False
        before = self.table["RegisterServer"]
        self.table = copy.deepcopy(table)
        self.written.append(copy.deepcopy(table))
        if before.get("Enable") and not register.get("Enable") and self.hangs_up:
            for connection in self.dialled:
                connection.writer.close()
        if register.get("Enable") and register != before and self.dials:
            task = asyncio.get_running_loop().create_task(self.dial(port))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        return True

    async def dial(self, port=None, pause=0.05):
        """Connect to the listener, as a camera does a moment after the setting was turned on."""
        await asyncio.sleep(pause)
        port = port or self.table["RegisterServer"]["Servers"][0]["Port"]
        connection = await _Connection(self, port, **self.dial_options).dial()
        self.dialled.append(connection)
        return connection


class _Search(asyncio.DatagramProtocol):
    def __init__(self, device):
        self.device = device
        self.transport = None

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, addr):
        if b"DHDiscover.search" in data:
            self.device.searches += 1
            if self.device.answers_search:
                self.transport.sendto(self.device.search_answer(), addr)
