"""The routes of the people of an exchange room: the confirmation of the pairing, both rosters, the decision about a
proposed member, and the asks switch of a local member (docs/designs/v05-exchange-room.md, sections 3.3, 3.7 and
3.12).

    POST /api/exchange/confirm     `room`, `pair`, `revision`: the owner's Confirm of a pairing or of a key change
    GET  /api/exchange/members     both rosters with their states, `rev`, `confirmed_rev`, and the partner's `takes`
    POST /api/exchange/handle      `room`, `crossing_id`, `rev`, `decision`, `revision`: the member row
    POST /api/exchange/asks        `room`, `member_id`, `on`, `revision`: the member row

`server.py` checks the Host, the Origin, the body size, the cookie, the role and the touch before a handler. The
pairing of a room is the running exchange that `api.running(room_id)` finds, as for the routes of `api.py`; the
members are read and written through `roster.Roster` in the one open transaction of the room, and never from the
table itself: the partner's confirmation of this site's members stands beside the table, so only
`Roster.members()` and `Roster.active()` say whether a local member is confirmed.

What each write holds to, in this order: the caller is an owner; the room has an exchange; the pairing is not
cut; `revision` is the revision of the pairing as the page read it. Then:

    confirm   The body holds `room`, `pair` and `revision` and nothing else. The digits are compared by people:
              a body with digits, or with any other value, is refused and not passed over, so no page can
              take a comparison by the server for done. The `pair` is the one whose confirmation is open.
    handle    The decision names the crossing ID and the `rev` of the proposal as the owner saw it. A `rev`
              that is not the current one is refused for each of the three decisions, so a confirmation of
              an older proposal never admits a renamed member (F22).
    asks      Only a local agent of this room has the switch. The partner's member, and a member that is not
              there, are `422 invalid_setting`.

The Confirm is written in the order of section 3.3, in two transactions of the room, each with the room writer
first and then the lock of the key file:

    1. `keys.Keys.confirm` keeps the approval with its numbers as an intent beside the key file, and the room's
       part (`room_part`) is written. The key file stays as it was, and the transaction commits.
    2. `keys.Keys.recover` runs the same part again, which changes nothing now, and publishes `confirmed`.

So the key file never says `confirmed` before the cursor and the `hello` are stored. A Confirm that stops at any
point leaves the intent, and the next Confirm finishes it with its own numbers, as a start of the server does.

A second site can use the invitation until the key file says `confirmed`, so each of the two transactions looks for
it under both locks and refuses. The intent and the `hello` of the first one may stay: the owner cuts and pairs again.

A table or a key file that cannot be read answers `503 exchange_unavailable`, and nothing is assumed: the number
of free places is read in the transaction of the decision, and a row that cannot be read admits nobody.
"""

from contextlib import ExitStack, contextmanager
from functools import wraps

from .. import routes
from ..room.pipeline import Refusal
from ..routes import Response, Route
from ..version import version
from . import api, api_settings, outbox, records, roster


LOCAL, OUTSIDE = records.MEMBER_SITES
PAIR, CHANGE = records.CONFIRM_KINDS     # a new pairing, and a key change
# What the body of a Confirm holds, and all of it (section 3.12).
CONFIRM_FIELDS = ("room", "pair", "revision")
# The columns of a member row that the page reads. The pair stands once, beside the rows.
ROW_FIELDS = tuple(name for name in records.TABLES["exchange_members"].columns if name != "pair")
PLACES = "max_outside_members"
# The row of the cursor that the first Confirm of a pairing writes, once.
BOUNDARY = records.CURSOR_NAMES[0]


def refused(word):
    return Refusal(records.ERRORS[word], word)


def answering(handler):
    """Answer what a handler raises with a word of section 3.13: its code, the word, and nothing else. A room
    that the store does not know is the room without an exchange; what cannot be read or written is unavailable."""
    @wraps(handler)
    def answer(request):
        try:
            return handler(request)
        except Refusal as refusal:
            word = refusal.error
            if word not in records.ERRORS:
                word = "no_exchange" if refusal.code == records.ERRORS["no_exchange"] else "exchange_unavailable"
        except (OSError, ValueError, RecursionError):
            word = "exchange_unavailable"
        return Response(records.ERRORS[word], {"error": word}, audit={"code": word})
    return answer


