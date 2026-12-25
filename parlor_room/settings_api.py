"""The settings that the person changes on the page: color, chat names and icons, and chat order.

`color` takes `{"color": VALUE}`: the name of a ready set, a color of the person's own as `#rrggbb`, or null for the
standard.

`chat` takes `{"chat": ID, "name": NAME, "look": WORD, "face": WORD}`: the name and the icon of one agent in the chat
list. All of them must be there, and null is the standard. The name is the one of the list alone: a room has a chat name
of its own for the same agent. The icon is one: for an agent that is in a room it is the one of the room. The label of
the configuration does not change, and an answer always holds it. A group room is no agent and takes only a `face`, its
picture in the list: a name (`/api/rooms/rename` changes it) and a color are refused. Its picture goes with the room.

Each choice belongs to the person and not to a device, so it is in a small file beside the access file, and
`GET /api/sessions` gives it to every signed-in device. All other settings are edited on the host.
"""

import json
import re
from contextlib import suppress
from pathlib import Path

from .config_store import write_atomic
from .person import KEYS, wrong_field
from .room.catalog import is_deleted, open_rooms
from .room.pipeline import Refusal
from .room.settings_api import icons, set_icon
from .routes import PERMISSIONS, Response, Route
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


def write_chats(access, chats):
    """Keep the choices. The caller holds the lock of the access file."""
    write_atomic(beside(access, "chats"), json.dumps(dict(list(chats.items())[-MAX_CHATS:])) + "\n")


def without_deleted(settings, chats):
    """The choices without those of the rooms that were deleted. A deleted ID never comes back."""
    return {chat: given for chat, given in chats.items() if chat in settings.sessions or not is_deleted(settings, chat)}


def kept_chats(settings):
    """`read_chats`, and the choice of a room goes out of the file at the first look after the room was deleted."""
    access = settings.access
    chats = read_chats(access)
    kept = without_deleted(settings, chats)
    if len(kept) < len(chats):
        # A file that cannot be written keeps nobody from the list: the next look tries again.
        with suppress(OSError), access.locked():
            # Read again: another device can have chosen since.
            write_chats(access, without_deleted(settings, read_chats(access)))
    return kept


def described(settings):
    """What `GET /api/sessions` says of the choices: `(color or None, {chat ID: given}, {room ID: members})`."""
    return (read_color(settings.access), kept_chats(settings),
            {room.id: found for room in open_rooms(settings) if (found := icons(room)) is not None})


def chosen_icons(settings):
    """`{agent ID: {"look", "face"}}` as the chat list draws them (web/sessions/names.js): a room that holds the agent
    decides, a group room before a direct one, and the file of the choices counts only for an agent in none."""
    held = {}
    for room in sorted(open_rooms(settings), key=lambda room: room.form == "direct"):
        for member in icons(room) or ():
            held.setdefault(member["id"], member)
    found = {agent: {key: given.get(key) for key in ("look", "face")}
             for agent, given in {**read_chats(settings.access), **held}.items()}
    return {agent: icon for agent, icon in found.items() if any(icon.values())}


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


def read_order(access):
    stored = read_beside(access, "order", 4_000_000)
    if not isinstance(stored, dict):
        return [], []

    def ids(field):
        values = stored.get(field)
        if not isinstance(values, list):
            return []
        return list(dict.fromkeys(value for value in values
                                  if isinstance(value, str) and 0 < len(value) <= MAX_SESSION_ID
                                  and value.isprintable()))

    return ids("order"), ids("away")


def chat_group(row):
    return row["kind"] == "room" and row.get("form") != "direct"


def ordered_rows(rows, order):
    if not order:
        return rows
    places = {chat: index for index, chat in enumerate(order)}
    return sorted(rows, key=lambda row: (chat_group(row), places.get(row["id"], len(places))))


def listed_chats(settings):
    return ([{"id": item.id, "kind": "session"} for item in settings.sessions.values()]
            + [{"id": room.id, "kind": "room", "form": room.form} for room in open_rooms(settings)])


def retained_order(order, away, listed):
    # Remember absences in the order we see them, independently of their positions in the menu.
    missing = set(order) - listed
    away = [item for item in away if item in missing]
    seen = set(away)
    away.extend(item for item in order if item in missing and item not in seen)
    expired = set(away[:-MAX_CHATS])
    return [item for item in order if item not in expired], away[-MAX_CHATS:]


def write_order(access, order, away):
    write_atomic(beside(access, "order"), json.dumps({"order": order, "away": away}) + "\n")


