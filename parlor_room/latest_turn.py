"""The prompt that started the latest turn of a transcript, also when it stands far back.

The input gates of Claude and Gemini ask here for the turn that Stop may end. One turn with many tool results is
long, so a look at the last part of the file alone would miss its prompt, and the page would lose Stop.
"""

import os
from threading import Lock

from .transcript import MAX_TAIL, ReadBefore


# How far back a gate looks for the prompt of the latest turn.
MAX_TURN_SCAN = 64 * 1024 * 1024
# `(id, text)` of no turn.
NO_TURN = (None, None)


def rows_back(source, floor, end):
    """The rows that start at `floor` or later, newest first and without their newlines. `end` is the place after a
    complete row. A row that starts before `floor` is left out. The length of a row has no limit of its own here,
    because a prompt with a picture is a long row too."""
    if end <= floor:
        return
    # One byte more: the newline before the floor shows that a row starts there.
    low = max(0, floor - 1)
    end -= 1
    pieces = []  # The parts of the row whose start is not reached yet, the last part first.
    while end > low:
        start = max(low, end - MAX_TAIL)
        source.seek(start)
        first, *others = source.read(end - start).split(b"\n")
        for part in reversed(others):
            pieces.append(part)
            yield b"".join(reversed(pieces))
            pieces = []
        pieces.append(first)
        end = start
    if floor == 0:
        yield b"".join(reversed(pieces))


class LatestTurn:
    """`(id, text)` of the prompt that started the latest turn.

    The first look reads backwards from the end until a row decides, at most MAX_TURN_SCAN bytes. The answer is kept
    with the identity of the file and the place read so far, so the next look reads only the rows that came since.
    `decide` takes one row as bytes and gives `(id, text)`, NO_TURN for a row that ends the turn, or None for a row
    that says nothing about it. In doubt there is no turn: without Stop the page is only less useful, and a Stop for
    the wrong turn would end work that nobody meant."""

    def __init__(self, decide):
        self.decide = decide
        self.lock = Lock()
        self.forget()

    def forget(self):
        self.file = self.times = None
        self.size = 0  # The size of the file at the last look.
        self.through = 0  # The place after the last complete row at the last look.
        self.mark = b""
        self.turn = NO_TURN

    def read(self, source):
        # Status and Stop can read the same gate's cache from different request threads.
        with self.lock:
            return self._read(source)

    def _read(self, source):
        info = os.fstat(source.fileno())
        file, size, times = (info.st_dev, info.st_ino), info.st_size, (info.st_mtime_ns, info.st_ctime_ns)
        if (file, size, times) == (self.file, self.size, self.times):
            return self.turn
        # A transcript only grows. Anything else is another text, also one of the same size.
        if file != self.file or size <= self.size or ReadBefore.end_of(source, self.size) != self.mark:
            self.forget()
        bottom = max(0, size - MAX_TURN_SCAN)
        end = self.complete_end(source, size, bottom)
        # With no word in the new rows the turn from before goes on, but only when all of them are read.
        turn = self.turn if self.through >= bottom else NO_TURN
        for line in rows_back(source, max(self.through, bottom), end):
            found = self.decide(line)
            if found is not None:
                turn = found
                break
        mark = ReadBefore.end_of(source, size)
        if os.fstat(source.fileno()).st_size < size:
            # The file got shorter during the read.
            self.forget()
            return NO_TURN
        self.file, self.size, self.times = file, size, times
        self.through, self.mark, self.turn = end, mark, turn
        return turn

    def complete_end(self, source, size, bottom):
        """The place after the last complete row. `through` when no row was completed since the last look."""
        end, floor = size, max(self.size, bottom)
        while end > floor:
            start = max(floor, end - MAX_TAIL)
            source.seek(start)
            at = source.read(end - start).rfind(b"\n")
            if at >= 0:
                return start + at + 1
            end = start
        return self.through
