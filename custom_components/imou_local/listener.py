"""Waits for the cameras to connect (their "auto-register" setting) and reports the people they see.

Nothing here knows Home Assistant: __init__.py gives it the cameras that are set up, with their
logins, and what to do with a person event, and tests/ runs it against a stand-in camera.

A camera with auto-register on opens a TCP connection to this port and keeps trying, every
8 seconds, until one is accepted. Home Assistant never connects to a camera and does not need
its address. On each connection:

    1. the camera states its DeviceID, which "Add device" sets to the serial number
       (autoregister.py). An id that is not a camera that is set up is turned away;
    2. we log in with that camera's user and password (dvrip.py);
    3. the camera must then report the same serial number;
    4. we subscribe to its events and keep the connection, with a keep-alive every 20 s.

A person is `SmartMotionHuman` on the IPC-C22S and `Intelligent` with event 336700 on the
IPC-C32S. Both come as a Start and, when the person is gone, a Stop. A Start is reported at
once, and again every `repeat` seconds while it lasts, for at most MAX_ACTIVE seconds: a person
who stays gets a new picture at each report, and the presence sensor takes one who has not been
reported for a while as gone, should the camera's Stop never come.

A login the camera refuses is not tried again until that camera's user or password is changed
(Reconfigure, on its entry) or Home Assistant restarts: the camera would lock the account.

A camera can also send the picture it took when an event started. The IPC-C22S does, about
half a second after its report; the IPC-C32S has the service by name and refuses the
subscription, so it sends none. A picture of a person is handed to `on_picture`; pictures of
other events (plain motion) are dropped. The camera sends one per Start, none for the repeats
made here. A camera that sends none still takes a picture when asked over the same connection
(snapshot()).

The connection also says what Home Assistant needs for the camera's video, which it does have
to fetch from the camera: the address the camera connected from, and a login the camera has
just accepted (access()). Its model, firmware and MAC address are asked once per connection
(facts()).
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import logging
import re
import socket
import time
from dataclasses import dataclass, field
from datetime import datetime

from .dvrip import LoginRefused, Picture, ProtocolError, Session

_LOGGER = logging.getLogger(__name__)

HUMAN_CODES = {"SmartMotionHuman"}        # IPC-C22S, firmware 2.680
INTELLIGENT = "Intelligent"               # IPC-C32S, firmware 3.020: the kind is in Data.event
HUMAN_INTELLIGENT = {"336700"}

KEEPALIVE = 20.0          # seconds between keep-alives; the camera answers each one
SILENCE = 75.0            # nothing at all from the camera for this long: the connection is dead
MAX_ACTIVE = 1800.0       # a Start with no Stop is not repeated for longer than this
MAX_CONNECTIONS = 32
COMPLAIN_EVERY = 1800.0   # the same complaint goes to the log at most this often
FACTS_TIMEOUT = 5.0       # for the model, firmware and MAC together; the events do not wait longer
# Which pictures a camera is asked to send: those of the events that are a person. The events
# have to be named: with "*" the IPC-C22S accepts the subscription and sends nothing (and with
# "*" and the flags Manual and Timing added, it sends one at every start of plain motion too).
PICTURE_FILTER = {"Flags": ["Event"], "Events": sorted(HUMAN_CODES | {INTELLIGENT})}
MAC = re.compile(r"^(?:[0-9a-f]{2}:){5}[0-9a-f]{2}$")


def fingerprint(user: str, password: str) -> str:
    """A login as it can be kept and compared without keeping the password."""
    return hashlib.sha256(f"{user}\0{password}".encode()).hexdigest()


@dataclass(frozen=True)
class Camera:
    name: str             # what it is called in the events, in the sensor's attributes and in the log
    serial: str
    user: str
    password: str = field(repr=False)
    key: str = ""         # what it is asked for by (camera(), access(), facts()); the name when not given

    def __post_init__(self) -> None:
        if not self.key:
            object.__setattr__(self, "key", self.name)

    def fingerprint(self) -> str:
        return fingerprint(self.user, self.password)


def is_person(event: dict) -> bool:
    code = event.get("Code")
    if code in HUMAN_CODES:
        return True
    data = event.get("Data")
    return code == INTELLIGENT and isinstance(data, dict) and str(data.get("event")) in HUMAN_INTELLIGENT


def local_time(event: dict | None = None) -> str:
    """The time of an event as 20261226T203815: the camera's own, else ours."""
    stamp = ((event or {}).get("Data") or {}).get("LocaleTime") if event else None
    try:
        return datetime.strptime(str(stamp), "%Y-%m-%d %H:%M:%S").strftime("%Y%m%dT%H%M%S")
    except ValueError:
        return datetime.now().strftime("%Y%m%dT%H%M%S")


