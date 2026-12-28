"""Fakes of the exchange interfaces, and a stand-in server that speaks the real carrier socket.

Everything is built from `parlor_room/exchange/records.py` and `tests/fixtures/exchange_contract.json`, so a
task can be written against the frozen contract before the real modules exist (design, section 7).

    north, south = two_sites()                    # one pairing, made at run time; nothing is written out
    south.outbox.add("message")                   # an envelope of South, numbered and sealed
    offer = north.from_partner("message")         # the next envelope that North needs, as a carrier offers it
    north.inbox.take(ROOM, *offer)                # -> "taken"

    with StandInServer(north, path) as server:    # the socket of section 3.5, on a path in a temporary folder
        ask(path, {"type": "need"})
        ask(path, north.request("in", **offered(offer)))

`FakeSite` is the state of one site: plain attributes that a test may set (`site.state`, `site.now`,
`site.broken`, `site.api`). Its fakes are `site.keys`, `site.inbox`, `site.outbox`, `site.border`,
`site.roster`, `site.receipts` and `site.retention`. Each row they hold has the columns of its table.

Every one of them takes the parameters of the real module of the branch that replaces it, for every call that
module also names, so a call the real module takes also works here. Where the stand-in holds the value itself
(one pairing, one room, no transaction of its own) it takes that parameter and does not use it, and says so at
the call; a call the real module has no name for is the stand-in's own. `test_exchange_skeleton` compares the
two, so a stand-in cannot drift from the module it stands in for.

What the stand-in server can do wrong on purpose, for the carrier's tests: `server.lose = 2` works the next two
requests and closes with no answer; `server.piece = 7` writes each answer seven bytes at a time, so a reader
gets short reads; `site.api = 2` answers `need` with a version that no carrier knows; `server.restart()` stops
and starts the socket while the site keeps what it stored.

The first exchange of a pairing, and a key change:

    north, south = invited_sites()                # North invited and knows no partner; South accepted
    north.inbox.take(ROOM, *north.from_partner("hello"))    # pins South; then north.keys.confirm()

    south.keys.accept(north.keys.rekey())         # both hold the pending epoch 2
    south.keys.confirm()                          # freezes epoch 1 and numbers the one hello at (2, 1)
    north.keys.confirm()                          # from here North takes that hello, drains epoch 1, goes on

The inbox of the stand-in keeps the order of section 3.6 with plain checks. The effects of the control types
on other rows (a roster statement, a receipt, a tombstone) are not played. All sites, members and text are
invented. Nothing here reaches further than a Unix socket on a path that the test gives.
The stand-in leaves pending-epoch offer refusal and malformed replacements of taken messages to the real inbox.
"""

import base64
import hashlib
import hmac
import json
import os
import secrets
import socket
import socketserver
import threading
import time
from pathlib import Path

from parlor_room import local_socket
from parlor_room.exchange import records


FIXTURE = json.loads((Path(__file__).resolve().parent / "fixtures" / "exchange_contract.json")
                     .read_text(encoding="utf-8"))
ROOM = FIXTURE["room"]
# An invented time: the clock of a site until a test sets `site.now`.
NOW = 1797724800
# Objects whose names are free: a shape comparison does not look inside them.
FREE = frozenset({"counts", "external", "outbound", "not_taken_here", "takes", "x"})


def shape_errors(example, value, where="", free=FREE):
    """The places where `value` has another shape than `example`: other names in an object, or another kind
    of value. An empty list when they agree. `None` fits any value, and bytes count as text."""
    if isinstance(example, dict):
        if not isinstance(value, dict):
            return [where or "."]
        if where.rsplit(".", 1)[-1] in free:
            return []
        found = [f"{where}.{name}" for name in sorted(set(example) ^ set(value))]
        for name in sorted(set(example) & set(value)):
            found += shape_errors(example[name], value[name], f"{where}.{name}", free)
        return found
    if isinstance(example, list):
        if not isinstance(value, list):
            return [where or "."]
        return [error for item in value for error in shape_errors(example[0], item, where + "[]", free)] \
            if example else []
    if example is None or value is None:
        return []
    if isinstance(example, bool) or isinstance(value, bool):
        return [] if isinstance(example, bool) and isinstance(value, bool) else [where or "."]
    kinds = (int, float) if isinstance(example, (int, float)) else (str, bytes)
    return [] if isinstance(value, kinds) else [where or "."]


def as_line(payload):
    """The bytes of line 1 for one payload, as these fakes write them. Only the bytes count afterwards."""
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def offered(offer):
    """The fields of a `tip` or `in` request for one offer: on the socket, `line` is padded base64."""
    return {"origin": offer.origin, "epoch": offer.epoch, "n": offer.n,
            "line": base64.b64encode(offer.line).decode("ascii"), "mac": offer.mac}


def position(place):
    return {"epoch": place[0], "n": place[1]}


