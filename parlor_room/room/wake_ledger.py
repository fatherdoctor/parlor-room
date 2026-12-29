"""The wake ledger: the wake rules of each member, in a file that other wake sources on the host can share.

The file holds one JSON line for each wake of the last hour that passed the gates (design, section 6.3):

    {"member": "claude-a", "action": "<32 hex>", "at": 1797724800.0, "cause": "operator", "kind": "live",
     "source": "room:desk"}

Another wake source of the same account adds its lines with its own `source`, while it holds `flock` on
`<path>.lock`. A line whose `cause` is missing or is not "operator" counts as automatic.

The file and its lock are regular files of this account with mode 0600, in a folder of this account with mode 0700,
and none of the three is a link. A ledger that fails this, cannot be read or written, or holds a line of another
form allows no wake: `charge` answers `unavailable`.
"""

import fcntl
import json
import os
import stat
import time
from contextlib import contextmanager

from .. import private
from ..config_store import write_atomic
from .pipeline import Decision


# The clock of the wait for the lock. The time of a wake is always the `now` of the caller. Tests replace it.
MONOTONIC = time.monotonic

# The wake rules of one member, in seconds. They are not settings (design, section 7). A floor holds after a wake of
# any cause, and the cause of the new wake says which one: a person who writes again waits less, but three lines in a
# row do not start three turns. The automatic rule is (wakes, window) by the member's kind, and counts automatic
# wakes only.
FLOOR = 10
OPERATOR_FLOOR = 2
AUTO_LIMITS = {"live": (2, 300), "runner": (1, 20)}
KEPT = 3600

# A charge runs inside a room's transaction, so another source that keeps the lock must not hold the room.
LOCK_WAIT, LOCK_POLL = 2.0, 0.01

# What an untrusted or unreachable ledger raises. json raises RecursionError for a deeply nested line.
UNAVAILABLE = (OSError, ValueError, RecursionError)


