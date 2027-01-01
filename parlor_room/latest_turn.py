"""The prompt of the latest turn of a transcript, for Stop: also in a turn with many tool results, where it stands
far before the end of the file."""

import os
import threading

from .transcript_more import ReadBefore


# How far back a gate looks for the prompt: one turn with many tool results is long.
MAX_TURN_SCAN = 64 * 1024 * 1024
# The bytes of one read.
BLOCK = 256 * 1024
# `(id, text)` of no turn.
NO_TURN = (None, None)


def rows_back(source, floor, end):
    """`(row, the place behind its newline)` of each complete row between `floor` and `end`, newest first. The bytes
    behind the last newline are no complete row, and a row that starts before `floor` is left out. A row can be
    longer than a block: a prompt with a picture is."""
    after = None  # The place behind the newline of the row that is being put together.
    parts = []  # Its parts so far, the last one first.
    while end > floor:
        start = max(floor, end - BLOCK)
        source.seek(start)
        first, *rest = source.read(end - start).split(b"\n")
        for part in reversed(rest):
            if after is not None:
                yield b"".join([part, *reversed(parts)]), after
            end -= len(part)
            after, parts = end, []
            end -= 1
        parts.append(first)
        end = start
    if after is not None:
        source.seek(max(0, floor - 1))
        if floor == 0 or source.read(1) == b"\n":
            yield b"".join(reversed(parts)), after


class LatestTurn:
    """`(id, text)` of the prompt that started the latest turn.

    The first look reads backwards from the end until a row decides, at most MAX_TURN_SCAN bytes. The answer is kept
    with the identity of the file and the place read so far, so the next look reads only the rows that came since then.
    `decide` takes one row as bytes and gives `(id, text)`, NO_TURN for a row that ends the turn, or None for a row that
    says nothing about it."""

    def __init__(self, decide):
        self.decide = decide
        self.lock = threading.Lock()
        self.forget()

    def forget(self):
        self.key = self.changed = None
        self.size = self.through = 0  # The size at the last look, and the place behind the last complete row.
        self.mark = b""
        self.turn = NO_TURN

    def read(self, source, *, fresh=False):
        with self.lock:
            if fresh:
                self.forget()
            return self.look(source)

    def look(self, source):
        info = os.fstat(source.fileno())
        key, size, changed = (info.st_dev, info.st_ino), info.st_size, (info.st_mtime_ns, info.st_ctime_ns)
        if (key, size, changed) == (self.key, self.size, self.changed):
            return self.turn
        if key != self.key or size <= self.size or ReadBefore.end_of(source, self.size) != self.mark:
            self.forget()  # Another file, or one that did not only grow.
        floor = max(self.through, size - MAX_TURN_SCAN)
        # When the new rows say nothing, the turn from before goes on, but only when all of them were read.
        turn = self.turn if floor == self.through else NO_TURN
        through = None
        for row, after in rows_back(source, floor, size):
            through = through or after
            found = self.decide(row)
            if found is not None:
                turn = found
                break
        mark = ReadBefore.end_of(source, size)
        after = os.fstat(source.fileno())
        if (after.st_size, after.st_mtime_ns, after.st_ctime_ns) != (size, *changed):
            self.forget()  # The file changed during the read.
            return NO_TURN
        self.key, self.size, self.changed, self.mark = key, size, changed, mark
        self.through, self.turn = through or self.through, turn
        return turn
