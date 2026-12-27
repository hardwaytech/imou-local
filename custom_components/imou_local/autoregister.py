"""A camera's "auto-register" setting: what makes it open a connection to Home Assistant and
keep it. "Add device" and "Reconfigure" turn it on, deleting a camera's entry turns it off.

Nothing here knows Home Assistant. The setting is `RegisterServer` in the camera's `DVRIP`
settings, and only these three values of it are ever written:

    Enable     true (on) or false (off)
    Servers    one entry, the address and port given (on)
    DeviceID   the camera's serial number (on): what the camera states when it connects, and how
               the integration knows which camera it is. The factory value is "none"

`off` only sets Enable to false. A camera as it left the factory has Enable false, DeviceID
"none" and one server, 0.0.0.0 port 7000. The address must be an IP: the cameras refuse a host
name. The setting takes effect at once, with no restart of the camera.

    async with logged_in(host, serial, user, password) as session:     # one login, on port 37777
        before, after = await apply(session, "on", serial, "192.0.2.10", 7070)

`logged_in` makes exactly one login and never repeats a refused one: a few wrong passwords in a
row lock the camera's account. A camera that reports another serial number than the one given is
left alone. `apply` also works on the connection a camera opened to Home Assistant, which is how
a camera is told to stop. Told there, the cameras close that connection instead of confirming:
`apply` raises HungUp then.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy

from .dvrip import LoginRefused, ProtocolError, Session

CAMERA_PORT = 37777
DEFAULT_PORT = 7070       # where Home Assistant waits for the cameras
FACTORY_ID = "none"


class Refused(Exception):
    """The camera, or this code, said no. The message is for a person."""


class NoAnswer(Refused):
    """Nothing answers on the camera's port."""


class WrongLogin(Refused):
    """The camera refused the user or the password. One attempt was made."""


class OtherCamera(Refused):
    """The camera at that address reports another serial number."""


class SettingRefused(Refused):
    """The camera did not take the setting, or its settings are not as expected."""


class HungUp(Refused):
    """The camera closed the connection once the setting was sent, so it was not read back.
    The IPC-C22S and the IPC-C32S do that when the connection is the one their auto-register
    opened and the setting turns it off."""


def describe(register: dict, serial: str) -> str:
    """The setting in a few words, without the serial number."""
    servers = register.get("Servers") or [{}]
    device_id = str(register.get("DeviceID") or "")
    if device_id.upper() == serial:
        named = "states its serial"
    elif device_id == FACTORY_ID:
        named = "states no id"
    else:
        named = "states another id"
    more = f" (+{len(servers) - 1} more)" if len(servers) > 1 else ""
    return (f"{'on ' if register.get('Enable') else 'off'}  "
            f"{servers[0].get('Address')}:{servers[0].get('Port')}{more}  {named}")


def wanted_register(register: dict, mode: str, serial: str, address: str | None, port: int) -> dict:
    """The RegisterServer part as it should be; everything else in it stays."""
    new = copy.deepcopy(register)
    if mode == "off":
        new["Enable"] = False
    elif mode == "on":
        first = dict((register.get("Servers") or [{}])[0])
        first.update({"Address": address, "Port": port})
        new.update({"Enable": True, "DeviceID": serial, "Servers": [first]})
    return new


@contextlib.asynccontextmanager
async def logged_in(host: str, serial: str, user: str, password: str,
                    camera_port: int = CAMERA_PORT, timeout: float = 10.0):
    """A session on the camera's own port, logged in and checked to be the camera with `serial`.

    Raises NoAnswer, WrongLogin or OtherCamera, and Refused when the connection fails on the
    way, also inside the `async with`."""
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(host, camera_port), timeout)
    except (OSError, asyncio.TimeoutError) as error:
        raise NoAnswer(f"no answer on port {camera_port} ({type(error).__name__})") from error
    session = Session(reader, writer, timeout)
    try:
        realm, random = await session.challenge()
        try:
            await session.login(user, password, realm, random)
        except LoginRefused:
            raise WrongLogin("login refused; nothing changed, and not tried again") from None
        session.start()
        try:
            answer = await session.call("magicBox.getSerialNo")
            if str((answer.get("params") or {}).get("sn") or "").strip().upper() != serial:
                raise OtherCamera("it reports another serial number than the one given; left alone")
            yield session
        finally:
            try:
                await session.call("global.logout", None, timeout=3)
            except (ProtocolError, ConnectionError, OSError, asyncio.TimeoutError):
                pass
    except (ProtocolError, ConnectionError, asyncio.TimeoutError) as error:
        raise Refused(f"the connection failed ({type(error).__name__}: {error})") from error
    finally:
        await session.close()


async def apply(session: Session, mode: str, serial: str, address: str | None = None,
                port: int = DEFAULT_PORT) -> tuple[str, str | None]:
    """Read the setting, change it when `mode` ("show", "on" or "off") asks for another, and
    read it again. Returns (the setting before, the setting after or None when nothing was
    written), both as describe() words them. Raises SettingRefused, and HungUp when the camera
    closes the connection once the new setting was sent."""
    async def read() -> dict:
        table = ((await session.call("configManager.getConfig", {"name": "DVRIP"})).get("params") or {}).get("table")
        if not isinstance(table, dict) or not isinstance(table.get("RegisterServer"), dict):
            raise SettingRefused("its DVRIP settings are not as expected; left alone")
        return table

    table = await read()
    before = describe(table["RegisterServer"], serial)
    register = wanted_register(table["RegisterServer"], mode, serial, address, port)
    if mode == "show" or register == table["RegisterServer"]:
        return before, None
    table["RegisterServer"] = register
    try:
        answer = await session.call("configManager.setConfig", {"name": "DVRIP", "table": table})
        if not answer.get("result"):
            code = (answer.get("error") or {}).get("code")
            raise SettingRefused(f"the camera refused the setting (code {code}); nothing changed")
        after = (await read())["RegisterServer"]
    except ConnectionError:      # the connection ended with the setting already on its way. Not
                                 # OSError: a camera that goes silent (TimeoutError) has not hung up
        raise HungUp("the camera closed the connection once the setting was sent") from None
    if after != register:
        raise SettingRefused(f"the camera accepted the setting but shows: {describe(after, serial)}")
    return before, describe(after, serial)

