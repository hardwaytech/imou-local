# How it works

How a camera and Home Assistant find and talk to each other, what
travels between them, and what that means for security. The last part
is for whoever wants to change the code.

- [The short version](#the-short-version)
- [A camera's connection](#a-cameras-connection)
- [Adding a camera](#adding-a-camera)
- [The video](#the-video)
- [The picture of a person](#the-picture-of-a-person)
- [Security model](#security-model)
- [The protocol](#the-protocol)

## The short version

```
camera (auto-register on)
   │  TCP, opened by the camera, to Home Assistant's port 7070
   ▼
Home Assistant: Imou Local ──► one entry and one device per camera
   │
   │  a person is reported
   │
   ├──► the device's Presence sensor turns on
   ├──► the camera hands over a picture of the person: the Person image
   └──► the events imou_local_event and imou_local_picture are fired

Home Assistant ──► camera     the video (RTSP) and the still image (HTTP),
                              fetched only while someone looks
```

- **For events and pictures, the camera connects to Home Assistant,
  never the other way round.** A camera that restarts or changes
  address connects again by itself.
- **The video goes the other way.** Home Assistant fetches it from the
  camera, at the address the camera's connection came from.
- **No address of a camera is stored anywhere.** A camera's entry
  holds its serial number, user and password.
- **Home Assistant's own address is stored on each camera**, as an IP
  address: the cameras refuse a host name there.
- **The integration contacts nothing but your cameras.** It has no
  dependency outside Home Assistant and makes no connection to the
  internet.

## A camera's connection

Imou cameras run firmware made by Dahua, and with it comes a setting
called auto-register: when it is on, the camera opens a TCP connection
to an address it was given and keeps it. The integration listens for
those connections on one port (7070 by default) for all cameras.

What happens on a connection:

1. **The camera states its device ID**, which **Add device** set to
   the camera's serial number. An ID that is not the serial number of
   a camera with an entry is turned away, before any login.
2. **Home Assistant logs in to the camera** over that same connection,
   with that camera's user and password. The password itself is not
   sent: the camera gives a challenge and gets a hash back.
3. **The camera must then report the same serial number.** Otherwise
   it is turned away.
4. **Home Assistant subscribes to the camera's events** and keeps the
   connection, with a keep-alive every 20 seconds. A camera that sends
   nothing for 75 seconds is dropped, and connects again.
5. **Home Assistant asks the camera what it is**: its model, firmware
   and MAC address, for the device page. A camera that does not answer
   within 5 seconds is served all the same.
6. **Home Assistant asks the camera to send the pictures it takes** of
   the people it sees. A camera that refuses is served all the same,
   and is asked for a picture at each person instead.

A camera whose connection ends tries again every 8 seconds, for as
long as it takes.

From then on the camera pushes its events. Two of them mean a person:
`SmartMotionHuman`, and `Intelligent` when its data carries event
336700. Each comes as a start and, when the person is gone, a stop.
Plain motion and everything else is ignored. Between the start and the
stop, Home Assistant repeats the report every `repeat` seconds, for at
most 30 minutes, so that a person who stays gets a fresh picture and
the Presence sensor has something to go by if the stop never comes.

## Adding a camera

**Add device** and **Reconfigure** do the same four things:

1. **Search.** Dahua's own device search, a small UDP request to port
   37810 that needs no login. It is sent by broadcast on Home
   Assistant's own network and, when `allowed_networks` is set, to
   every address of those networks (4,096 addresses at most). A camera
   answers with its serial number, model and address. The answers are
   collected for up to 3 seconds.
2. **One login**, on the camera's TCP port 37777, with the user and
   password typed in the dialog. The camera must then report the
   serial number that was typed. A device that reports another is left
   as it is.
3. **The setting.** The camera's auto-register is read, and written
   only if it differs: on, with Home Assistant's address towards that
   camera, the integration's port, and the camera's serial number as
   its device ID. Nothing else in the camera's settings is changed.
4. **The connection.** The camera connects within seconds. Home
   Assistant waits up to 20 seconds for it, then makes or updates the
   entry.

If the camera takes the setting and does not connect, the dialog says
so and makes no entry. The setting stays on the camera: once the
network lets the camera through, submitting again finds it connected.

Removing a camera does the reverse over the connection the camera
holds: its auto-register is turned off, and nothing else is written.
Both tested models take the setting and close that connection instead
of confirming it, so the setting is not read back. The integration
takes the closed connection as the camera's answer. A camera that
kept the setting on after all would connect again and be turned away,
which the log shows.

## The video

The two `camera` entities open the camera's RTSP streams on port 554:

| Entity | Path |
|---|---|
| Low | `/cam/realmonitor?channel=1&subtype=1` |
| High | `/cam/realmonitor?channel=1&subtype=0` |

The address is the one the camera's connection came from, and the
login is the one the camera accepted for that connection. A login the
camera has not accepted is never used for the video, so a wrong
password in an entry cannot be tried against the camera over and over.

The still image is the camera's own, over HTTP on port 80, at
`/onvifsnapshot/media_service/snapshot`, with digest authentication.
A login the camera refuses there is not tried again until the camera
connects with another one.

## The picture of a person

The report of a person carries no picture: it is a short message with
the event's name, its action and its time. The picture comes one of
three ways, described from the user's side in
[ENTITIES.md](ENTITIES.md#the-picture-of-a-person):

- **Sent by the camera.** A second subscription on the same
  connection asks the camera for the pictures it takes at its events.
  The IPC-C22S accepts it and sends a JPEG at the start of each
  person.
- **Taken when asked.** The IPC-C32S refuses that subscription. It
  does answer an older request of the same protocol, one packet that
  says "take a picture now", with the JPEG, at once and on the
  connection it already holds.
- **The still image**, over HTTP, when neither came in time.

The IPC-C32S's picture is 640x352 because that is the only size its
snapshot encoder offers. A frame of its High video would be larger and
about a second later; the integration does not do that. The picture is
to be the camera's own picture of the moment.

On a camera that sends its own pictures, a frame of the Low video is
the last resort when the still image fails for another reason than the
login.

## Security model

### What is exposed

- **One listening port**, 7070 by default, for the cameras to connect
  to. Keep it inside your network: there is no reason to forward it
  from the internet, and nothing in the integration needs the internet.
- **`allowed_networks` limits who may connect.** A connection from an
  address outside the listed networks is closed before a byte is read.
  When it is not set, a connection is accepted from any address that
  can reach the port.
- **A connection that is not a known camera gets nothing.** It has to
  state the serial number of a camera that is set up before anything
  else happens, and it is then asked to prove it: Home Assistant logs
  in to it, and it must report that serial number.
- **At most 32 connections** are served at a time.

### The camera's password

- **It is stored in the camera's entry**, which Home Assistant keeps
  in its own storage in plain text, as it keeps every integration's
  credentials. It is therefore in every Home Assistant backup.
- **It is never shown.** No dialog shows a stored password, and it is
  in no entity state or attribute, no event and no log line. The test
  suite checks the states and the log.
- **It is never sent over the camera's connection.** The login is a
  challenge and a hash.
- **It is sent to the camera once per attempt.** A login the camera
  refused in a dialog is not sent again for 30 minutes, and after
  three refused logins nothing is sent to that camera until the 30
  minutes are over. A login an entry holds and the camera refuses is
  not sent again until it is changed or Home Assistant restarts. This
  is to keep the camera from locking its account, and it also means
  the dialog cannot be used to try passwords against a camera. The
  count is kept in memory: a restart clears it.
- **Only an administrator** can add or change a camera, as with every
  integration.

### What travels in the clear

Nothing between the camera and Home Assistant is encrypted. That is
how these cameras speak on a local network, and it is the same for
any integration that uses their local interfaces.

- **The events and the pictures** cross your network in the clear.
- **The video** is RTSP, and the still image HTTP, both with the
  camera's login. The login is part of the address Home Assistant
  opens, which it keeps to itself.

### A weakness to know

The login hash is made from a challenge that the camera chooses, with
MD5, which is what the cameras' protocol uses. A device on your
network that pretends to be one of your cameras, and knows that
camera's serial number, receives such a hash and can try passwords
against it on its own. It cannot use the hash to log in.

So: keep the camera's password long and not used anywhere else, treat
the serial number as something not to publish, and set
`allowed_networks` to the network your cameras are on.

### What the integration does to a camera

It writes one setting, the auto-register, on the camera whose serial
number and password were typed, and only after that camera proved to
be the one with that serial number. It reads the camera's model,
firmware and MAC address. It never changes a password, a detection
setting or anything else.

To report a security problem, see [SECURITY.md](SECURITY.md).

## The protocol

For whoever has to change the code. The module is
`custom_components/imou_local/dvrip.py`, and its first lines describe
the packets.

- **It is Dahua's own protocol**, the one the cameras serve on TCP
  port 37777. An HTTP or RTSP request to that port gets no answer.
- **With auto-register on**, the camera connects out and first sends a
  greeting with its device ID. From then on the connection works
  exactly like one opened to its port 37777: a login, then JSON
  requests and answers, then events pushed by the camera after
  `eventManager.attach`.
- **Events arrive only while a connection is held.**
- **A camera accepts several connections at once** (10 in its
  factory settings), so a login to its port 37777 works while it is
  connected to Home Assistant. Reconfigure relies on that.
- **Pictures sent by the camera** (IPC-C22S). After
  `snapManager.factory.instance` and `snapManager.attachFileProc` with
  a filter that names the events, the camera sends
  `client.notifySnapFile` at the start of each of those events. The
  JPEG follows the JSON in the same message.
- **What the filter does**, tried on the IPC-C22S: the events have to
  be named. A filter for every event with only the `Event` flag is
  accepted and nothing is sent; with the `Manual` and `Timing` flags
  as well, the camera sends a picture for plain motion too.
- **The IPC-C32S refuses the subscription** in every form that was
  tried, although it lists the service. Another project reports the
  same from another recent Dahua-based camera: see
  [ACKNOWLEDGEMENTS.md](ACKNOWLEDGEMENTS.md).
- **Encrypted calls.** Both models also offer Dahua's encrypted form
  of a request (`system.multiSec`, `system.attachSec`). They change
  nothing about what a camera refuses, and the integration does not
  use them. A warning for anyone who experiments: an IPC-C22S that was
  sent `system.attachSec` with a list of requests, where it expects a
  single one, closed its connections and restarted its software. It
  was back by itself two minutes later.

### The code

| Module | What it does | Needs Home Assistant |
|---|---|---|
| `dvrip.py` | The protocol: packets, login, requests, events, pictures | No |
| `listener.py` | Waits for the cameras, identifies them, reports people | No |
| `discovery.py` | The search for a camera by its serial number | No |
| `autoregister.py` | Reads and writes the auto-register setting | No |
| `__init__.py` | The hub the entries share, devices, set-up | Yes |
| `config_flow.py` | Add device and Reconfigure | Yes |
| `pictures.py`, `still.py` | The picture of a person; video address and still image | Yes |
| `camera.py`, `image.py`, `binary_sensor.py`, `sensor.py` | The entities | Yes |

The four modules that do not need Home Assistant are tested with
Python alone, against a stand-in camera on localhost
(`tests/protocol`). The rest is tested inside Home Assistant
(`tests/test_*.py`), against the same stand-in. No test reaches a real
camera.
