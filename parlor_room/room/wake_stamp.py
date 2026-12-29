"""The owner's stamp file: the wake limits of one agent by cause. Each call holds `flock` on `<path>.lock`.

The file holds one line for each wake of the last hour that reached the paste: the UTC time in seconds and the
cause as one letter (`o` operator, `a` auto), the oldest first. It outlasts a restart, so a restart gives no free
wake. Whatever cannot be read, trusted or written refuses the wake with `unavailable`.

The wake endpoint, the runner and the Codex bridge all use this file, so its only local dependency is private.
"""

import fcntl
import math
import os
import re
import tempfile
import time
from dataclasses import dataclass

from .. import private


MONOTONIC = time.monotonic

HOUR = 3600
FLOOR = 10  # seconds from a wake of any cause to an automatic one
OPERATOR_FLOOR = 2  # seconds from a wake of any cause to one that the operator causes
LIVE_AUTO = (2, 300)  # automatic wakes of a live session, in so many seconds
RUNNER_AUTO = (1, 20)  # automatic starts of a runner, in so many seconds
MAX_PER_HOUR = 336
MAX_LINES = 400
MAX_BYTES = MAX_LINES * 40  # longer than 400 lines of the longest valid form
LOCK_WAIT = 1.0  # the endpoint must answer within 2.7 seconds, so a held lock may not block it

LETTERS = {"operator": "o", "auto": "a"}
KINDS = ("live", "runner")
LINE = re.compile(r"[0-9]{1,12}(?:\.[0-9]{1,20})? [oa]")


@dataclass(frozen=True)
class Limits:
    """Wakes in an hour, each 1 to 336 or None for no such limit.

    `operator_per_hour` holds for a live session; `auto_per_hour` and `total_per_hour` hold for a runner.
    """

    operator_per_hour: int | None = 120
    auto_per_hour: int | None = None
    total_per_hour: int | None = None

    def __post_init__(self):
        for name in ("operator_per_hour", "auto_per_hour", "total_per_hour"):
            value = getattr(self, name)
            # `type`, not `isinstance`: true in an owner's JSON file is not the number 1.
            if value is not None and (type(value) is not int or not 1 <= value <= MAX_PER_HOUR):
                raise ValueError(f"{name} must be a whole number from 1 to {MAX_PER_HOUR}")


@dataclass(frozen=True)
class Taken:
    allowed: bool
    reason: str | None = None
    retry_after: float | None = None
    line: str | None = None  # the text of the line that `take` wrote


def take(path, cause, kind, limits, now):
    """Apply the rules and write one line when they allow the wake; a `Taken`.

    A refusal is `floor` with `retry_after`, the seconds until every rule allows this wake, or `unavailable`.
    """
    if cause not in LETTERS:
        raise ValueError("The cause of a wake is operator or auto")
    if kind not in KINDS:
        raise ValueError("The kind of a member is live or runner")
    try:
        now = float(now)
        line = _StampFile.line(now, LETTERS[cause])
        with _StampFile(path) as stamp:
            lines = stamp.read()
            # A time later than the clock becomes the clock's time and is stored so, also when the wake is
            # refused. Else every look would find it new again until the old time came back.
            ahead = any(stamp.at(old) > now for old in lines)
            lines = [stamp.line(now, old[-1]) if stamp.at(old) > now else old
                     for old in lines if stamp.at(old) + HOUR > now]
            free = _StampFile.free_at(lines, cause, kind, limits)
            if free > now:
                if ahead:
                    stamp.write(lines)
                return Taken(False, "floor", free - now)
            stamp.write([*lines, line])
            return Taken(True, line=line)
    except (OSError, ValueError):
        return Taken(False, "unavailable")


def give_back(path, line):
    """Take out the line of one wake that was not made. `line` is what `take` gave.

    When that is not possible, or the line is no longer there as written, the file stays as it is: the wake then
    counts, which is the safe side. The caller has its answer to give, so nothing is raised.
    """
    try:
        with _StampFile(path) as stamp:
            lines = stamp.read()
            if line in lines:
                # The newest of equal lines. One line only: an equal one belongs to another wake.
                del lines[len(lines) - 1 - lines[::-1].index(line)]
                stamp.write(lines)
    except (OSError, ValueError):
        pass