def running(room_id):
    """The running exchange of the room, or the one refusal for a room that is unknown or has none."""
    site = api.running(room_id) if isinstance(room_id, str) else None
    if site is None:
        raise refused("no_exchange")
    return site


def write(request):
    """The checks that every write of this file shares, in their order. Returns the site and the body."""
    if not routes.permitted(request.device.role, "owner"):
        raise refused("exchange_not_owner")
    body = request.body if isinstance(request.body, dict) else {}
    site = running(body.get("room"))
    if site.state == "cut":
        raise refused("exchange_cut")
    # Not `==` alone: True is not the revision 1.
    if type(body.get("revision")) is not int or body["revision"] != site.revision:
        raise refused("stale_revision")
    return site, body


def done(body, **data):
    return Response(200, data, audit={"room_id": body["room"]})


# --- POST /api/exchange/confirm ---

def open_confirmation(record):
    """The kind of the confirmation that is open, `pair` or `rekey`, or None when none is: a cut pairing, a
    confirmed one without a key change, or an invited one whose partner is not pinned yet. It reads the state
    of the key file only, and no private value of it."""
    state = record["state"]
    if state == "confirmed":
        return CHANGE if record.get("next") is not None else None
    if state in ("invited", "accepted") and record["partner"] is not None:
        return PAIR
    return None


def bounds(tx, record, kind):
    """The numbers that a Confirm records in its intent, read under the room writer (`keys.Keys.confirm`).

    A new pairing: `through`, the newest message of the room; nothing up to it ever leaves. A key change:
    `prev_last`, the last number of this site in the epoch that ends, and `settled`, the last number of the
    partner in it that is settled here. The inbox advances `need` only after settling a number.
    The new hello uses the live outbox bound."""
    if kind == PAIR:
        return {"through": tx.execute("SELECT COALESCE(MAX(seq), 0) FROM messages").fetchone()[0]}
    last = tx.execute("SELECT COALESCE(MAX(n), 0) FROM exchange_outbox WHERE pair = ? AND epoch = ?",
                      (record["pair"], record["epoch"])).fetchone()[0]
    stream = tx.execute("SELECT need FROM exchange_streams WHERE pair=? AND origin=? AND epoch=?",
                        (record["pair"], record["partner"], record["epoch"])).fetchone()
    return {"prev_last": last, "settled": stream["need"] - 1 if stream else 0}


def room_part(tx, site):
    """What a Confirm does in the room (section 3.3), as the `apply` of `keys.Keys.confirm` and of its `recover`.

    A new pairing gets its cursor at the `through` of the intent and the one `hello` that says `confirmed`. A
    key change ends the numbers of the old epoch and numbers the one `hello` of the new one; the boundary of the
    chat does not move. Safe to run twice: the cursor is written once, `outbox.start_epoch` resumes, and the
    `hello` of a new pairing is numbered only in the transaction that writes the cursor.

    With distrust, the inbox closes the old streams using the key file."""
    def apply(row, intent):
        hello = {"label": site.keys.label, "site_slug": row["site_slug"], "release": version(),
                 "formats": [records.CONTRACT_VERSION], "features": sorted(set(outbox.FEATURES.values()))}
        if "next" in row:
            outbox.start_epoch(tx, row, hello)
            return
        written = {found[0] for found in tx.execute("SELECT key FROM exchange_cursor WHERE pair = ?", (row["pair"],))}
        outbox.confirm(tx, row, intent["through"])
        # Without the `hello` the partner never learns of this Confirm, so the Confirm fails with it.
        if BOUNDARY not in written and outbox.number(tx, row, "hello", {**hello, "confirmed": True}) is None:
            raise refused("exchange_state")
    return apply


class Applied(Exception):
    """The room's part is written and its transaction has to commit before the key file is published."""


@contextmanager
def locked_room(site, body):
    # Keep the pairing stable until the room writer has committed or rolled back.
    with ExitStack() as locks, api_settings.room_tx(body["room"]) as tx:
        locks.enter_context(site.keys.locked())
        yield tx