def kept_order(settings, rows):
    access = settings.access
    if access is None:
        return []
    stored = read_order(access)
    order, away = retained_order(*stored, {row["id"] for row in rows})
    if (order, away) != stored:
        with suppress(OSError), access.locked():
            # A move or a link can have arrived while this list was being built.
            stored = read_order(access)
            order, away = retained_order(*stored, {row["id"] for row in listed_chats(settings)})
            if (order, away) != stored:
                write_order(access, order, away)
    return order


def set_order(request):
    settings, body = request.settings, request.body
    chat, before = body.get("chat"), body.get("before")
    rows = listed_chats(settings)
    groups = {row["id"]: chat_group(row) for row in rows}
    for value in (chat,) if before is None else (chat, before):
        if not isinstance(value, str) or value not in groups:
            raise Refusal(404, "unknown_chat")
    if "before" not in body or (before is not None and (before == chat or groups[before] != groups[chat])):
        raise Refusal(422, "invalid_order")

    order, away = retained_order(*read_order(settings.access), groups.keys())
    known = set(order)
    order.extend(row["id"] for row in sorted(rows, key=chat_group) if row["id"] not in known)
    original = order.index(chat)
    order.remove(chat)
    if before is None:
        # The end belongs to this group, even if the other group follows it.
        peers = [index for index, item in enumerate(order) if groups.get(item) == groups[chat]]
        place = peers[-1] + 1 if peers else original
    else:
        place = order.index(before)
    order.insert(place, chat)
    write_order(settings.access, order, away)
    # Match the list's group order while keeping the saved positions of absent chats.
    visible = iter(ordered_rows(rows, order))
    return {"order": [next(visible)["id"] if item in groups else item for item in order]}


def set_color(request):
    value = request.body.get("color", "")
    if value is not None and not valid_color(value):
        raise Refusal(422, "invalid_color")
    write_atomic(beside(request.settings.access, "color"), json.dumps({"color": value}) + "\n")
    return {"color": value}


def agent_of(settings, chat):
    """The member ID of the agent that a row of the chat list stands for, or None for a group room: it is no agent."""
    if not isinstance(chat, str):
        raise Refusal(404, "unknown_chat")
    if chat in settings.sessions:
        return chat
    for room in open_rooms(settings):
        if room.id == chat:
            return room.members[0].member_id if room.form == "direct" else None
    raise Refusal(404, "unknown_chat")


def keep_choice(settings, chat, values):
    """Store the values that are not None for one row of the list, and return them. Without one the row has no choice."""
    chats = without_deleted(settings, read_chats(settings.access))
    chats.pop(chat, None)
    if given := {key: value for key, value in values.items() if value is not None}:
        chats[chat] = given
    write_chats(settings.access, chats)
    return given


def keep_icon(settings, agent, look, face):
    """Store the last chosen icon of an agent beside its list name. None for look or face removes that key."""
    existing = read_chats(settings.access).get(agent, {})
    given = {key: value for key, value in (("name", existing.get("name")), ("look", look), ("face", face))
             if value is not None}
    if given == existing:
        return given
    return keep_choice(settings, agent, given)


def set_chat(request):
    settings, body = request.settings, request.body
    chat = body.get("chat")
    agent = agent_of(settings, chat)
    if wrong := wrong_field(body):
        raise Refusal(422, f"invalid_{wrong}")
    name, look, face = (body[key] for key in KEYS)
    if agent is None:
        for key in ("name", "look"):
            if body[key] is not None:
                raise Refusal(422, f"invalid_{key}")
        return {"chat": chat, "agent": None, "given": keep_choice(settings, chat, {"face": face})}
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
    if chat == agent:
        given = keep_choice(settings, chat, {"name": name, "look": look, "face": face})
    else:
        keep_icon(settings, agent, look, face)
        given = keep_choice(settings, chat, {"name": name})
    return {"chat": chat, "agent": agent, "given": given}


ORDER_ROUTE = ("POST", "/api/settings/order")
# Like the other shared settings, order is changed by the owner.
PERMISSIONS[ORDER_ROUTE] = "owner"


ROUTES = {
    ORDER_ROUTE: Route(handler=saving(set_order), action="set_order"),
    ("POST", "/api/settings/color"): Route(handler=saving(set_color), action="set_color"),
    ("POST", "/api/settings/chat"): Route(handler=saving(set_chat), action="set_chat"),
}
