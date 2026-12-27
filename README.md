![logo](custom_components/imou_local/brand/icon.png)

Please report any [issues](https://github.com/hardwaytech/imou-local/issues) and feel free to raise [pull requests](https://github.com/hardwaytech/imou-local/pulls).

# Imou Local

This is a Home Assistant integration for Imou cameras that works over
your own network, without going via the Imou cloud. A camera tells
Home Assistant the moment it sees a person, hands over a picture of
that person, and serves its live video, all on the local network.

For each camera you add, you get:

- **Presence**: a sensor that is on while the camera sees a person.
- **Person**: the picture of the last person it saw, taken by the
  camera itself.
- **Low and High**: its two live video streams.
- **Online and IP**: whether the camera is connected, and from where.
- **Events** for your automations, for each person and each picture.

Nothing is polled. The camera opens a connection to Home Assistant and
reports over it, so a person shows up in Home Assistant within the
second, and a camera that restarts or changes address finds its own
way back. You add a camera with its serial number and password; you
never type an address.

The integration was developed on two models, the IPC-C22S and the
IPC-C32S: see [Device support](#device-support) for what each one
gives.

Using this integration does not take your cameras away from Imou. They
stay set up in the Imou app, which is still where you change a
camera's password, its detection settings and its Wi-Fi, and they keep
talking to Imou's service as before. So this should not be seen as a
security measure. What it gives you is speed, and automations that
keep working when the internet connection or Imou's service does not.

This project is not affiliated with, endorsed by or supported by Imou
or Dahua. "Imou" and "Dahua" are trademarks of their owners.

---

## Device support

| Model | Firmware | Presence | Person picture | Low video | High video | Online and IP | Events |
|---|---|---|---|---|---|---|---|
| **IPC-C22S** | 2.680 | Yes | 1920x1080, sent by the camera | H.264, 640x480 | H.265, 1920x1080 | Yes | Yes |
| **IPC-C32S** | 3.020 | Yes | 640x352, taken when asked | H.264, 640x352 | H.265, 2304x1296 | Yes | Yes |

These two models were tested on real cameras, with the firmware
shown. Every other model is untested: other Imou cameras, and other
cameras built on Dahua firmware, may work, so please
[tell us](https://github.com/hardwaytech/imou-local/issues/new/choose)
how yours behaves. What was tried on these two, what was not, and how
to report another model is in [DEVICES.md](DEVICES.md).

## Requirements

- **Home Assistant 2026.11 or later.**
- **A camera that is already working in the Imou app**, on and on the
  network, and its serial number, user and password. Where to find
  them is in [DEVICE_DETAILS.md](DEVICE_DETAILS.md).
- **A fixed IPv4 address for Home Assistant.** The camera stores that
  address and refuses a host name. If the address changes, each camera
  has to be pointed at the new one (see
  [Troubleshooting](#troubleshooting)).
- **A network that lets the two reach each other.** The camera has to
  reach Home Assistant on TCP port 7070, and Home Assistant has to
  reach the camera on the ports listed in
  [DEVICE_DETAILS.md](DEVICE_DETAILS.md#network). On a single home
  network this is already the case. With the cameras on a network of
  their own, see [Cameras on another network](#cameras-on-another-network).

<!-- ha-marketplace:exclude-start -->
## Installation

Installation is easiest via the Marketplace, the place in Home
Assistant to get third-party integrations. Click the button below
(requires My Home Assistant configured), or open **Settings >
Marketplace**, choose **Add from link** and enter
`hardwaytech/imou-local`. The [instructions for adding a custom
repository](https://www.home-assistant.io/integrations/marketplace/#custom-repositories)
have the details. The integration can then be installed and updated
like any other.

[![Open your Home Assistant instance and open a repository inside the Marketplace.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=hardwaytech&repository=imou-local&category=integration)

If Home Assistant asks for a restart after installing, restart it.

### Manual installation

1. Download the [latest release](https://github.com/hardwaytech/imou-local/releases/latest)
   and unpack it.
2. Copy the folder `custom_components/imou_local` into the
   `custom_components` folder of your Home Assistant configuration
   (create `custom_components` if it is not there).
3. Restart Home Assistant.

An integration installed by hand is not updated by the Marketplace:
repeat the steps for each new release.
<!-- ha-marketplace:exclude-end -->

## Configuration

After installing, add your cameras one at a time. Go to **Settings >
Devices & services**, press **Add integration** and choose **Imou
Local**, or click the shortcut button below (requires My Home
Assistant configured). For the cameras after the first, use **Add
device** on the integration's page.

[![Add Integration to your Home Assistant instance.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=imou_local)

### Adding a camera

The dialog asks for three things.

#### serial

&nbsp;&nbsp;&nbsp;&nbsp;_(string) (Required)_ The camera's serial number: letters and digits, on the camera's label and in the Imou app. It can be typed in small letters.

#### user

&nbsp;&nbsp;&nbsp;&nbsp;_(string) (Required)_ The camera's user. `admin` is filled in, and is right unless another user was made on the camera.

#### password

&nbsp;&nbsp;&nbsp;&nbsp;_(string) (Required)_ The camera's own password. Unless it was changed in the Imou app, it is the safety code on the camera's label. It is not the password of your Imou account.

When you submit, Home Assistant does four things, in this order:

1. **It looks for the camera by its serial number** on Home
   Assistant's own network, and waits up to 3 seconds for the answer.
   No login is needed for this.
2. **It logs in to the camera once** and checks that the camera
   reports that same serial number.
3. **It turns on the camera's auto-register setting** and points it at
   this Home Assistant. This is the one setting of your camera that
   the integration ever writes.
4. **It waits up to 20 seconds for the camera to connect**, then makes
   the camera's entry and device.

Home Assistant then asks for the device's name and area, as it does
for every new device. The name it suggests is the one the camera
holds, where it holds one: an IPC-C32S holds the name it has in the
Imou app. A camera that holds none, as the IPC-C22S, is suggested as
"Camera" and its model. The name you give is the camera's name
everywhere: its entry, its device and its entities.

If a step fails, the dialog stays open and says which one and why. See
[Troubleshooting](#troubleshooting).

**A wrong password is sent only once.** A camera locks its account
after a few wrong logins in a row, so a login that the camera refused
is not sent again for 30 minutes, whatever you type, and after three
refused logins nothing is sent to that camera until the 30 minutes are
over.

### Changing a camera

Open the camera's entry menu and choose **Reconfigure**. The serial
number and the user are filled in. The password is never shown, and an
empty password field keeps the one there is. Reconfigure goes through
the same four steps as adding a camera, so it serves three purposes:

- **A new password or user.** Change it in the Imou app first:
  Reconfigure does not change it on the camera. The new login is kept
  only after the camera accepted it.
- **A replacement camera.** Type the new camera's serial number and
  password. The entry, the device, its area and its entities stay, and
  the device takes the new camera's model, firmware and MAC address.
  The old camera, if it is still connected, is told to stop
  connecting.
- **A camera that stopped connecting.** Submit the dialog as it is. It
  turns the camera's auto-register back on and points it at the
  address Home Assistant has today.

### Removing a camera

Delete the camera's entry. Its device and entities go with it, and the
camera is told to stop connecting: its auto-register is turned off,
over the connection it holds. The camera closes that connection when
it is told.

A camera that was not connected at that moment keeps the setting. It
tries every 8 seconds and is turned away each time, which costs
nothing but a line in the log every half hour. To turn the setting off
on such a camera, add it again and delete it while it is connected.

To remove the integration itself, delete every camera first, then
remove it in the Marketplace (or delete the `imou_local` folder) and
restart Home Assistant.

### Options

Everything works without any YAML. Three things can be changed in
`configuration.yaml`, and take effect after a restart:

```yaml
imou_local:
  port: 7070
  repeat: 60
  allowed_networks:
    - 192.0.2.0/24
```

#### port

&nbsp;&nbsp;&nbsp;&nbsp;_(integer) (Optional)_ The TCP port where Home Assistant waits for the cameras. Default `7070`. Each camera stores the port it was given, so after changing it, run **Reconfigure** on every camera, submitted as it is.

#### repeat

&nbsp;&nbsp;&nbsp;&nbsp;_(number) (Optional)_ While a person stays in view, how many seconds pass between two reports of that person, from 5 to 600. Default `60`. Each report fires the event and refreshes the Person image.

#### allowed_networks

&nbsp;&nbsp;&nbsp;&nbsp;_(list of networks) (Optional)_ The networks the cameras are on, such as `192.0.2.0/24`. When set, a connection from any other address is closed before anything is read, and **Add device** also looks for a camera at every address of these networks. Default: empty, which accepts a connection from any address and looks for cameras on Home Assistant's own network only.

### Cameras on another network

If your cameras are on a network of their own (a separate VLAN or
Wi-Fi), list it as `allowed_networks`. The search that **Add device**
makes on Home Assistant's own network does not cross to another one,
so without it the camera is not found. Your router also has to let:

- the cameras reach Home Assistant on TCP port 7070, and
- Home Assistant reach the cameras on UDP 37810, TCP 37777, TCP 554
  and TCP 80.

## What each camera gets

One entry and one device per camera, with six entities. Their ids are
made by Home Assistant from the name you gave the device: "Camera
Porch" gives `camera.camera_porch_low`, `binary_sensor.camera_porch_presence`
and so on.

| Entity | Kind | What it is |
|---|---|---|
| **Low** | `camera` | The camera's sub stream: H.264, 640 pixels wide. The one for dashboards |
| **High** | `camera` | The camera's main stream: H.265, full size |
| **Person** | `image` | The picture of the last person the camera reported |
| **Presence** | `binary_sensor` | On while the camera sees a person, and for one minute at least |
| **Online** | `binary_sensor` | On while the camera holds its connection to Home Assistant |
| **IP** | `sensor` | The address the camera is connected from |

The device page also shows the camera's model, firmware, MAC address
and serial number, as the camera reported them.

There is one more sensor for all cameras together,
`sensor.imou_local_cameras`: how many are connected, with the details
of each one as attributes.

Two events are there for automations that need more than the sensors
say: `imou_local_event` for each report of a person, and
`imou_local_picture` when the picture of that report is ready.

All of it, field by field, with the size of the pictures on each
model and example automations, is in [ENTITIES.md](ENTITIES.md).

## Troubleshooting

### Adding or reconfiguring a camera

| The dialog says | What it means |
|---|---|
| No camera with this serial number answered | A wrong number, the camera is off, or it is on a network that was not searched. The message names where it looked. For a camera on another network than Home Assistant's, see [Cameras on another network](#cameras-on-another-network) |
| The camera refused this user and password | The login was sent once, and is not sent again for 30 minutes. Type the right one. The password is the camera's own (the safety code on its label unless it was changed), not your Imou account's |
| The camera refused this very user and password a short while ago | The same wrong login was submitted again. It was not sent |
| The camera refused three logins | Nothing more is sent to this camera for the minutes the message names, so that its account is not locked |
| The camera with this serial number is already set up, as "…" | It has an entry. Use Reconfigure on that one |
| The camera is at …, and connections from there are turned away | It is on a network that `allowed_networks` does not list. Add the network, restart Home Assistant, add the camera again |
| The camera was found at …, but nothing answers on its port | The search reaches the camera and the login does not: TCP port 37777 of the camera is blocked on the way |
| The device at … reports another serial number after the login | Something answered the search with this serial number and is another device. It was left as it is |
| The camera took the setting but did not connect | The camera cannot reach Home Assistant's address and port. Its setting stays on: once the network lets it through, submit again |
| It did not work: … | The reason follows. "Its DVRIP settings are not as expected" means the camera has no auto-register setting where the integration looks for it: please send a camera report |
| Imou Local is not running | Its port could not be opened. The reason is in the Home Assistant log; see the last rows of the next table |

### Afterwards

| What you see | Why | What to do |
|---|---|---|
| A camera's **Online** is off | The camera is off or off the network, or its auto-register setting is no longer on | Check its power and its Wi-Fi. Then Reconfigure on its entry, submitted as it is: it finds the camera and turns the setting on again, or says why it cannot |
| Every camera went offline at once | Most likely Home Assistant's address changed. The cameras keep trying the old one | Reconfigure on each entry, submitted as it is. Then give Home Assistant a fixed address |
| A camera's video entities are unavailable | The camera is not connected to Home Assistant | The first row of this table |
| The video does not load, the camera is connected | TCP port 554 of the camera is not reachable from Home Assistant, or the browser cannot play the stream | Try Low: it is H.264 and plays everywhere. High is H.265, which some browsers cannot play |
| **Presence** never turns on, **Online** is on | The camera does not report people, or reports them in a way the integration does not know | Check that human detection is on for the camera in the Imou app. On a model that is not listed in [DEVICES.md](DEVICES.md), please send a camera report |
| **Person** stays unknown after a restart | The picture is kept in memory | It is back with the next person the camera reports |
| Log: `refused its login. It is not tried again until its user or password is changed` | The user or password in the camera's entry is not the camera's any more | Reconfigure with the right one |
| Log: `refused its login for the still image` | The camera took the login for its connection but not for its picture | It is asked again after the camera's next connection, or after Reconfigure. If it repeats, the camera's account may be locked: wait a few minutes |
| Log: `its DeviceID is not the serial of a camera that is set up` | A camera with auto-register on has no entry: its entry was deleted while it was not connected | Add it with **Add device**. To make it stop, see [Removing a camera](#removing-a-camera) |
| Log: `reports another serial number` | A device states one camera's serial number and, after the login, reports another | Reconfigure with the serial number on the camera's label |
| Log: `not in allowed_networks` | Something outside the networks you listed connected to the port | If it is a camera on another network, add that network and restart Home Assistant |
| Log: `Could not listen on port 7070` | Something else on the host uses the port | Choose another `port`, restart, and Reconfigure each camera as it is |

For more detail about the pictures, turn on debug logging on the
integration's page. Passwords are never written to the log.

## Limitations

- **Two models are tested.** See [DEVICES.md](DEVICES.md).
- **Reconfigure has so far only run against a simulated camera** (the
  test suite), not yet on a real one. Adding and removing a camera
  have run on real cameras of both models, and listening to the
  cameras, their pictures and their video are in daily use on them.
- **People only.** Plain motion and everything else a camera reports
  is ignored. There is no pan and tilt, no two-way audio, no siren or
  light control, no playback of recordings, and no access to the
  camera's settings.
- **The picture of a person is the camera's own**, at the size the
  camera makes: 640x352 on the IPC-C32S. It is kept in memory, one per
  camera, and gone after a restart until the next person.
- **Home Assistant needs an address the camera can reach, and should
  keep it.** Installations where Home Assistant sits behind address
  translation, such as a container on a bridge network, are untested:
  the camera would be given an address it cannot reach. Home Assistant
  OS, and a container with host networking, have the address the
  camera needs.
- **IPv4 only.**
- **A camera has one auto-register setting.** If yours already
  registers with something else, such as a recorder, adding it here
  points it at Home Assistant instead.
- **The traffic is not encrypted.** The password itself is never sent
  for the camera's connection, but the events, the pictures and the
  video cross your network in the clear, as they do with any local
  camera protocol. See [HOW_IT_WORKS.md](HOW_IT_WORKS.md#security-model).
- **A login the camera refuses is not retried by itself.** After a
  password change in the Imou app, run Reconfigure.
- **The options are YAML only**, and the dialogs are in English only.
- **Battery-powered cameras are untested.**

## How it works

A camera with its auto-register setting on opens a TCP connection to
Home Assistant and keeps it. Home Assistant logs in to the camera over
that connection, subscribes to its events, and asks it for pictures.
The video is fetched from the camera only while someone looks.
[HOW_IT_WORKS.md](HOW_IT_WORKS.md) has the connection step by step,
the protocol, and the security model. To report a security problem,
see [SECURITY.md](SECURITY.md).

## Contributing

Reports of how other models behave are the most useful contribution:
use the **Camera report** form under
[Issues](https://github.com/hardwaytech/imou-local/issues/new/choose).
Take the camera's serial number and password out of anything you
paste.

For code, see [AGENTS.md](AGENTS.md) for how the project is laid out,
tested and linted. The protocol tests run with Python alone:

```sh
python3 -m unittest discover -s tests/protocol -t .
```

and the full suite, inside Home Assistant, with [uv](https://docs.astral.sh/uv/):

```sh
uv run pytest
```

No test reaches a real camera.

## Acknowledgements

See [ACKNOWLEDGEMENTS.md](ACKNOWLEDGEMENTS.md).
