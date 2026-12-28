"""The server side of the carrier socket (docs/designs/v05-exchange-room.md, section 3.5).

A border: the carrier can write to a shared repository and run `git`, so it is given nothing that it does not
need. The kernel names the caller before a byte is read, each line is bounded before it is parsed, the pairing
is read again for each request before anything has an effect, and an answer holds only the fields of the
contract, whatever the modules behind it return. What an envelope means is the matter of `inbox` alone.
"""

import base64
import json
import os
import stat
import threading
import time
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from types import SimpleNamespace

from ..audit import audit
from ..local_socket import clear_socket, peer_uid, unix_server
from . import has_exchange, module, records

# An answer is written within this time, or its reader would keep the one place for good.
WRITE_SECONDS = 5
# How often the server looks whether it was told to stop.
POLL_SECONDS = 0.1
# A number is an integer of the database.
MAX_N = 2 ** 63 - 1

# Room ID -> the newest report of its carrier, with the pair that it is about. In memory only: a carrier reports
# on each pass, and no table of section 3.4 holds this. A report can arrive just after a new pairing: whoever shows one
# compares its `pair` with the pairing of now, and a report of another pair counts as none.
REPORTS = {}


class BadRequest(Exception):
    """A request that is not one of the contract. It has no text: the answer is one fixed word."""


class StalePair(Exception):
    """The pairing of a call is not the one of now, or it is cut. The modules behind `Site` raise it."""


def _require(condition):
    if not condition:
        raise BadRequest


def _whole(value, low, high):
    _require(type(value) is int and low <= value <= high)      # `type`: True is no number
    return value


def _position(value):
    _require(isinstance(value, dict) and set(value) == set(records.POSITION_FIELDS))
    return records.Position(_whole(value["epoch"], 1, records.MAX_EPOCH), _whole(value["n"], 0, MAX_N))


def _offer(request):
    """The envelope of a `tip` or `in`. Only its frame is read here: a damaged line or check value goes on to the
    inbox, which holds the stream and says so. A `bad_request` would hide the damage from the owner."""
    _require(all(isinstance(request[name], str) for name in ("origin", "line", "mac")))
    try:
        line = base64.b64decode(request["line"], validate=True)
    except ValueError:
        raise BadRequest from None
    _require(base64.b64encode(line).decode("ascii") == request["line"])  # Python also takes "YWJj=" and "YWJ="
    return records.Offer(request["origin"], _whole(request["epoch"], 1, records.MAX_EPOCH),
                         _whole(request["n"], 1, MAX_N), line, request["mac"])


def _report(value):
    _require(isinstance(value, dict) and set(value) == set(records.REPORT_FIELDS))
    if value["at"] is not None:
        _whole(value["at"], 0, MAX_N)
    _require(value["result"] in records.CARRIER_RESULTS)
    detail = value["detail"]
    _require(detail is None or isinstance(detail, str) and records.STATUS_DETAIL.fullmatch(detail))
    return value


def _only(names, row):
    return {name: row[name] for name in names}


def _place(value):
    return None if value is None else _only(records.POSITION_FIELDS, value)


def _verdict(word):
    if word not in records.VERDICTS:
        raise ValueError("No verdict of the contract")
    return word


def _bytes(answer):
    return json.dumps(answer, separators=(",", ":")).encode("ascii")


class Site:
    """Everything that this file asks of the other modules, for one room.

    What `inbox` and `outbox` have to keep, because a cut or a new pairing can come between the check of a request and
    the call that it leads to:

    - Every call names its pair, as `pair=`. The module compares it with the pairing of now inside its own
      transaction, under the lock that a change of the pairing takes, before it reads or writes a row. Another pair
      raises `StalePair`.
    - It reads the state there too. After a cut `page` and `mark_published` raise `StalePair`, `take` and `tip`
      answer `cut`, and `streams` and `cursor` still answer: `need` has to say that the pairing is cut.
    - The outbox numbers only `hello` until this site is confirmed and has taken a `hello` with `confirmed: true`
      (3.3, step 4). So each numbered envelope may leave, and `through` and `more` of a page speak of those alone.
    - `mark_published` raises for a place after the newest numbered envelope. A call that raises changes nothing.
    """

    def __init__(self, room):
        self.room, self.settings = room.id, room.exchange
        self.inbox, outbox = module("inbox"), module("outbox")
        self.outbox = SimpleNamespace(page=partial(outbox.page, room.id), cursor=partial(outbox.cursor, room.id),
                                      mark_published=partial(outbox.mark_published, room.id))
        self.keys = SimpleNamespace(record=partial(module("keys").record, room.exchange.pair_file))

    def need(self):
        # `cursor` gives `out_after`, `oldest`, `rewrite` and `resume`. Both reads name the pair of the first one, so
        # one answer never mixes two pairings. `streams` has the oldest epoch first: the carrier drains it first.
        pairing = self.keys.record()
        return {"api": records.API_VERSION, **_only(("state", "pair", "site", "partner"), pairing),
                "repository": self.settings.repository,
                "streams": self.inbox.streams(self.room, pair=pairing["pair"]),
                **self.outbox.cursor(pair=pairing["pair"])}