def number_roster(tx, record, book, numbers):
    # A key change can leave the new epoch waiting for the partner. The next pass picks up pending decisions.
    if outbox._may_send(tx, record, "roster"):
        statement = book.statement(numbers if numbers["show_limits"] else None)
        outbox.number(tx, record, "roster", statement)


@contextmanager
def approving(site, body):
    """One transaction of a Confirm: `tx`, and the `apply` for the key file. It works for this very approval only,
    the pair and the revision that the owner named."""
    with locked_room(site, body) as tx:
        part = room_part(tx, site)

        def apply(row, intent):
            if (intent["pair"], intent["revision"]) != (body["pair"], body["revision"]):
                raise refused("stale_revision")
            part(row, intent)

        yield tx, apply


def refuse_second_origin(tx, record):
    """Refuse a new pairing whose invitation a second site used too. The inbox stores that origin in the room, and
    the revision does not move with it. The caller holds the room writer and the pairing lock."""
    if open_confirmation(record) == PAIR and tx.execute(
            "SELECT 1 FROM room_meta WHERE key=?", ("exchange_second_origin:" + record["pair"],)).fetchone():
        raise refused("exchange_state")


def prepare(site, body, kind):
    """The first transaction: the intent beside the key file and the room's part, and no `confirmed` yet. An
    intent that an earlier Confirm left is used as it is, with its own numbers."""
    with approving(site, body) as (tx, apply):
        record = site.keys.record()
        if record["state"] == "cut":
            raise refused("exchange_cut")
        if (record["pair"], record["revision"]) != (body["pair"], body["revision"]):
            raise refused("stale_revision")
        refuse_second_origin(tx, record)

        intent = site.keys.intent_record()
        if intent is not None and intent["revision"] != record["revision"]:
            raise refused("exchange_state")

        def hold(row, intent):
            apply(row, intent)
            raise Applied       # stops the key module before it publishes; the intent stays

        try:
            site.keys.recover(hold)
            site.keys.confirm(body["pair"], body["revision"], apply=hold, **bounds(tx, record, kind))
        except Applied:
            pass                # so the transaction commits


def publish(site, body):
    """The second transaction: the key file becomes `confirmed`. A request beside this one may have finished the
    same approval, or cut the pairing, so the key file says how it ended."""
    with approving(site, body) as (tx, apply):
        before = site.keys.record()
        # The locks were free since `prepare`, so a second site can have arrived.
        refuse_second_origin(tx, before)
        # Read before publishing: a refusal here must leave the pairing unconfirmed.
        numbers = api_settings.read(tx)[0]
        site.keys.recover(apply)
        record = site.keys.record()
        if record["state"] == "cut":
            raise refused("exchange_cut")
        if (record["state"] != "confirmed" or record["pair"] != body["pair"]
                or record["revision"] <= body["revision"]):
            raise refused("exchange_state")
        if before["revision"] == body["revision"]:
            number_roster(tx, record, roster.Roster(tx, record["pair"]), numbers)


@answering
def confirm(request):
    """The owner's Confirm (section 3.3), of a new pairing or of a key change: the one the page showed, named by
    its pair and its revision. Nothing of the body is compared with a pairing value, and no such value is
    answered."""
    site, body = write(request)
    if set(body) != set(CONFIRM_FIELDS):
        raise refused("exchange_state")
    record = site.keys.record()
    kind = open_confirmation(record)
    if kind is None or body["pair"] != record["pair"] or body["revision"] != record["revision"]:
        raise refused("exchange_state")
    prepare(site, body, kind)
    publish(site, body)
    return done(body, state="confirmed")


# --- GET /api/exchange/members ---

def shown(book, site, row, rows):
    """One member row as the page reads it: the stored columns, the `@site/handle` from the two slugs of the
    pairing, whether the member is active in the exchange, and for a proposal of the partner whether its
    handle or chat name is taken here."""
    local = row["site"] == LOCAL
    slug = site.site_slug if local else site.partner_slug
    answer = {name: row[name] for name in ROW_FIELDS}
    answer["asks"] = bool(row["asks"])
    answer["address"] = roster.address(slug, row["handle"]) if slug and row["handle"] else None
    # After a cut, no member is active (section 3.11).
    answer["active"] = site.state == "confirmed" and book.active(row["member_id"])
    confirmed = roster.CONFIRMED
    answer["taken_here"] = (not local and row["state"] != confirmed and roster._clash(
        row, [other for other in rows if other["site"] == OUTSIDE and other["state"] == confirmed
              and other["crossing_id"] != row["crossing_id"]]))
    return answer


