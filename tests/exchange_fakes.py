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

What the stand-in server can do wrong on purpose, for the carrier's tests: `server.lose = 2` works the next two
requests and closes with no answer; `server.piece = 7` writes each answer seven bytes at a time, so a reader
gets short reads; `site.api = 2` answers `need` with a version that no carrier knows; `server.restart()` stops
and starts the socket while the site keeps what it stored.

The inbox of the stand-in keeps the order of section 3.6 with plain checks. It pins no partner and closes no
epoch by itself: a test sets `site.partner` and `site.partner_epoch`. All sites, members and text are
invented. Nothing here reaches further than a Unix socket on a path that the test gives.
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


def _place(value):
    """An `{"epoch", "n"}` object as a `Position`, or None when it is none."""
    if (isinstance(value, dict) and set(value) == set(records.POSITION_FIELDS)
            and _whole(value["epoch"]) and _whole(value["n"]) and value["epoch"] >= 1 and value["n"] >= 0):
        return records.Position(value["epoch"], value["n"])
    return None


class FakeKeys:
    """The pairing of a site, in place of the key file."""

    def __init__(self, site):
        self.site = site
        self.local = secrets.token_bytes(32)

    def record(self):
        """What the key file holds. The two private values are made at run time."""
        site = self.site
        record = dict.fromkeys(records.PAIR_FILE_FIELDS)
        record.update(schema=records.PAIR_FILE_SCHEMA, pair=site.pair, room=site.room, site=site.site,
                      site_slug=site.site_slug, partner=site.partner, partner_slug=site.partner_slug,
                      partner_label=site.partner_label, state=site.state, epoch=site.epoch, closed=[],
                      invited=NOW, revision=site.revision)
        for name, value in zip(records.PAIR_FILE_PRIVATE, (site.pairing, self.local)):
            record[name] = value.hex()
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

    def allow(self, sender):
        """None when a message of this outside member may pass, else the verdict word."""
        if self.settings["paused_outside"]:
            return "paused"
        return self.refuse.get(sender)

    def count(self, reason):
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

    def _closed(self, origin, epoch):
        """The pairing, the origin and the epoch, before any hold or lookup: a verdict word, or None."""
        site = self.site
        if site.state == "cut":
            return "cut"
        if site.broken:
            return "full"
        if origin != site.partner:
            return "origin"
        if epoch != site.partner_epoch:
            return "epoch_closed"
        if site.stream(origin, epoch)["state"] == "held":
            return "held"
        return None

    def _good(self, origin, epoch, line, mac):
        return isinstance(mac, str) and hmac.compare_digest(self.site.seal(origin, epoch, line), mac)

    def _read(self, origin, epoch, n, line):
        """Step 6: `(verdict or None, payload or None)`."""
        try:
            payload = json.loads(line)
        except ValueError:
            return "shape", None
        if not isinstance(payload, dict) or not _whole(payload.get("v")):
            return "shape", None
        if payload["v"] > records.CONTRACT_VERSION:
            return "newer_format", None
        header = (payload.get("pair"), payload.get("origin"), payload.get("epoch"), payload.get("n"))
        if (header != (self.site.pair, origin, epoch, n) or set(payload) & set(records.FORBIDDEN_FIELDS)
                or not set(records.ENVELOPE_FIELDS) <= set(payload)):
            return "shape", None
        if not isinstance(payload["type"], str):
            return "shape", None
        if payload["type"] not in records.TYPE_FIELDS:
            return "unknown_type", payload
        required, optional = records.TYPE_FIELDS[payload["type"]]
        names = set(payload) - set(records.ENVELOPE_FIELDS) - {records.FREE_FIELD}
        if not set(required) <= names or names - set(required) - set(optional):
            return "shape", payload
        if payload["type"] == "message" and payload["kind"] not in records.MESSAGE_KINDS:
            return "unknown_kind", payload
        return None, payload

    def _hold(self, stream, why, n):
        # A future number cannot set a hold for itself.
        if n <= stream["need"]:
            stream.update(state="held", held_why=why, held_n=n)
            self.site.border.count(why)
        return why

    def _settle(self, stream, place, line, payload, verdict):
        site = self.site
        payload = payload or {}
        seq = None
        if verdict == "taken" and payload["type"] == "message":
            seq = site.next_seq
            site.next_seq += 1
            site.messages.append({"seq": seq, "sender_id": records.OUTSIDE_PREFIX + payload["sender"],
                                  "kind": payload["kind"], "body": payload["body"], "standing": None})
        elif verdict != "taken":
            site.border.count(verdict)
        origin, epoch, n = place
        # A message that was not taken leaves no text behind: the row has no body.
        site.seen[place] = {"pair": site.pair, "origin": origin, "epoch": epoch, "n": n,
                            "digest": hashlib.sha256(line).hexdigest(), "type": payload.get("type"),
                            "sender": payload.get("sender") if payload.get("type") == "message" else None,
                            "sender_site": site.partner_slug, "hop": records.HOP_INBOUND, "verdict": verdict,
                            "seq": seq, "sent": payload.get("sent"), "taken_at": site.now}
        stream["need"] = n + 1
        stream["newest_verified"] = max(stream["newest_verified"], n)
        return verdict

    def take(self, room_id, origin, epoch, n, line, mac):
        site = self.site
        closed = self._closed(origin, epoch)
        if closed:
            return closed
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
        if n != stream["need"]:
            return "old" if n < stream["need"] else "gap"
        if not good:
            return self._hold(stream, "bad_mac", n)
        verdict, payload = self._read(origin, epoch, n, line)
        if verdict == "newer_format":
            return self._hold(stream, verdict, n)
        if verdict is None and site.state != "confirmed" and payload["type"] != "hello":
            return "unpaired"
        if verdict is None and payload["type"] == "message":
            verdict = (site.border.allow(payload["sender"]) if site.roster.confirmed(payload["sender"])
                       else "unknown_member")
        return self._settle(stream, place, line, payload, verdict or "taken")

    def tip(self, room_id, origin, epoch, n, line, mac):
        """The answer of the verb `tip`. It takes nothing, moves no `need` and sets no hold."""
        refused = self._closed(origin, epoch)
        if refused is None and len(line) > records.MAX_LINE:
            refused = "too_large"
        if refused is None and not self._good(origin, epoch, line, mac):
            refused = "bad_mac"
        if refused is None:
            verdict, payload = self._read(origin, epoch, n, line)
            refused = verdict if payload is None else None
        if refused:
            return {"ok": False, "verdict": refused}
        stream = self.site.stream(origin, epoch)
        stream["newest_verified"] = max(stream["newest_verified"], n)
        return {"ok": True, "newest": stream["newest_verified"]}

    def again(self, origin, epoch):
        """The owner's **Fetch again**: the stream opens, and the carrier offers the held number again."""
        self.site.stream(origin, epoch).update(state="open", held_why=None, held_n=None)

    def skip(self, origin, epoch):
        """The owner's **Skip**: the current `need` is settled as `skipped`. Not for a newer format."""
        stream = self.site.stream(origin, epoch)
        if stream["state"] != "held" or stream["held_why"] in records.UNSKIPPABLE or stream["held_n"] != stream["need"]:
            raise ValueError("exchange_state")
        self.again(origin, epoch)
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

    def add(self, name="message", **changes):
        """Number and seal one envelope of the fixture, with `changes` to its payload. Returns its row, or
        None after a cut: nothing is numbered then."""
        site = self.site
        if site.state == "cut":
            return None
        n = sum(row["epoch"] == site.epoch for row in self.rows) + 1
        payload = {**FIXTURE["envelopes"][name], "pair": site.pair, "origin": site.site, "epoch": site.epoch,
                   "n": n, "sent": site.now, **changes}
        seq = None
        if payload["type"] == "message":
            seq = site.next_seq
            site.next_seq += 1
        line = as_line(payload)
        row = {"pair": site.pair, "epoch": site.epoch, "n": n, "type": payload["type"], "seq": seq, "line": line,
               "mac": site.seal(site.site, site.epoch, line), "state": "queued", "why": None,
               "made_at": site.now, "published_at": None}
        self.rows.append(row)
        return row

    def page(self, after, limit):
        """The answer of the verb `out`: the envelopes after one place, oldest first, in one bounded page."""
        waiting = [row for row in self.rows if (row["epoch"], row["n"]) > tuple(after)]
        files, size = [], 0
        for row in waiting:
            entry = {"epoch": row["epoch"], "n": row["n"],
                     "line": base64.b64encode(row["line"]).decode("ascii"), "mac": row["mac"]}
            size += len(json.dumps(entry))
            # Always one envelope when one exists, then the count and the size stop the page.
            if files and (len(files) >= limit or size > records.OUT_PAGE_BYTES):
                break
            files.append(entry)
        newest = self.rows[-1] if self.rows else None
        return {"files": files, "more": len(files) < len(waiting),
                "through": position((newest["epoch"], newest["n"])) if newest else None}

    def mark_published(self, through, rewrite):
        """The verb `published`. Safe to say twice. An older rewrite number does not clear a newer one."""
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

    def snapshot(self):
        site = self.site
        held = next((stream for stream in site.streams.values() if stream["state"] == "held"), None)
        external = {str(row["seq"]): {"origin_n": row["n"], "sender_site": row["sender_site"],
                                      "sent": row["sent"], "crossed": 0}
                    for row in site.seen.values() if row["seq"] is not None}
        outbound = {str(row["seq"]): {"state": row["state"]} for row in site.outbox.rows
                    if row["seq"] is not None and row["type"] != "gone"}
        return {"pair": site.pair, "state": site.state, "site_slug": site.site_slug,
                "partner": {"site": site.partner, "slug": site.partner_slug, "label": site.partner_label},
                "link": "cut" if site.state == "cut" else "held" if held else "current", "link_reason": None,
                "rewrite_supported": True, "last_in": site.now, "last_out": site.now,
                "held": held and {"origin": held["origin"], "epoch": held["epoch"], "n": held["held_n"],
                                  "why": held["held_why"]},
                "external": external, "outbound": outbound, "not_taken_here": dict(site.border.counts),
                "removed": [row["seq"] for row in site.retention.rows if row["seq"] is not None]}


