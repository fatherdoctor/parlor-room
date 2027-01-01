"""Fakes of the exchange interfaces, and a stand-in server that speaks the real carrier socket.

Everything is built from `parlor_room/exchange/records.py` and `tests/fixtures/exchange_contract.json`, so a
task can be written against the frozen contract before the real modules exist (design, section 7).

    north, south = two_sites()                    # one pairing, made at run time; nothing is written out
    south.outbox.add("message")                   # an envelope of South, numbered and sealed
    offer = north.from_partner("message")         # the next envelope that North needs, as a carrier offers it
    north.inbox.take(ROOM, *offer, pair=north.pair)   # -> "taken"

    with StandInServer(north, path) as server:    # the socket of section 3.5, on a path in a temporary folder
        ask(path, {"type": "need"})
        ask(path, north.request("in", **offered(offer)))

`FakeSite` is the state of one site: plain attributes that a test may set (`site.state`, `site.now`,
`site.broken`, `site.api`). Its fakes are `site.keys`, `site.inbox`, `site.outbox`, `site.border`,
`site.roster`, `site.receipts` and `site.retention`. Each row they hold has the columns of its table.

What the stand-in server can do wrong on purpose, for the carrier's tests: `server.lose = 2` works the next two
requests and closes with no answer; `server.piece = 7` writes each answer seven bytes at a time, so a reader
gets short reads; `site.api = 2` answers `need` with a version that no carrier knows; `server.restart()` stops
and starts the socket while the site keeps what it stored.

The first exchange of a pairing, and a key change:

    north, south = invited_sites()                # North invited and knows no partner; South accepted
    north.inbox.take(ROOM, *north.from_partner("hello"), pair=north.pair)    # pins South; then confirm(north)

    south.keys.accept(north.keys.rekey())         # both hold the pending epoch 2
    confirm(south)                                # freezes epoch 1 and numbers the one hello at (2, 1)
    confirm(north)                                # from here North takes that hello, drains epoch 1, goes on

The inbox of the stand-in keeps the order of section 3.6 with plain checks. The effects of the control types
on other rows (a roster statement, a receipt, a tombstone) are not played. All sites, members and text are
invented. Nothing here reaches further than a Unix socket on a path that the test gives.
The stand-in leaves pending-epoch offer refusal and malformed replacements of taken messages to the real inbox.
"""

import base64
import hmac
import json
import secrets
import socket  # noqa: F401
from pathlib import Path

from parlor_room.exchange import records

from exchange_fakes_more import Caller, FakeInbox, StandInServer, ask, position, wire  # noqa: F401
from exchange_shapes import _epoch, _from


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


