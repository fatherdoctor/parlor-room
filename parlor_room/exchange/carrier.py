"""The carrier of the exchange room: its loop (docs/designs/v05-exchange-room.md, sections 3.5, 3.9, 3.10).

A separate process runs `Loop`. It asks the server over the carrier socket what is needed, and moves bytes
between that socket and two branches of the shared repository. It holds no key and cannot tell a good envelope
from a bad one: the server checks each. This file opens no connection but that Unix socket and starts no process.

How the branches move is the part that plugs in: a class with these methods, `carrier_git.GitCarrier` in real use
and a shared folder in the tests. The loop makes one with `make(repository, folder, pair)`:

    hold()                              the only user of `folder` until this object is gone, or `error` / `busy`
    fetch(site, known) -> {site ID: tip}    every branch `parlor-exchange/<pair>/<site ID>`, after a finished fetch.
                                        The tip of `site`, the own branch, has to be in `known` (None in it: no
                                        branch yet), as advertised before any transfer and as fetched
                                        `folder` is for these methods alone: the loop keeps its files beside it
    has(tip) -> bool                    the commit is still in `folder`, the disposable local copy. It raises only
                                        when `folder` cannot be held: `error` / `busy` or `strange_folder`
    files(tip) -> {path: size}          the regular files of a commit; links and submodules are left out
    read(tip, path) -> bytes            called only for a file whose size is allowed
    build(parent, files) -> tip         a local commit: `files` over the files of `parent`, or only `files`, and
                                        no history, when `parent` is None
    push(site, tip, expected, force)    the remote branch moves from `expected` (None: no branch) to `tip`; a
                                        repeat of an accepted push succeeds. After `force` nothing of the
                                        replaced branch stays in `folder`
    remove(ended)                       `folder` goes if `ended()` is true under the hold; the object is not used again

A tip is an opaque text, and `known` is any container. Each method raises `CarrierError` with a word of
`records.CARRIER_RESULTS`. `fetch` says `habit_broken` at once for an own tip that is not known: one that is seen
and then taken back, or followed by a failed transfer, must stop the loop too. `push` says it when the remote branch
is at any tip but `expected`, and `force_refused` when the branch is still at `expected` and the repository refuses
a forced push.
"""

import base64
import hashlib
import heapq
import json
import os
import random
import re
import socket
import sys
import threading
import time
from contextlib import suppress
from pathlib import Path

from . import module, records
from .carrier_journal import Journal, matches, whole


CONFIG_FIELDS = ("carrier_socket", "state_folder")
CONFIG_BYTES = 16 * 1024
ANSWER_SECONDS = 10
# What `tip` says of one envelope and not of its epoch: a lower number may still pass.
TIP_REFUSED = ("bad_mac", "shape", "too_large", "newer_format", "epoch_closed", "distrusted", "unpaired")
TIP_FINAL = TIP_REFUSED[:4]     # of the bytes alone; the others can change with the state of the pairing
CHUNK_PATH = re.compile(rf"{records.CHUNK_ROOT}/([1-9][0-9]{{0,9}})/([0-9]{{{records.CHUNK_NAME_DIGITS}}})"
                        + re.escape(records.CHUNK_SUFFIX))
WINDOW = records.PASS_ENVELOPES + 1      # of a long branch, one pass remembers one line more than it can offer
# What `out` may give in one pass, for all its commits. 14 days, the age of a clean-up, are 80,640 envelopes when
# messages and receipts both come at the highest rate that an owner can set.
PUSH_ENVELOPES = 100_000
PUSH_BYTES = 64 * 1024 * 1024
# A branch that has to be whole, because it is gone or may lack envelopes, may take so many budgets in one push: no
# other push can take its place. The clone of the partner holds no more.
WHOLE_PARTS = records.CLONE_BYTES // PUSH_BYTES
PASS_BUILDS = 3                 # commits built in one pass while removals change what is staged
MAX_NUMBER = 10 ** records.CHUNK_NAME_DIGITS - 1


class CarrierError(Exception):
    """A fetch or a push that did not work: a word of `records.CARRIER_RESULTS` and a short machine word."""

    def __init__(self, result, detail=None):
        super().__init__(result)
        self.result = result if result in records.CARRIER_RESULTS else "error"
        self.detail = detail if isinstance(detail, str) and records.STATUS_DETAIL.fullmatch(detail) else None


class ServerError(Exception):
    """The server gave no answer, an answer of another shape, or an error word. The next pass asks again."""


class PassFull(Exception):
    """The envelopes or the bytes of one pass are used up."""


class AnyTip:
    """The known tips after the owner cleared a stop: the branch as it is now is accepted."""

    def __contains__(self, tip):
        return True


class UnsupportedApi(Exception):
    """The server speaks a version of the carrier socket that this carrier does not know."""


