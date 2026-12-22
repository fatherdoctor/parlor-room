"""How the person who runs the rooms is shown there: the name, the color and the face that the person chose.

The choice belongs to the person and not to a device, so it is one small file beside the access file, as the color of the
page is. `GET /api/sessions` gives it to every signed-in device, and `POST /api/room/person` changes it. No agent gets it.
"""

import json
import re
from pathlib import Path

from .config_store import write_atomic
from .site_config import LOOKS, MAX_CHAT_NAME, RESERVED_CHAT_NAMES, chat_name_key, room_text


KEYS = ("name", "look", "face")
# The names of the person and of the whole room, and the empty key of a name that is only "@".
NO_CHAT_NAMES = RESERVED_CHAT_NAMES | {"everyone", "all", ""}
FACE = re.compile(r"[a-z]{2,16}")


def wrong_field(values):
    """The first of the three values that cannot be shown, or None. All three must be there; None is the standard."""
    try:
        # The rule of a chat name in the configuration. A bidi mark or another invisible character is not printable.
        if values["name"] is not None and chat_name_key(
                room_text(values["name"], "A chat name", MAX_CHAT_NAME)) in NO_CHAT_NAMES:
            return "name"
    except (KeyError, ValueError):
        return "name"
    if "look" not in values or values["look"] not in (None, *LOOKS):
        return "look"
    face = values.get("face")
    if "face" not in values or not (face is None or isinstance(face, str) and FACE.fullmatch(face)):
        return "face"
    return None


def person_path(access):
    return Path(access.path).with_name(Path(access.path).name + ".person")


def read_person(access):
    """The three values. A value that is missing or damaged is the standard, and the other two still count."""
    try:
        with open(person_path(access), encoding="utf-8") as source:
            stored = json.loads(source.read(1000))
    except (OSError, ValueError, RecursionError):
        stored = None
    if not isinstance(stored, dict):
        stored = {}
    standard = dict.fromkeys(KEYS)
    return {key: stored.get(key) if wrong_field({**standard, key: stored.get(key)}) is None else None for key in KEYS}


def write_person(access, values):
    """Keep three values that `wrong_field` let pass. The caller holds the lock of the access file."""
    write_atomic(person_path(access), json.dumps({key: values[key] for key in KEYS}) + "\n")
