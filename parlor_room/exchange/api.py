"""The routes of the link of an exchange room: its status, the cut, the removal of external messages, a held
stream, and the removal of an own message (docs/designs/v05-exchange-room.md, section 3.12).

`server.py` checks the Host, the Origin, the body size, the cookie and the role before a handler, so a handler
never sees a request that failed a check. Each route here works on the running exchange of the room the
request names, found by `running(room_id)`: the adapter of `running.py`, which the start of the server
registers. A route answers `404 no_exchange` while no exchange runs for the room —
the room is unknown, or it has no `exchange` block; one answer for both.

What this file holds — the five routes of the table, and `start_pass` beside them:

    status           the `exchange` key of the snapshot and the carrier, and for an owner only the revision,
                     the open confirmation with its check digits (section 3.12) and the name of the repository.
                     A room whose pairing has not started gets the state `unpaired` and a null revision
    cut              the cut of section 3.11, with the cancellation of the open `external` triggers
    purge-external   the removal of this site's local copies of external messages; it sends nothing
    hold             the owner's choice for a held stream or a stopped carrier (sections 3.6 and 3.10)
    delete           the removal of an own message; the partner's side is a request (section 5.4)
    start_pass       what a start of the server does for one exchange, before anything else (F11)
"""

import hmac
from urllib.parse import urlsplit

from .. import routes
from ..room import store
from ..room.pipeline import Refusal
from ..routes import Response, Route
from . import border, inbox, outbox, receipts, records, retention


FAILURES = (*store.DATABASE_ERRORS, Refusal, RecursionError)

# The state of a room whose pairing has not started: `parlor-room exchange invite` at the terminal has written no key
# file yet (design section 3.3). It is no word of `records.PAIR_STATES`. Such a room opens like every other, and the
# page draws this state and names that command (web/exchange/status.js, web/exchange/people.js), so a shared room with
# no pairing is no room that fails to load.
UNPAIRED = "unpaired"


def running(room_id):
    """The active exchange of this room, if any."""
    from .running import get
    return get(room_id)


def _error(word):
    """One answer of section 3.13: the code of the word and the word itself, and nothing else."""
    return Response(records.ERRORS[word], {"error": word})


def _owner(request):
    """Whether the caller's role reaches owner: every write of this file but `delete` (section 3.13)."""
    return routes.permitted(request.device.role, "owner")


def _fields(request):
    """The fields of a write: the parsed JSON object of its body, and an empty one for none."""
    return request.body if isinstance(request.body, dict) else {}


def _stale(record, revision):
    """Whether a write names a revision the state has moved past (section 3.13, `stale_revision`).
    Not `==` alone: True is not the revision 1."""
    return type(revision) is not int or revision != record["revision"]


# --- GET /api/exchange/status ---

def digits(pairing_value, pair, site, partner, epoch):
    """The check digits two owners compare by phone or in person (section 3.3): HMAC-SHA256 of the
    pairing value over the pair, both site IDs in sorted order and the epoch, shown as two groups of three
    decimal digits. The pairing value itself never enters an answer of a route."""
    raw = hmac.digest(bytes.fromhex(pairing_value),
                      records.CHECK_LABEL + pair.encode("ascii")
                      + min(site, partner).encode("ascii") + max(site, partner).encode("ascii")
                      + epoch.to_bytes(records.EPOCH_BYTES, "big"), "sha256")
    span = records.CHECK_DIGIT_GROUPS * records.CHECK_DIGIT_GROUP
    number = int.from_bytes(raw, "big") % 10 ** span
    return " ".join(f"{number // 10 ** step % 10 ** records.CHECK_DIGIT_GROUP:0{records.CHECK_DIGIT_GROUP}d}"
                    for step in range(span - records.CHECK_DIGIT_GROUP, -1, -records.CHECK_DIGIT_GROUP))