def read_config(path):
    """The configuration file of a carrier: the socket and a private folder for its state. The repository comes
    from the server, and the sign-in is the one of the machine, so any other field is refused, a key too."""
    with open(path, "rb") as source:
        data = source.read(CONFIG_BYTES + 1)
    try:
        config = json.loads(data) if len(data) <= CONFIG_BYTES else None
    except (ValueError, RecursionError):
        config = None
    if (not isinstance(config, dict) or set(config) != set(CONFIG_FIELDS)
            or not all(isinstance(value, str) and os.path.isabs(value) for value in config.values())):
        raise ValueError("The carrier configuration has exactly these fields, each an absolute path: "
                         + ", ".join(CONFIG_FIELDS))
    return config


def configured(path, make=None, *, socket_path=None):
    """Use the same private state for setup, a single pass and the running carrier."""
    config = read_config(path)
    if socket_path is not None and config["carrier_socket"] != str(socket_path):
        raise ValueError("The carrier file belongs to another socket")
    return Loop(config["carrier_socket"], config["state_folder"], make or module("carrier_git").GitCarrier)


def run(path, make=None):
    """`parlor-room exchange carrier FILE`: carry until the process ends. Returns the word that stopped it."""
    return configured(path, make).run()


# --- The carrier socket, the side of the carrier ---

def ask(path, request):
    """One request on its own connection, and its answer as an object."""
    data = b""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
            channel.settimeout(ANSWER_SECONDS)
            channel.connect(str(path))
            channel.sendall(json.dumps(request, separators=(",", ":")).encode("utf-8") + b"\n")
            # The server takes one connection at a time. Reading to its end means that it let go of this one.
            channel.shutdown(socket.SHUT_WR)
            while len(data) <= records.SOCKET_LINE_MAX:
                piece = channel.recv(65536)
                if not piece:
                    break
                data += piece
        answer = json.loads(data) if data.endswith(b"\n") and len(data) <= records.SOCKET_LINE_MAX else None
    except (OSError, ValueError, RecursionError):
        answer = None
    if not isinstance(answer, dict) or "error" in answer:
        raise ServerError
    return answer


def _epoch(value):
    return whole(value, 1) and value <= records.MAX_EPOCH


def _position(value):
    if (not isinstance(value, dict) or set(value) != set(records.POSITION_FIELDS)
            or not _epoch(value["epoch"]) or not whole(value["n"])):
        raise ServerError
    return records.Position(value["epoch"], value["n"])


def _place(position):
    return {"epoch": position[0], "n": position[1]}


# --- Chunk files (3.2, 3.10) ---

def chunk_path(epoch, first):
    return f"{records.CHUNK_ROOT}/{epoch}/{first:0{records.CHUNK_NAME_DIGITS}d}{records.CHUNK_SUFFIX}"


def chunk_files(envelopes, path=None, data=b""):
    """`{path: bytes}` of the chunk files that change when `envelopes`, each `(epoch, n, line, mac)`, are added
    after the chunk file `path` with the bytes `data`."""
    files = {}
    epoch = int(CHUNK_PATH.fullmatch(path)[1]) if path else None
    # Nothing is added to a file that ends in half a line.
    count = data.count(b"\n") if data.endswith(b"\n") else records.CHUNK_ENVELOPES
    for place, n, line, mac in envelopes:
        added = mac.encode("ascii") + b" " + line + b"\n"
        if (place != epoch or count >= records.CHUNK_ENVELOPES
                or len(data) + len(added) > records.CHUNK_BYTES):
            path, epoch, data, count = chunk_path(place, n), place, b"", 0
        data += added
        count += 1
        files[path] = data
    return files


def chunk_offers(origin, epoch, first, data):
    """The envelopes of one chunk file, line by line. An empty line and a tail with no line end are dropped.

    The number is the one that the line states, else the place of the line in the file. The server settles a
    line under a number that is not its own for good, so a line that somebody moved must not take the number of
    the place where it now stands. What cannot be right is offered all the same: the server holds the stream."""
    offers = []
    for index, raw in enumerate(data.split(b"\n")[:-1]):
        if not raw:
            continue
        mac, line, n = raw[:records.MAC_HEX].decode("latin-1"), raw[records.MAC_HEX + 1:], first + index
        if raw[records.MAC_HEX:records.MAC_HEX + 1] != b" " or not records.MAC.fullmatch(mac):
            mac, line = "0" * records.MAC_HEX, raw
        try:
            stated = json.loads(line)
        except (ValueError, RecursionError):
            stated = None
        if (isinstance(stated, dict) and stated.get("epoch") == epoch and whole(stated.get("n"), 1)
                and stated["n"] <= MAX_NUMBER):
            n = stated["n"]
        # One byte over the limit has the same verdict as many, and always fits a line of the socket.
        offers.append(records.Offer(origin, epoch, n, line[:records.MAX_LINE + 1], mac))
    return offers