class FakeSite:
    """One site of a pairing: its state, and one fake for each interface."""

    def __init__(self, name="north", partner="south", *, pairing=None, state="confirmed"):
        here, there = FIXTURE["sites"][name], FIXTURE["sites"][partner]
        self.pair, self.room = FIXTURE["pair"], ROOM
        self.site, self.site_slug = here["site"], here["slug"]
        self.partner, self.partner_slug, self.partner_label = there["site"], there["slug"], there["label"]
        # 32 random bytes for this run. Both sites of `two_sites` hold the same ones.
        self.pairing = pairing or secrets.token_bytes(32)
        self.state, self.epoch, self.partner_epoch, self.revision = state, 1, 1, 1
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

    def seal(self, origin, epoch, line):
        """The check value of one line under the send value of its origin, as 64 hex digits."""
        send = hmac.digest(self.pairing, records.SEND_LABEL + self.pair.encode("ascii") + origin.encode("ascii")
                           + epoch.to_bytes(4, "big"), "sha256")
        return hmac.new(send, records.MAC_LABEL + line, "sha256").hexdigest()

    def stream(self, origin, epoch):
        return self.streams.setdefault((origin, epoch), {
            "pair": self.pair, "origin": origin, "epoch": epoch, "need": 1, "newest_verified": 0, "state": "open",
            "held_why": None, "held_n": None, "oldest_offered": 1})

    def from_partner(self, name="message", *, n=None, epoch=None, size=None, **changes):
        """An envelope of the fixture as the partner would send it and a carrier would offer it: sealed under
        the partner's send value, at the number this site needs next (or `n`), with `changes` to the payload.
        `size` fills the free object until line 1 has exactly that many bytes."""
        epoch = self.partner_epoch if epoch is None else epoch
        n = self.stream(self.partner, epoch)["need"] if n is None else n
        payload = {**FIXTURE["envelopes"][name], "pair": self.pair, "origin": self.partner, "epoch": epoch,
                   "n": n, **changes}
        if size is not None:
            payload[records.FREE_FIELD] = {"pad": ""}
            payload[records.FREE_FIELD]["pad"] = "a" * (size - len(as_line(payload)))
        line = as_line(payload)
        return records.Offer(self.partner, epoch, n, line, self.seal(self.partner, epoch, line))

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
        """The answer of the verb `need`. It holds no pairing value and no message text."""
        outbox = self.outbox
        return {"api": self.api, "state": self.state, "pair": self.pair, "site": self.site,
                "partner": self.partner, "repository": self.repository,
                "streams": [{name: stream[name] for name in records.NEED_STREAM_FIELDS}
                            for stream in self.streams.values()],
                "out_after": position(outbox.published), "oldest": position(outbox.oldest),
                "rewrite": outbox.rewrite if outbox.rewrite != outbox.rewritten else None,
                "resume": outbox.resume}