def pending_confirm(record):
    """The confirmation that is open, for an owner: the check digits both owners compare, with the pair, the
    epoch, the partner's label and slug, the revision and the kind (`pair` or `rekey`). None when none is
    open: a cut pairing, a confirmed pairing without a key change, or a pairing whose partner is not pinned
    yet."""
    state = record["state"]
    if state not in records.PAIR_STATES or state == "cut":
        return None
    pair, rekey = records.CONFIRM_KINDS
    pending = record.get("next")
    if state == "confirmed":
        if pending is None:
            return None
        kind, epoch, value, distrust = rekey, pending["epoch"], pending["secret"], pending["distrust"]
    else:
        if record["partner"] is None:
            return None
        kind, epoch, value, distrust = pair, record["epoch"], record["secret"], False
    return {"pair": record["pair"], "epoch": epoch,
            "digits": digits(value, record["pair"], record["site"], record["partner"], epoch),
            "partner_label": record["partner_label"], "partner_slug": record["partner_slug"],
            "revision": record["revision"], "kind": kind, "distrust": distrust}


def carrier(site):
    """The last fetch and push with their results, whether the repository allows rewrites, and whether the
    carrier stopped at a break of habit (section 3.12)."""
    reports = site.reports
    report = reports[-1] if reports else None
    return {"fetch": report["fetch"] if report else None,
            "push": report["push"] if report else None,
            "rewrite_supported": report["rewrite_supported"] if report else None,
            "habit_broken": site.habit_broken}


def unpaired(site):
    """Whether the pairing of this room has not started: its key file does not stand. A look only, and it takes no
    lock, as `keys.Keys.peek` is: the file is replaced whole, so one read gives one whole record."""
    return site.keys.peek() is None


def unpaired_key(site):
    """The `exchange` key of the snapshot of that room: every field of `records.SNAPSHOT_FIELDS` and its own order,
    with no pair, no partner and nothing that crossed. `site.exchange` is the room's own `exchange` block."""
    return {"pair": None, "state": UNPAIRED, "site_slug": site.exchange.site_slug, "partner": None, "link": None,
            "link_reason": None, "rewrite_supported": None, "last_in": None, "last_out": None, "held": None,
            "external": {}, "outbound": {}, "not_taken_here": {}, "removed": []}


def unpaired_carrier():
    """The `carrier` key of that room: no pass ran, so nothing was fetched or pushed and no stop is known.
    `carrier(site)` cannot say it: each of its keys reads the reports of the running exchange, and each report
    compares its pair with the key file, which does not stand here."""
    return {"fetch": None, "push": None, "rewrite_supported": None, "habit_broken": False}


def snapshot(tx, record, reports):
    """Both routes hold the room writer and pairing lock through commit, including receipt changes.

    The marks and the removals belong to the messages of the room, so they are read for all pairings (section
    3.4). Each crossing count compares positions within its original pair.
    Why the secret check could not run is what the last pass of the running exchange found."""
    pair, origin, site = record["pair"], record["partner"], running(tx.room.id)
    all_rows = [dict(row) for row in tx.execute(
        "SELECT pair,epoch,n,type,seq,state,why,published_at FROM exchange_outbox")]
    rows = [row for row in all_rows if row["pair"] == pair]
    for moved in receipts.unconfirmed(rows, tx.now):
        tx.execute("UPDATE exchange_outbox SET state=? WHERE pair=? AND epoch=? AND n=?",
                   (moved["state"], pair, moved["epoch"], moved["n"]))
    # A repeat, also one under a later pairing, gets the seq of the stored message. The first crossing is its origin.
    seen = tx.execute("""
        SELECT pair,epoch,n,seq,sender_site,sent,taken_at,seen_epoch,seen_n FROM exchange_seen
        WHERE rowid IN (SELECT MIN(rowid) FROM exchange_seen WHERE seq IS NOT NULL GROUP BY seq)
    """).fetchall()
    crossings = {row["seq"]: records.Position(row["seen_epoch"], row["seen_n"]) for row in seen
                 if row["seen_epoch"] is not None and row["seen_n"] is not None}
    streams = tx.execute("SELECT * FROM exchange_streams WHERE pair=? AND origin=? ORDER BY epoch", (pair, origin))
    removed = tx.execute("SELECT DISTINCT seq FROM exchange_deleted ORDER BY seq")
    unsent = outbox.local_outbound(tx, pair, record, site.unchecked if site else None)
    partner = dict(site=origin, slug=record["partner_slug"], label=record["partner_label"])
    result = receipts.snapshot(seen, streams, rows, border.counts(tx), reports, tx.now, pair=pair,
                               state=record["state"], site_slug=record["site_slug"], partner=partner,
                               removed=removed, crossings=crossings, unsent=unsent)
    for row in seen:
        if row["pair"] != pair and row["seq"] in crossings:
            original = (out for out in all_rows if out["pair"] == row["pair"])
            result["external"][str(row["seq"])]["crossed"] = receipts.crossed(
                crossings[row["seq"]], original, row["taken_at"])
    return result


