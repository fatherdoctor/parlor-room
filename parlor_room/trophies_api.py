"""Trophies: small pictures beside an agent's name, which a person gives and takes away.

`give` takes `{"chat": ID, "kind": KIND, "why": LINE, "id": TROPHY}` and `take` takes `{"id": TROPHY}`. Both are
routes for a signed-in owner, and there is no other way in: no command, no request of a member socket and no job. So
an agent cannot give a trophy, not to itself either.

A weekly trophy has one holder. When it is given again the earlier row stays, marked `moved`, and counts as a win.
Taking a trophy away removes its row, and with it that one win.

The rows are in one small file beside the access file, as the other choices of a person are, and `GET /api/sessions`
gives the trophies of each row of the chat list to every signed-in device. A damaged file shows no trophies.
"""

import json
import re
import time

from .config_store import write_atomic
from .room.catalog import open_rooms
from .room.pipeline import Refusal
from .routes import Route
from .settings_api import agent_of, beside, saving
from .site_config import MAX_SESSION_ID, room_text


# web/trophies/art.js has the names and the pictures.
KINDS = ("turd", "cup", "bug", "broom", "owl", "ring", "star", "bolt")
WEEKLY = ("star", "bolt")
MAX_WHY = 80
# Far above what people give. It bounds the read of a damaged file, and no write goes over it.
MAX_FILE = 16 * 1024 * 1024
KEYS = {"id", "agent", "kind", "why", "at", "by", "moved"}
IDENT = re.compile(r"[0-9a-f]{32}")
ACCOUNT = re.compile(r"[A-Za-z0-9_-]{1,64}")


def reason(value):
    """The line of a trophy, or ValueError. Its length is counted as the field of the page counts it: in UTF-16."""
    if len(room_text(value, "A reason", MAX_WHY).encode("utf-16-le")) > 2 * MAX_WHY:
        raise ValueError("The reason is too long")
    return value


def is_ident(value):
    return isinstance(value, str) and IDENT.fullmatch(value) is not None


def good_row(row):
    return (isinstance(row, dict) and set(row) == KEYS and is_ident(row["id"])
            and isinstance(row["agent"], str) and 0 < len(row["agent"]) <= MAX_SESSION_ID
            and isinstance(row["kind"], str) and row["kind"] in KINDS and bool(reason(row["why"]))
            and type(row["at"]) is int and 0 <= row["at"] < 2 ** 40
            and isinstance(row["by"], str) and ACCOUNT.fullmatch(row["by"]) is not None
            and type(row["moved"]) is bool and not (row["moved"] and row["kind"] not in WEEKLY))


def once(pairs):
    """An object whose keys come once each. The parser alone would drop the earlier ones, and hide the damage."""
    if len(data := dict(pairs)) < len(pairs):
        raise ValueError("The file of the trophies is damaged")
    return data


def checked(text):
    """`(rows, taken)` of a file that is good as a whole: every row, each ID once, one holder of a weekly trophy.

    `taken` has the ID of every trophy that was taken away: a late repeat of its give must not bring it back."""
    data = json.loads(text, object_pairs_hook=once)
    if not isinstance(data, dict) or set(data) != {"trophies", "taken"} or len(text) > MAX_FILE:
        raise ValueError("The file of the trophies is damaged")
    rows, taken = data["trophies"], data["taken"]
    if not (isinstance(rows, list) and isinstance(taken, list) and all(map(good_row, rows))
            and all(map(is_ident, taken))):
        raise ValueError("The file of the trophies is damaged")
    idents = [row["id"] for row in rows] + taken
    held = [row["kind"] for row in rows if row["kind"] in WEEKLY and not row["moved"]]
    if len(set(idents)) < len(idents) or len(set(held)) < len(held):
        raise ValueError("The file of the trophies is damaged")
    return rows, taken


def stored(access):
    """`(rows, taken, whole)`, the oldest first. A damaged file has none and is not `whole`. A file that cannot be read
    at all raises OSError: it can be good, so nothing may take its place."""
    try:
        with open(beside(access, "trophies"), encoding="utf-8") as source:
            return *checked(source.read(MAX_FILE + 1)), True
    except FileNotFoundError:
        return [], [], True
    except (ValueError, RecursionError):
        return [], [], False


