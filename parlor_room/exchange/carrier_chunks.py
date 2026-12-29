"""The chunk files of an exchange branch (docs/designs/v05-exchange-room.md, sections 3.2 and 3.10): their names, their
lines and the branch that holds them. Used by the loop in `carrier.py`."""

import hashlib
import json
import re

from . import records
from .carrier_journal import whole


CHUNK_PATH = re.compile(rf"{records.CHUNK_ROOT}/([1-9][0-9]{{0,9}})/([0-9]{{{records.CHUNK_NAME_DIGITS}}})"
                        + re.escape(records.CHUNK_SUFFIX))
MAX_NUMBER = 10 ** records.CHUNK_NAME_DIGITS - 1


class CarrierError(Exception):
    """A fetch or a push that did not work: a word of `records.CARRIER_RESULTS` and a short machine word."""

    def __init__(self, result, detail=None):
        super().__init__(result)
        self.result = result if result in records.CARRIER_RESULTS else "error"
        self.detail = detail if isinstance(detail, str) and records.STATUS_DETAIL.fullmatch(detail) else None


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