def facts_of(device_type, software, interfaces) -> dict:
    """{model, firmware, mac} from the camera's answers to magicBox.getDeviceType,
    magicBox.getSoftwareVersion and netApp.getNetInterfaces; what an answer lacks is left out."""
    def params(answer):
        value = answer.get("params") if isinstance(answer, dict) and answer.get("result") else None
        return value if isinstance(value, dict) else {}

    facts = {}
    model = params(device_type).get("type")
    if isinstance(model, str) and model.strip():
        facts["model"] = model.strip()
    version = params(software).get("version")
    if isinstance(version, dict) and isinstance(version.get("Version"), str) and version["Version"].strip():
        facts["firmware"] = version["Version"].strip()
    cards = params(interfaces).get("netInterface")
    cards = [card for card in cards if isinstance(card, dict)] if isinstance(cards, list) else []
    # The one in use first: a Wi-Fi camera also lists a wired card, with another address.
    for card in sorted(cards, key=lambda card: card.get("ConnStatus") != "Connected"):
        mac = str(card.get("PhysicalAddress") or "").strip().lower().replace("-", ":")
        if MAC.match(mac) and mac != "00:00:00:00:00:00":
            facts["mac"] = mac
            break
    return facts


class Listener:
    def __init__(self, cameras, on_person, *, repeat: float = 60.0, allowed_networks=(),
                 keepalive: float = KEEPALIVE, silence: float = SILENCE, timeout: float = 10.0):
        """`cameras`: an async function returning {SERIAL: Camera}, asked at every connection.
        `on_person(data)`: called for every report, with what goes into the event."""
        self._cameras = cameras
        self._on_person = on_person
        self.on_change = None                      # called when what status() returns changed
        self.on_picture = None                     # called with (camera key, Picture, its person event)
        self.repeat = repeat
        self.keepalive = keepalive
        self.silence = silence
        self.timeout = timeout
        self._allowed = [ipaddress.ip_network(net) for net in allowed_networks]
        self._server: asyncio.AbstractServer | None = None
        self._known: dict[str, Camera] = {}
        self._live: dict[str, Session] = {}        # serial: its connection
        self._status: dict[str, dict] = {}         # serial: what the sensor shows
        self._repeats: dict[str, asyncio.Task] = {}
        self._refused: dict[str, str] = {}         # serial: the login that was refused
        self._logins: dict[str, Camera] = {}       # serial: the login its connection was made with
        self._facts: dict[str, dict] = {}          # serial: model, firmware, mac
        self._dropped: dict[str, float] = {}       # serial: when its connection ended
        self._ended: set[Session] = set()          # connections ended from here, or told to end, on purpose
        self._handlers: set[asyncio.Task] = set()
        self._complained: dict[tuple, float] = {}
        self.port = 0

    # ------------------------------------------------------------ start and stop

    async def start(self, port: int, host: str = "0.0.0.0") -> None:
        try:
            self._known = await self._cameras()
        except Exception as error:  # the cameras are asked again at the first connection
            _LOGGER.warning("Could not read the cameras: %s", error)
        self._server = await asyncio.start_server(self._accepted, host, port)
        self.port = self._server.sockets[0].getsockname()[1]
        _LOGGER.info("Waiting for the cameras on port %s", self.port)

    async def stop(self) -> None:
        server, self._server = self._server, None
        if server:
            server.close()                         # no new connections
        handlers = list(self._handlers)
        for task in handlers:
            task.cancel()
        if handlers:
            await asyncio.gather(*handlers, return_exceptions=True)
        if server:                                 # waits for the connections, hence after them
            try:
                await asyncio.wait_for(server.wait_closed(), 5)
            except asyncio.TimeoutError:
                pass

    # ------------------------------------------------------------ what the sensor shows

    def status(self) -> dict[str, dict]:
        """{camera name: {connected, address, since, person, last_person, pictures}}, every
        camera that is set up, connected or not."""
        shown = {}
        for serial, camera in sorted(self._known.items(), key=lambda item: item[1].name):
            shown[camera.name] = dict(self._status.get(serial) or {"connected": False})
        return shown

    def connected(self) -> int:
        return sum(1 for serial in self._known if (self._status.get(serial) or {}).get("connected"))

    # ------------------------------------------------------------ one camera, by its key

    async def refresh(self) -> None:
        """Ask for the cameras again now, instead of at the next connection."""
        self._known = await self._cameras()

    def names(self) -> list[str]:
        return sorted(camera.name for camera in self._known.values())

    def camera(self, key: str) -> Camera | None:
        return next((camera for camera in self._known.values() if camera.key == key), None)

    def by_serial(self, serial: str) -> Camera | None:
        return self._known.get(serial)

    def state(self, key: str) -> dict:
        """One camera's part of status(): {connected, address, ...}; {connected: False} before
        it ever connected."""
        camera = self.camera(key)
        return dict((self._status.get(camera.serial) if camera else None) or {"connected": False})

    def live(self, serial: str) -> Session | None:
        """The connection the camera holds now, to ask it something more over it."""
        return self._live.get(serial)

    def leaving(self, serial: str) -> None:
        """The camera is about to be told to stop connecting, and it closes its connection when
        it is: that end is expected, and is not reported as trouble."""
        session = self._live.get(serial)
        if session is not None:
            self._ended.add(session)

    def address(self, serial: str) -> str | None:
        """Where the camera with this serial number is connected from now; None when it is not."""
        status = self._status.get(serial) or {}
        return status.get("address") if status.get("connected") else None

    def refused(self, serial: str) -> str | None:
        """The fingerprint of the login the camera refused at its last connection, if it did."""
        return self._refused.get(serial)

    def accepted(self, camera: Camera) -> None:
        """The camera has just accepted this login on its own port (Reconfigure checks it there):
        the video uses it from now on, without waiting for the camera's next connection."""
        self._refused.pop(camera.serial, None)
        if camera.serial in self._logins:
            self._logins[camera.serial] = camera

    async def drop(self, serial: str) -> None:
        """A camera that is no longer set up: end its connection and forget what it said."""
        session = self._live.pop(serial, None)
        self._stop_repeat(serial)
        for kept in (self._status, self._logins, self._facts, self._dropped, self._refused):
            kept.pop(serial, None)
        if session is not None:
            self._ended.add(session)
            await session.close()
            self._changed()

    def access(self, key: str, grace: float = 0.0) -> tuple[str, Camera] | None:
        """(address, login) to reach the camera for its video, or None.

        Only while the camera holds its connection, or lost it less than `grace` seconds ago:
        that is where it is, and the login is the one it accepted for that connection. A login
        that was never accepted is not handed out, so a wrong password cannot be tried over and
        over against the camera, which would lock the account."""
        camera = self.camera(key)
        if camera is None:
            return None
        status = self._status.get(camera.serial) or {}
        accepted = self._logins.get(camera.serial)
        if accepted is None or not status.get("address"):
            return None
        if not status.get("connected"):
            dropped = self._dropped.get(camera.serial)
            if dropped is None or time.monotonic() - dropped > grace:
                return None
        return status["address"], accepted

    def sends_pictures(self, key: str) -> bool:
        """Whether the camera, as connected now, sends the pictures it takes at its events."""
        camera = self.camera(key)
        status = self._status.get(camera.serial) if camera else None
        return bool(status and status.get("connected") and status.get("pictures"))

    async def snapshot(self, key: str, timeout: float) -> bytes | None:
        """A picture the camera takes now with its own snapshot encoder, asked and sent over the
        connection it holds: a JPEG, or None when it is not connected or sends none in time."""
        camera = self.camera(key)
        session = self._live.get(camera.serial) if camera else None
        if session is None:
            return None
        try:
            return await session.snapshot(timeout=timeout)
        except (ConnectionError, OSError):
            return None

    def facts(self, key: str) -> dict:
        """{model, firmware, mac} as the camera last reported them; {} before it ever connected."""
        camera = self.camera(key)
        return dict(self._facts.get(camera.serial) or {}) if camera else {}

    def _now(self, camera: Camera) -> Camera:
        """The camera as it is set up now: its name and key can change while it is connected."""
        return self._known.get(camera.serial, camera)

    def _name(self, camera: Camera) -> str:
        return self._now(camera).name

    def _changed(self) -> None:
        if self.on_change:
            try:
                self.on_change()
            except Exception:  # a failing listener must not end a camera's connection
                _LOGGER.exception("Could not show the new state")

    def _complain(self, key: tuple, message: str, *args) -> None:
        now = time.monotonic()
        if now - self._complained.get(key, -COMPLAIN_EVERY) >= COMPLAIN_EVERY:
            self._complained[key] = now
            _LOGGER.warning(message, *args)

    def allows(self, address: str) -> bool:
        """Whether a connection from this address is taken: any, when no network was named."""
        if not self._allowed:
            return True
        try:
            return any(ipaddress.ip_address(address) in net for net in self._allowed)
        except ValueError:
            return False

    # ------------------------------------------------------------ one connection

    async def _accepted(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        self._handlers.add(task)
        try:
            await self._serve(reader, writer)
        except asyncio.CancelledError:
            pass
        except Exception:
            _LOGGER.exception("A camera's connection ended in an error")
        finally:
            self._handlers.discard(task)
            try:
                writer.close()
            except OSError:
                pass

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = (writer.get_extra_info("peername") or ("?",))[0]
        if not self.allows(peer):
            self._complain(("network", peer), "Turned away %s: not in allowed_networks", peer)
            return
        if len(self._handlers) > MAX_CONNECTIONS:
            self._complain(("full",), "Turned away %s: too many connections", peer)
            return
        sock = writer.get_extra_info("socket")
        if sock is not None:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)

        session = Session(reader, writer, self.timeout)
        camera = None
        try:
            camera = await self._identify(session, peer)
            if camera is None:
                return
            await self._follow(session, camera, peer)
        except (ProtocolError, ConnectionError, OSError, asyncio.TimeoutError) as error:
            name = self._name(camera) if camera else peer
            if session not in self._ended:
                self._complain(("ended", name, type(error).__name__),
                               "Connection of %s ended: %s", name, error or type(error).__name__)
        finally:
            self._ended.discard(session)
            await session.close()
            if camera and self._live.get(camera.serial) is session:
                del self._live[camera.serial]
                self._dropped[camera.serial] = time.monotonic()
                self._stop_repeat(camera.serial)
                self._status[camera.serial] = {**self._status.get(camera.serial, {}),
                                               "connected": False, "person": False}
                self._status[camera.serial].pop("since", None)
                _LOGGER.info("Camera %s disconnected", self._name(camera))
                self._changed()

    async def _identify(self, session: Session, peer: str) -> Camera | None:
        """Who dialled in, and the login: the camera, or None when it is turned away."""
        device_id = (await session.read_hello(min(5.0, self.timeout))).upper()
        self._known = await self._cameras()
        camera = self._known.get(device_id)
        if camera is None:
            self._complain(("unknown", peer, device_id),
                           "Turned away %s: its DeviceID is not the serial of a camera that is set up "
                           "(add it in Settings > Devices & services > Imou Local)", peer)
            return None
        if self._refused.get(camera.serial) == camera.fingerprint():
            return None
        realm, random = await session.challenge()
        try:
            await session.login(camera.user, camera.password, realm, random)
        except LoginRefused:
            self._refused[camera.serial] = camera.fingerprint()
            _LOGGER.error("Camera %s refused its login. It is not tried again until its user or "
                          "password is changed (Reconfigure, on the camera's entry) or Home Assistant "
                          "restarts", camera.name)
            return None
        self._refused.pop(camera.serial, None)
        session.start()
        answer = await session.call("magicBox.getSerialNo")
        serial = str((answer.get("params") or {}).get("sn") or "").strip().upper()
        if serial != camera.serial:
            self._complain(("serial", peer, device_id),
                           "Turned away %s: it says it is camera %s and reports another serial number",
                           peer, camera.name)
            return None
        return camera

    async def _follow(self, session: Session, camera: Camera, peer: str) -> None:
        answer = await session.call("eventManager.attach", {"codes": ["All"]})
        if not answer.get("result"):
            raise ProtocolError("the camera refused the event subscription")

        facts, pictures = await asyncio.gather(self._ask_facts(session), self._ask_pictures(session))
        if facts:
            self._facts[camera.serial] = {**self._facts.get(camera.serial, {}), **facts}

        previous = self._live.get(camera.serial)
        self._live[camera.serial] = session
        self._logins[camera.serial] = camera
        self._dropped.pop(camera.serial, None)
        if previous is not None:                   # the camera gave up on that one and dialled again
            self._stop_repeat(camera.serial)
            await previous.close()
        self._status[camera.serial] = {
            **{k: v for k, v in self._status.get(camera.serial, {}).items() if k == "last_person"},
            "connected": True, "address": peer, "person": False, "pictures": pictures,
            "since": datetime.now().astimezone().isoformat(timespec="seconds"),
        }
        _LOGGER.info("Camera %s connected from %s", camera.name, peer)
        self._changed()

        loop = asyncio.get_running_loop()
        next_keepalive = loop.time() + self.keepalive
        while True:
            try:
                event = await asyncio.wait_for(session.events.get(), max(0.05, next_keepalive - loop.time()))
            except asyncio.TimeoutError:
                event = False
            if event is None:
                raise ConnectionError("closed by the camera")
            if self._live.get(camera.serial) is not session:   # replaced by a newer one, or dropped
                raise ConnectionError("ended here")
            if isinstance(event, Picture):
                self._picture(camera, event)
            elif event:
                self._event(camera, event)
            now = loop.time()
            if now - session.last_received > self.silence:
                raise ConnectionError(f"silent for {self.silence:.0f} s")
            if now >= next_keepalive:
                session.send("global.keepAlive", {"timeout": 60, "active": True})
                await session.writer.drain()
                next_keepalive = now + self.keepalive

    async def _ask_facts(self, session: Session) -> dict:
        """The camera's model, firmware and MAC. A camera that does not answer one of them, or
        answers late, is served all the same."""
        async def ask(method):
            try:
                return await session.call(method, timeout=min(FACTS_TIMEOUT, self.timeout))
            except (asyncio.TimeoutError, ProtocolError):
                return None

        return facts_of(*await asyncio.gather(ask("magicBox.getDeviceType"),
                                               ask("magicBox.getSoftwareVersion"),
                                               ask("netApp.getNetInterfaces")))

    async def _ask_pictures(self, session: Session) -> bool:
        """Ask the camera to send the pictures it takes at its events. True when it will. A
        camera that refuses, or has no such service, is served all the same."""
        wait = min(FACTS_TIMEOUT, self.timeout)
        try:
            made = await session.call("snapManager.factory.instance", {"channel": 0}, timeout=wait)
            handle = made.get("result")
            if not isinstance(handle, int) or isinstance(handle, bool) or not handle:
                return False
            answer = await session.call("snapManager.attachFileProc",
                                        {"proc": session.session_id, "filter": PICTURE_FILTER},
                                        timeout=wait, object_id=handle)
        except (asyncio.TimeoutError, ProtocolError):
            return False
        return answer.get("result") is True

    # ------------------------------------------------------------ people

    def _event(self, camera: Camera, event: dict) -> None:
        if not isinstance(event, dict) or not is_person(event):
            if isinstance(event, dict) and event.get("Code") == INTELLIGENT:
                kind = (event.get("Data") or {}).get("event") if isinstance(event.get("Data"), dict) else None
                self._complain(("intelligent", kind), "Camera %s sent an Intelligent event of a kind "
                               "that is not known as a person: %s", self._name(camera), kind)
            return
        action = event.get("Action")
        if action == "Stop":
            self._stop_repeat(camera.serial)
            self._status[camera.serial]["person"] = False
            self._report(camera, event, "Stop")
        elif action in ("Start", "Pulse"):
            self._report(camera, event, action)
            if action == "Start":
                self._status[camera.serial]["person"] = True
                self._stop_repeat(camera.serial)
                self._repeats[camera.serial] = asyncio.get_running_loop().create_task(
                    self._repeat(camera, event))
        else:
            return
        self._changed()

    def _picture(self, camera: Camera, picture: Picture) -> None:
        """A picture the camera sent. Kept when it is of a person who has just been seen."""
        events = picture.info.get("Events")
        person = next((event for event in events if isinstance(event, dict) and is_person(event)
                       and event.get("Action") in ("Start", "Pulse")), None) if isinstance(events, list) else None
        if person is None or not picture.data.startswith(b"\xff\xd8"):
            return
        if self.on_picture:
            try:
                self.on_picture(self._now(camera).key, picture, person)
            except Exception:  # a failing listener must not end a camera's connection
                _LOGGER.exception("Could not pass on the picture of camera %s", self._name(camera))

    def _report(self, camera: Camera, event: dict, action: str) -> None:
        seen = action != "Stop"
        if seen:
            self._status[camera.serial]["last_person"] = datetime.now().astimezone().isoformat(timespec="seconds")
        data = {
            "msgType": "human" if seen else "humanStop",
            "deviceId": camera.serial,
            "camera": self._name(camera),
            "code": event.get("Code"),
            "action": action,
            "localTime": local_time(None if action == "Repeat" else event),
            "source": "local",
        }
        try:
            self._on_person(data)
        except Exception:
            _LOGGER.exception("Could not report the person seen by camera %s", self._name(camera))

    async def _repeat(self, camera: Camera, event: dict) -> None:
        started = time.monotonic()
        while time.monotonic() - started + self.repeat <= MAX_ACTIVE:
            await asyncio.sleep(self.repeat)
            self._report(camera, event, "Repeat")
            self._changed()

    def _stop_repeat(self, serial: str) -> None:
        task = self._repeats.pop(serial, None)
        if task and task is not asyncio.current_task():
            task.cancel()
