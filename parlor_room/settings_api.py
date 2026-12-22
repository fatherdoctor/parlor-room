"""The route of the one setting that the person changes on the page: `POST /api/settings/color`.

It takes `{"color": VALUE}`: the name of a ready set, a color of the person's own as `#rrggbb`, or null for the
standard. The choice belongs to the person and not to a device, so it is one small file beside the access file, and
`GET /api/sessions` gives it to every signed-in device in its `site` block. All other settings are edited on the host.
"""

import json
import re
from pathlib import Path

from .config_store import write_atomic
from .routes import Response, Route


# The names of web/lib/colors.js without the standard one, which is stored as no choice.
COLOR_SETS = ("warm", "green", "violet", "gray", "lime")
OWN_COLOR = re.compile(r"#[0-9a-f]{6}")


def valid_color(value):
    return isinstance(value, str) and (value in COLOR_SETS or OWN_COLOR.fullmatch(value) is not None)


def color_path(access):
    return Path(access.path).with_name(Path(access.path).name + ".color")


def read_color(access):
    """The chosen color, or None for the standard. A file that is missing, damaged or holds another value is the
    standard: a color never keeps the page from its start."""
    try:
        with open(color_path(access), encoding="utf-8") as source:
            value = json.loads(source.read(100))["color"]
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return None
    return value if valid_color(value) else None


def set_color(request):
    value = request.body.get("color", "")
    if value is not None and not valid_color(value):
        return Response(422, {"error": "invalid_color"})
    access = request.settings.access
    # As for a send: the device can be revoked while the request waits, and nothing changes then.
    with access.locked():
        if not request.device.allowed():
            return Response(401, {"error": "Open a one-time Parlor Room link"})
        write_atomic(color_path(access), json.dumps({"color": value}) + "\n")
    return Response(200, {"color": value})


ROUTES = {("POST", "/api/settings/color"): Route(handler=set_color, action="set_color")}
