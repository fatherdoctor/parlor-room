"""How much of its limits each agent family has used: `GET /api/usage`, from the one file that `usage_file` names.

A program of the site writes the file (docs/configuration.md, "Usage"). It is only read, and only the values of the shape
below go to the page, so another file that is named by mistake gives nothing away. No file is no usage. A file that is too
large or has another shape is no usage either, with one line in the log.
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


def meter(raw):
    if raw["window"] not in WINDOWS:
        raise ValueError("a window is unknown")
    resets_at = raw.get("resets_at")
    return {"label": word(raw["label"], 40), "window": raw["window"], "used": whole(raw["used"], 100),
            "resets_at": None if resets_at is None else whole(resets_at, 2 ** 40)}


WRONG = (ValueError, KeyError, TypeError, AttributeError)


def good(check, rows):
    """What `check` gives for each row, without the rows that it refuses."""
    out = []
    for row in rows:
        try:
            out.append(check(row))
        except WRONG:
            continue
    return out


def parse(raw):
    """The families of a file. Every value is checked and copied by name; a key that is not known here stays out."""
    if type(raw) is not dict or raw.get("version") != 1 or type(raw.get("families")) is not dict:
        raise ValueError("it has another shape")

    def family(name):
        row = raw["families"][name]
        return name, {"read_at": whole(row["read_at"], 2 ** 40), "meters": good(meter, row["meters"][:MAX_METERS])}
    return dict(good(family, FAMILIES))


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
    """The families of the file, and what is wrong with it or None. The words hold no part of the file."""
    try:
        return read(path), None
    except OSError as error:
        return {}, f"the usage file cannot be read ({type(error).__name__})"
    except (ValueError, RecursionError) as error:
        # The JSON reader has a type of its own, and its words can hold a part of the file.
        return {}, f"the usage file is not used: {error if type(error) is ValueError else 'it is no JSON'}"


class Kept:
    """The last answer, and the last trouble in the log: one line for each trouble is enough."""

    path, until, families, trouble = None, 0, {}, None

    @classmethod
    def of(cls, path):
        if path != cls.path or CLOCK() >= cls.until:
            families, trouble = look(path)
            if trouble and trouble != cls.trouble:
                print(f"Parlor Room shows no usage: {trouble}", file=sys.stderr, flush=True)
            cls.path, cls.until, cls.families, cls.trouble = path, CLOCK() + KEEP_SECONDS, families, trouble
        return cls.families


CLOCK = time.monotonic


def usage(request):
    path = request.settings.usage_file
    return Response(200, {"families": Kept.of(path) if path is not None else {}})


ROUTES = {("GET", "/api/usage"): Route(handler=usage)}
