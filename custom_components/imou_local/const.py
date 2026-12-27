"""Names and numbers the files of this integration share."""

DOMAIN = "imou_local"
EVENT = "imou_local_event"            # fired for every person report
EVENT_PICTURE = "imou_local_picture"  # fired when the picture of a person report is there
SIGNAL = "imou_local_changed"         # dispatched when what the listener knows changed
SIGNAL_PICTURE = "imou_local_picture_{}"   # dispatched, per camera key, when its person picture changed
SIGNAL_PERSON = "imou_local_person_{}"     # dispatched, per camera key, with each person report

# An entry's data. The serial, user and password are the camera's own; nothing else is kept.
CONF_SERIAL = "serial"
CONF_USER = "user"
CONF_PASSWORD = "password"

DEFAULT_USER = "admin"
DEFAULT_PORT = 7070
DEFAULT_REPEAT = 60

# A camera that loses its connection dials again within about 10 seconds. Its video entities
# stay available for this long, so a reconnection does not blank a dashboard.
GRACE = 30.0

RTSP_PORT = 554

# A camera that sends its own picture of a person does so 0.4 to 1.0 s after its report. One that
# has not come after this long is replaced by the camera's still image.
PICTURE_WAIT = 3.0

# The presence sensor stays on at least this long, however short the person's visit.
MIN_PRESENCE = 60.0


def camera_key(entry) -> str:
    """What a camera is known by for as long as its entry lives: its device's identifier and the
    start of its entities' unique ids. It is the entry's own id. The serial would not do: a
    camera can be replaced."""
    return entry.entry_id
