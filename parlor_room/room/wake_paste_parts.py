"""The one text a wake ever types, with its mark, and the records that the two ways of the paste compare:
`WAKE_LINE`, `FIRST_MARK`, `Pasted`, `FirstFile`, `Stop`, `Look`, `TurnLook` and `queued_line`.

A part of `wake_paste.py`, split so that each file stays within the working-line limit of the code. The rules are
those of the room design, section 4.4: the idle check, the five steps of each way and the words of the refusal are
in `wake_paste.py`, which imports every name defined here, so each of them can still be imported from it."""

import os
import time
from dataclasses import dataclass
from pathlib import Path

from ..transcript import RECEIPT_CLOCK_MARGIN, claude_user_text, recorded_time


# The only text a wake ever types, but for the number of `FIRST_MARK`. 57 characters.
WAKE_LINE = 'Run "parlor-room member read" now and answer in the room.'

# What follows the line when it is the first message of a session. The number is new for each attempt, so a row that
# holds it was made by this attempt and by no other (`FirstFile`).
FIRST_MARK = " (wake {})"


@dataclass(frozen=True)
class Pasted:
    result: str  # "accepted", "refused" or "unconfirmed"
    reason: str | None = None


class FirstFile:
    """Stands in for the transcript of a session that has said nothing yet: the wake line is its first message, and
    that message makes the file. It has what the steps use of an open file.

    A file at the path is not yet the file of this session: anything of the account can write there. It is a
    candidate until `ours` finds the row of this attempt in it, and only then the gate pins it."""

    def __init__(self, gate):
        self.gate = gate
        self.file = None

    def __enter__(self):
        return self

    def __exit__(self, *error):
        if self.file is not None:
            self.file.close()

    def seek(self, offset, whence=os.SEEK_SET):
        if self.file is not None:
            self.file.seek(offset, whence)
        elif whence == os.SEEK_END and not self.gate.no_file_yet():
            # Just before the paste: a file came, so somebody else wrote first. Nothing is typed.
            raise OSError("The transcript came before the wake line")

    def tell(self):
        return 0 if self.file is None else self.file.tell()

    def readline(self, limit):
        if self.file is None:
            fd = self.gate.open_first()
            if fd is None:
                return b""
            self.file = os.fdopen(fd, "rb")
        return self.file.readline(limit)

    def ours(self, row, line, sent_at):
        """True for the operator record of this attempt, and then the file is pinned. The record holds the line with
        the number of this attempt, a time after the paste, and the session ID that names the file."""
        if not isinstance(row, dict) or claude_user_text(row) != line:
            return False
        recorded = recorded_time(row.get("timestamp"))
        if recorded is None or not sent_at <= recorded <= time.time() + RECEIPT_CLOCK_MARGIN:
            return False
        return (row.get("sessionId") == Path(self.gate.transcript).stem
                and self.gate.pin_first(self.file.fileno(), line.removeprefix(WAKE_LINE)))


class Stop(Exception):
    """The wake ends here. Before the paste the word is a clean refusal; after it the answer is `unconfirmed`."""

    def __init__(self, word):
        super().__init__(word)
        self.word = word


@dataclass(frozen=True)
class Look:
    """One idle pane: what the paste compares later."""

    marker: str  # the 11 fields of PANE_FORMAT
    screen_hash: str
    pane: dict
    prefix: str  # the composer row up to the cursor
    program: str  # the name of the program in front of the pane


@dataclass(frozen=True)
class TurnLook:
    """One pane at work whose composer is open: what the paste into a turn compares later."""

    marker: str  # the 6 fields of CURSOR_FORMAT: the first 4 pane fields, `cursor_x` and `cursor_y`
    rows_hash: str  # the composer's rows: the prompt row, the rule line under it, and a rule line above it
    pane: dict
    prefix: str
    program: str
    width: int

    def same(self, other):
        return ((self.marker, self.rows_hash, self.program, self.width)
                == (other.marker, other.rows_hash, other.program, other.width))


def queued_line(row, sent_at):
    """True for the row that Claude Code writes at once when it queues the wake line in a turn:
    `{"type": "queue-operation", "operation": "enqueue", "content": <the text>}`. The operator record comes only
    when the running tool ends, which can be minutes later."""
    if not isinstance(row, dict) or row.get("type") != "queue-operation" or row.get("operation") != "enqueue":
        return False
    content = row.get("content")
    if (isinstance(content, list) and len(content) == 1 and isinstance(content[0], dict)
            and content[0].get("type") == "text"):
        content = content[0].get("text")
    if not isinstance(content, str) or content != WAKE_LINE:
        return False
    recorded = recorded_time(row.get("timestamp"))
    return recorded is None or sent_at - RECEIPT_CLOCK_MARGIN <= recorded <= time.time() + RECEIPT_CLOCK_MARGIN
