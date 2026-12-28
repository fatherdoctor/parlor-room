"""The two routes of the border numbers of an exchange room (docs/designs/v05-exchange-room.md, sections 3.9 and
3.12).

    GET  /api/exchange/settings     the border numbers with their ceilings, and the revision
    POST /api/exchange/settings     `room`, `change`, `revision`, `preview`: the preview, or the applied values

One table of checks decides a change, so a preview and the same body sent to save give the same checks and the
same values; only `preview` and `revision` differ. A number is lowered freely and raised to its ceiling
(`records.BORDER`), a switch is true or false, and a value outside its limit is `422 invalid_setting`. The
`revision` the page read is `409 stale_revision` when it is no longer the stored one, and a room that is unknown
or that holds no `exchange` block is `404 no_exchange`, one answer for both (section 3.13).

The rows live in `exchange_settings` (section 3.4, owned by `border.py`) and the numbers the partner states in
`exchange_partner` (owned by `roster.py`); a table that cannot be read answers `503 exchange_unavailable` and
nothing is assumed, so a row that holds no value of its limit refuses, and so does the `revision` row when it holds
no whole number. `change` may hold the one word `match`: "match the partner" (section 3.9) proposes the lower
of this number and the number the partner states, and applies nothing by itself — the owner saves what it proposes
as an ordinary change. No pairing value, no invitation and no text of a message is read or answered here, and
`server.py` has checked the Host, the Origin, the cookie and the role before a handler.

`409 exchange_cut` of section 3.13 is not answered here yet: the state of the pairing lives in the key file of
`keys.py`, and that module is not built, so a cut pairing is not yet refused by this route.
"""

import json
from contextlib import contextmanager
from dataclasses import replace

from ..room import catalog, store
from ..room.api import refusal_response, refusing
from ..room.pipeline import Refusal
from ..routes import Response, Route
from . import has_exchange, records


# The one word of `change` that is no border number: "match the partner" (section 3.9).
MATCH = "match"


def refused(word):
    """A `Refusal` of one of the words of `records.ERRORS`, with its code of that table."""
    return Refusal(records.ERRORS[word], word)


def exchange_room(request, room_id):
    """The room of a request. A room that is unknown and a room that holds no `exchange` block are one answer."""
    room = next((room for room in catalog.open_rooms(request.settings) if room.id == room_id), None)
    if room is None or not has_exchange(room):
        raise refused("no_exchange")
    return room


@contextmanager
def room_tx(room_id):
    """The open transaction of the room. A database that cannot be used refuses as the design says: nothing is
    assumed, and the page is told that the exchange is unavailable."""
    try:
        with store.transaction(room_id) as tx:
            yield tx
    except store.DATABASE_ERRORS as error:
        raise refused("exchange_unavailable") from error


# --- The numbers, and what a change may do to them ---

def fits(limit, value):
    """Whether `value` is a value of this limit: a switch true or false, or a whole number from its floor to its
    ceiling. A true number is no switch, and a switch is no number."""
    if type(limit.default) is bool:
        return type(value) is bool and limit.floor <= value <= limit.ceiling
    return type(value) is int and limit.floor <= value <= limit.ceiling


def why(limit, value):
    """Why `value` is no value of this limit: `"kind"`, `"floor"` or `"ceiling"`; None when it fits."""
    if fits(limit, value):
        return None
    return "kind" if type(value) is not type(limit.default) else ("floor" if value < limit.floor else "ceiling")


def held(limit, value):
    """Whether a row of `exchange_settings` holds this value. SQLite keeps a switch as the 0 or 1 behind it, so a
    row holds a whole number for a switch; a number is a whole number from its floor to its ceiling."""
    if type(limit.default) is bool:
        return type(value) is int and limit.floor <= value <= limit.ceiling
    return fits(limit, value)


def read(tx):
    """The border numbers of this room and its revision: every name of `records.BORDER`, a name with no row at its
    default, and the revision as its stored whole number, or 0 while there is none. A row that holds no value of its
    limit refuses, and so does a revision that is no whole number: nothing is assumed, and no row is read as another
    one."""
    rows = {row["key"]: row["value"] for row in tx.execute("SELECT key, value FROM exchange_settings")}
    numbers = {}
    for name, limit in records.BORDER.items():
        if name not in rows:
            numbers[name] = limit.default          # the record's own value: no row to check
            continue
        value = rows[name]
        if not held(limit, value):
            raise refused("exchange_unavailable")
        numbers[name] = bool(value) if type(limit.default) is bool else value
    revision = rows.get(records.SETTINGS_REVISION, 0)
    if type(revision) is not int:
        raise refused("exchange_unavailable")
    return numbers, revision


