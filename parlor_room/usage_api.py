"""How much of its limits each agent family has used: `GET /api/usage`, from the one file that `usage_file` names.

A program of the site writes the file (docs/configuration.md, "Usage"). It is only read, and only the values of the shape
below go to the page, so another file that is named by mistake gives nothing away. No file is no usage. A file that is too
large or has another shape is no usage either, with one line in the log. A family or a meter with a wrong value is left out,
and one line names the family and the field, never the value.
"""

import json
import os
import stat
import sys
import time

from .routes import Response, Route


MAX_BYTES = 16 * 1024
FAMILIES = ("claude", "codex", "gemini")
MAX_METERS = 8
# The file is read at most once in this time, whatever the number of pages.
KEEP_SECONDS = 60
WINDOWS = ("week", "5h")


def whole(value, most):
    if type(value) is not int or not 0 <= value <= most:
        raise ValueError("a number is out of its range")
    return value


def word(value, limit):
    if not isinstance(value, str) or not 0 < len(value) <= limit or not value.isprintable():
        raise ValueError("a word is not printable text")
    return value


def seconds(value):
    return whole(value, 2 ** 40)


def known_window(value):
    if value not in WINDOWS:
        raise ValueError("a window is unknown")
    return value


class WrongField(ValueError):
    """A field is missing or wrong. The text is the name of the field, never its value."""


def field(row, name, check):
    """What `check` gives for this field of the row."""
    try:
        return check(row.get(name))
    except (ValueError, KeyError, TypeError, AttributeError):
        raise WrongField(name) from None


def meter(raw):
    return {"label": field(raw, "label", lambda value: word(value, 40)),
            "window": field(raw, "window", known_window),
            "used": field(raw, "used", lambda value: whole(value, 100)),
            "resets_at": field(raw, "resets_at", lambda value: None if value is None else seconds(value))}


def parse(raw):
    """The families of a file, and the places of what is left out for a wrong value.

    Every value is checked and copied by name; a key that is not known here stays out. A place holds only names of this
    module and the number of the meter, so no part of the file reaches the log.
    """
    if type(raw) is not dict or raw.get("version") != 1 or type(raw.get("families")) is not dict:
        raise ValueError("it has another shape")
    families, left_out = {}, []
    for name in FAMILIES:
        if any(key != name and key.lower() == name for key in raw["families"]):
            left_out.append(f"{name} (a key of families is not in small letters)")
        if name not in raw["families"]:
            continue
        row = raw["families"][name]
        try:
            read_at = field(row, "read_at", seconds)
            rows = field(row, "meters", lambda value: value[:MAX_METERS])
        except WrongField as error:
            left_out.append(f"{name} ({error})")
            continue
        meters = []
        for number, one in enumerate(rows, 1):
            try:
                meters.append(meter(one))
            except WrongField as error:
                left_out.append(f"{name} meter {number} ({error})")
        families[name] = {"read_at": read_at, "meters": meters}
    return families, left_out


def read(path):
    # A link is not followed, and a pipe holds nobody up.
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as source:
        if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
            raise ValueError("it is no regular file")
        data = source.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("it is too large")
    return parse(json.loads(data))


def look(path):
    """The families of the file, and the line for what is wrong with it or None. The line holds no part of the file."""
    none = "Parlor Room shows no usage: the usage file"
    try:
        families, left_out = read(path)
    except OSError as error:
        return {}, f"{none} cannot be read ({type(error).__name__})"
    except (ValueError, RecursionError) as error:
        # The JSON reader has a type of its own, and its words can hold a part of the file.
        return {}, f"{none} is not used: {error if type(error) is ValueError else 'it is no JSON'}"
    return families, f"Parlor Room leaves a part of the usage out: {', '.join(left_out)}" if left_out else None


class Kept:
    """The last answer, and the last trouble in the log: one line for each trouble is enough."""

    path, until, families, trouble = None, 0, {}, None

    @classmethod
    def of(cls, path):
        if path != cls.path or CLOCK() >= cls.until:
            families, trouble = look(path)
            if trouble and trouble != cls.trouble:
                print(trouble, file=sys.stderr, flush=True)
            cls.path, cls.until, cls.families, cls.trouble = path, CLOCK() + KEEP_SECONDS, families, trouble
        return cls.families


CLOCK = time.monotonic


def usage(request):
    path = request.settings.usage_file
    return Response(200, {"families": Kept.of(path) if path is not None else {}})


ROUTES = {("GET", "/api/usage"): Route(handler=usage)}
