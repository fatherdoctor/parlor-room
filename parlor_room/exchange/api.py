"""The routes of the link of an exchange room: its status, the cut, the removal of external messages, a held
stream, and the removal of an own message (docs/designs/v05-exchange-room.md, section 3.12).

`server.py` checks the Host, the Origin, the body size, the cookie and the role before a handler, so a handler
never sees a request that failed a check. Each route here works on the running exchange of the room the
request names, found by `running(room_id)`: the state one site keeps of its pairing, as the fakes of
`tests/exchange_fakes.py` hold it. A route answers `404 no_exchange` while no exchange runs for the room —
the room is unknown, or it has no `exchange` block; one answer for both.

What this file holds — the five routes of the table, and `start_pass` beside them:

    status           the `exchange` key of the snapshot and the carrier, and for an owner only the revision
                     and the open confirmation with its check digits (section 3.12)
    cut              the cut of section 3.11, with the cancellation of the open `external` triggers
    purge-external   the removal of this site's local copies of external messages; it sends nothing
    hold             the owner's choice for a held stream or a stopped carrier (sections 3.6 and 3.10)
    delete           the removal of an own message; the partner's side is a request (section 5.4)
    start_pass       what a start of the server does for one exchange, before anything else (F11)
"""

import hmac

from .. import routes
from ..routes import Response, Route
from . import records


# The words a removed message leaves behind (section 5.4): "removed from the room", never "erased".
REMOVED_WORDS = "Removed from the room"


def running(room_id):
    """The running exchange of one room, or None. Nothing provides a running exchange in this build: the
    start of the exchange opens the carrier socket (section 3.5) and names no room, so every route answers
    `no_exchange` for every room until the wiring that gives a room its running exchange exists."""
    return None


def _error(word):
    """One answer of section 3.13: the code of the word and the word itself, and nothing else."""
    return Response(records.ERRORS[word], {"error": word})


def _owner(request):
    """Whether the caller's role reaches owner: every write of this file but `delete` (section 3.13)."""
    return routes.permitted(request.device.role, "owner")


def _fields(request):
    """The fields of a write: the parsed JSON object of its body, and an empty one for none."""
    return request.body if isinstance(request.body, dict) else {}


def _stale(site, revision):
    """Whether a write names a revision the state has moved past (section 3.13, `stale_revision`).
    Not `==` alone: True is not the revision 1."""
    return type(revision) is not int or revision != site.revision


# --- GET /api/exchange/status ---