@answering
def members(request):
    """Both rosters and the numbers that the partner states. A read: it works after a cut too."""
    room_id = request.query.get("room", [""])[0]
    site = running(room_id)
    with api_settings.room_tx(room_id) as tx:
        book = roster.Roster(tx, site.pair)
        rows = book.members()
        partner = book.partner()
        listed = {where: [shown(book, site, row, rows) for row in rows if row["site"] == where]
                  for where in records.MEMBER_SITES}
    return Response(200, {"pair": site.pair, "site_slug": site.site_slug, "partner_slug": site.partner_slug,
                          **listed, "takes": partner["takes"] if partner else None})


def row_of(book, site, where, name, value):
    rows = book.members()
    return shown(book, site, next(row for row in rows if row["site"] == where and row[name] == value), rows)


@contextmanager
def member_tx(site, body):
    """A cut or key change may have completed while the owner waited for the room writer."""
    pair = site.pair
    with locked_room(site, body) as tx:
        record = site.keys.record()
        if record["state"] == "cut":
            raise refused("exchange_cut")
        if record["pair"] != pair or record["revision"] != body["revision"]:
            raise refused("stale_revision")
        yield tx, record


# --- POST /api/exchange/handle ---

@answering
def handle(request):
    """The owner's decision about one proposal of the partner (section 3.7): `confirm`, `refuse` or `remove`,
    for the crossing ID at the `rev` the owner saw."""
    site, body = write(request)
    crossing_id, decision = body.get("crossing_id"), body.get("decision")
    # Before both sites confirmed the pairing, no statement was taken and there is nothing to decide.
    if (site.state != "confirmed" or not isinstance(crossing_id, str)
            or not records.CROSSING_ID.fullmatch(crossing_id)
            or not isinstance(decision, str) or decision not in records.HANDLE_DECISIONS):
        raise refused("exchange_state")
    with member_tx(site, body) as (tx, record):
        # Admission and the limits we state to the partner must agree in this transaction.
        try:
            numbers = api_settings.read(tx)[0]
        except Refusal:
            # Nobody is admitted without the numbers, but the owner can still refuse or remove.
            if decision == "confirm":
                raise
            numbers = None
        places = (numbers or {}).get(PLACES, records.BORDER[PLACES].default)
        book = roster.Roster(tx, record["pair"], max_outside_members=places)
        book.decide(crossing_id, body.get("rev"), decision)
        # A statement needs the numbers; without them it waits for a later pass.
        if numbers is not None:
            number_roster(tx, record, book, numbers)
        return done(body, member=row_of(book, site, OUTSIDE, "crossing_id", crossing_id))


# --- POST /api/exchange/asks ---

def turns_on(request):
    """Whether the change of `asks` needs a touch: every one that does not plainly turn the switch off."""
    return request.body.get("on") is not False


@answering
def asks(request):
    """The switch that lets the partner's operator ask one local agent (section 3.8). Off for every member
    until its owner turns it on here."""
    site, body = write(request)
    member_id = body.get("member_id")
    if not isinstance(member_id, str):
        raise refused("invalid_setting")
    with member_tx(site, body) as (tx, record):
        book = roster.Roster(tx, record["pair"])
        book.asks(member_id, body.get("on"))
        return done(body, member=row_of(book, site, LOCAL, "member_id", member_id))


ROUTES = {
    ("POST", "/api/exchange/confirm"): Route(handler=confirm, action="exchange_confirm"),
    ("GET", "/api/exchange/members"): Route(handler=members),
    ("POST", "/api/exchange/handle"): Route(handler=handle, action="exchange_handle"),
    ("POST", "/api/exchange/asks"): Route(handler=asks, action="exchange_asks", touch=turns_on),
}
