"""The settings that the person changes on the page: color, chat names and icons, chat order, and quick links.

`color` takes `{"color": VALUE}`: the name of a ready set, a color of the person's own as `#rrggbb`, or null for the
standard.

`chat` takes `{"chat": ID, "name": NAME, "look": WORD, "face": WORD}`: the name and the icon of one agent in the chat
list. All of them must be there, and null is the standard. The name is the one of the list alone: a room has a chat name
of its own for the same agent. The icon is one: for an agent that is in a room it is the one of the room. The label of
the configuration does not change, and an answer always holds it. A group room is no agent and takes only a `face`, its
picture in the list: a name (`/api/rooms/rename` changes it) and a color are refused. Its picture goes with the room.

`hidden` takes `{"chat": ID, "hidden": true}` or false. An owner can hide an agent row or restore it, even while
it is absent. Hiding changes the list only; it does not change access to the agent or its conversation.

`links` takes `{"links": [{"label": NAME, "url": ADDRESS}]}`: the whole list of the quick links that were added on the
page, in its order. The links of the configuration are not in it and stay as they are.

Each choice belongs to the person and not to a device, so it is in a small file beside the access file, and
`GET /api/sessions` applies them to every signed-in device. Only an owner gets hidden-row metadata. All other
settings are edited on the host.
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
from .site_config import MAX_LINK_LABEL, MAX_LINK_URL, MAX_SESSION_ID, parse_links


# The names of web/lib/colors.js without the standard one, which is stored as no choice.
COLOR_SETS = ("warm", "green", "violet", "gray", "lime", "charcoal")
OWN_COLOR = re.compile(r"#[0-9a-f]{6}")
# An agent that is not linked now can come back, so its choice stays. The oldest ones go.
MAX_CHATS = 200
MAX_LINKS = 20


def beside(access, name):
    return Path(access.path).with_name(f"{Path(access.path).name}.{name}")


def read_beside(access, name, limit, *, complete=False):
    """The JSON of a file of the person's choices, or None: no such file, or one that is damaged. A choice never keeps
    the page from its start."""
    try:
        with open(beside(access, name), encoding="utf-8") as source:
            text = source.read(limit + int(complete))
            if complete and len(text) > limit:
                return None
            return json.loads(text)
    except (OSError, ValueError, RecursionError):
        return None


def valid_color(value):
    return isinstance(value, str) and (value in COLOR_SETS or OWN_COLOR.fullmatch(value) is not None)


def read_color(access):
    """The chosen color, or None for the standard."""
    stored = read_beside(access, "color", 100)
    value = stored.get("color") if isinstance(stored, dict) else None
    return value if valid_color(value) else None


def checked_links(raw):
    """The list by the rule for the links of the configuration, with a limit. ValueError when one link is bad."""
    if isinstance(raw, list) and len(raw) > MAX_LINKS:
        raise ValueError("Too many quick links")
    return [{"label": link.label, "url": link.url} for link in parse_links(raw)]


def read_links(access):
    """The links that the person added, in their order. A file with one bad link gives none of them."""
    if access is None:
        return []
    # An escaped character outside the basic multilingual plane takes twelve bytes in the file.
    limit = MAX_LINKS * (12 * (MAX_LINK_LABEL + MAX_LINK_URL) + 40) + 20
    stored = read_beside(access, "links", limit)
    try:
        return checked_links(stored.get("links") if isinstance(stored, dict) else None)
    except ValueError:
        return []


def set_links(request):
    try:
        answer = {"links": checked_links(request.body.get("links"))}
    except ValueError:
        raise Refusal(422, "invalid_links") from None
    write_atomic(beside(request.settings.access, "links"), json.dumps(answer) + "\n")
    return answer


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


def valid_ids(values):
    """Keep the first occurrence of each printable, bounded ID in a stored list."""
    if not isinstance(values, list):
        return []
    return list(dict.fromkeys(value for value in values
                              if isinstance(value, str) and 0 < len(value) <= MAX_SESSION_ID
                              and value.isprintable()))


def read_order(access):
    stored = read_beside(access, "order", 4_000_000)
    if not isinstance(stored, dict):
        return [], []

    return valid_ids(stored.get("order")), valid_ids(stored.get("away"))


def read_hidden(access):
    """Read hidden IDs in oldest-first order; a damaged file hides nobody."""
    if access is None:
        return []
    # JSON can encode each supplementary character as two six-character escapes.
    limit = len('{"hidden": []}\n') + MAX_CHATS * (12 * MAX_SESSION_ID + 4)
    stored = read_beside(access, "hidden", limit, complete=True)
    if not isinstance(stored, dict):
        return []
    return valid_ids(stored.get("hidden"))[-MAX_CHATS:]


def write_hidden(access, hidden):
    """Replace the hidden IDs; the caller holds the access file lock."""
    kept = valid_ids(hidden)[-MAX_CHATS:]
    write_atomic(beside(access, "hidden"), json.dumps({"hidden": kept}) + "\n")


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


def set_hidden(request):
    chat, hidden = request.body.get("chat"), request.body.get("hidden")
    if not isinstance(hidden, bool):
        raise Refusal(422, "invalid_hidden")
    stored = read_hidden(request.settings.access)
    if not (isinstance(chat, str) and not hidden and chat in stored):
        if agent_of(request.settings, chat) is None:
            raise Refusal(422, "invalid_hidden")
    if hidden and chat not in stored:
        stored.append(chat)
        write_hidden(request.settings.access, stored)
    elif not hidden and chat in stored:
        stored.remove(chat)
        write_hidden(request.settings.access, stored)
    return {"chat": chat, "hidden": hidden}


def keep_choice(settings, chat, values):
    """Store the values that are not None for one row of the list, and return them. Without one the row has no choice."""
    chats = without_deleted(settings, read_chats(settings.access))
    chats.pop(chat, None)
    if given := {key: value for key, value in values.items() if value is not None}:
        chats[chat] = given
    write_chats(settings.access, chats)
    return given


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
    given = keep_choice(settings, chat, {"name": name, **({} if rooms else {"look": look, "face": face})})
    return {"chat": chat, "agent": agent, "given": given}


ORDER_ROUTE = ("POST", "/api/settings/order")
HIDDEN_ROUTE = ("POST", "/api/settings/hidden")
# Only the owner changes order and hidden rows.
PERMISSIONS[ORDER_ROUTE] = "owner"
PERMISSIONS[HIDDEN_ROUTE] = "owner"


ROUTES = {
    ORDER_ROUTE: Route(handler=saving(set_order), action="set_order"),
    HIDDEN_ROUTE: Route(handler=saving(set_hidden), action="set_hidden"),
    ("POST", "/api/settings/color"): Route(handler=saving(set_color), action="set_color"),
    ("POST", "/api/settings/chat"): Route(handler=saving(set_chat), action="set_chat"),
    ("POST", "/api/settings/links"): Route(handler=saving(set_links), action="set_links"),
}