def digits(pairing_value, pair, site, partner, epoch):
    """The check digits two owners compare over a channel they trust (section 3.3): HMAC-SHA256 of the
    pairing value over the pair, both site IDs in sorted order and the epoch, shown as six groups of five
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
    report = site.reports[-1] if site.reports else None
    return {"fetch": report["fetch"] if report else None,
            "push": report["push"] if report else None,
            "rewrite_supported": report["rewrite_supported"] if report else None,
            "habit_broken": bool(getattr(site, "habit_broken", False))}


def status(request):
    site = running(request.query.get("room", [""])[0])
    if site is None:
        return _error("no_exchange")
    try:
        answer = {"exchange": site.receipts.snapshot(), "carrier": carrier(site)}
        # The revision and the open confirmation are the owner's alone; a viewer and an operator get neither.
        if _owner(request):
            record = site.keys.record()
            answer["revision"] = record["revision"]
            answer["pending_confirm"] = pending_confirm(record)
    except (OSError, ValueError, RecursionError):
        return _error("exchange_unavailable")
    return Response(200, answer)


# --- POST /api/exchange/cut ---

def cancel_external(site):
    """Every open trigger whose source is `external` is cancelled (section 3.11, C4.3). The room owns its
    triggers and cancels them in the transaction of the cut; the site performs the cancellation. A site that
    holds no open trigger cancels none."""
    cancel = getattr(site, "cancel_external", None)
    return cancel() if cancel is not None else 0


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
    if _stale(site, body.get("revision")):
        return _error("stale_revision")
    try:
        site.keys.cut()
        cancel_external(site)
    except (OSError, ValueError, RecursionError):
        return _error("exchange_unavailable")
    return Response(200, {"state": "cut"})


def start_pass(site):
    """What the start of the server does for one exchange, before anything else (F11): it reads the state of
    the key file first. A `cut` cancels the open `external` triggers again, so a stop between the cut's
    write and its transaction leaves nothing asked open."""
    state = site.keys.record()["state"]
    if state == "cut":
        cancel_external(site)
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
    if _stale(site, body.get("revision")):
        return _error("stale_revision")
    try:
        removed = 0
        for row in list(site.seen.values()):
            if row["seq"] is None:
                continue
            for message in site.messages:
                if message["seq"] == row["seq"]:
                    message["body"] = REMOVED_WORDS
                    removed += 1
    except (OSError, ValueError, RecursionError):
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
    if site.state == "cut":
        return _error("exchange_cut")
    if _stale(site, body.get("revision")):
        return _error("stale_revision")
    if body.get("pair") != site.pair:
        return _error("exchange_state")
    action = body.get("action")
    if action == "resume_habit":
        return _resume_habit(site, body)
    if action not in records.HOLD_ACTIONS:
        return _error("exchange_state")
    return _stream(site, body, action)


def _stream(site, body, action):
    """`again` or `skip` on one held stream: the stream must be held at the number the body names, and an
    unrelated origin or epoch cannot set or clear a hold."""
    stream = site.streams.get((body.get("origin"), body.get("epoch")))
    if (stream is None or stream["state"] != "held" or stream["held_n"] != body.get("held_n")
            or stream["origin"] != site.partner):
        return _error("exchange_state")
    if action == "skip":
        # Skip settles only the current `need`, and is unavailable for a newer format.
        if stream["held_why"] in records.UNSKIPPABLE or stream["held_n"] != stream["need"]:
            return _error("exchange_state")
        try:
            site.inbox.skip(body["origin"], body["epoch"])
        except ValueError:
            return _error("exchange_state")
        except OSError:
            return _error("exchange_unavailable")
    else:
        try:
            site.inbox.again(body["origin"], body["epoch"])
        except OSError:
            return _error("exchange_unavailable")
    return Response(200, {"origin": stream["origin"], "epoch": stream["epoch"], "need": stream["need"],
                          "state": stream["state"], "held_why": stream["held_why"], "held_n": stream["held_n"]})


def _resume_habit(site, body):
    """`resume_habit` clears a break of habit (section 3.10): `held_n` is none, the carrier must have
    stopped, and one transaction raises `resume` and `rewrite` by one."""
    if body.get("held_n") is not None:
        return _error("exchange_state")
    if not getattr(site, "habit_broken", False):
        return _error("exchange_state")
    site.outbox.resume += 1
    site.outbox.rewrite += 1
    return Response(200, {"resume": site.outbox.resume, "rewrite": site.outbox.rewrite})


# --- POST /api/exchange/delete ---

def delete(request):
    """The removal of an own message from the room (section 5.4): a `gone` envelope takes the place of its
    outbox row, a rewrite is asked, and a `tombstone` asks the partner. The partner's side is a request and
    never an erasure, so the answer says `asked`. Its role is the operator's; `server.py` checks it before
    this handler, and `delete` is the one write of this file that checks no role (section 3.13)."""
    body = _fields(request)
    site = running(body.get("room"))
    if site is None:
        return _error("no_exchange")
    if site.state == "cut":
        return _error("exchange_cut")
    seq = body.get("seq")
    if type(seq) is not int:
        return _error("not_own_message")
    # Not of this site: a message that came from outside, or no message at all.
    if any(row["seq"] == seq for row in site.seen.values()):
        return _error("not_own_message")
    row = next((row for row in site.outbox.rows if row["seq"] == seq), None)
    if row is None:
        return _error("not_own_message")
    try:
        site.retention.remove(row["n"], row["epoch"])
    except OSError:
        return _error("exchange_unavailable")
    return Response(200, {"removed": True, "partner": "asked"})


ROUTES = {
    ("GET", "/api/exchange/status"): Route(handler=status),
    ("POST", "/api/exchange/cut"): Route(handler=cut, action="exchange_cut"),
    ("POST", "/api/exchange/purge-external"): Route(handler=purge, action="exchange_purge"),
    ("POST", "/api/exchange/hold"): Route(handler=hold, action="exchange_hold"),
    ("POST", "/api/exchange/delete"): Route(handler=delete, action="exchange_delete"),
}