"""The settings that the person changes on the page: `POST /api/settings/color` and `POST /api/settings/chat`.

`color` takes `{"color": VALUE}`: the name of a ready set, a color of the person's own as `#rrggbb`, or null for the
standard.

`chat` takes `{"chat": ID, "name": NAME, "look": WORD, "face": WORD}`: the name and the icon of one agent in the chat
list. All of them must be there, and null is the standard. The name is the one of the list alone: a room has a chat name
of its own for the same agent. The icon is one: for an agent that is in a room it is the one of the room. The label of
the configuration does not change, and an answer always holds it.

Each choice belongs to the person and not to a device, so it is in a small file beside the access file, and
`GET /api/sessions` gives it to every signed-in device. All other settings are edited on the host.
"""

import json
import re
from pathlib import Path

from .config_store import write_atomic
from .person import KEYS, wrong_field
from .room.catalog import open_rooms
from .room.pipeline import Refusal
from .room.settings_api import icons, set_icon
from .routes import Response, Route
from .site_config import MAX_SESSION_ID


# The names of web/lib/colors.js without the standard one, which is stored as no choice.
COLOR_SETS = ("warm", "green", "violet", "gray", "lime", "charcoal")
OWN_COLOR = re.compile(r"#[0-9a-f]{6}")
# An agent that is not linked now can come back, so its choice stays. The oldest ones go.
MAX_CHATS = 200


def beside(access, name):
    return Path(access.path).with_name(f"{Path(access.path).name}.{name}")


def read_beside(access, name, limit):
    """The JSON of a file of the person's choices, or None: no such file, or one that is damaged. A choice never keeps
    the page from its start."""
    try:
        with open(beside(access, name), encoding="utf-8") as source:
            return json.loads(source.read(limit))
    except (OSError, ValueError, RecursionError):
        return None


def valid_color(value):
    return isinstance(value, str) and (value in COLOR_SETS or OWN_COLOR.fullmatch(value) is not None)


def read_color(access):
    """The chosen color, or None for the standard."""
    stored = read_beside(access, "color", 100)
    value = stored.get("color") if isinstance(stored, dict) else None
    return value if valid_color(value) else None


def good_values(row):
    """The values of a stored row that can be shown. Each one counts alone."""
    standard = dict.fromkeys(KEYS)
    return {key: row[key] for key in KEYS
            if row.get(key) is not None and wrong_field({**standard, key: row[key]}) is None}


def read_chats(access):
    """What the person chose for each agent: `{ID: {"name", "look", "face"}}`, each key only with a good value."""
    stored = read_beside(access, "chats", MAX_CHATS * 2000)
    found = {}
    for chat, row in stored.items() if isinstance(stored, dict) else ():
        given = good_values(row) if isinstance(row, dict) else {}
        if given and len(chat) <= MAX_SESSION_ID:
            found[chat] = given
    return found


def described(settings):
    """What `GET /api/sessions` says of the choices: `(color or None, {chat ID: given}, {room ID: members})`."""
    return (read_color(settings.access), read_chats(settings.access),
            {room.id: found for room in open_rooms(settings) if (found := icons(room)) is not None})


def saving(act):
    """Run `act(request)` for a device that is still signed in: it can be revoked while the request waits, as for a
    send, and nothing changes then."""
    def handler(request):
        with request.settings.access.locked():
            if not request.device.allowed():
                return Response(401, {"error": "Open a one-time Parlor Room link"})
            try:
                return Response(200, act(request))
            except Refusal as refusal:
                return Response(refusal.code, {"error": refusal.error})
    return handler


def set_color(request):
    value = request.body.get("color", "")
    if value is not None and not valid_color(value):
        raise Refusal(422, "invalid_color")
    write_atomic(beside(request.settings.access, "color"), json.dumps({"color": value}) + "\n")
    return {"color": value}


def agent_of(settings, chat):
    """The member ID of the agent that a row of the chat list stands for. A group room is no agent."""
    if not isinstance(chat, str):
        raise Refusal(404, "unknown_chat")
    if chat in settings.sessions:
        return chat
    for room in open_rooms(settings):
        if room.id == chat and room.form == "direct":
            return room.members[0].member_id
    raise Refusal(404, "unknown_chat")


def set_chat(request):
    settings, body = request.settings, request.body
    chat = body.get("chat")
    agent = agent_of(settings, chat)
    if wrong := wrong_field(body):
        raise Refusal(422, f"invalid_{wrong}")
    name, look, face = (body[key] for key in KEYS)
    # A live member has the ID of its session. A member that was taken out of its room is not in it.
    rooms = []
    for room in open_rooms(settings):
        if all(member.member_id != agent for member in room.members):
            continue
        if (listed := icons(room)) is None:
            raise Refusal(503, "room_unavailable")
        if any(member["id"] == agent for member in listed):
            rooms.append(room)
    # First, because it can be refused: then nothing changed.
    set_icon(rooms, agent, look, face)
    given = {"name": name, **({} if rooms else {"look": look, "face": face})}
    chats = read_chats(settings.access)
    chats.pop(chat, None)
    if given := {key: value for key, value in given.items() if value is not None}:
        chats[chat] = given
    write_atomic(beside(settings.access, "chats"), json.dumps(dict(list(chats.items())[-MAX_CHATS:])) + "\n")
    return {"chat": chat, "agent": agent, "given": given}


ROUTES = {
    ("POST", "/api/settings/color"): Route(handler=saving(set_color), action="set_color"),
    ("POST", "/api/settings/chat"): Route(handler=saving(set_chat), action="set_chat"),
}