class Branch:
    """The chunk files of one commit. A file with any other name or place is passed over."""

    def __init__(self, carrier, tip, origin):
        self.carrier, self.tip, self.origin = carrier, tip, origin
        self.epochs, self.chunk = {}, (None, None)
        for path, size in (carrier.files(tip) if tip else {}).items():
            found = CHUNK_PATH.fullmatch(path)
            if found and int(found[1]) <= records.MAX_EPOCH and int(found[2]) >= 1:
                self.epochs.setdefault(int(found[1]), []).append((int(found[2]), path, size))

    def last(self):
        """`(path, bytes)` of the newest chunk file, or nothing."""
        if not self.epochs:
            return ()
        _, path, size = max(self.epochs[max(self.epochs)])
        return path, self._read(path, size)

    def _read(self, path, size):
        if size > records.CHUNK_READ_MAX:
            raise CarrierError("too_large", "chunk")
        return self.carrier.read(self.tip, path)

    def _offers(self, epoch, chunk):
        if self.chunk[0] != chunk:          # one chunk file at a time is in memory
            first, path, size = chunk
            data = self._read(path, size)
            if data.count(b"\n") > records.CHUNK_ENVELOPES:
                raise CarrierError("too_large", "chunk")
            self.chunk = chunk, chunk_offers(self.origin, epoch, first, data)
        return self.chunk[1]

    def lines(self, epoch, least=1):
        """`[n, digest, chunk, place]` of each envelope from number `least` on, one after another, in no order:
        anybody who can write the branch can name a file. A branch may be long, so a caller keeps few of them."""
        for chunk in sorted(self.epochs.get(epoch, ())):
            for place, offer in enumerate(self._offers(epoch, chunk)):
                if offer.n >= least:
                    yield [offer.n, hashlib.sha256(offer.mac.encode("ascii") + offer.line).hexdigest(), chunk, place]

    def offer(self, epoch, line):
        return self._offers(epoch, line[2])[line[3]]


# --- The loop ---