def repository(address):
    """OWNER/NAME of the configured address (`https://`, `ssh://` or `user@host:path`), with the host before it when
    that is not github.com. The user, the password, the port and the query of the address are never in it. None for
    a text that names no host and path."""
    if "://" not in address:
        address = "ssh://" + address.rpartition("@")[2].replace(":", "/", 1)
    parts = urlsplit(address)
    path = parts.path.strip("/").removesuffix(".git")
    if not parts.hostname or not path:
        return None
    return path if parts.hostname == "github.com" else f"{parts.hostname}/{path}"


def status(request):
    site = running(request.query.get("room", [""])[0])
    if site is None:
        return _error("no_exchange")
    try:
        if unpaired(site):
            # No key file stands, so `snapshot` has no record to read. There is no revision to write with and no
            # confirmation open. An owner still reads which repository the room will use.
            answer = {"exchange": unpaired_key(site), "carrier": unpaired_carrier()}
            if _owner(request):
                answer.update(revision=None, pending_confirm=None, repository=repository(site.exchange.repository))
            return Response(200, answer)
        with site._writer() as (tx, record):
            answer = {"exchange": snapshot(tx, record, site.reports), "carrier": carrier(site)}
            if _owner(request):
                answer["revision"] = record["revision"]
                answer["pending_confirm"] = pending_confirm(record)
                answer["repository"] = repository(site.exchange.repository)
    except FAILURES:
        return _error("exchange_unavailable")
    return Response(200, answer)


# --- POST /api/exchange/cut ---

def cut(request):
    """The cut (section 3.11): one write of the key file under its lock, the open `external` triggers
    cancelled with it, and nothing sent — the partner hears no word of it. It never waits for a touch
    (C4.2), it works with the carrier stopped and the partner silent, and it is never refused for a cut:
    a cut ends only by a new pairing (section 3.11)."""
    if not _owner(request):
        return _error("exchange_not_owner")
    body = _fields(request)
    site = running(body.get("room"))
    if site is None:
        return _error("no_exchange")
    try:
        with site.keys.locked():
            if _stale(site.keys.record(), body.get("revision")):
                return _error("stale_revision")
            site.keys.cut()
        # The cut must hold even if the writer is busy. Startup retries cancellation.
        site.cancel_external()
    except FAILURES:
        return _error("exchange_unavailable")
    return Response(200, {"state": "cut"})


def start_pass(site):
    """What the start of the server does for one exchange, before anything else (F11): it reads the state of
    the key file first. A `cut` cancels the open `external` triggers again, so a stop between the cut's
    write and its transaction leaves nothing asked open."""
    state = site.keys.record()["state"]
    if state == "cut":
        site.cancel_external()
    return state


# --- POST /api/exchange/purge-external ---

def purge(request):
    """The removal of this site's local copies of external messages (section 5.4): allowed before and after
    a cut, it replaces the local copies with the room's removal words and sends nothing — no envelope is
    numbered, no rewrite is raised, and the partner hears no word of it. The rows of `exchange_seen` keep
    their place: the provenance of a room row outlasts the row."""
    if not _owner(request):
        return _error("exchange_not_owner")
    body = _fields(request)
    site = running(body.get("room"))
    if site is None:
        return _error("no_exchange")
    try:
        with site._writer() as (tx, record):
            if _stale(record, body.get("revision")):
                return _error("stale_revision")
            removed = retention.purge_external(tx)
    except FAILURES:
        return _error("exchange_unavailable")
    return Response(200, {"removed": removed})


# --- POST /api/exchange/hold ---

