from datetime import timedelta
import ipaddress
import socket
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

DOMAIN = "ha_ps5_remotecontrol"

CONF_CREDENTIALS = "credentials"
CONF_PASSCODE = "passcode"
CONF_ACCOUNT_ID = "account_id"
CONF_STREAM_RESOLUTION = "stream_resolution"
CONF_STREAM_FPS = "stream_fps"
CONF_STREAM_IDLE_TIMEOUT = "stream_idle_timeout"
CONF_MACROS = "macros"

DEFAULT_STREAM_RESOLUTION = "540p"
DEFAULT_STREAM_FPS = 3
DEFAULT_STREAM_IDLE_TIMEOUT = 120

STREAM_RESOLUTIONS = ("360p", "540p", "720p")

# Map friendly button aliases -> stream_client FeedbackEvent.Type names
BUTTON_ALIASES: dict[str, str] = {
    "up": "UP",
    "dpad_up": "UP",
    "down": "DOWN",
    "dpad_down": "DOWN",
    "left": "LEFT",
    "dpad_left": "LEFT",
    "right": "RIGHT",
    "dpad_right": "RIGHT",
    "cross": "CROSS",
    "x": "CROSS",
    "circle": "CIRCLE",
    "o": "CIRCLE",
    "square": "SQUARE",
    "triangle": "TRIANGLE",
    "l1": "L1",
    "r1": "R1",
    "l2": "L2",
    "r2": "R2",
    "l3": "L3",
    "r3": "R3",
    "options": "OPTIONS",
    "share": "SHARE",
    "create": "SHARE",
    "touchpad": "TOUCHPAD",
    "ps": "PS",
    "home": "PS",
}

# (entity_key, button_command, label, icon, hold_ms)
QUICK_BUTTONS: tuple[tuple[str, str, str, str, int], ...] = (
    ("ps", "ps", "PS", "mdi:sony-playstation", 100),
    ("ps_long", "ps", "PS (Long Press)", "mdi:sony-playstation", 1000),
    ("cross", "cross", "Cross", "mdi:alpha-x-circle-outline", 100),
    ("circle", "circle", "Circle", "mdi:alpha-o-circle-outline", 100),
    ("square", "square", "Square", "mdi:square-outline", 100),
    ("triangle", "triangle", "Triangle", "mdi:triangle-outline", 100),
    ("dpad_up", "dpad_up", "D-Pad Up", "mdi:arrow-up-bold-box-outline", 100),
    ("dpad_down", "dpad_down", "D-Pad Down", "mdi:arrow-down-bold-box-outline", 100),
    ("dpad_left", "dpad_left", "D-Pad Left", "mdi:arrow-left-bold-box-outline", 100),
    ("dpad_right", "dpad_right", "D-Pad Right", "mdi:arrow-right-bold-box-outline", 100),
    ("options", "options", "Options", "mdi:dots-horizontal", 100),
    ("share", "share", "Share", "mdi:share-variant", 100),
    ("touchpad", "touchpad", "Touchpad", "mdi:touchpad", 100),
    ("l1", "l1", "L1", "mdi:gamepad-round-left", 100),
    ("r1", "r1", "R1", "mdi:gamepad-round-right", 100),
    ("l2", "l2", "L2", "mdi:gamepad-round-left", 100),
    ("r2", "r2", "R2", "mdi:gamepad-round-right", 100),
    ("l3", "l3", "L3", "mdi:controller-classic-outline", 100),
    ("r3", "r3", "R3", "mdi:controller-classic-outline", 100),
)

# Short so a console switched on with the controller shows up quickly; a poll is one small UDP exchange
SCAN_INTERVAL = timedelta(seconds=3)
STATUS_TIMEOUT = 3.0
# The console stops answering status queries for 10-20 s while it changes power
# state; only report it unavailable after it has been silent this long. A fully
# powered-off console never answers, so this is also how long that takes to show.
UNAVAILABLE_AFTER = timedelta(seconds=30)
# How long the switch keeps showing the requested state while the console catches up
PENDING_STATE_SECONDS = 60


async def async_resolve_host(hass: "HomeAssistant", host: str) -> str:
    """Return IPv4 address for host, resolving DNS hostnames if needed."""
    try:
        ipaddress.ip_address(host)
        return host
    except ValueError:
        infos = await hass.loop.getaddrinfo(host, None, family=socket.AF_INET, type=socket.SOCK_DGRAM)
        return infos[0][4][0]