class Ledger:
    """The ledger at one path. A method raises one of UNAVAILABLE when the ledger cannot be trusted or reached."""

    def __init__(self, path=None):
        self.path = path

    @staticmethod
    def opened(path, flags):
        """Open without following a link; return the descriptor of a file with this type, owner and exact mode."""
        descriptor = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            info = os.fstat(descriptor)
            if flags & os.O_DIRECTORY:
                valid = private.folder(info) and stat.S_IMODE(info.st_mode) == 0o700
            else:
                valid = private.file(info)
            if not valid:
                raise ValueError("The wake ledger must be owner-only")
        except BaseException:
            os.close(descriptor)
            raise
        return descriptor

    @contextmanager
    def locked(self):
        """Hold the lock for one read-change-write. Closing the descriptor lets it go."""
        if self.path is None:
            raise ValueError("The wake ledger has no path")
        os.close(self.opened(os.path.dirname(self.path), os.O_RDONLY | os.O_DIRECTORY))
        descriptor = self.opened(f"{self.path}.lock", os.O_RDWR | os.O_CREAT)
        try:
            deadline = MONOTONIC() + LOCK_WAIT
            while True:
                try:
                    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if MONOTONIC() >= deadline:
                        raise
                    time.sleep(LOCK_POLL)
            yield
        finally:
            os.close(descriptor)

    @staticmethod
    def checked(line):
        """One line in the written form, or ValueError. Keys that another source adds are kept."""
        if (not isinstance(line, dict)
                or any(not isinstance(line.get(key), str) or not line[key] for key in ("member", "action", "source"))
                or line.get("kind") not in tuple(AUTO_LIMITS)
                or type(line.get("at")) not in (int, float) or not 0 <= line["at"] < float("inf")):
            raise ValueError("The wake ledger holds a line of another form")
        return line

    def read(self):
        """Every line of the file. A file that does not exist yet has none."""
        try:
            descriptor = self.opened(self.path, os.O_RDONLY)
        except FileNotFoundError:
            return []
        with os.fdopen(descriptor, "rb") as source:
            rows = source.read().decode("utf-8").split("\n")
        if not rows[-1]:
            rows.pop()
        return [self.checked(json.loads(row)) for row in rows]

    def write(self, lines):
        write_atomic(self.path, "".join(json.dumps(line) + "\n" for line in lines))

    def current(self, now):
        """The lines of the last hour, and whether one was later than the clock. Such a line gets the clock's time,
        and the caller writes it back also when it refuses. Else it would be "now" in every read until the old
        time came again, and a clock that was set back would hold a member for that long."""
        lines = self.read()
        late = [line for line in lines if line["at"] > now]
        for line in late:
            line["at"] = now
        return [line for line in lines if now - line["at"] <= KEPT], bool(late)

    @staticmethod
    def wait(lines, member_id, cause, kind, now):
        """Seconds until the rules allow a wake of this member; 0 when they allow it now."""
        own = [line for line in lines if line["member"] == member_id]
        floor = OPERATOR_FLOOR if cause == "operator" else FLOOR
        ends = [line["at"] + floor for line in own]
        if cause != "operator":
            limit, window = AUTO_LIMITS[kind]
            automatic = sorted(line["at"] for line in own if line.get("cause") != "operator")
            # The rule is full until the oldest of the newest `limit` wakes leaves the window.
            if len(automatic) >= limit:
                ends.append(automatic[-limit] + window)
        return max([0, *(end - now for end in ends)])

    def charge(self, line):
        # Checked before anything is written: a line of another form would close the ledger for every member.
        self.checked(line)
        now = line["at"]
        with self.locked():
            lines, late = self.current(now)
            wait = self.wait(lines, line["member"], line["cause"], line["kind"], now)
            # One action has one line, so that `void` can never take out the line of another wake.
            repeated = any(other["action"] == line["action"] for other in lines)
            if not wait and not repeated:
                self.write([*lines, line])
                return Decision(True)
            if late:
                self.write(lines)
        return Decision(False, "floor", wait) if wait else Decision(False, "unavailable")

    def void(self, action_id):
        with self.locked():
            lines = self.read()
            kept = [line for line in lines if line["action"] != action_id]
            if len(kept) != len(lines):
                self.write(kept)

    def next_allowed(self, member_id, cause, kind, now):
        with self.locked():
            lines, late = self.current(now)
            if late:
                self.write(lines)
        return self.wait(lines, member_id, cause, kind, now)


LEDGER = Ledger()


def configure(path):
    """Name the ledger file. Nothing is opened or created here; until this call `charge` answers `unavailable`."""
    global LEDGER
    LEDGER = Ledger(path)


def charge(member_id, action_id, cause, kind, source, now):
    """Apply the member's wake rules for this cause ("operator" or "auto") and kind ("live" or "runner"), and add
    the ledger line of one wake attempt when they allow it; a `Decision`. A rule that refuses answers `floor` with
    the seconds until it allows the wake. Any cause but "operator" is automatic."""
    try:
        return LEDGER.charge({"member": member_id, "action": action_id, "at": now,
                              "cause": "operator" if cause == "operator" else "auto", "kind": kind,
                              "source": source})
    except UNAVAILABLE:
        return Decision(False, "unavailable")


def void(action_id):
    """Give back one attempt after a clean "no": take out its ledger line and no other. When the ledger cannot be
    reached the line stays, so the member waits for its window and never gets a wake too many."""
    try:
        LEDGER.void(action_id)
    except UNAVAILABLE:
        pass


def next_allowed(member_id, cause, kind, now):
    """Seconds until the member's next wake of this cause, for the `allowance` key; no charge. It is 0 also when
    the ledger is unavailable, because no time is known then; `charge` still denies."""
    try:
        return LEDGER.next_allowed(member_id, cause, kind, now)
    except UNAVAILABLE:
        return 0
