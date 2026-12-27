# Supported devices

Imou Local was developed on two camera models. Both are listed here
with what was tried on them and what was not. Every other model is
**untested**: it may work fully, in part, or not at all, and the only
way to know is to try it. If you do, please send a
[camera report](https://github.com/hardwaytech/imou-local/issues/new/choose),
whether it worked or not.

The model and the firmware are the ones the camera itself reports.
Home Assistant shows them under "Device info" on the camera's device
page once the camera has connected.

## Tested models

| | IPC-C22S | IPC-C32S |
|---|---|---|
| Firmware tested | 2.680 | 3.020 |
| Connects to Home Assistant (auto-register) | Yes | Yes |
| Reports a person | Yes, as `SmartMotionHuman` | Yes, as `Intelligent` with event 336700 |
| Reports that the person is gone | Yes | Yes |
| Picture of the person | Sent by the camera itself, 1920x1080 | Taken when Home Assistant asks, 640x352 |
| Picture while the person stays | The camera's still image, 1920x1080 | Taken when Home Assistant asks, 640x352 |
| Low video | H.264, 640x480 | H.264, 640x352 |
| High video | H.265, 1920x1080 | H.265, 2304x1296 |
| Model, firmware and MAC address on the device | Yes | Yes |
| Name of a new camera | "Camera IPC-C22S" (it holds no name) | The name it has in the Imou app |
| Told to stop connecting (its entry is deleted) | Takes the setting and closes its connection | Takes the setting and closes its connection |

### IPC-C22S

- **Person.** The camera reports `SmartMotionHuman`, with a start and
  a stop.
- **Picture.** The camera takes a picture at the moment it detects the
  person and sends it by itself, over the connection it already holds.
  It reached Home Assistant 0.2 to 1.0 seconds after the report and
  was 1920x1080, 160 to 170 KB. It sends one per person, at the start.
  While the person stays, each further report gets the camera's still
  image instead, which is the same size.
- **Video.** Low is 640x480 H.264, High is 1920x1080 H.265.

### IPC-C32S

- **Person.** The camera reports `Intelligent`, and the kind of thing
  it saw is a number in the event's data: 336700 is a person. Other
  numbers are ignored.
- **Picture.** This firmware refuses to send pictures by itself. Home
  Assistant asks the camera for one the moment a report arrives, over
  the same connection, and the camera answers in a few hundredths of a
  second. The picture is 640x352, about 16 KB. That is the only size
  this camera's snapshot encoder makes, so no setting makes it larger.
  It can be up to a second old: the camera hands over the last picture
  its encoder made, and it makes one every half second to a second.
- **Video.** Low is 640x352 H.264, High is 2304x1296 H.265.

## What was tested, and how

**On real cameras of both models**, in daily use:

- the camera's connection to Home Assistant, the login over it, and
  the reconnection after the connection is lost;
- person reports, from the start to the stop, and the Presence sensor
  that follows them;
- the pictures, from each of the three sources (sent by the camera,
  taken when asked, and the still image);
- the model, firmware and MAC address the camera reports;
- both video streams, played through Home Assistant, and the still
  image of the camera entities. The still image came in 0.1 to 0.5
  seconds and the first video in 7 to 10 seconds;
- reading and writing the camera's auto-register setting.

**On real cameras of both models**, once on each camera:

- the **Add device** dialog from start to end, with the cameras on
  another network than Home Assistant's, named in `allowed_networks`;
- the name suggested for the new camera. An IPC-C22S holds no name of
  its own: where a camera keeps one, it has its serial number, so the
  suggestion is "Camera IPC-C22S". An IPC-C32S holds the name it has
  in the Imou app;
- **removing** a camera, which turns its auto-register off. Neither
  model confirms it: the camera takes the setting and closes its
  connection. The setting was read from each camera afterwards, and
  it was off.

**Against a simulated camera only** (the test suite in `tests/`), not
yet on a real one:

- **Reconfigure**, including the replacement of a camera by another.

**Not tried at all:**

- a camera that changes address while its video is being watched;
- a camera that loses power, or is reset to factory settings, while it
  is set up here. The auto-register setting is stored with the
  camera's other settings, so it is expected to survive a power cut
  and not to survive a factory reset. **Reconfigure** turns it on
  again;
- Home Assistant behind address translation (a container on a bridge
  network);
- IPv6;
- battery-powered cameras, doorbells and recorders.

## Other models

For an untested camera to work fully, it has to do what the two tested
models do:

| What the integration relies on | What happens without it |
|---|---|
| It answers Dahua's device search (UDP port 37810) with its serial number | **Add device** does not find it |
| It takes a login on TCP port 37777 with the camera's user and password | **Add device** says the login was refused, or that nothing answers |
| It has an auto-register setting (`RegisterServer` in its `DVRIP` settings) | **Add device** says the camera's settings are not as expected, or that the camera refused the setting |
| It reports a person as `SmartMotionHuman`, or as `Intelligent` with event 336700 | The camera connects and its video works, and **Presence** never turns on |
| It serves video over RTSP on port 554 at `/cam/realmonitor` | **Low** and **High** do not play |
| It sends its own pictures, or takes one when asked, or serves a still image over HTTP | **Person** stays empty |

Imou cameras run firmware made by Dahua, and these are Dahua's own
interfaces, so other Imou models and some Dahua-based cameras of other
brands are candidates. None of them has been tried.

Adding an untested camera is safe to try: the integration logs in
once, writes nothing unless the camera has the setting it expects, and
writes only that one setting. Removing the camera turns the setting
off again.

## Reporting a model

Use the **Camera report** form under
[Issues](https://github.com/hardwaytech/imou-local/issues/new/choose).
It asks for the model and firmware, whether **Add device** worked, and
which of the entities work. Take the camera's serial number and
password out of anything you paste.
