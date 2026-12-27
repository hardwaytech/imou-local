# Camera details

What you need to add a camera, where to find it, and what the camera
and Home Assistant need from your network.

## Finding your serial number, user and password

**Add device** asks for three things. None of them is your Imou
account: they belong to the camera itself.

### Serial number

The serial number is printed on the camera's label, and shown in the
Imou app under the camera's details. It is letters and digits only,
with no spaces. It can be typed in small letters.

Home Assistant finds the camera on the network by this number, so the
camera's address is never asked for.

### User

`admin`, unless another user was made on the camera. The dialog fills
it in.

### Password

The camera's own password. Unless it was changed in the Imou app, it
is the safety code printed on the camera's label.

**Take care to type it right.** A camera locks its account after a few
wrong logins in a row. The integration therefore sends a login once: a
login the camera refused is not sent again for 30 minutes, and after
three refused logins nothing more is sent to that camera until the 30
minutes are over. If the camera's account does get locked (by the
integration or by anything else that tried), wait a few minutes before
the next attempt.

If you change the camera's password in the Imou app later, tell Home
Assistant with **Reconfigure** on the camera's entry.

## Before you add a camera

- The camera is set up in the Imou app, switched on, and on the
  network.
- Home Assistant has a fixed IPv4 address. Reserve it on your router.
  The camera stores the address and refuses a host name.
- Nothing else uses the camera's auto-register setting. A camera has
  one, and adding the camera here points it at Home Assistant.

## Network

The camera and Home Assistant talk to each other directly. On a single
home network nothing has to be opened. If the cameras are on a network
of their own, the router has to allow these:

| From | To | Port | What for |
|---|---|---|---|
| Camera | Home Assistant | TCP 7070 | The camera's connection: its events and pictures. The port can be changed with `port` under `imou_local` in `configuration.yaml` |
| Home Assistant | Camera | UDP 37810 | The search for the camera by its serial number, when it is added or reconfigured |
| Home Assistant | Camera | TCP 37777 | One login to turn on the camera's auto-register, when it is added or reconfigured |
| Home Assistant | Camera | TCP 554 | The video (RTSP), only while someone watches it |
| Home Assistant | Camera | TCP 80 | The camera's still image (HTTP) |

Nothing needs to be opened to the internet, and nothing should be.

The search on Home Assistant's own network is a broadcast, which does
not cross to another network. For cameras on another network, list
that network as `allowed_networks` under `imou_local` in
`configuration.yaml`: the search then goes to every address of it.

```yaml
imou_local:
  allowed_networks:
    - 192.0.2.0/24
```

With `allowed_networks` set, a connection to port 7070 from any other
address is closed before anything is read. It is worth setting even
when it is not needed for the search.

## What is changed on the camera

One setting, and nothing else: the camera's **auto-register**. It is
what makes the camera open a connection to an address and keep it. In
the camera's own settings it is `RegisterServer`, and the integration
writes three values of it:

| Value | Set to |
|---|---|
| `Enable` | on |
| `Servers` | one server: Home Assistant's address and the integration's port |
| `DeviceID` | the camera's serial number, which is how Home Assistant knows which camera connected |

A camera as it left the factory has the setting off. Removing the
camera from Home Assistant turns it off again, if the camera is
connected at that moment. The setting takes effect at once, with no
restart of the camera.

The camera's password, its detection settings, its video settings and
its link to the Imou app are never touched.
