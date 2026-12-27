# Entities and events

Everything Imou Local puts into Home Assistant: the entities on each
camera's device, the one sensor for all cameras, the two events, and
how the picture of a person is made on each model.

Nothing here is polled. Every entity changes when the camera's own
connection says so.

- [The camera's device](#the-cameras-device)
- [Entities on each camera](#entities-on-each-camera)
- [The overview sensor](#the-overview-sensor)
- [Event: `imou_local_event`](#event-imou_local_event)
- [Event: `imou_local_picture`](#event-imou_local_picture)
- [The picture of a person](#the-picture-of-a-person)
- [Examples](#examples)

## The camera's device

Each camera is one entry under **Settings > Devices & services > Imou
Local**, and the entry has one device.

- **The entry and the device share one name.** Rename either and the
  other follows, with the names of the entities. The entity ids do not
  change with a rename.
- **Device info** shows the manufacturer (Imou), the model, the
  firmware, the MAC address and the serial number, as the camera
  reported them at its last connection. They are kept, so they are
  known after a restart before the camera connects again. No sensor
  repeats them; in a template they are
  `device_attr('<any entity of the camera>', 'model')`, and
  `sw_version` and `serial_number` the same way.
- **Disabling the entry** ends the camera's connection. The camera
  keeps trying and is turned away until the entry is enabled again.
- **The entry stores** the camera's serial number, user and password,
  and never its address.

### The camera's short name

The events, and the attributes of the overview sensor, name a camera
by a short name: the device's name in small letters with underscores,
without a leading "Camera". "Camera Back Garden" is `back_garden`, and
"Driveway" is `driveway`.

The short name follows a rename. If two cameras have the same name,
the second one gets `_2`. An automation that must survive a rename
should match on `device_id` or `deviceId` instead.

## Entities on each camera

The entity ids are made by Home Assistant from the device's name when
the camera is added. For a device named "Camera Porch":

| Entity | Example id | Category |
|---|---|---|
| [Low](#low-and-high) | `camera.camera_porch_low` | |
| [High](#low-and-high) | `camera.camera_porch_high` | |
| [Person](#person) | `image.camera_porch_person` | |
| [Presence](#presence) | `binary_sensor.camera_porch_presence` | |
| [Online](#online) | `binary_sensor.camera_porch_online` | Diagnostic |
| [IP](#ip) | `sensor.camera_porch_ip` | Diagnostic |

Take an id from the entity itself, never build it from a camera's
name: it stays as it was made when the camera is renamed later.

### Low and High

The camera's two video streams, as `camera` entities.

| | Stream | Codec | IPC-C22S | IPC-C32S |
|---|---|---|---|---|
| **Low** | The camera's sub stream | H.264 | 640x480 | 640x352 |
| **High** | The camera's main stream | H.265 | 1920x1080 | 2304x1296 |

- **Low is the one for dashboards.** It is light and plays in every
  browser. High is H.265: a browser that cannot play H.265 shows
  nothing for it.
- **The video is fetched from the camera only while someone looks**,
  over RTSP (port 554), with the login the camera accepted for its
  connection.
- **Available means connected.** Both are available while the camera
  holds its connection, and for 30 seconds after it ended, so that a
  camera that reconnects does not blank a dashboard. A camera that is
  off shows as unavailable instead of as a video that never loads.
- **The still image** of both entities is the camera's own picture,
  fetched over HTTP. If that fails for another reason than the login,
  a frame of the video is taken instead.
- **A camera that moved** to another address is followed at its next
  connection. Nothing stores the address.

### Person

An `image` entity: the picture of the last person the camera reported.

| | |
|---|---|
| State | The time the picture reached Home Assistant |
| `source` | How the picture was made: `camera`, `snapshot` or `still`. See [The picture of a person](#the-picture-of-a-person) |
| `action` | `Start` if it is the picture of the moment the person was first seen, `Repeat` if the person was still there |
| `width`, `height` | The picture's size in pixels |
| `camera_time` | The camera's own time for the picture, when the camera sent it by itself; empty otherwise |

- **It is kept in memory**, one picture per camera. After a restart of
  Home Assistant the entity is unknown until the camera reports its
  next person.
- **Nothing is written to disk.** To keep a picture, save it with the
  `image.snapshot` action: see the [examples](#examples).

### Presence

A `binary_sensor` with device class `motion`: on while the camera sees
a person.

- **On** at the camera's report of a person.
- **Off** at the camera's report that the person is gone, but not
  before it has been on for one minute, so that someone who only walks
  past can still be seen on a dashboard and acted on.
- **It stays on without a break** while the person stays.
- **It also turns off** when the camera's connection ends, and when a
  person the camera never reported as gone has not been reported again
  for 2.5 times `repeat` (150 seconds with the default), so it cannot
  stay on forever.

This is the entity to trigger an automation on when a camera sees
someone.

### Online

A `binary_sensor` with device class `connectivity`: on while the
camera holds its connection to Home Assistant. A camera that loses its
connection tries again every 8 seconds, by itself.

### IP

A `sensor`: the address the camera is connected from. Unknown while
the camera is not connected.

## The overview sensor

`sensor.imou_local_cameras` is there once, for all cameras. Its state
is the number of cameras connected. It has one attribute per camera,
under the camera's [short name](#the-cameras-short-name):

| Field | Value |
|---|---|
| `connected` | `true` while the camera holds its connection |
| `address` | Where it connected from |
| `since` | When that connection started |
| `person` | `true` between the camera's report of a person and its report that the person is gone |
| `last_person` | The last time a person was reported |
| `pictures` | `true` when the camera sends the pictures it takes by itself (IPC-C22S), `false` when it is asked for them (IPC-C32S) |

A camera that has never connected since Home Assistant started has
only `connected: false`.

## Event: `imou_local_event`

Fired for every report of a person. The Presence sensor is enough for
most automations; the event is for what the sensor does not say: each
repeat while a person stays, and the camera's own name for what it
saw.

| Field | Value |
|---|---|
| `msgType` | `human` while a person is seen; `humanStop` when the camera says the person is gone |
| `action` | `Start` when the person is first seen, `Repeat` while the person stays, `Stop` when the person is gone |
| `camera` | The camera's [short name](#the-cameras-short-name), such as `porch` |
| `device_id` | The camera's device in Home Assistant |
| `deviceId` | The camera's serial number |
| `code` | The camera's own event: `SmartMotionHuman` (IPC-C22S) or `Intelligent` (IPC-C32S) |
| `localTime` | The camera's time for the event, as `20261226T203815`. For a repeat, Home Assistant's time |
| `source` | Always `local` |

The camera sends a start when it sees a person and a stop when the
person is gone. In between, Home Assistant fires the event again every
`repeat` seconds (60 by default) with `action: Repeat`, for at most 30
minutes.

An example of a first report:

```yaml
event_type: imou_local_event
data:
  msgType: human
  deviceId: 0A00EXAMPLE0001
  device_id: 3f6d2c0e9a7b4d1e8c5f0a1b2c3d4e5f
  camera: porch
  code: SmartMotionHuman
  action: Start
  localTime: 20261226T203815
  source: local
```

## Event: `imou_local_picture`

Fired when the picture of a report is in the camera's Person image:
shortly after each `imou_local_event` with `msgType: human`. If no
picture could be had, the event is not fired.

| Field | Value |
|---|---|
| `camera` | The camera's short name, as in the report |
| `device_id` | The camera's device in Home Assistant |
| `deviceId` | The camera's serial number |
| `entity_id` | The Person image that holds the picture |
| `code`, `action`, `localTime` | As in the report the picture belongs to |
| `source` | `camera`, `snapshot` or `still`: see below |
| `width`, `height` | The picture's size in pixels |
| `size` | The picture's size in bytes |

## The picture of a person

Every report of a person gets one picture, and it is always a picture
the camera itself takes. Which one depends on what the camera can do:

| `source` | What it is | When |
|---|---|---|
| `camera` | The picture the camera takes at the moment it detects the person. The camera sends it by itself, over the connection it already holds | IPC-C22S, when a person is first seen |
| `snapshot` | A picture the camera takes when Home Assistant asks for one, the moment the report arrives. Asked and sent over the connection the camera already holds | IPC-C32S, when a person is first seen and at each repeat |
| `still` | The camera's still image, fetched over HTTP when the report arrives | IPC-C22S, at each repeat while a person stays, and when its own picture has not arrived 3 seconds after the report. IPC-C32S, only when its snapshot has not come 2 seconds after it was asked |

What that gives on each model:

| | IPC-C22S | IPC-C32S |
|---|---|---|
| Picture when a person is first seen | `camera`, 1920x1080, 160 to 170 KB | `snapshot`, 640x352, about 16 KB |
| How soon after the report | 0.2 to 1.0 s | A few hundredths of a second |
| Picture at each repeat | `still`, 1920x1080 | `snapshot`, 640x352 |
| If that fails | `still`, then a frame of the Low video | `still`, 640x352. Its video is never opened for a picture |

- **The IPC-C22S's own picture is the one of the detection.** The
  camera stamps it with its own time, which the Person image shows as
  `camera_time`.
- **The IPC-C32S picture is small because the camera makes it small.**
  640x352 is the only size its snapshot encoder has, whichever way the
  picture is asked for. It can be up to a second old.
- **Only pictures of people are asked for.** The cameras take pictures
  of plain motion too; those are not wanted and are dropped.
- **Which way a camera works** is the `pictures` field of the
  [overview sensor](#the-overview-sensor). A camera is asked once per
  connection whether it sends its own pictures.
- **With no picture at all**, nothing is announced and the Person
  image keeps the one it had.

## Examples

### Do something when a camera sees a person

The Presence sensor is the trigger. In the automation editor it is
"Motion detected".

```yaml
triggers:
  - trigger: state
    entity_id: binary_sensor.camera_porch_presence
    to: "on"
actions:
  - action: light.turn_on
    target:
      entity_id: light.porch
```

### Save the picture of each visit

Wait for the picture of the first report, then save it. The folder has
to be one Home Assistant is allowed to write to
(`allowlist_external_dirs`).

```yaml
triggers:
  - trigger: event
    event_type: imou_local_picture
    event_data:
      action: Start
actions:
  - action: image.snapshot
    target:
      entity_id: "{{ trigger.event.data.entity_id }}"
    data:
      filename: >-
        /media/people/{{ trigger.event.data.camera }}/{{ trigger.event.data.localTime }}.jpg
```

Leave out `action: Start` to save a picture at each repeat as well.

### React to one camera's reports, repeats included

```yaml
triggers:
  - trigger: event
    event_type: imou_local_event
    event_data:
      msgType: human
      camera: porch
```

### Know when a camera went offline

```yaml
triggers:
  - trigger: state
    entity_id: binary_sensor.camera_porch_online
    to: "off"
    for: "00:05:00"
```