class Loop:
    """`once` is one pass; `run` repeats it. `clock` gives UTC seconds for the reports, `ticks` the seconds
    that the pass times are measured with."""

    def __init__(self, path, folder, make, *, clock=time.time, ticks=time.monotonic):
        self.path, self.folder, self.make = path, Path(folder), make
        self.clock, self.ticks = clock, ticks
        self.opened = self.told = None

    def run(self, stop=None):
        """Pass after pass until `stop` is set. An unknown version of the socket ends it at once."""
        stop = stop or threading.Event()
        while not stop.is_set():
            if self.once() == "unsupported_api":
                return "unsupported_api"
            stop.wait(records.PUSH_EVERY_SECONDS)
        return "stopped"

    def once(self):
        """One pass, from `need` to `status`. Returns `ok`, `no_server`, `cut`, `unsupported_api`, or the word
        of the fetch or push that ended it."""
        try:
            need = self._need()
            if need["state"] == "cut":
                self.opened = self.carrier = None
                self._remove_ended(need)
                return "cut"
            try:
                word = self._open(need)
                if word:
                    return word         # the status belongs to the carrier that has the hold
                self._remove_ended(need)
                word = self._pass(need)
            except ServerError:
                word = "no_server"
            self._status()
            return word
        except UnsupportedApi:
            return "unsupported_api"
        except ServerError:
            return "no_server"

    def setup_check(self):
        """Run the probe under the same hold as a pass, then leave the journal for the first pass."""
        try:
            need = self._need()
            if need["state"] == "cut" or self._open(need):
                raise ValueError("Carrier unavailable")

            def check():
                if not self._same(self._need()):
                    raise ServerError

            try:
                if not self.journal.known and need["out_after"].n:
                    # As in `_known`: the probe must not make a new journal over a lost one, also with no branch left.
                    self._stop(need, "journal_lost")
                    raise CarrierError("habit_broken", "journal_lost")
                result = self.carrier.setup_check(need["site"], need["partner"], self.journal,
                                                  need["resume"], check=check)
            except CarrierError as error:
                self._report("fetch", error.result, error.detail)
                self._report("push", "error", "not_tried")
                supported = False
            else:
                if result.read == "pending":
                    self._report("fetch", "ok", "pending")
                else:
                    self._report("fetch", result.read or "error")
                # A changed branch during the read stops the probe before replacement.
                self._report("push", result.replace or result.write)
                supported = result.replace == "ok"
                if supported:
                    self.journal.save(refused=None)
                elif result.replace == "force_refused" and self.journal.refused is None:
                    # Zero records a probe refusal without skipping any server rewrite.
                    self.journal.save(refused=0)
            report = {**self.reports, "rewrite_supported": supported}
            self._ask("status", **report)
            return report
        except (ServerError, UnsupportedApi):
            raise ValueError("Carrier unavailable") from None
        finally:
            if self.opened:
                self.carrier.close()
                self.opened = self.carrier = self.journal = None

    def _open(self, need):
        """The carrier and the journal of this pairing: made again only when the pair or repository changes.
        Returns the word of a trouble, which is told here and not to the server. The journal is read under the
        hold: `setup-check` writes it under the same one, so a loop that starts meanwhile cannot take a half-made
        pairing for a lost journal."""
        opened = need["pair"], need["repository"]
        if opened == self.opened:
            return None
        self.pair = need["pair"]
        self.opened = self.journal = self.carrier = None    # the old carrier lets go before the new one holds
        self.fetched = self.pushed = None       # when the last one began
        self.busy_until = self.ticks()
        self.settled = False                    # the evidence of each epoch is confirmed for the fetched branch
        self.tipped, self.about = {}, None      # what `tip` said of a line, and the state it was said in
        self.unsaved = False                    # a stop that the journal could not take yet
        self.queue = []                         # while nobody is pinned: the other branches, the next one first
        self.checked = False                    # a pending push was compared with the remote and may go again
        self.reports = {name: {"at": 0, "result": "ok", "detail": "not_yet"} for name in ("fetch", "push")}
        try:
            carrier = self.make(need["repository"], self.folder / f"{self.pair}.clone", self.pair)
            carrier.hold()
            self.journal = Journal(self.folder, self.pair)
        except Exception as error:              # a full disk, or an address that git does not take
            return self._tell("cannot start", error)
        self.told, self.carrier, self.opened = None, carrier, opened
        return None

    def _remove_ended(self, need):
        """The local copies of ended pairings go: that of any other pair, and of this one after its cut. The server is
        asked again under the hold of each, so a pairing that began meanwhile keeps its own. The journals stay."""
        def ended(folder, now):
            return folder.stem != now["pair"] or now["state"] == "cut"
        for folder in self.folder.glob("*.clone"):
            if matches(records.PAIR_ID, folder.stem) and ended(folder, need):
                try:
                    old = self.make(need["repository"], folder, folder.stem)
                    old.remove(lambda: ended(folder, self._need()))
                except Exception as error:
                    self._tell("cannot remove an old copy", error)

    def _tell(self, what, error):
        """Name a trouble on the error output, and not twice in a row. Its own text may hold a path or an address."""
        word, detail = "error", "local" if isinstance(error, OSError) else type(error).__name__
        if isinstance(error, CarrierError):
            word, detail = error.result, error.detail or "local"
        told = f"The carrier {what}: {word} ({detail})"
        if told != self.told:
            self.told = told
            with suppress(OSError, ValueError):
                print(told, file=sys.stderr, flush=True)
        return word

    # What it says to the server.

    def _need(self):
        need = ask(self.path, {"type": "need"})
        if not whole(need.get("api")):
            raise ServerError
        if need["api"] != records.API_VERSION:
            raise UnsupportedApi
        if (set(need) != set(records.NEED_FIELDS) or need["state"] not in records.PAIR_STATES
                or not matches(records.PAIR_ID, need["pair"]) or not matches(records.SITE_ID, need["site"])
                or not (need["partner"] is None or matches(records.SITE_ID, need["partner"]))
                or not isinstance(need["repository"], str) or not need["repository"]
                or not need["repository"].isprintable()
                or not (need["rewrite"] is None or whole(need["rewrite"])) or not whole(need["resume"])
                or not isinstance(need["streams"], list)
                or not all(isinstance(row, dict) and set(row) == set(records.NEED_STREAM_FIELDS)
                           and _epoch(row["epoch"]) and whole(row["need"], 1)
                           and whole(row["newest_verified"]) and row["state"] in ("open", "held", "closed")
                           and (row["newer"] is None or _position(row["newer"]).epoch == row["epoch"])
                           for row in need["streams"])):
            raise ServerError
        return {**need, "out_after": _position(need["out_after"]), "oldest": _position(need["oldest"])}

    def _ask(self, verb, **fields):
        return ask(self.path, {"type": verb, "api": records.API_VERSION, "pair": self.pair, **fields})

    def _offer(self, verb, offer):
        """Every envelope that goes to the server, by either verb, is counted before it goes."""
        if not self.count or len(offer.line) > self.size:
            raise PassFull
        self.count, self.size = self.count - 1, self.size - len(offer.line)
        return self._ask(verb, origin=offer.origin, epoch=offer.epoch, n=offer.n,
                         line=base64.b64encode(offer.line).decode("ascii"), mac=offer.mac)

    def _out(self, after, bound=None):
        """The envelopes of this site after one place, up to the newest one at the start of the first page or up to
        `bound`. With them that last place when the budget of the pass left some of them out, else None. Each number
        follows the one before, or starts the next epoch: a hole would stay on the branch for good."""
        envelopes, fresh = [], self.rows == PUSH_ENVELOPES     # one always goes, in the first build
        while True:
            page = self._ask("out", after=_place(after), limit=records.OUT_LIMIT)
            if set(page) != set(records.OUT_FIELDS) or not isinstance(page["files"], list):
                raise ServerError
            if bound is None:
                bound = _position(page["through"]) if page["files"] or page["through"] is not None else after
            for entry in page["files"]:
                if not isinstance(entry, dict) or set(entry) != set(records.OUT_FILE_FIELDS):
                    raise ServerError
                here = _position({name: entry[name] for name in records.POSITION_FIELDS})
                try:
                    line = base64.b64decode(entry["line"], validate=True)
                except (TypeError, ValueError):
                    raise ServerError from None
                if (here not in ((after.epoch, after.n + 1), (after.epoch + 1, 1)) or here.n > MAX_NUMBER
                        or not matches(records.MAC, entry["mac"])
                        or b"\n" in line or len(line) > records.MAX_LINE):
                    raise ServerError
                if here > bound:
                    if after < bound:
                        raise ServerError       # it left the epoch before the end
                    return envelopes, None
                self.rows, self.bytes = self.rows - 1, self.bytes - len(line) - len(entry["mac"])
                if (envelopes or not fresh) and min(self.rows, self.bytes) < 0:
                    return envelopes, bound
                envelopes.append((*here, line, entry["mac"]))
                after = here
            if not page["files"] or not page["more"]:
                if after < bound:
                    raise ServerError       # the end is missing, and a rewrite would drop it from the branch
                return envelopes, None

    def _status(self):
        try:
            self._ask("status", **self.reports, rewrite_supported=self.journal.refused is None)
        except ServerError:
            pass                    # every pass says it again

    def _report(self, name, result="ok", detail=None):
        self.reports[name] = {"at": int(self.clock()), "result": result, "detail": detail}
        return result

    # The pass.

    def _pass(self, need):
        journal, now, cleared = self.journal, self.ticks(), self._cleared(need)
        if journal.stopped and not cleared:
            return self._say_stopped()
        name = "fetch"
        try:
            waited = None if self.fetched is None else now - self.fetched
            soon = journal.pending or not self.settled or now < self.busy_until
            if waited is None or waited >= (records.FETCH_BUSY_SECONDS if soon else records.FETCH_QUIET_SECONDS):
                self.fetched, self.settled = now, False
                self.count, self.size = records.PASS_ENVELOPES, records.PASS_BYTES
                tips = self.carrier.fetch(need["site"], self._known(need, cleared))
                self._own_branch(need, tips.get(need["site"]), cleared)
                self._partner(need, tips)
                self._report("fetch")
            name = "push"
            if self.pushed is None or now - self.pushed >= records.PUSH_EVERY_SECONDS:
                return self._push(now)
            return "ok"
        except CarrierError as error:
            if error.result == "habit_broken":
                return self._stop(need, (error.detail or "own_branch") if journal.known else "journal_lost")
            return self._report(name, error.result, error.detail)
        except (ServerError, UnsupportedApi):
            raise
        except Exception as error:              # whatever it is, it ends this pass and not the process
            return self._report(name, self._tell(f"failed in a {name}", error), "local")

    def _cleared(self, need):
        """The owner cleared a stop since the journal was written."""
        return self.journal.resume is not None and need["resume"] > self.journal.resume

    def _stop(self, need, why):
        """The stop is in the journal, so a restart does not end it. Only a higher `resume` does. It holds here
        also while the disk refuses it, and each pass tries again."""
        self.journal.stopped, self.journal.resume = {"why": why, "at": int(self.clock())}, need["resume"]
        self.unsaved = True
        return self._say_stopped()

    def _say_stopped(self):
        if self.unsaved:
            with suppress(OSError):
                self.journal.save()
                self.unsaved = False
        stopped = self.journal.stopped
        for name in self.reports:
            self.reports[name] = {"at": stopped["at"], "result": "habit_broken", "detail": stopped["why"]}
        return "habit_broken"

    def _known(self, need, cleared):
        """The tips that this site's branch may have. With no journal there is no branch yet, unless the server
        says that something was published: then the journal is lost."""
        journal = self.journal
        if cleared:
            return AnyTip()
        if not journal.known:
            return () if need["out_after"].n else (None,)
        return journal.expected, *([journal.pending["candidate"]] if journal.pending else [])

    def _own_branch(self, need, tip, cleared):
        """Settle a push that may have arrived: the tip is one that `_known` allows."""
        journal = self.journal
        if cleared:
            # The owner looked: the branches as they are now are the new marks.
            journal.save(expected=tip, pending=None, seen=None, stopped=None, resume=need["resume"], refused=None,
                         excused={str(row["epoch"]): self._verified(row)
                                  for row in self._streams(need).values()},
                         rebuild=journal.rebuild or (True if tip != journal.expected else None))
            self._report("push")        # a stop is over, also when nothing waits to be pushed
            return
        if not journal.known:
            journal.save(resume=need["resume"])
        pending = journal.pending
        if pending and tip == pending["candidate"]:
            self._published(pending)
            self._report("push")
        elif pending:
            # The server hears of a push only after the remote took it. A rewrite may carry nothing new, so its number
            # tells. When it heard of this one and the branch is where it was before, somebody put it back. A push of
            # `setup-check` ends at number 0 and carries nothing that the server could have heard of: `_push` drops it.
            if pending["through"][1] and (need["rewrite"] is None if pending["rewrite"] is not None
                                          else tuple(pending["through"]) <= need["out_after"]):
                raise CarrierError("habit_broken", "own_branch")
            self.checked = True

    # What arrived.

    @staticmethod
    def _streams(need):
        """The rows of the epochs of the partner that can still deliver. Any other epoch on the branch is not open
        yet, over, or invented by somebody, and is left alone."""
        return {row["epoch"]: row for row in need["streams"]
                if row["origin"] == need["partner"] and row["state"] != "closed"}

    @staticmethod
    def _verified(row):
        """The highest number of a format that the server reads, and of a newer one, that passed its check."""
        return [row["newest_verified"], row["newer"]["n"] if row["newer"] else 0]

    def _partner(self, need, tips):
        if need["partner"] is None:
            self.settled = True
            return self._introduce(need, tips)
        if need["state"] == "invited":
            self._introduce(need, tips)         # until Confirm the owner has to see a second site
        branch = Branch(self.carrier, tips.get(need["partner"]), need["partner"])
        try:
            proven = self._settle(need, branch)
        except PassFull:
            raise CarrierError("error", "unverified") from None     # the next pass goes on from here
        self.settled = True
        try:
            missing = self._hand_in(need, branch, proven)
        except PassFull:
            return
        if missing:
            raise CarrierError("error", "gap")

    def _introduce(self, need, tips):
        """Before Confirm: the first envelope of the other branches, for the server to choose from. They take
        turns: one that was looked at waits behind all that were not, like a new one. So none can keep another one
        waiting for more than its own turn, whatever it holds. Chance orders those that join together, so that also
        a carrier that starts often gets to each."""
        others = set(tips) - {need["site"], need["partner"]}
        self.queue = [site for site in self.queue if site in others]
        new = sorted(others - set(self.queue))
        self.queue += random.sample(new, len(new))
        trouble = None
        for _ in range(min(records.PIN_OFFERS, len(self.queue))):
            site = self.queue.pop(0)
            try:
                branch = Branch(self.carrier, tips[site], site)
                epoch = min(branch.epochs, default=1)
                offer = next((branch.offer(epoch, line) for line in branch.lines(epoch)), None)
            except CarrierError as error:
                trouble = error         # one bad branch does not hide the partner
                continue
            if offer and offer.n == 1:
                self._in(offer)
        if trouble and need["partner"] is None:
            raise trouble

    def _settle(self, need, branch):
        """For each epoch that can still deliver, the journal has one piece of evidence: the highest envelope that
        the server authenticated. Offers and pushes go on only while each is confirmed for the branch as it is
        now: the same envelope is there unchanged, or a higher one of that epoch has been authenticated.

        So the server knows what is late before it gets a backlog, and a branch that went back stops the carrier.
        Evidence that is there costs no offer, and what `tip` refused is remembered, so each pass goes further than
        the one before. Returns the epochs that may give a backlog: a number that was refused only because its epoch
        is not open yet can be higher than the evidence, and then the first `hello` goes alone."""
        streams = self._streams(need)
        if not streams and branch.epochs and need["state"] == "confirmed":
            raise CarrierError("error", "no_stream")
        about = need["state"], {epoch: row["need"] > 1 for epoch, row in streams.items()}
        self.tipped = {key: word for key, word in self.tipped.items()
                       if key[0] in streams and (about == self.about or word in TIP_FINAL)}
        self.about = about
        seen = {epoch: found for epoch, found in (self.journal.seen or {}).items() if int(epoch) in streams}
        if seen != (self.journal.seen or {}):
            self.journal.save(seen=seen)
        proven, unsure = set(), False
        for epoch, row in sorted(streams.items()):
            found = self._evidence(row, branch, seen)
            unsure = unsure or found is None        # said last: another epoch may show that the branch went back
            early = ("unpaired", "epoch_closed") if row["need"] == 1 else ("unpaired",)
            if found and not any(key[0] == epoch and word in early for key, word in self.tipped.items()):
                proven.add(epoch)
        if unsure:
            raise CarrierError("error", "unverified")
        return proven

    def _evidence(self, row, branch, seen):
        """True when the evidence of one epoch is confirmed, False when there never was any, None when the server
        does not tell now. An envelope of a newer format is evidence too, but the server cannot use its number: the
        search goes on below it, down to the highest one that the server knows."""
        epoch, known, kept = str(row["epoch"]), row["newest_verified"], seen.get(str(row["epoch"]))
        # The server saves its numbers before it answers `tip`, so they outlast an answer that was lost.
        excused = (self.journal.excused or {}).get(epoch, (0, 0))
        mark = max(kept[0] if kept else 0, *(n for n, old in zip(self._verified(row), excused) if n > old), 0)
        here = found = unsure = False
        judged, window, waiting = {}, [], set()
        for line in branch.lines(row["epoch"], min(mark, known + 1)):
            here = here or line[:2] == kept and line[0] == mark
            key = row["epoch"], *line[:2]
            if key in self.tipped:
                judged[key] = line
            elif key not in waiting:            # the highest ones wait for an answer; a copy takes no place
                waiting.add(key)
                heapq.heappush(window, line)
                if len(window) > WINDOW:
                    waiting.remove((row["epoch"], *heapq.heappop(window)[:2]))
        self.tipped = {key: word for key, word in self.tipped.items() if key[0] != row["epoch"] or key in judged}
        lines = sorted([*judged.values(), *window], reverse=True)
        if row["state"] == "held" and here:
            return True                     # the server may not check a line of a held epoch, and need not
        for line in lines:
            if line[:2] == kept and mark <= known:
                return True
            if line[0] <= (known if found else mark - 1):
                break
            key = row["epoch"], *line[:2]
            if key not in self.tipped:
                answer = self._offer("tip", branch.offer(row["epoch"], line))
                word = "ok" if answer.get("ok") is True else answer.get("verdict")
                if word == "held":
                    unsure = True               # the server does not check a line of this epoch now
                    break
                if word not in ("ok", *TIP_REFUSED):
                    raise CarrierError("error", "unverified")
                self.tipped[key] = word
            word = self.tipped[key]
            if word in ("ok", "newer_format") and not found:
                seen[epoch], found = line[:2], True
                self.journal.save(seen=seen)
            if word == "ok":
                return True
            unsure = unsure or word == "unpaired"
        if found or not mark:
            return found
        if unsure:
            return None
        raise CarrierError("habit_broken", "numbers_back")

    def _in(self, offer):
        """The verdict of one `in`. Something new makes the next fetches come sooner."""
        verdict = self._offer("in", offer).get("verdict")
        if verdict not in records.VERDICTS:
            raise ServerError
        if verdict == "full":
            # The next fetch comes soon. Our own messages do not wait for it: the branch is confirmed.
            self.busy_until = self.ticks() + records.FETCH_BUSY_FOR
            raise CarrierError("error", "full")
        if verdict == "taken":
            self.busy_until = self.ticks() + records.FETCH_BUSY_FOR
            # It may be the `hello` that opens the stream for those behind it.
            self.tipped = {key: word for key, word in self.tipped.items() if word != "unpaired"}
        return verdict

    def _hand_in(self, need, branch, proven):
        """Offer what the server needs, epoch by epoch in the order of the numbers. True when a number that it
        needs is missing: something after it is there, or a later epoch has begun. With no evidence, an epoch gives
        one envelope: the first `hello`, or a damaged line that the server must see to hold the stream."""
        missing, rows = False, self._streams(need)
        for epoch, row in sorted(rows.items()):
            start = row["need"] if row["state"] != "held" else None
            ending = any(new > epoch and rows[new]["need"] > 1 for new in rows)
            while start is not None:
                again, lines = None, heapq.nsmallest(WINDOW, branch.lines(epoch, start))
                missing = missing or ending and start not in (line[0] for line in lines)
                for line in lines:
                    verdict = self._in(branch.offer(epoch, line))
                    if verdict == "gap":
                        # The server needs an earlier number than it said, and gets that one first. Else a number
                        # is missing: of this epoch, or of an earlier one that has to end before.
                        streams = self._streams(self._need())
                        wanted = streams[epoch]["need"] if epoch in streams else line[0]
                        again = wanted if wanted < start else None
                        missing = missing or again is None and (wanted < line[0] or any(
                            old < epoch and streams[old]["state"] == "open" for old in streams))
                    if epoch not in proven or verdict not in records.VERDICTS_SETTLING + ("duplicate", "old"):
                        break
                start = again
        return missing

    # What goes out.

    def _push(self, now):
        """Publish what waits. The journal knows the push before it starts, and `need` is asked right before."""
        journal = self.journal
        if not self.settled:
            return "ok"
        builds, self.rows, self.bytes = 0, PUSH_ENVELOPES, PUSH_BYTES
        while builds < PASS_BUILDS:
            need = self._need()
            if not self._same(need):
                return "ok"
            pending = journal.pending
            if pending:
                if not self.checked:
                    return "ok"         # it may have arrived: the next fetch tells
                if (pending["generation"] != need["rewrite"] or not self.carrier.has(pending["candidate"])
                        or tuple(pending["through"]) < need["out_after"]):      # it would drop a published one
                    journal.save(pending=None)
                    continue
            else:
                builds += 1
                pending = self._stage(need, now)
                if pending is None:
                    return "ok"
                journal.save(pending=pending)
                need = self._need()
                if not self._same(need):
                    self.checked = True     # it never started
                    return "ok"
                if pending["generation"] != need["rewrite"]:
                    journal.save(pending=None)
                    continue            # something was removed while this was built
            self.pushed, self.checked = now, False
            forced = pending["rewrite"] is not None and journal.expected is not None
            try:
                self.carrier.push(need["site"], pending["candidate"], journal.expected, forced)
            except CarrierError as error:
                if error.result == "force_refused" and forced:
                    self._no_rewrite(pending["rewrite"])
                raise
            self._published(pending)
            self._report("push")
            return "ok"
        raise CarrierError("error", "rewrites")     # the next pass goes on

    def _same(self, need):
        return need["state"] != "cut" and (need["pair"], need["repository"]) == self.opened

    def _no_rewrite(self, rewrite):
        """The rewrite waits for its next number. Chat goes on with the next push, unless the branch may lack some."""
        if self.journal.rebuild:
            raise CarrierError("habit_broken", "rebuild_refused") from None
        self.journal.save(pending=None, refused=rewrite)

    def _stage(self, need, now):
        """Build the commit of the next push. None when nothing waits."""
        journal, rewrite = self.journal, need["rewrite"]
        all_of_it = rewrite is not None and (rewrite != journal.refused or journal.expected is None)
        after = records.Position(need["oldest"].epoch, max(need["oldest"].n - 1, 0)) if all_of_it else need["out_after"]
        full = self.rows == PUSH_ENVELOPES
        envelopes, more = self._out(after)
        if more and journal.expected is None and after >= need["out_after"]:
            all_of_it = False                   # nothing was ever published: the first part drops nothing
        if all_of_it and more:                  # a part of a rewrite would drop the rest from the branch
            self.pushed = now
            if not full:
                raise CarrierError("error", "rewrites")     # an earlier build used it up: the next pass goes on
            if not journal.rebuild and journal.expected is not None:
                self._no_rewrite(rewrite)
                raise CarrierError("too_large", "rewrite")
        if not envelopes:
            return None
        if all_of_it or journal.expected is None:
            files, parts = chunk_files(envelopes), 1
            while all_of_it and more and parts < WHOLE_PARTS:
                parts, self.rows, self.bytes = parts + 1, PUSH_ENVELOPES, PUSH_BYTES
                envelopes, more = self._out(records.Position(*envelopes[-1][:2]), more)
                last = next(reversed(files))
                files.update(chunk_files(envelopes, last, files[last]))
            if all_of_it and more:              # no stop: the fetch goes on, and a clean-up can make it fit
                self.pushed = now + records.FETCH_QUIET_SECONDS         # so much is not read every five seconds
                raise CarrierError("too_large", "rewrite")
        if all_of_it and envelopes[-1][:2] < need["out_after"]:
            self.pushed = now
            raise ServerError       # the newest published one is always kept: this end would drop it from the branch
        if envelopes[-1][:2] > need["out_after"]:
            self.busy_until = now + records.FETCH_BUSY_FOR
        self.pushed = now
        if all_of_it or journal.expected is None:
            tip = self.carrier.build(None, files)
        elif self.carrier.has(journal.expected):
            last = Branch(self.carrier, journal.expected, need["site"]).last()
            tip = self.carrier.build(journal.expected, chunk_files(envelopes, *last))
        else:
            self.fetched = None         # the local copy was removed: fetch before adding to it
            return None
        return {"candidate": tip, "through": list(envelopes[-1][:2]), "rewrite": rewrite if all_of_it else None,
                "generation": rewrite}

    def _published(self, pending):
        """Said only of what the remote holds. The push stays pending until the server has heard it."""
        answer = self._ask("published", through=_place(pending["through"]), rewrite=pending["rewrite"])
        if answer.get("ok") is not True:
            raise ServerError
        journal = self.journal
        kept = {} if pending["rewrite"] is None else {"refused": None, "rebuild": None}
        journal.save(expected=pending["candidate"], pending=None, **kept)