class CarrierSocket:
    """The socket of one site, from `start` to `stop`."""

    def __init__(self, site, path, carrier_uid):
        self.site, self.path, self.carrier_uid = site, Path(path), carrier_uid
        self.place = threading.Lock()       # the one connection
        self.stopping = False

    def start(self):
        folder = os.stat(self.path.parent)
        if folder.st_uid != os.geteuid() or folder.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            raise ValueError("The carrier socket needs a folder of this account that no other account can write")
        clear_socket(self.path)
        self.server = unix_server(self.path, None)
        self.server.process_request = self.accept
        self.thread = threading.Thread(target=self.server.serve_forever, args=(POLL_SECONDS,),
                                       name="parlor-exchange-carrier", daemon=True)
        self.thread.start()

    def stop(self):
        self.stopping = True
        self.server.shutdown()
        self.server.server_close()
        self.path.unlink(missing_ok=True)
        # The request that is being worked ends first, however long it takes: after this nothing changes the room. An
        # idle caller is gone after its read timeout.
        self.place.acquire()

    # One connection.

    def accept(self, channel, address):
        """On the thread that accepts, so a caller that is refused or too many costs no thread."""
        try:
            known = peer_uid(channel) == self.carrier_uid
        except OSError:
            known = False       # no answer of the kernel is no caller
        if not known:
            audit(records.AUDIT_CARRIER, records.AUDIT_PEER_REFUSED, room_id=self.site.room)
        elif not self.place.acquire(blocking=False):
            self.write(channel, {"error": "busy"})
        else:
            try:
                threading.Thread(target=self.work, args=(channel,), daemon=True).start()
                return
            except RuntimeError:        # no thread to be had
                self.place.release()
        self.server.shutdown_request(channel)

    def work(self, channel):
        try:
            self.lines(channel)
        except OSError:
            pass        # the caller is gone, or too slow: half a line changes nothing
        finally:
            # Before the close: a caller that sees the end may connect again at once.
            self.place.release()
            self.server.shutdown_request(channel)

    def lines(self, channel):
        waiting = b""
        while not self.stopping:
            # One time for the whole line, so that a byte now and then does not keep the place.
            deadline = time.monotonic() + records.SOCKET_READ_SECONDS
            while b"\n" not in waiting and len(waiting) < records.SOCKET_LINE_MAX:
                piece = self.read(channel, deadline)
                if not piece:
                    return
                waiting += piece
            line, newline, waiting = waiting.partition(b"\n")
            if not newline or len(line) >= records.SOCKET_LINE_MAX:
                self.write(channel, {"error": "too_large"})
                # Read on for a moment: a caller that is still writing then gets the answer and no broken pipe.
                deadline = time.monotonic() + records.SOCKET_READ_SECONDS
                while self.read(channel, deadline):
                    pass
                return
            if not self.write(channel, self.answer(line)):
                return

    @staticmethod
    def read(channel, deadline):
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError
        channel.settimeout(left)
        return channel.recv(65536)

    @staticmethod
    def write(channel, answer):
        try:
            channel.settimeout(WRITE_SECONDS)
            channel.sendall(_bytes(answer) + b"\n")
            return True
        except OSError:
            return False        # every verb is safe to repeat

    # One request.

    def answer(self, line):
        try:
            answer = self.checked(line)
            if len(_bytes(answer)) >= records.SOCKET_LINE_MAX:      # with its newline it is too long
                raise ValueError("The answer does not fit into one line")
            return answer
        except BadRequest:
            return {"error": "bad_request"}
        except StalePair:
            return {"error": "unavailable"}
        except Exception:
            # A key file or a table that cannot be read. The text of the error stays here: it can hold a path.
            audit(records.AUDIT_CARRIER, "failed", room_id=self.site.room)
            return {"error": "unavailable"}

    def checked(self, line):
        """The fields, then the version, then the pair, and all of them before any effect."""
        try:
            request = json.loads(line.decode("utf-8"))
        except (ValueError, RecursionError):
            raise BadRequest from None
        _require(isinstance(request, dict))
        verb = request.get("type")
        _require(isinstance(verb, str) and verb in records.SOCKET_REQUESTS
              and set(request) == set(records.SOCKET_REQUESTS[verb]))
        if verb == "need":
            answer = _only(records.NEED_FIELDS, self.site.need())
            return {**answer, "out_after": _place(answer["out_after"]), "oldest": _place(answer["oldest"]),
                    "streams": [_only(records.NEED_STREAM_FIELDS, row) for row in answer["streams"]]}
        _whole(request["api"], records.API_VERSION, records.API_VERSION)
        # One read of the key file: the pair and the state are of the same moment.
        pairing = self.site.keys.record()
        if request["pair"] != pairing["pair"]:
            raise StalePair
        return getattr(self, "on_" + verb)(request, pairing["state"])

    def on_out(self, request, state):
        after, limit = _position(request["after"]), _whole(request["limit"], 1, records.OUT_LIMIT)
        if state == "cut":
            return {"error": "unavailable"}
        page = self.site.outbox.page(after, limit, pair=request["pair"])
        lines = [base64.b64decode(row["line"]) for row in page["files"]]
        # In both cases the outbox is wrong: nothing goes out.
        if any(len(line) > records.MAX_LINE for line in lines):
            raise ValueError("An envelope over the limit")
        if state != "confirmed" and any(json.loads(line)["type"] != "hello" for line in lines):
            raise ValueError("Only a hello leaves before the Confirm")
        # The bounds are kept here too: one answer has to fit into one line, whatever the outbox gives.
        answer = {"files": [], "more": page["more"], "through": _place(page["through"])}
        size = len(_bytes({**answer, "more": False}))
        for row in page["files"]:
            entry = _only(records.OUT_FILE_FIELDS, row)
            size += len(_bytes(entry)) + 1
            if len(answer["files"]) == limit or size > records.OUT_PAGE_BYTES:
                if not answer["files"]:     # a full envelope fits, so this is none
                    raise ValueError("An envelope over the limit")
                answer["more"] = True
                break
            answer["files"].append(entry)
        return answer

    def on_published(self, request, state):
        through, rewrite = _position(request["through"]), request["rewrite"]
        if rewrite is not None:
            _whole(rewrite, 0, MAX_N)
        if state == "cut":
            return {"error": "unavailable"}
        self.site.outbox.mark_published(through, rewrite, pair=request["pair"])
        return {"ok": True}

    def on_tip(self, request, state):
        offer = _offer(request)
        if state == "cut":
            return {"ok": False, "verdict": "cut"}
        found = self.site.inbox.tip(self.site.room, *offer, pair=request["pair"])
        if found["ok"] is True:
            return {"ok": True, "newest": found["newest"]}
        return {"ok": False, "verdict": _verdict(found["verdict"])}

    def on_in(self, request, state):
        offer = _offer(request)
        if state == "cut":
            return {"verdict": "cut"}
        return {"verdict": _verdict(self.site.inbox.take(self.site.room, *offer, pair=request["pair"]))}

    def on_status(self, request, state):
        # Also after a cut: a last report changes nothing in the room.
        report = {"pair": request["pair"], "fetch": _report(request["fetch"]), "push": _report(request["push"]),
                  "rewrite_supported": request["rewrite_supported"]}
        _require(isinstance(report["rewrite_supported"], bool))
        if self.site.keys.record()["pair"] != request["pair"]:      # a new pairing came since the first look
            raise StalePair
        REPORTS[self.site.room] = report
        return {"ok": True}


@contextmanager
def running(settings):
    """Serve the carrier socket of the one exchange room while the block runs. A socket that does not open is an
    OSError or a ValueError, and stops the start."""
    room = next(room for room in settings.rooms if has_exchange(room))
    server = CarrierSocket(Site(room), room.exchange.carrier_socket, room.exchange.carrier_uid)
    server.start()
    try:
        yield
    finally:
        server.stop()
        REPORTS.pop(room.id, None)