def two_sites():
    """North and South of one confirmed pairing: an envelope that one seals passes the check of the other."""
    north = FakeSite("north", "south")
    return north, FakeSite("south", "north", pairing=north.pairing)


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
        data = json.dumps(answer, separators=(",", ":")).encode("utf-8") + b"\n"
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
            request = json.loads(raw)
        except ValueError:
            return _error("bad_request")
        if not isinstance(request, dict) or request.get("type") not in records.SOCKET_REQUESTS:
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
        return self.site.outbox.page(after, limit)

    def _published(self, request):
        through, rewrite = _place(request["through"]), request["rewrite"]
        if through is None or not (rewrite is None or _whole(rewrite)):
            return _error("bad_request")
        if self.site.state == "cut":
            return _error("unavailable")
        self.site.outbox.mark_published(through, rewrite)
        return {"ok": True}

    def _offer(self, request):
        """The offer of a `tip` or `in` request, or None. The base64 is read strictly, and the envelope
        limit is for the bytes it gives."""
        origin, epoch, n, text, mac = (request[name] for name in ("origin", "epoch", "n", "line", "mac"))
        if not (isinstance(origin, str) and isinstance(text, str) and isinstance(mac, str)
                and _whole(epoch) and _whole(n) and epoch >= 1 and n >= 1):
            return None
        try:
            return records.Offer(origin, epoch, n, base64.b64decode(text, validate=True), mac)
        except ValueError:
            return None

    def _tip(self, request):
        offer = self._offer(request)
        return self.site.inbox.tip(self.site.room, *offer) if offer else _error("bad_request")

    def _in(self, request):
        offer = self._offer(request)
        return {"verdict": self.site.inbox.take(self.site.room, *offer)} if offer else _error("bad_request")

    def _status(self, request):
        for name in ("fetch", "push"):
            report = request[name]
            if (not isinstance(report, dict) or set(report) != set(records.REPORT_FIELDS)
                    or report["result"] not in records.CARRIER_RESULTS):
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
