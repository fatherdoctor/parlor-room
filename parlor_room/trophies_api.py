"""Trophies: small pictures beside an agent's name, which a person gives and takes away.

`give` takes `{"chat": ID, "kind": KIND, "why": LINE}` and `take` takes `{"id": TROPHY}`. Both are routes for a
signed-in owner, and there is no other way in: no command, no request of a member socket and no job. So an agent
cannot give a trophy, not to itself either.

A weekly trophy has one holder. When it is given again the earlier row stays, marked `moved`, and counts as a win.
Taking a trophy away removes its row, and with it that one win.

The rows are in one small file beside the access file, as the other choices of a person are, and `GET /api/sessions`
gives the trophies of each row of the chat list to every signed-in device. A damaged row shows no trophy.
"""

import json
import re
import secrets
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
MAX_ROWS = 2000
# An escaped character outside the basic multilingual plane takes twelve bytes in the file.
MAX_FILE = MAX_ROWS * (12 * (MAX_WHY + MAX_SESSION_ID) + 200)
KEYS = {"id", "agent", "kind", "why", "at", "by", "moved"}
ACCOUNT = re.compile(r"[A-Za-z0-9_-]{1,64}")


def good_row(row):
    try:
        return (set(row) == KEYS and re.fullmatch(r"[0-9a-f]{12}", row["id"]) is not None
                and 0 < len(row["agent"]) <= MAX_SESSION_ID and row["kind"] in KINDS
                and room_text(row["why"], "A reason", MAX_WHY) == row["why"]
                and type(row["at"]) is int and 0 <= row["at"] < 2 ** 40
                and ACCOUNT.fullmatch(row["by"]) is not None and type(row["moved"]) is bool)
    except (KeyError, TypeError, ValueError):
        return False


def stored(access):
    """`(rows, whole)`: the good rows, the oldest first, and whether the file holds nothing else."""
    try:
        with open(beside(access, "trophies"), encoding="utf-8") as source:
            text = source.read(MAX_FILE + 1)
        rows = json.loads(text)["trophies"] if len(text) <= MAX_FILE else None
    except FileNotFoundError:
        return [], True
    except (OSError, ValueError, RecursionError, KeyError, TypeError):
        return [], False
    if not isinstance(rows, list):
        return [], False
    good = [row for row in rows if good_row(row)]
    return good, len(good) == len(rows)


def write(access, rows, whole):
    """Replace the file. The caller holds the lock of the access file. One that is damaged is kept beside it first."""
    path = beside(access, "trophies")
    if not whole:
        path.replace(beside(access, "trophies.failed"))
    write_atomic(path, json.dumps({"trophies": rows}) + "\n")


def shown(settings):
    """`{chat ID: {"now": [...], "wins": {...}}}` for each row of the chat list whose agent has a trophy or a win.

    `now` has the newest first. `wins` counts every win of a weekly trophy, the present one too, with the last date."""
    if settings.access is None or not (rows := stored(settings.access)[0]):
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
    chats.update((room.id, room.members[0].member_id) for room in open_rooms(settings) if room.form == "direct")
    return {chat: agents[agent] for chat, agent in chats.items() if agent in agents}


def give(request):
    access, body = request.settings.access, request.body
    if (agent := agent_of(request.settings, body.get("chat"))) is None:
        raise Refusal(422, "invalid_agent")
    kind = body.get("kind")
    if not isinstance(kind, str) or kind not in KINDS:
        raise Refusal(422, "invalid_kind")
    try:
        why = room_text(body.get("why"), "A reason", MAX_WHY)
    except ValueError:
        raise Refusal(422, "invalid_why") from None
    rows, whole = stored(access)
    if len(rows) >= MAX_ROWS:
        raise Refusal(409, "too_many")
    if kind in WEEKLY:
        rows = [{**row, "moved": True} if row["kind"] == kind else row for row in rows]
    rows.append({"id": secrets.token_hex(6), "agent": agent, "kind": kind, "why": why, "at": int(time.time()),
                 "by": request.device.account_id, "moved": False})
    write(access, rows, whole)
    return {"trophies": shown(request.settings)}


def take(request):
    rows, whole = stored(request.settings.access)
    kept = [row for row in rows if row["id"] != request.body.get("id")]
    if len(kept) == len(rows):
        raise Refusal(404, "unknown_trophy")
    write(request.settings.access, kept, whole)
    return {"trophies": shown(request.settings)}


ROUTES = {
    ("POST", "/api/trophies/give"): Route(handler=saving(give), action="trophy_give"),
    ("POST", "/api/trophies/take"): Route(handler=saving(take), action="trophy_take"),
}
