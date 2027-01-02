"""Short-lived requests to connect by number. All state belongs to one process."""

import secrets
import threading
import time
from hashlib import sha256
from hmac import compare_digest

from .access_parts import SEEN
from .enroll_limit import _one_form


POLL_FIELD = "secret"
VALUE_FIELD = "key"
NUMBERS = tuple(str(n) for n in range(10, 100))
WAIT = 180
HOUR = 3600
UNKNOWN = "unknown_request"


class Requests:
    """Refusals are strings. Start and poll return dictionaries, take returns an opaque ticket,
    and successful finish, deny and cancel return None.

    After a successful take, call finish with the ticket and the issued value, or with the
    ticket alone if the account checks fail. Until then the computer can still poll or cancel.
    """

    def __init__(self, clock=time.monotonic, random=None):
        self._clock = clock
        self._random = secrets.SystemRandom() if random is None else random
        self._lock = threading.Lock()
        self._now = float("-inf")
        self._rows = {}
        self._recent = {}
        self._starts = []
        self._wrong = []
        self._approvals = []

    def _expire(self, sample):
        # Threads can acquire the lock in a different order from their clock samples.
        now = self._now = max(self._now, sample)
        for ident, row in list(self._rows.items()):
            if row["end"] <= now:
                self._remove(ident, row["end"])
        self._recent = {n: end for n, end in self._recent.items() if end > now}
        for events in (self._starts, self._wrong, self._approvals):
            events[:] = [(end, who) for end, who in events if end > now]
        return now

    def _remove(self, ident, now):
        row = self._rows.pop(ident)
        if row["status"] == "waiting":
            # Keep only the number, separately from the answer and its poll digest.
            self._recent[row["number"]] = now + WAIT
        return row

    def _answer(self, ident, now, value=None):
        row = self._remove(ident, now)
        answer = {"digest": row["digest"], "status": "denied", "end": now + 30}
        if value is not None:
            answer.update(status="approved", value=value, end=now + 60)
            self._approvals.append((now + HOUR, row["account"]))
        self._rows[ident] = answer

    def start(self, peer, seen=None):
        peer = _one_form(peer)
        if not isinstance(seen, str) or seen not in SEEN:
            seen = None
        ident = secrets.token_hex(8)
        value = secrets.token_hex(32)
        digest = sha256(value.encode()).digest()
        # Draw a full ordering before locking. Filtering it gives a uniform draw even
        # when other starts have changed the available numbers in the meantime.
        order = self._random.sample(NUMBERS, len(NUMBERS))
        sample = self._clock()
        with self._lock:
            now = self._expire(sample)
            waiting = [r for r in self._rows.values() if r["status"] == "waiting"]
            if len(waiting) >= 16 or sum(r["peer"] == peer for r in waiting) >= 4:
                return "places"
            if len(self._starts) >= 30 or sum(p == peer for _, p in self._starts) >= 10:
                return "hour"
            if ident in self._rows:
                return "unavailable"

            blocked = set(self._recent)
            # Waiting cards share no choice: a shared one could be the number of neither,
            # so the owner's list would give a part of the answer away.
            for row in waiting:
                blocked.update(row["choices"])
            choices = [n for n in order if n not in blocked][:4]
            if len(choices) < 4:
                return "numbers"
            number = choices[0]
            self._rows[ident] = {
                "status": "waiting", "end": now + WAIT, "digest": digest,
                "peer": peer, "seen": seen, "number": number, "choices": sorted(choices),
            }
            self._starts.append((now + HOUR, peer))
            return {"id": ident, POLL_FIELD: value, "number": number, "seconds": WAIT}

    def waiting(self):
        sample = self._clock()
        with self._lock:
            now = self._expire(sample)
            result = []
            for ident, row in self._rows.items():
                if self._open(row):
                    age = int(now - (row["end"] - WAIT))
                    result.append({"id": ident, "seen": row["seen"], "age_seconds": age,
                                   "expires_in": WAIT - age, "choices": row["choices"].copy()})
            return result

    @staticmethod
    def _open(row):
        return row is not None and row["status"] == "waiting" and "ticket" not in row

    def take(self, ident, number, account):
        if not isinstance(number, str) or not number.isascii():
            number = ""
        sample = self._clock()
        with self._lock:
            now = self._expire(sample)
            # Reserve an approval until finish, cancel or expiry so concurrent takes
            # cannot both claim the last approval for the same account.
            pending = sum("ticket" in r and r["account"] == account for r in self._rows.values())
            if (sum(a == account for _, a in self._wrong) >= 3
                    or pending + sum(a == account for _, a in self._approvals) >= 6):
                return "closed"
            row = self._rows.get(ident)
            if not self._open(row):
                return UNKNOWN
            if not compare_digest(row["number"], number):
                self._wrong.append((now + HOUR, account))
                self._answer(ident, now)
                return "wrong_number"
            ticket = object()
            row.update(ticket=ticket, account=account)
            return ticket

    def finish(self, ticket, value=None):
        sample = self._clock()
        with self._lock:
            now = self._expire(sample)
            for ident, row in self._rows.items():
                if "ticket" in row and row["ticket"] is ticket:
                    self._answer(ident, now, value)
                    return
            return UNKNOWN

    def deny(self, ident):
        sample = self._clock()
        with self._lock:
            now = self._expire(sample)
            if not self._open(self._rows.get(ident)):
                return UNKNOWN
            self._answer(ident, now)

    def poll(self, ident, word):
        return self._claim(ident, word, cancel=False)

    def cancel(self, ident, word):
        return self._claim(ident, word, cancel=True)

    def _claim(self, ident, word, cancel):
        digest = sha256(word.encode("utf-8", "replace")).digest() if isinstance(word, str) else None
        sample = self._clock()
        with self._lock:
            now = self._expire(sample)
            row = self._rows.get(ident)
            if row is None or digest is None or not compare_digest(row["digest"], digest):
                return UNKNOWN
            if cancel:
                self._remove(ident, now)
                return
            if row["status"] == "waiting":
                age = int(now - (row["end"] - WAIT))
                return {"status": "waiting", "seconds_left": WAIT - age}
            if row["status"] == "approved":
                # A poll can finish here even when its response never reaches the device.
                # Return the same one-use link until the original approval expires.
                return {"status": "approved", VALUE_FIELD: row["value"]}
            self._remove(ident, now)
            return {"status": "denied"}