def checks(change):
    """The checks of one `change`: `{"key", "why"}` for each value that is no value of its limit, in the order of
    `records.BORDER`, then the names that are no border number, then `match`. An empty list when every value fits."""
    found = []
    for name, limit in records.BORDER.items():
        if name in change:
            word = why(limit, change[name])
            if word is not None:
                found.append({"key": name, "why": word})
    found += [{"key": name, "why": "unknown"} for name in change
              if name not in records.BORDER and name != MATCH]
    if MATCH in change and change[MATCH] is not True:
        found.append({"key": MATCH, "why": "kind"})
    return found


def takes(tx):
    """The numbers the partner states in its `takes` (section 3.9), or none while it states none. One exchange room
    per site (section 3.1), so the newest statement of `exchange_partner` is the partner of this room."""
    row = tx.execute("SELECT takes FROM exchange_partner ORDER BY rowid DESC LIMIT 1").fetchone()
    text = row["takes"] if row is not None else None
    stated = json.loads(text) if isinstance(text, str) and text.strip() else {}
    return stated if isinstance(stated, dict) else {}


def proposes(numbers, stated):
    """What "match the partner" proposes (section 3.9): the number the partner states, for each name of
    `records.TAKES_FIELDS` where that number is the lower of the two. The stricter one wins, and no number is
    raised here."""
    return {name: stated[name] for name in records.TAKES_FIELDS
            if name in stated and fits(records.BORDER[name], stated[name]) and stated[name] < numbers[name]}


def shown(numbers):
    """The border numbers as the page reads them: each value with its default, its ceiling and its floor."""
    return {name: {"value": value, "default": records.BORDER[name].default,
                   "ceiling": records.BORDER[name].ceiling, "floor": records.BORDER[name].floor}
            for name, value in numbers.items()}


def store_values(tx, numbers, revision, wanted):
    """Store the values that are not what is stored already, and count the revision once for the change. A save
    that changes nothing writes no row and counts nothing."""
    changed = {name: value for name, value in wanted.items() if value != numbers[name]}
    if not changed:
        return revision
    for name, value in changed.items():
        tx.execute("INSERT OR REPLACE INTO exchange_settings (key, value) VALUES (?, ?)", (name, value))
    tx.execute("INSERT OR REPLACE INTO exchange_settings (key, value) VALUES (?, ?)",
               (records.SETTINGS_REVISION, revision + 1))
    return revision + 1


# --- The routes ---

@refusing
def read_route(request):
    """`GET /api/exchange/settings`: the border numbers with their ceilings, and the revision."""
    room = exchange_room(request, request.query.get("room", [""])[0])
    with room_tx(room.id) as tx:
        numbers, revision = read(tx)
    return Response(200, {"settings": shown(numbers), "revision": revision}, audit={"room_id": room.id})


@refusing
def write_route(request):
    """`POST /api/exchange/settings`: the preview, or the applied values."""
    body = request.body or {}
    room = exchange_room(request, body.get("room"))
    try:
        answer = posted(room, body)
    except Refusal as refusal:
        # A refusal of a write names the room too, as the post of a message does.
        response = refusal_response(refusal)
        return replace(response, audit={"room_id": room.id, **response.audit})
    return Response(200, answer, audit={"room_id": room.id})


def posted(room, body):
    """One POST, in one order: the shape of the body, the revision the page read, the checks, and then the values.
    A preview answers what the same body would store and writes nothing; a match proposes and writes nothing
    either, so the owner saves what it proposes as an ordinary change."""
    change, preview = body.get("change"), body.get("preview", False)
    if not isinstance(change, dict) or type(preview) is not bool:
        raise refused("invalid_setting")
    with room_tx(room.id) as tx:
        numbers, revision = read(tx)
        # Before the values: a page that read another revision is told to read again, whatever it meant to set.
        if type(body.get("revision")) is not int or body["revision"] != revision:
            raise refused("stale_revision")
        found = checks(change)
        if found:
            refusal = refused("invalid_setting")
            refusal.more = {"checks": found}
            raise refusal
        asked = change.get(MATCH) is True
        proposed = proposes(numbers, takes(tx)) if asked else {}
        wanted = {**numbers, **{name: change[name] for name in records.BORDER if name in change}}
        if not preview:
            revision = store_values(tx, numbers, revision, wanted)
        return {"preview": preview, "settings": shown(wanted), "revision": revision, "checks": [],
                "proposed": proposed}


ROUTES = {
    ("GET", "/api/exchange/settings"): Route(handler=read_route),
    ("POST", "/api/exchange/settings"): Route(handler=write_route, action="exchange_settings"),
}