def _filled(payload, size):
    """The payload as line 1. With a `size`, the free object is filled until the line has that many bytes."""
    if size is not None:
        payload = {**payload, records.FREE_FIELD: {"pad": ""}}
        payload[records.FREE_FIELD]["pad"] = "a" * (size - len(as_line(payload)))
    return as_line(payload)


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

    def confirm(self, pair, revision, *, apply, through=None, prev_last=None, settled=None):
        """The local **Confirm**, of a new pairing or of a key change. It numbers the `hello` that says so."""
        site, pending = self.site, self.site.next
        if site.pair != pair or not _from(0)(revision) or site.revision != revision:
            raise ValueError("stale_revision")
        if site.state == "confirmed" and pending is not None and not pending["confirmed"]:
            if not _from(0)(prev_last) or not _from(0)(settled):
                raise ValueError("exchange_state")
            saved = {"pair": pair, "epoch": pending["epoch"], "revision": revision,
                     "through": 0, "prev_last": prev_last, "settled": settled}
            apply(self.record(), saved)
            pending["confirmed"] = True
            if pending["distrust"]:
                # The old epoch ends at what is settled here now, whatever the partner still sends in it.
                old = site.stream(site.partner, site.partner_epoch)
                site.closed[site.partner_epoch] = {"last": old["need"] - 1, "distrust": True}
                old.update(state="closed", held_why=None, held_n=None)
            site.stream(site.partner, pending["epoch"])     # `need` now asks for the first envelope of it
            site.outbox._number("hello", pending["epoch"], confirmed=True, prev_last=site.outbox.last(site.epoch))
        elif site.state in ("invited", "accepted") and site.partner is not None:
            if not _from(0)(through):
                raise ValueError("exchange_state")
            saved = {"pair": pair, "epoch": site.epoch, "revision": revision,
                     "through": through, "prev_last": 0, "settled": 0}
            apply(self.record(), saved)
            site.state = "confirmed"
            site.outbox.add("hello", confirmed=True, prev_last=0)
        else:
            raise ValueError("exchange_state")
        site.revision += 1

    def switch(self, pair, epoch, last, *, settled):
        """The confirmed `hello` of the pending epoch was taken: `last` is the partner's number that ends the
        old epoch. The old one is drained up to it, and the chat that waited here is numbered."""
        site, old = self.site, self.site.partner_epoch
        if (site.next is None or pair != site.pair or not _epoch(epoch) or epoch != site.next["epoch"]
                or not _from(0)(last) or not _from(0)(settled)):
            raise ValueError("exchange_state")
        site.closed.setdefault(old, {"last": last, "distrust": False})
        site.epoch = site.partner_epoch = epoch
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
        """None when a message of this outside member may pass, else the verdict word."""
        if self.settings["paused_outside"]:
            return "paused"
        return self.refuse.get(payload["sender"])

    def count(self, tx, reason):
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
        return self._number(name, site.epoch, size=size, **changes)

    def flush(self):
        waiting, self.waiting = self.waiting, []
        for name, size, changes in waiting:
            self.add(name, size=size, **changes)

    def _number(self, name, epoch, *, size=None, **changes):
        site = self.site
        n = self.last(epoch) + 1
        payload = {**FIXTURE["envelopes"][name], "pair": site.pair, "origin": site.site, "epoch": epoch,
                   "n": n, "sent": site.now}
        if name == "hello":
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

    def page(self, room, after, limit, *, pair):
        """The answer of the verb `out`: the envelopes after one place, oldest first, in one bounded page."""
        if pair != self.site.pair or self.site.state == "cut":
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

    def mark_published(self, room, through, rewrite, *, pair):
        """The verb `published`. Safe to say twice. An older rewrite number does not clear a newer one."""
        if pair != self.site.pair or self.site.state == "cut":
            raise records.StalePair
        self.published = max(self.published, records.Position(*through))
        for row in self.rows:
            if (row["epoch"], row["n"]) <= tuple(through) and row["state"] == "queued":
                row.update(state="published", published_at=self.site.now)
        if rewrite is not None and rewrite == self.rewrite:
            self.rewritten = rewrite
        return True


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
    """The `exchange` key of the room snapshot, with the signature of `receipts.snapshot`."""

    def __init__(self, site):
        self.site = site

    def snapshot(self, seen, streams, rows, counts, reports, now, *, pair, state, site_slug, partner,
                 removed=(), crossings=None, unsent=()):
        held = next((stream for stream in streams if stream["state"] == "held"), None)
        external = {str(row["seq"]): {"origin_n": row["n"], "sender_site": row["sender_site"],
                                      "sent": row["sent"], "crossed": 0}
                    for row in seen if row["seq"] is not None}
        outbound = {str(row["seq"]): {"state": row["state"]} for row in rows
                    if row["seq"] is not None and row["type"] != "gone"}
        return {"pair": pair, "state": state, "site_slug": site_slug,
                "partner": {"site": partner["site"], "slug": partner["slug"], "label": partner["label"]},
                "link": ("cut" if state == "cut" else "pending" if state != "confirmed"
                         else "held" if held else "current"), "link_reason": None,
                "rewrite_supported": True, "last_in": now, "last_out": now,
                "held": held and {"origin": held["origin"], "epoch": held["epoch"], "n": held["held_n"],
                                  "why": held["held_why"]},
                "external": external, "outbound": outbound, "not_taken_here": dict(counts or {}),
                "removed": [row["seq"] for row in removed if row["seq"] is not None]}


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


def confirm(site):
    """Confirm the open pairing or key change of a `FakeSite` with its current numbers."""
    if site.next is not None:
        old = site.streams.get((site.partner, site.partner_epoch), {"need": 1})
        site.keys.confirm(site.pair, site.revision, apply=lambda *_: None,
                          prev_last=site.outbox.last(site.epoch), settled=old["need"] - 1)
    else:
        site.keys.confirm(site.pair, site.revision, apply=lambda *_: None, through=0)