def hold(request):
    """The owner's choice for a held stream or a stopped carrier (sections 3.6 and 3.10): `again` lets the
    carrier offer the held number again, `skip` settles the current number, and `resume_habit` clears a
    break of habit. A stale pair or a held number that is not there is `409 exchange_state`; nothing skips
    by itself."""
    if not _owner(request):
        return _error("exchange_not_owner")
    body = _fields(request)
    site = running(body.get("room"))
    if site is None:
        return _error("no_exchange")
    action = body.get("action")
    try:
        with site._writer() as (tx, record):
            if record["state"] == "cut":
                return _error("exchange_cut")
            if _stale(record, body.get("revision")):
                return _error("stale_revision")
            if body.get("pair") != record["pair"] or action not in records.HOLD_ACTIONS:
                return _error("exchange_state")
            if action == "resume_habit":
                if body.get("held_n") is not None or not site.habit_broken:
                    return _error("exchange_state")
                outbox.raise_by_one(tx, record["pair"], "resume", "rewrite")
                counters = tx.execute("SELECT key,value FROM exchange_cursor WHERE pair=?"
                                      " AND key IN ('resume','rewrite')", (record["pair"],))
                return Response(200, dict(counters))
            stream = _stream(tx, record, body)
            if (not stream or stream["state"] != "held" or type(body.get("held_n")) is not int
                    or stream["held_n"] != body["held_n"]):
                return _error("exchange_state")
            if action == "skip" and (stream["held_why"] in records.UNSKIPPABLE
                                     or stream["held_n"] != stream["need"]):
                return _error("exchange_state")

        # The inbox owns its writer and rechecks the pair and held number there.
        release = inbox.skip if action == "skip" else inbox.again
        try:
            release(site.room, body["origin"], body["epoch"], pair=body["pair"], held_n=body["held_n"])
        except (records.StalePair, ValueError):
            return _error("exchange_state")
        with site._writer() as (tx, record):
            stream = _stream(tx, record, body)
            return Response(200, dict(stream)) if stream else _error("exchange_state")
    except FAILURES:
        return _error("exchange_unavailable")


def _stream(tx, record, body):
    epoch = body.get("epoch")
    if (record["pair"] != body["pair"] or record["partner"] != body.get("origin")
            or type(epoch) is not int or not 1 <= epoch <= records.MAX_EPOCH):
        return None
    return tx.execute("SELECT origin,epoch,need,state,held_why,held_n FROM exchange_streams"
                      " WHERE pair=? AND origin=? AND epoch=?", (record["pair"], record["partner"], epoch)).fetchone()


# --- POST /api/exchange/delete ---

def delete(request):
    """Remove an own message. The server checks the operator role before calling this handler."""
    body = _fields(request)
    site = running(body.get("room"))
    if site is None:
        return _error("no_exchange")
    seq = body.get("seq")
    try:
        with site._writer() as (tx, record):
            if type(seq) is not int or not 0 < seq < 2 ** 63:
                return _error("not_own_message")
            try:
                partner = retention.delete(
                    tx, seq, pair=record["pair"], site=record["site"], epoch=record["epoch"],
                    seal=lambda epoch, line: outbox._seal(record, epoch, line),
                    may_send=lambda: outbox._may_send(tx, record, "tombstone"),
                )
            except ValueError as error:
                # Leave the writer with an exception so no partial removal can commit.
                raise Refusal(records.ERRORS["not_own_message"], "not_own_message") from error
    except Refusal as refusal:
        return _error("not_own_message" if refusal.error == "not_own_message" else "exchange_unavailable")
    except FAILURES:
        return _error("exchange_unavailable")
    return Response(200, {"removed": True, "partner": partner})


ROUTES = {
    ("GET", "/api/exchange/status"): Route(handler=status),
    ("POST", "/api/exchange/cut"): Route(handler=cut, action="exchange_cut"),
    ("POST", "/api/exchange/purge-external"): Route(handler=purge, action="exchange_purge"),
    ("POST", "/api/exchange/hold"): Route(handler=hold, action="exchange_hold"),
    ("POST", "/api/exchange/delete"): Route(handler=delete, action="exchange_delete"),
}
