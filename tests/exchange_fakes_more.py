"""The stand-in inbox, carrier socket server and test caller of `tests/exchange_fakes.py`."""

import base64
import hashlib
import hmac
import json
import os
import socket
import socketserver
import threading
import time
from pathlib import Path

from parlor_room import local_socket
from parlor_room.exchange import records

from exchange_shapes import FIELD_CHECKS, _epoch, _from, _like, _place, _whole


def position(place):
    return {"epoch": place[0], "n": place[1]}


def wire(answer):
    """The bytes of one answer line, as the stand-in server writes it."""
    return json.dumps(answer, separators=(",", ":")).encode("utf-8") + b"\n"


def _read_json(data):
    """The JSON value of UTF-8 bytes. Everything that is none is a ValueError, nesting without end too."""
    try:
        return json.loads(data.decode("utf-8"))
    except RecursionError:
        raise ValueError("nested too deep") from None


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
                old = site.streams.get((site.partner, site.partner_epoch), {"need": 1})
                site.keys.switch(site.pair, epoch, payload["prev_last"], settled=old["need"] - 1)
        return verdict

    def take(self, room_id, origin, epoch, n, line, mac, *, pair):
        site = self.site
        if pair != site.pair:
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

    def tip(self, room_id, origin, epoch, n, line, mac, *, pair):
        """The answer of the verb `tip`. It takes nothing, moves no `need`, sets no hold and pins no partner."""
        if pair != self.site.pair:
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

    def again(self, room_id, origin, epoch, *, pair, held_n):
        """The owner's **Fetch again**: the stream opens, and the carrier offers the held number again."""
        if pair != self.site.pair:
            raise records.StalePair
        stream = self.site.stream(origin, epoch)
        if stream["state"] != "held" or stream["held_n"] != held_n:
            raise ValueError("exchange_state")
        stream.update(state=self.site.rest(stream), held_why=None, held_n=None)

    def skip(self, room_id, origin, epoch, *, pair, held_n):
        """The owner's **Skip**: the current `need` is settled as `skipped`. Not for a newer format."""
        if pair != self.site.pair:
            raise records.StalePair
        stream = self.site.stream(origin, epoch)
        if (stream["state"] != "held" or stream["held_why"] in records.UNSKIPPABLE
                or stream["held_n"] != held_n or held_n != stream["need"]):
            raise ValueError("exchange_state")
        self.again(room_id, origin, epoch, pair=pair, held_n=held_n)
        return self._settle(stream, (origin, epoch, stream["need"]), b"", None, "skipped")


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

    def answer(self, line):
        """The answer to one request line. The version comes before the pair, and both before any effect."""
        site = self.site
        try:
            request = _read_json(line)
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
        return (self.site.inbox.tip(self.site.room, *offer, pair=request["pair"])
                if offer else _error("bad_request"))

    def _in(self, request):
        offer = self._offer(request)
        return ({"verdict": self.site.inbox.take(self.site.room, *offer, pair=request["pair"])}
                if offer else _error("bad_request"))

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