def _whole(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _epoch(value):
    return _whole(value) and 1 <= value <= records.MAX_EPOCH


def _place(value):
    """An `{"epoch", "n"}` object as a `Position`, or None when it is none."""
    if (isinstance(value, dict) and set(value) == set(records.POSITION_FIELDS)
            and _epoch(value["epoch"]) and _whole(value["n"]) and value["n"] >= 0):
        return records.Position(value["epoch"], value["n"])
    return None


def wire(answer):
    """The bytes of one answer line, as the stand-in server writes it."""
    return json.dumps(answer, separators=(",", ":")).encode("utf-8") + b"\n"


def _read_json(data):
    """The JSON value of UTF-8 bytes. Everything that is none is a ValueError, nesting without end too."""
    try:
        return json.loads(data.decode("utf-8"))
    except RecursionError:
        raise ValueError("nested too deep") from None


def _filled(payload, size):
    """The payload as line 1. With a `size`, the free object is filled until the line has that many bytes."""
    if size is not None:
        payload = {**payload, records.FREE_FIELD: {"pad": ""}}
        payload[records.FREE_FIELD]["pad"] = "a" * (size - len(as_line(payload)))
    return as_line(payload)


# --- The shape of each field (section 3.2) ---

def _from(low):
    return lambda value: _whole(value) and value >= low


def _like(pattern):
    return lambda value: isinstance(value, str) and pattern.fullmatch(value) is not None


def _object(value, names):
    return isinstance(value, dict) and set(value) == set(names)


def _list(check, most=None):
    return lambda value: (isinstance(value, list) and (most is None or len(value) <= most)
                          and all(check(item) for item in value))


def _is_text(value):
    return isinstance(value, str)


def _is_flag(value):
    return isinstance(value, bool)


def _is_label(value):
    return (isinstance(value, str) and 1 <= len(value) <= records.MAX_LABEL and value.strip() != ""
            and value.isprintable())


def _is_body(value):
    """The check of the room itself: not blank, bounded, printable characters with newline and tab."""
    return (isinstance(value, str) and value.strip() != "" and len(value) <= records.MAX_BODY
            and all(char.isprintable() or char in "\n\t" for char in value))


def _is_place(value):
    return _place(value) is not None


def _is_envelope(value):
    """The place of one envelope: its number is from 1."""
    return _is_place(value) and value["n"] >= 1


def _is_proposal(value):
    return (_object(value, records.ROSTER_CONFIRMED_FIELDS) and _like(records.CROSSING_ID)(value["id"])
            and _from(1)(value["rev"]))


def _is_member(value):
    return (_object(value, records.ROSTER_MEMBER_FIELDS) and value["role"] in records.MEMBER_ROLES
            and _is_proposal({name: value[name] for name in records.ROSTER_CONFIRMED_FIELDS})
            and (value["handle"] is None and value["role"] == "operator"
                 or _like(records.ROOM_HANDLE)(value["handle"])
                 and value["handle"] not in records.RESERVED_HANDLES)
            and _is_text(value["name"]) and all(value[name] is None or _is_text(value[name])
                                                for name in ("look", "kind", "provider", "model")))


def _is_answered(value):
    return (_object(value, records.FOR_FIELDS) and _like(records.SITE_ID)(value["origin"])
            and _is_envelope({name: value[name] for name in records.POSITION_FIELDS}))


def _is_reference(value):
    return (_object(value, records.REF_FIELDS) and _like(records.REF_KIND)(value["kind"])
            and _like(records.REF_ID)(value["id"]))


def _is_outcome(value):
    return _object(value, ("state", "key")) and value["state"] == "uncertain" and _is_text(value["key"])


def _is_refusal(value):
    return (_object(value, records.NOT_TAKEN_FIELDS) and _is_text(value["why"])
            and _is_envelope({name: value[name] for name in records.POSITION_FIELDS}))


def _is_counts(value):
    return isinstance(value, dict) and all(_from(0)(count) for count in value.values())


FIELD_CHECKS = {
    "hello": {"label": _is_label, "site_slug": _like(records.SITE_SLUG), "release": _is_text,
              "formats": _list(_whole), "features": _list(_is_text), "confirmed": _is_flag,
              "prev_last": _from(0)},
    "roster": {"members": _list(_is_member, records.ROOM_MEMBERS), "confirmed": _list(_is_proposal),
               "takes": lambda value: value is None or isinstance(value, dict)},
    "message": {"sender": _like(records.CROSSING_ID), "msg_id": _like(records.MSG_ID), "kind": _is_text,
                "body": _is_body, "seen": _is_place, "for": _is_answered, "ref": _is_reference,
                "image": lambda value: _object(value, ("withheld",)) and value["withheld"] is True,
                "outcome": _is_outcome},
    "receipt": {"through": _is_place, "not_taken": _list(_is_refusal, records.RECEIPT_NOT_TAKEN),
                "listed_from": _is_place, "counts": _is_counts},
    "tombstone": {"target": _is_envelope},
    "checkpoint": {"oldest": _is_envelope},
    "gone": {},
}


class FakeKeys:
    """The pairing of a site, in place of the key file: the first Confirm, a key change and the cut."""

    def __init__(self, site):
        self.site = site
        self.local = secrets.token_bytes(records.PAIRING_BYTES)

    def rekey(self, distrust=False):
        """Start epoch N+1. Returns the invitation for `accept` of the partner. Refused unless confirmed."""
        site = self.site
        if site.state != "confirmed" or site.next is not None or site.epoch >= records.MAX_EPOCH:
            raise ValueError("exchange_state")
        epoch = site.epoch + 1
        self._pending(epoch, secrets.token_bytes(records.PAIRING_BYTES), "invited", distrust)
        return epoch, site.pairings[epoch]

    def accept(self, invitation):
        """Take the invitation of a key change of the same pair."""
        site = self.site
        if (site.state != "confirmed" or site.next is not None
                or not _epoch(invitation[0]) or invitation[0] != site.epoch + 1):
            raise ValueError("exchange_state")
        self._pending(*invitation, "accepted", False)

    def _pending(self, epoch, pairing, state, distrust):
        site = self.site
        site.pairings[epoch] = pairing
        site.next = {"epoch": epoch, "state": state, "distrust": distrust, "confirmed": False}
        site.revision += 1

    def confirm(self, pair=None, revision=None, *, apply=None,
                through=None, prev_last=None, settled=None):
        """The local **Confirm**, of a new pairing or of a key change. It numbers the `hello` that says so.

        The parameters are those of `keys.Keys.confirm`. The stand-in holds one pairing at one revision, runs no
        room transaction and reads the numbers of section 3.3 from its own state, so it takes `pair`, `revision`
        and `apply` for the shape of the real call, checks the pair and the revision against what it holds, and
        uses none of the others."""
        site, pending = self.site, self.site.next
        if (pair is not None and pair != site.pair) or (revision is not None and revision != site.revision):
            raise ValueError("stale_revision")
        if site.state == "confirmed" and pending is not None and not pending["confirmed"]:
            pending["confirmed"] = True
            if pending["distrust"]:
                # The old epoch ends at what is settled here now, whatever the partner still sends in it.
                old = site.stream(site.partner, site.partner_epoch)
                site.closed[site.partner_epoch] = {"last": old["need"] - 1, "distrust": True}
                old.update(state="closed", held_why=None, held_n=None)
            site.stream(site.partner, pending["epoch"])     # `need` now asks for the first envelope of it
            site.outbox.number(None, {"epoch": pending["epoch"]}, "hello",
                               {"confirmed": True, "prev_last": site.outbox.last(site.epoch)})
        elif site.state in ("invited", "accepted") and site.partner is not None:
            site.state = "confirmed"
            site.outbox.add("hello", confirmed=True, prev_last=0)
        else:
            raise ValueError("exchange_state")
        site.revision += 1

    def switch(self, pair, epoch, last, *, settled):
        """The confirmed `hello` of the pending epoch was taken: `last` is the partner's number that ends the
        old epoch. The old one is drained up to it, and the chat that waited here is numbered.

        The parameters are those of `keys.Keys.switch`. The stand-in holds one pairing and one room, so it takes
        `settled` for the shape of the real call, and refuses a pair or an epoch it does not hold, and a call
        with no change pending, with `ValueError("exchange_state")` as `keys` does."""
        site, old = self.site, self.site.partner_epoch
        if pair != site.pair or site.next is None or epoch != site.next["epoch"]:
            raise ValueError("exchange_state")
        site.closed.setdefault(old, {"last": last, "distrust": False})
        site.epoch = site.partner_epoch = site.next["epoch"]
        site.next = None
        site.revision += 1
        stream = site.stream(site.partner, old)
        if stream["state"] != "held":
            stream["state"] = site.rest(stream)
        site.outbox.flush()

    def record(self):
        """What the key file holds. The two private values are made at run time."""
        site = self.site
        record = dict.fromkeys(records.PAIR_FILE_FIELDS)
        record.update(schema=records.PAIR_FILE_SCHEMA, pair=site.pair, room=site.room, site=site.site,
                      site_slug=site.site_slug, partner=site.partner, partner_slug=site.partner_slug,
                      partner_label=site.partner_label, state=site.state, epoch=site.epoch,
                      closed=[dict(zip(records.PAIR_FILE_CLOSED_FIELDS,
                                       (epoch, site.pairings[epoch].hex(), closed["last"])))
                              for epoch, closed in sorted(site.closed.items())],
                      invited=site.invited, revision=site.revision)
        for name, value in zip(records.PAIR_FILE_PRIVATE, (site.pairing, self.local)):
            record[name] = value.hex()
        if site.next is not None:
            epoch = site.next["epoch"]
            record["next"] = dict(zip(records.PAIR_FILE_NEXT_FIELDS,
                                      (epoch, site.pairings[epoch].hex(), site.next["state"],
                                       site.next["distrust"])))
        return record

    def cut(self):
        self.site.state = "cut"
        self.site.revision += 1


class FakeBorder:
    """`allow` and the border numbers. `refuse[crossing_id] = "rate"` makes the border refuse one sender."""

    def __init__(self, site):
        self.site = site
        self.settings = {name: limit.default for name, limit in records.BORDER.items()}
        self.refuse = {}
        self.counts = {}

    def allow(self, tx, payload):
        """None when a message of this outside member may pass, else the verdict word. The parameters are those
        of `border.allow`: the stand-in has no transaction of its own and reads the sender of the payload."""
        if self.settings["paused_outside"]:
            return "paused"
        return self.refuse.get(payload["sender"])

    def count(self, tx, reason):
        """One refusal by reason, as `border.count` does. The stand-in keeps the counts of the site."""
        self.counts[reason] = self.counts.get(reason, 0) + 1


class FakeRoster:
    """The rows of `exchange_members`. A new site holds the members of the fixture roster as confirmed
    outside members."""

    def __init__(self, site):
        self.site = site
        self.rows = [{"pair": site.pair, "site": "outside", "crossing_id": member["id"],
                      "member_id": records.OUTSIDE_PREFIX + member["id"], "rev": member["rev"],
                      "confirmed_rev": member["rev"], **{name: member[name] for name in
                                                         records.ROSTER_MEMBER_FIELDS[2:]},
                      "state": "confirmed", "asks": 0, "changed_at": NOW}
                     for member in FIXTURE["envelopes"]["roster"]["members"]]

    def confirmed(self, crossing_id):
        """True for an outside member that is confirmed here at its current revision."""
        return any(row["site"] == "outside" and row["crossing_id"] == crossing_id and row["state"] == "confirmed"
                   and row["confirmed_rev"] == row["rev"] for row in self.rows)


class FakeInbox:
    """`take` and `tip`, in the order of section 3.6."""

    def __init__(self, site):
        self.site = site

    def _refused(self, origin, epoch, n, *, tip=False):
        """The pairing, the origin and the epoch, before any hold or lookup: a verdict word, or None."""
        site = self.site
        if site.state == "cut":
            return "cut"
        if site.broken:
            return "full"
        if origin != site.partner:
            return "origin"
        if site.next is not None and epoch == site.next["epoch"]:
            if not site.next["confirmed"]:
                return "unpaired"       # a pending epoch opens with the local Confirm
        elif epoch in site.closed:
            if n > site.closed[epoch]["last"]:
                return "distrusted" if site.closed[epoch]["distrust"] else "epoch_closed"
        elif epoch != site.partner_epoch:
            return "epoch_closed"
        if not tip and site.stream(origin, epoch)["state"] == "held":
            return "held"
        return None

    def _first_hello(self, origin, epoch, n, line, mac):
        """`(verdict, None)`, or `(None, payload)` for a valid first `hello` before the invitation expires.
        No stream is there yet, so a refusal holds and settles nothing."""
        site = self.site
        if (site.state not in ("invited", "accepted")
                or site.now >= site.invited + records.INVITATION_SECONDS):
            return "unpaired", None
        if len(line) > records.MAX_LINE:
            return "too_large", None
        if epoch != site.partner_epoch:
            return "epoch_closed", None
        if n != 1:
            return "gap", None
        if not self._good(origin, epoch, line, mac):
            return "bad_mac", None
        verdict, payload = self._read(origin, epoch, n, line)
        if verdict is None and payload["type"] != "hello":
            verdict = "unpaired"
        return verdict, None if verdict else payload

    def _stranger(self, origin, epoch, n, line, mac):
        """An offer of an origin that is not the pinned partner: the first valid `hello` pins it (None), and
        everything else is refused. A second valid one before **Confirm** is noted for the page."""
        site = self.site
        if site.state == "cut":
            return "cut"
        if site.broken:
            return "full"
        if origin == site.site or not records.SITE_ID.fullmatch(origin):
            return "origin"
        verdict, payload = self._first_hello(origin, epoch, n, line, mac)
        if site.partner is not None:
            if verdict is None:
                site.second_origin = origin
            return "origin"
        if verdict is None:
            site.partner, site.partner_slug, site.partner_label = origin, payload["site_slug"], payload["label"]
            site.revision += 1
        return verdict

    def _good(self, origin, epoch, line, mac):
        return (records.MAC.fullmatch(mac) is not None
                and hmac.compare_digest(self.site.seal(origin, epoch, line), mac))

    def _read(self, origin, epoch, n, line):
        """Step 6: `(verdict or None, payload or None)`. The payload is None when the header is not good."""
        try:
            payload = _read_json(line)
        except ValueError:
            return "shape", None
        if not isinstance(payload, dict) or not _whole(payload.get("v")) or payload["v"] < 1:
            return "shape", None
        if payload["v"] > records.CONTRACT_VERSION:
            return "newer_format", None
        header = (payload.get("pair"), payload.get("origin"), payload.get("epoch"), payload.get("n"))
        if (b"\n" in line or b"\r" in line or header != (self.site.pair, origin, epoch, n)
                or not _whole(header[2]) or not _whole(header[3])
                or set(payload) & set(records.FORBIDDEN_FIELDS)
                or not set(records.ENVELOPE_FIELDS) <= set(payload)):
            return "shape", None
        if (not isinstance(payload["type"], str) or not _from(0)(payload["sent"])
                or not isinstance(payload.get(records.FREE_FIELD, {}), dict)):
            return "shape", None
        if payload["type"] not in records.TYPE_FIELDS:
            return "unknown_type", payload
        required, optional = records.TYPE_FIELDS[payload["type"]]
        names = set(payload) - set(records.ENVELOPE_FIELDS) - {records.FREE_FIELD}
        if not set(required) <= names or names - set(required) - set(optional):
            return "shape", payload
        if (payload["type"] == "message" and isinstance(payload["kind"], str)
                and payload["kind"] not in records.MESSAGE_KINDS):
            return "unknown_kind", payload
        checks = FIELD_CHECKS[payload["type"]]
        if (not all(checks[name](payload[name]) for name in names)
                or payload["type"] == "roster" and len(line) > records.ROSTER_BYTES
                or payload["type"] == "hello" and payload["site_slug"] == self.site.site_slug):
            return "shape", payload
        return None, payload

    def _hold(self, stream, why, n):
        # A future number cannot set a hold for itself.
        if n <= stream["need"]:
            stream.update(state="held", held_why=why, held_n=n)
            self.site.border.count(None, why)
        return why

    def _settle(self, stream, place, line, payload, verdict):
        site = self.site
        verified = payload is not None
        payload = payload or {}
        seq = None
        if verdict == "taken" and payload["type"] == "message":
            seq = site.next_seq
            site.next_seq += 1
            site.messages.append({"seq": seq, "sender_id": records.OUTSIDE_PREFIX + payload["sender"],
                                  "kind": payload["kind"], "body": payload["body"], "standing": None})
        elif verdict != "taken":
            site.border.count(None, verdict)
        origin, epoch, n = place
        # A message that was not taken leaves no text behind: the row has no body.
        site.seen[place] = {"pair": site.pair, "origin": origin, "epoch": epoch, "n": n,
                            "digest": hashlib.sha256(line).hexdigest(), "type": payload.get("type"),
                            "sender": payload.get("sender") if payload.get("type") == "message" else None,
                            "sender_site": site.partner_slug, "hop": records.HOP_INBOUND, "verdict": verdict,
                            "seq": seq, "sent": payload.get("sent"), "taken_at": site.now}
        stream["need"] = n + 1
        if verified:
            stream["newest_verified"] = max(stream["newest_verified"], n)
        stream["state"] = site.rest(stream)
        if verdict == "taken" and payload["type"] == "hello":
            if payload["confirmed"]:
                site.partner_confirmed = True
            if site.next is not None and epoch == site.next["epoch"]:
                # `settled` is the last number of the old epoch that is settled here, as the real inbox counts it.
                site.keys.switch(site.pair, epoch, payload["prev_last"],
                                 settled=site.stream(site.partner, site.partner_epoch)["need"] - 1)
        return verdict

    def take(self, room_id, origin, epoch, n, line, mac, *, pair=None):
        """The parameters are those of `inbox.take`: the stand-in holds one pairing, so it takes `pair` for the
        shape of the real call and refuses another one the way the real module does."""
        site = self.site
        if pair is not None and pair != site.pair:
            raise records.StalePair
        refused = self._stranger(origin, epoch, n, line, mac) if origin != site.partner else None
        refused = refused or self._refused(origin, epoch, n)
        if refused:
            return refused
        stream = site.stream(origin, epoch)
        if len(line) > records.MAX_LINE:
            return self._hold(stream, "too_large", n)
        place = (origin, epoch, n)
        good = self._good(origin, epoch, line, mac)
        if place in site.seen:
            was = site.seen[place]
            if not good:
                return self._hold(stream, "bad_mac", n)
            if was["digest"] == hashlib.sha256(line).hexdigest():
                return "duplicate"
            _, payload = self._read(origin, epoch, n, line)
            if "gone" in (was["type"], (payload or {}).get("type")):
                return "duplicate"
            return self._hold(stream, "fork", n)
        if n < stream["need"]:
            return "old"
        if n > stream["need"] or site.draining(epoch):
            return "gap"                # after a key change, the rest of the old epoch comes first
        if not good:
            return self._hold(stream, "bad_mac", n)
        verdict, payload = self._read(origin, epoch, n, line)
        if verdict == "newer_format":
            self._newer(stream, n)
            return self._hold(stream, verdict, n)
        pending = site.next is not None and epoch == site.next["epoch"]
        if verdict is None and (site.state != "confirmed" or pending) and payload["type"] != "hello":
            return "unpaired"
        if verdict is None and pending and not payload["confirmed"]:
            return "unpaired"
        if verdict is None and payload["type"] == "message":
            verdict = (site.border.allow(None, payload) if site.roster.confirmed(payload["sender"])
                       else "unknown_member")
        return self._settle(stream, place, line, payload, verdict or "taken")

    @staticmethod
    def _newer(stream, n):
        if stream["newer"] is None or n > stream["newer"]["n"]:
            stream["newer"] = position((stream["epoch"], n))

    def tip(self, room_id, origin, epoch, n, line, mac, *, pair=None):
        """The answer of the verb `tip`. It takes nothing, moves no `need`, sets no hold and pins no partner.

        The parameters are those of `inbox.tip`, and `pair` is refused as in `take`."""
        if pair is not None and pair != self.site.pair:
            raise records.StalePair
        refused = self._refused(origin, epoch, n, tip=True)
        if refused is None and len(line) > records.MAX_LINE:
            refused = "too_large"
        if refused is None and not self._good(origin, epoch, line, mac):
            refused = "bad_mac"
        if refused is None:
            verdict, payload = self._read(origin, epoch, n, line)
            if verdict == "newer_format":
                self._newer(self.site.stream(origin, epoch), n)
            refused = verdict if payload is None else None
        if refused:
            return {"ok": False, "verdict": refused}
        stream = self.site.stream(origin, epoch)
        stream["newest_verified"] = max(stream["newest_verified"], n)
        return {"ok": True, "newest": stream["newest_verified"]}

    def again(self, room_id, origin, epoch, *, pair=None, held_n=None):
        """The owner's **Fetch again**: the stream opens, and the carrier offers the held number again.

        The parameters are those of `inbox.again`: the stand-in holds one room and one pairing, so it takes
        `room_id` and `pair` for the shape of the real call."""
        site = self.site
        if pair is not None and pair != site.pair:
            raise records.StalePair
        stream = site.stream(origin, epoch)
        if held_n is not None and (stream["state"] != "held" or stream["held_n"] != held_n):
            raise ValueError("exchange_state")
        stream.update(state=site.rest(stream), held_why=None, held_n=None)

    def skip(self, room_id, origin, epoch, *, pair=None, held_n=None):
        """The owner's **Skip**: the current `need` is settled as `skipped`. Not for a newer format.

        The parameters are those of `inbox.skip`, and `held_n` is the number the stream holds, as in `again`."""
        site = self.site
        if pair is not None and pair != site.pair:
            raise records.StalePair
        stream = site.stream(origin, epoch)
        if (stream["state"] != "held" or stream["held_why"] in records.UNSKIPPABLE
                or stream["held_n"] != stream["need"] or held_n is not None and stream["held_n"] != held_n):
            raise ValueError("exchange_state")
        self.again(room_id, origin, epoch, pair=pair)
        return self._settle(stream, (origin, epoch, stream["need"]), b"", None, "skipped")


class FakeOutbox:
    """The rows of `exchange_outbox` and the cursor of this site's own stream."""

    def __init__(self, site):
        self.site = site
        self.rows = []
        self.published = records.Position(site.epoch, 0)
        self.oldest = records.Position(site.epoch, 1)
        self.rewrite = 0
        self.rewritten = 0
        self.resume = 0
        self.waiting = []           # what `add` got between the Confirm of a key change and the new epoch

    def last(self, epoch):
        """The last number of one epoch, or 0."""
        return sum(row["epoch"] == epoch for row in self.rows)

    def add(self, name="message", *, size=None, **changes):
        """Number and seal one envelope of the fixture, with `changes` to its payload; `size` is that of
        `from_partner`. Returns its row, or None when nothing is numbered. The first exchange sends only
        hello until both sites confirm. After the Confirm of a key change, envelopes wait for the new epoch."""
        site = self.site
        if site.state == "cut":
            return None
        if name != "hello" and (site.state != "confirmed" or not site.partner_confirmed):
            return None
        if site.next is not None and site.next["confirmed"]:
            self.waiting.append((name, size, changes))
            return None
        return self._row(name, site.epoch, size, changes)

    def flush(self):
        waiting, self.waiting = self.waiting, []
        for name, size, changes in waiting:
            self.add(name, size=size, **changes)

    def number(self, tx, pairing, kind, fields):
        """Number one envelope of a control type. The parameters are those of `outbox.number`: the stand-in has
        no transaction of its own and holds one pairing, so it takes `tx` for the shape of the real call, and
        `pairing` may name the epoch to number at."""
        return self._row(kind, (pairing or {}).get("epoch", self.site.epoch), None, fields)

    def _row(self, kind, epoch, size, changes):
        """One envelope of the fixture, numbered and sealed. The work behind `number` and `add`."""
        site = self.site
        n = self.last(epoch) + 1
        payload = {**FIXTURE["envelopes"][kind], "pair": site.pair, "origin": site.site, "epoch": epoch,
                   "n": n, "sent": site.now}
        if kind == "hello":
            payload.update(label=site.label, site_slug=site.site_slug, confirmed=site.state == "confirmed")
        payload.update(changes)
        seq = None
        if payload["type"] == "message":
            seq = site.next_seq
            site.next_seq += 1
        line = _filled(payload, size)
        row = {"pair": site.pair, "epoch": epoch, "n": n, "type": payload["type"], "seq": seq, "line": line,
               "mac": site.seal(site.site, epoch, line), "state": "queued", "why": None,
               "made_at": site.now, "published_at": None}
        self.rows.append(row)
        return row

    def offers(self):
        """Every envelope of this site, as the carrier of the partner hands it in."""
        return [records.Offer(self.site.site, row["epoch"], row["n"], row["line"], row["mac"])
                for row in self.rows]

    def page(self, room, after, limit, *, pair=None):
        """The answer of the verb `out`: the envelopes after one place, oldest first, in one bounded page.

        The parameters are those of `outbox.page`: the stand-in holds one room and one pairing, so it takes
        `room` and `pair` for the shape of the real call."""
        if pair is not None and pair != self.site.pair:
            raise records.StalePair
        waiting = [row for row in self.rows if (row["epoch"], row["n"]) > tuple(after)]
        newest = self.rows[-1] if self.rows else None
        through = position((newest["epoch"], newest["n"])) if newest else None
        # The size is that of the whole answer line on the wire: its frame, each entry and each comma.
        files, size = [], len(wire({"files": [], "more": False, "through": through}))
        for row in waiting:
            entry = {"epoch": row["epoch"], "n": row["n"],
                     "line": base64.b64encode(row["line"]).decode("ascii"), "mac": row["mac"]}
            size += len(wire(entry)) - 1 + bool(files)
            # Always one envelope when one exists, then the count and the size stop the page.
            if files and (len(files) >= limit or size > records.OUT_PAGE_BYTES):
                break
            files.append(entry)
        return {"files": files, "more": len(files) < len(waiting), "through": through}

    def mark_published(self, room, through, rewrite, *, pair=None):
        """The verb `published`. Safe to say twice. An older rewrite number does not clear a newer one.

        The parameters are those of `outbox.mark_published`, and `room` and `pair` are taken as in `page`."""
        if pair is not None and pair != self.site.pair:
            raise records.StalePair
        self.published = max(self.published, records.Position(*through))
        for row in self.rows:
            if (row["epoch"], row["n"]) <= tuple(through) and row["state"] == "queued":
                row.update(state="published", published_at=self.site.now)
        if rewrite is not None and rewrite == self.rewrite:
            self.rewritten = rewrite


class FakeRetention:
    """Removal of an own message: a `gone` envelope at the same number, and a rewrite of the branch."""

    def __init__(self, site):
        self.site = site
        self.rows = []

    def remove(self, n, epoch=None):
        site = self.site
        epoch = site.epoch if epoch is None else epoch
        row = next(row for row in site.outbox.rows if (row["epoch"], row["n"]) == (epoch, n))
        payload = {**FIXTURE["envelopes"]["gone"], "pair": site.pair, "origin": site.site, "epoch": epoch,
                   "n": n, "sent": site.now}
        line = as_line(payload)
        self.rows.append({"pair": site.pair, "origin": site.site, "epoch": epoch, "n": n, "seq": row["seq"],
                          "by": "local", "at": site.now})
        row.update(type="gone", line=line, mac=site.seal(site.site, epoch, line))
        site.outbox.rewrite += 1
        return row


class FakeReceipts:
    """The `exchange` key of the room snapshot, made from what the other fakes hold."""

    def __init__(self, site):
        self.site = site

    def snapshot(self, seen=None, streams=None, rows=None, counts=None, reports=None, now=None, *,
                 pair=None, state=None, site_slug=None, partner=None, removed=None, crossings=None,
                 unsent=()):
        """The `exchange` key of the room snapshot, with the parameters of `receipts.snapshot`.

        The stand-in holds every row it reads, so each of them is optional here and the stand-in reads it from
        the other fakes when a caller gives it none. `reports`, `crossings` and `unsent` are taken for the shape
        of the real call: this site reports no carrier report, no crossing and no unsent envelope. The `state` a
        caller gives also moves the `link` word, as `receipts.link` does, so the two always agree."""
        site = self.site
        held = next((stream for stream in (site.streams.values() if streams is None else streams)
                     if stream["state"] == "held"), None)
        seen_rows = site.seen.values() if seen is None else seen
        sent_rows = site.outbox.rows if rows is None else rows
        external = {str(row["seq"]): {"origin_n": row["n"], "sender_site": row["sender_site"],
                                      "sent": row["sent"], "crossed": 0}
                    for row in seen_rows if row["seq"] is not None}
        outbound = {str(row["seq"]): {"state": row["state"]} for row in sent_rows
                    if row["seq"] is not None and row["type"] != "gone"}
        now = site.now if now is None else now
        word = site.state if state is None else state
        return {"pair": site.pair if pair is None else pair,
                "state": word,
                "site_slug": site.site_slug if site_slug is None else site_slug,
                "partner": ({"site": site.partner, "slug": site.partner_slug, "label": site.partner_label}
                            if partner is None else partner),
                "link": ("cut" if word == "cut" else "pending" if word != "confirmed"
                         else "held" if held else "current"), "link_reason": None,
                "rewrite_supported": True, "last_in": now, "last_out": now,
                "held": held and {"origin": held["origin"], "epoch": held["epoch"], "n": held["held_n"],
                                  "why": held["held_why"]},
                "external": external, "outbound": outbound,
                "not_taken_here": dict(site.border.counts if counts is None else counts),
                "removed": [row["seq"] for row in (site.retention.rows if removed is None else removed)
                            if row["seq"] is not None]}


class FakeSite:
    """One site of a pairing: its state, and one fake for each interface."""

    def __init__(self, name="north", partner="south", *, pairing=None, state="confirmed"):
        here, there = FIXTURE["sites"][name], FIXTURE["sites"][partner]
        self.pair, self.room = FIXTURE["pair"], ROOM
        self.site, self.site_slug, self.label = here["site"], here["slug"], here["label"]
        self.other = there          # the invented partner of `from_partner`, also while none is pinned
        # The inviter learns its partner from the first valid `hello`.
        self.partner, self.partner_slug, self.partner_label = (
            (None, None, None) if state == "invited" else (there["site"], there["slug"], there["label"]))
        self.second_origin = None   # another site that used the invitation before **Confirm**
        self.state, self.epoch, self.partner_epoch, self.revision = state, 1, 1, 1
        self.partner_confirmed = state == "confirmed"
        # epoch -> 32 random bytes for this run. Both sites of `two_sites` hold the same ones.
        self.pairings = {1: pairing or secrets.token_bytes(records.PAIRING_BYTES)}
        self.invited = NOW
        self.next = None            # the pending epoch of an open key change
        self.closed = {}            # earlier epoch -> its last number that is still taken, and `distrust`
        self.api = records.API_VERSION
        self.repository = FIXTURE["socket"]["need"]["answer"]["repository"]
        self.now = NOW
        self.broken = False         # True: a table cannot be read, and every `in` answers `full`
        self.next_seq = 400
        self.messages = []          # the external messages that the room took
        self.streams = {}           # (origin, epoch) -> a row of `exchange_streams`
        self.seen = {}              # (origin, epoch, n) -> a row of `exchange_seen`
        self.reports = []           # what the verb `status` handed in
        self.keys = FakeKeys(self)
        self.border = FakeBorder(self)
        self.roster = FakeRoster(self)
        self.inbox = FakeInbox(self)
        self.outbox = FakeOutbox(self)
        self.retention = FakeRetention(self)
        self.receipts = FakeReceipts(self)

    @property
    def pairing(self):
        return self.pairings[self.epoch]

    def rest(self, stream):
        """The state of a stream that is not held: `closed` when its epoch is over and drained."""
        closed = self.closed.get(stream["epoch"])
        return "closed" if closed and stream["need"] > closed["last"] else "open"

    def draining(self, epoch):
        """True while an earlier epoch still has numbers to settle."""
        return any(old < epoch and self.stream(self.partner, old)["need"] <= closed["last"]
                   for old, closed in self.closed.items())

    def seal(self, origin, epoch, line):
        """The check value of one line under the send value of its origin, as 64 hex digits."""
        send = hmac.digest(self.pairings.get(epoch, self.pairing),
                           records.SEND_LABEL + self.pair.encode("ascii") + origin.encode("ascii")
                           + epoch.to_bytes(records.EPOCH_BYTES, "big"), "sha256")
        return hmac.new(send, records.MAC_LABEL + line, "sha256").hexdigest()

    def stream(self, origin, epoch):
        return self.streams.setdefault((origin, epoch), {
            "pair": self.pair, "origin": origin, "epoch": epoch, "need": 1, "newest_verified": 0, "state": "open",
            "held_why": None, "held_n": None, "oldest_offered": 1, "newer": None})

    def from_partner(self, name="message", *, n=None, epoch=None, size=None, origin=None, line=None, **changes):
        """An envelope of the fixture as the partner would send it and a carrier would offer it: sealed under
        the partner's send value, at the number this site needs next (or `n`), with `changes` to the payload.
        `size` fills the free object until line 1 has exactly that many bytes. `line` seals these bytes as
        they are, and `origin` seals as another site that holds the same invitation."""
        epoch = self.partner_epoch if epoch is None else epoch
        origin = origin or self.partner or self.other["site"]
        if n is None:
            n = self.streams.get((origin, epoch), {"need": 1})["need"]
        payload = {**FIXTURE["envelopes"][name], "pair": self.pair, "origin": origin, "epoch": epoch, "n": n}
        if name == "hello":
            payload.update(label=self.other["label"], site_slug=self.other["slug"])
        if line is None:
            line = _filled({**payload, **changes}, size)
        return records.Offer(origin, epoch, n, line, self.seal(origin, epoch, line))

    def request(self, verb, **fields):
        """One request after `need`, with the version and the pair that each must carry."""
        return {"type": verb, "api": records.API_VERSION, "pair": self.pair, **fields}

    def sample_requests(self, offer=None):
        """One well-formed request of every verb after `need`."""
        offer = offer or self.from_partner("hello")
        report = {"at": self.now, "result": "ok", "detail": None}
        return {"out": self.request("out", after=position((self.epoch, 0)), limit=records.OUT_LIMIT),
                "published": self.request("published", through=position((self.epoch, 0)), rewrite=None),
                "tip": self.request("tip", **offered(offer)),
                "in": self.request("in", **offered(offer)),
                "status": self.request("status", fetch=report, push=dict(report), rewrite_supported=True)}

    def need(self):
        """The answer of the verb `need`. It holds no pairing value and no message text. The streams come
        with the oldest epoch first: a carrier that follows the list drains an old epoch before the next."""
        outbox = self.outbox
        if self.partner is not None:
            self.stream(self.partner, self.partner_epoch)
        streams = sorted(self.streams.values(), key=lambda stream: (stream["epoch"], stream["origin"]))
        return {"api": self.api, "state": self.state, "pair": self.pair, "site": self.site,
                "partner": self.partner, "repository": self.repository,
                "streams": [{name: stream[name] for name in records.NEED_STREAM_FIELDS}
                            for stream in streams],
                "out_after": position(outbox.published), "oldest": position(outbox.oldest),
                "rewrite": outbox.rewrite if outbox.rewrite != outbox.rewritten else None,
                "resume": outbox.resume}


def two_sites():
    """North and South of one confirmed pairing: an envelope that one seals passes the check of the other."""
    north = FakeSite("north", "south")
    return north, FakeSite("south", "north", pairing=north.pairing)


def invited_sites():
    """North and South right after `invite` and `accept`: no **Confirm** yet, and North knows no partner."""
    north = FakeSite("north", "south", state="invited")
    south = FakeSite("south", "north", pairing=north.pairing, state="accepted")
    for site in (north, south):
        site.outbox.add("hello")
    return north, south


def _error(word):
    return {"error": word}


class _Handler(socketserver.BaseRequestHandler):
    concurrent = True

    def handle(self):
        self.server.stand_in.serve(self.request)


class StandInServer:
    """The server side of the carrier socket (section 3.5) for one `FakeSite`, on a Unix socket at `path`.

    One JSON line for each request and each answer; a line limit of 256 KiB with its newline, refused before
    any parse; one connection at a time; a read timeout of half a second; only `carrier_uid` (this account,
    unless a test names another) gets a byte.
    """

    def __init__(self, site, path, *, carrier_uid=None):
        self.site = site
        self.path = str(path)
        self.carrier_uid = os.getuid() if carrier_uid is None else carrier_uid
        self.lose = 0               # the next requests that are worked and get no answer
        self.piece = 0              # write each answer this many bytes at a time; 0 writes it whole
        self.refused = 0            # callers of another account
        self.requests = []          # the verbs that were answered, in order
        self.server = None
        self._one = threading.Lock()

    def start(self):
        Path(self.path).unlink(missing_ok=True)
        self.server = local_socket.unix_server(self.path, _Handler)
        self.server.stand_in = self
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01},
                                       daemon=True)
        self.thread.start()
        return self

    def stop(self):
        if self.server is None:
            return
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.server = None
        Path(self.path).unlink(missing_ok=True)

    def restart(self):
        """Stop and start the socket. The site keeps everything that it stored."""
        self.stop()
        return self.start()

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()

    def serve(self, channel):
        if local_socket.peer_uid(channel) != self.carrier_uid:
            self.refused += 1       # no byte is read and none is written
            return
        if not self._one.acquire(blocking=False):
            self._write(channel, _error("busy"))
            return
        try:
            self._lines(channel)
        finally:
            self._one.release()

    def _lines(self, channel):
        channel.settimeout(records.SOCKET_READ_SECONDS)
        waiting = b""
        while True:
            while b"\n" not in waiting:
                if len(waiting) >= records.SOCKET_LINE_MAX:
                    return self._too_large(channel)
                try:
                    piece = channel.recv(65536)
                except OSError:
                    return          # a timeout: half a line changes nothing
                if not piece:
                    return          # the end: half a line changes nothing
                waiting += piece
            raw, _, waiting = waiting.partition(b"\n")
            if len(raw) + 1 > records.SOCKET_LINE_MAX:
                return self._too_large(channel)
            answer = self.answer(raw)
            if self.lose:
                self.lose -= 1
                return
            self._write(channel, answer)

    def _too_large(self, channel):
        self._write(channel, _error("too_large"))
        try:
            # Read on to the end, so the caller gets the answer and no reset.
            while channel.recv(65536):
                pass
        except OSError:
            pass

    def _write(self, channel, answer):
        data = wire(answer)
        step = self.piece or len(data)
        try:
            for start in range(0, len(data), step):
                channel.sendall(data[start:start + step])
                if self.piece:
                    time.sleep(0.002)
        except OSError:
            pass

    def answer(self, raw):
        """The answer to one request line. The version comes before the pair, and both before any effect."""
        site = self.site
        try:
            request = _read_json(raw)
        except ValueError:
            return _error("bad_request")
        # The tuple of verbs compares: a type that is a list or an object is no error of its own.
        if not isinstance(request, dict) or request.get("type") not in records.SOCKET_VERBS:
            return _error("bad_request")
        verb = request["type"]
        if set(request) != set(records.SOCKET_REQUESTS[verb]):
            return _error("bad_request")
        if verb != "need":
            if not _whole(request["api"]) or request["api"] != records.API_VERSION:
                return _error("bad_request")
            if request["pair"] != site.pair:
                return _error("unavailable")    # a stale pair changes nothing
        answer = getattr(self, "_" + verb)(request)
        self.requests.append(verb)
        return answer

    def _need(self, request):
        return self.site.need()

    def _out(self, request):
        after, limit = _place(request["after"]), request["limit"]
        if after is None or not _whole(limit) or not 1 <= limit <= records.OUT_LIMIT:
            return _error("bad_request")
        if self.site.state == "cut":
            return _error("unavailable")
        return self.site.outbox.page(self.site.room, after, limit, pair=request["pair"])

    def _published(self, request):
        through, rewrite = _place(request["through"]), request["rewrite"]
        if through is None or not (rewrite is None or _whole(rewrite)):
            return _error("bad_request")
        if self.site.state == "cut":
            return _error("unavailable")
        self.site.outbox.mark_published(self.site.room, through, rewrite, pair=request["pair"])
        return {"ok": True}

    def _offer(self, request):
        """The offer of a `tip` or `in` request, or None. The base64 is read strictly, and the envelope
        limit is for the bytes it gives."""
        origin, epoch, n, text, mac = (request[name] for name in ("origin", "epoch", "n", "line", "mac"))
        if not (isinstance(origin, str) and isinstance(text, str) and isinstance(mac, str)
                and _epoch(epoch) and _whole(n) and n >= 1):
            return None
        try:
            return records.Offer(origin, epoch, n, base64.b64decode(text, validate=True), mac)
        except ValueError:
            return None

    def _tip(self, request):
        offer = self._offer(request)
        return self.site.inbox.tip(self.site.room, *offer, pair=request["pair"]) \
            if offer else _error("bad_request")

    def _in(self, request):
        offer = self._offer(request)
        return {"verdict": self.site.inbox.take(self.site.room, *offer, pair=request["pair"])} \
            if offer else _error("bad_request")

    def _status(self, request):
        for name in ("fetch", "push"):
            report = request[name]
            if (not isinstance(report, dict) or set(report) != set(records.REPORT_FIELDS)
                    or report["result"] not in records.CARRIER_RESULTS
                    or not (report["at"] is None or _whole(report["at"]))
                    or not (report["detail"] is None or _like(records.STATUS_DETAIL)(report["detail"]))):
                return _error("bad_request")
        if not isinstance(request["rewrite_supported"], bool):
            return _error("bad_request")
        self.site.reports.append({name: request[name] for name in ("fetch", "push", "rewrite_supported")})
        return {"ok": True}


class Caller:
    """One connection of a carrier to the socket, for a test."""

    def __init__(self, path, timeout=5.0):
        self.channel = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.channel.settimeout(timeout)
        self.channel.connect(str(path))

    def send(self, request):
        """One request: an object goes as one JSON line, bytes go as they are."""
        data = request if isinstance(request, bytes) else json.dumps(request).encode("utf-8") + b"\n"
        try:
            self.channel.sendall(data)
        except OSError:
            pass                    # the server closed while it was refusing

    def answer(self):
        """The next answer line as an object, or None when the server closed without one."""
        data = b""
        try:
            while not data.endswith(b"\n"):
                piece = self.channel.recv(65536)
                if not piece:
                    break
                data += piece
        except OSError:
            pass
        return json.loads(data) if data.endswith(b"\n") else None

    def ask(self, request):
        self.send(request)
        return self.answer()

    def close(self):
        """End the connection and wait until the server has let go of it: the next caller is not `busy`."""
        try:
            self.channel.shutdown(socket.SHUT_WR)
            while self.channel.recv(65536):
                pass
        except OSError:
            pass
        self.channel.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def ask(path, request):
    """One request on its own connection: the answer, or None when there was none."""
    with Caller(path) as caller:
        return caller.ask(request)