def write(access, rows, taken, whole):
    """Replace the file. The caller holds the lock of the access file. One that is damaged is kept under a new name.

    The newest row is held to the rules for reading: one bad row would make the whole file count as damaged."""
    if rows and not good_row(rows[-1]):
        raise Refusal(422, "invalid_trophy")
    text = json.dumps({"trophies": rows, "taken": taken}) + "\n"
    if len(text) > MAX_FILE:
        raise Refusal(409, "too_many")
    path = beside(access, "trophies")
    if not whole:
        path.replace(beside(access, f"trophies.failed-{time.time_ns()}"))
    write_atomic(path, text)


def shown(settings):
    """`{chat ID: {"now": [...], "wins": {...}}}` for each row of the chat list whose agent has a trophy or a win.

    `now` has the newest first. `wins` counts every win of a weekly trophy, the present one too, with the last date."""
    try:
        rows = stored(settings.access)[0] if settings.access is not None else []
    except OSError:
        rows = []
    if not rows:
        return {}
    names = {account["id"]: account["label"] for account in settings.access.accounts()["accounts"]}
    agents = {}
    for row in reversed(rows):
        found = agents.setdefault(row["agent"], {"now": [], "wins": {}})
        if not row["moved"]:
            found["now"].append({**{key: row[key] for key in ("id", "kind", "why", "at")}, "by": names.get(row["by"])})
        if row["kind"] in WEEKLY:
            found["wins"].setdefault(row["kind"], {"count": 0, "last": row["at"]})["count"] += 1
    chats = {chat: chat for chat in settings.sessions}
    chats.update((room.id, room.members[0].member_id) for room in open_rooms(settings)
                 if room.form == "direct" and room.members)
    return {chat: agents[agent] for chat, agent in chats.items() if agent in agents}


def give(request):
    """Give one trophy, once for each `id`: the page makes one for each intended trophy, so a give that is sent again
    after a lost answer is answered as the first one was."""
    access, body = request.settings.access, request.body
    if (agent := agent_of(request.settings, body.get("chat"))) is None:
        raise Refusal(422, "invalid_agent")
    if not is_ident(ident := body.get("id")):
        raise Refusal(422, "invalid_id")
    kind = body.get("kind")
    if not isinstance(kind, str) or kind not in KINDS:
        raise Refusal(422, "invalid_kind")
    try:
        why = reason(body.get("why"))
    except ValueError:
        raise Refusal(422, "invalid_why") from None
    rows, taken, whole = stored(access)
    if ident in taken:
        raise Refusal(404, "unknown_trophy")
    if first := next((row for row in rows if row["id"] == ident), None):
        if (first["agent"], first["kind"], first["why"]) != (agent, kind, why):
            raise Refusal(409, "already_given")
        return {"ok": True}
    if kind in WEEKLY:
        rows = [{**row, "moved": True} if row["kind"] == kind else row for row in rows]
    rows.append({"id": ident, "agent": agent, "kind": kind, "why": why, "at": int(time.time()),
                 "by": request.device.account_id, "moved": False})
    write(access, rows, taken, whole)
    return {"ok": True}


def take(request):
    """Take away a trophy that its agent still has. One that moved on is a win on record, and stays."""
    rows, taken, whole = stored(request.settings.access)
    row = next((row for row in rows if row["id"] == request.body.get("id")), None)
    if row is None:
        raise Refusal(404, "unknown_trophy")
    if row["moved"]:
        raise Refusal(409, "trophy_moved")
    write(request.settings.access, [other for other in rows if other is not row], [*taken, row["id"]], whole)
    return {"ok": True}


ROUTES = {
    ("POST", "/api/trophies/give"): Route(handler=saving(give), action="trophy_give"),
    ("POST", "/api/trophies/take"): Route(handler=saving(take), action="trophy_take"),
}