class _StampFile:
    """One stamp file, held under its lock from `with` to the end of the block."""

    def __init__(self, path):
        self.path = os.fspath(path)
        self.folder = os.path.dirname(self.path) or "."
        self.lock = None

    @staticmethod
    def line(at, letter):
        text = f"{at!r} {letter}"
        # Refuse a clock that the next read would refuse: it would lock the owner out of the file.
        if not math.isfinite(at) or not LINE.fullmatch(text):
            raise ValueError("The clock gives no usable time")
        return text

    @staticmethod
    def at(line):
        return float(line[:-2])

    @classmethod
    def free_at(cls, lines, cause, kind, limits):
        """The first time at which every rule for this cause and kind allows a wake."""
        every = [cls.at(line) for line in lines]
        same = [cls.at(line) for line in lines if line[-1] == LETTERS[cause]]
        # Each rule: at most `count` of these times in `window` seconds. The last one keeps `take` from writing a
        # file that the next read refuses.
        rules = [(every, 1, OPERATOR_FLOOR if cause == "operator" else FLOOR), (every, MAX_LINES, HOUR)]
        if kind == "runner":
            rules.append((every, limits.total_per_hour, HOUR))
            if cause == "auto":
                rules += [(same, *RUNNER_AUTO), (same, limits.auto_per_hour, HOUR)]
        elif cause == "auto":
            rules.append((same, *LIVE_AUTO))
        else:
            rules.append((same, limits.operator_per_hour, HOUR))
        return max((times[-count] + window for times, count, window in rules
                    if count is not None and len(times) >= count), default=0.0)

    def __enter__(self):
        folder = os.stat(self.folder)
        # Who can write the folder can remove the file, and a missing file allows a wake.
        if folder.st_uid != os.geteuid() or folder.st_mode & 0o022:
            raise ValueError("The folder of the stamp file must be the owner's, and no one else may write in it")
        self.lock = os.open(self.path + ".lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            deadline = MONOTONIC() + LOCK_WAIT
            while True:
                try:
                    fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    return self
                except BlockingIOError:
                    if MONOTONIC() >= deadline:
                        raise TimeoutError("The stamp file is in use") from None
                time.sleep(0.01)
        except BaseException:
            os.close(self.lock)
            raise

    def __exit__(self, *_):
        os.close(self.lock)

    def read(self):
        """The checked lines, the oldest first. A missing file has none."""
        try:
            descriptor = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return []
        try:
            if not private.file(os.fstat(descriptor)):
                raise ValueError("The stamp file must be an owner-only file")
            with os.fdopen(descriptor, "rb", closefd=False) as source:
                data = source.read(MAX_BYTES + 1)
        finally:
            os.close(descriptor)
        if not data:
            return []
        lines = data.decode("ascii").split("\n")
        # The text after the last line end must be empty; anything else is a line that was cut.
        if len(data) > MAX_BYTES or lines.pop() != "" or len(lines) > MAX_LINES:
            raise ValueError("The stamp file is too long or cut")
        if not all(LINE.fullmatch(line) for line in lines):
            raise ValueError("The stamp file holds a bad line")
        times = [self.at(line) for line in lines]
        if times != sorted(times):
            raise ValueError("The lines of the stamp file are out of order")
        return lines

    def write(self, lines):
        """Replace the file in one rename and sync it, so a crash leaves the old lines or the new ones."""
        descriptor, temporary = tempfile.mkstemp(prefix=f".{os.path.basename(self.path)}-", dir=self.folder)
        try:
            with os.fdopen(descriptor, "wb") as target:
                os.fchmod(target.fileno(), 0o600)
                target.write("".join(line + "\n" for line in lines).encode("ascii"))
                target.flush()
                os.fsync(target.fileno())
            os.replace(temporary, self.path)
        except BaseException:
            os.unlink(temporary)
            raise
        folder = os.open(self.folder, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(folder)
        finally:
            os.close(folder)
