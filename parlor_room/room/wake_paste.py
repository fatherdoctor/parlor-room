"""The idle check and the 5-step paste of the one wake line, over the public methods of the merged gate classes.

A wake is the only time the room causes input in a session (design section 4.4). `Gate.inspect(for_send=True)`
and `Gate.paste` of `terminal_gate.py` are made for an operator's message, which is wanted in the middle of a
turn: they compare the first 4 pane fields and send the text and Enter in one step. A wake must not land in a
turn, a dialog, a draft or a wrapped row, so this file has its own check and its own paste:

1. State: the idle check gives the full pane marker (all 11 fields) and the hash of the screen's plain rows,
   without a dim suggestion behind the prompt: a suggestion is no draft, and it may change by itself.
2. Look again after `load-buffer`: the same marker and the same hash, or stop.
3. Take the stamp line, then paste without Enter under `if-shell -F` on all 11 fields, the name of the provider's
   program in front of the pane, and the owner tag. `stale` means that nothing was typed: the stamp line goes
   back. The word is `ended` when another program, such as the shell, is in front.
4. Read the composer every 0.1 seconds until its row is the prompt and the line as written, with the cursor at
   its end. A dialog, a busy marker, a changed pane or the deadline ends the wake with no Enter.
5. Enter alone, under a second `if-shell -F` on the marker of step 4 and the same program name.

Then the transcript must hold the line as a new operator record. Everything that fails before the paste of step 3
is a clean refusal; everything after it is `unconfirmed`, and no key is sent to clear the composer.

The caller holds `input_lock` for `inspect_for_wake`. `paste` takes it itself through `gate.lock()`, which gives
the endpoint's own held lock back when the endpoint already has it.
"""

import hashlib
import json
import os
import re
import stat
import subprocess
import time
from dataclasses import dataclass

from ..audit import audit
from ..terminal_gate import FIELDS, MAX_TRANSCRIPT_DELTA, PANE_FORMAT, PROGRAM_FORMAT, PROGRAM_NAME
from ..terminal_readiness import classify, plain_rows, screen_busy
from ..transcript import matches_receipt


BUILT = True

CLOCK = time.time
MONOTONIC = time.monotonic

# The only text a wake ever types. 57 characters.
WAKE_LINE = 'Run "parlor-room member read" now and answer in the room.'

# One wake, from the first look to the receipt (design section 4.4). The console waits 4 seconds.
DEADLINE = 2.7
# The wait between two looks at the composer in step 4, and between two looks at the transcript.
POLL = 0.1
RECEIPT_POLL = 0.03
# The longest wait for one tmux command, as in `terminal_gate.Gate.call`.
CALL_SECONDS = 0.6


@dataclass(frozen=True)
class Pasted:
    result: str  # "accepted", "refused" or "unconfirmed"
    reason: str | None = None


class FirstFile:
    """Stands in for the transcript of a session that has said nothing yet: the wake line is its first message, and
    that message makes the file. It has what the steps use of an open file."""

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


class Wake:
    """The helpers of the two calls below, over one gate."""

    FORMAT = PANE_FORMAT + ":#{pane_width}:" + PROGRAM_FORMAT
    TMUX_ERRORS = (OSError, subprocess.SubprocessError, ValueError)

    def __init__(self, gate):
        self.gate = gate
        self.deadline = None
        self.typed = False

    # tmux

    def left(self):
        if self.deadline is None:
            return CALL_SECONDS
        remaining = self.deadline - MONOTONIC()
        if remaining <= 0:
            raise TimeoutError("The wake timed out")
        return min(remaining, CALL_SECONDS)

    def call(self, *args, data=None):
        return self.gate.call(*args, data=data, timeout=self.left())

    def read_pane(self):
        """`(marker, pane, width, program)` of the pane now, or None when tmux did not give 12 numbers. A program
        name that cannot be compared is an empty text."""
        answer = self.call("display-message", "-p", "-t", self.gate.pane, self.FORMAT).decode("utf-8", "replace")
        *values, program = answer.strip().split(":", len(FIELDS) + 1)
        if len(values) != len(FIELDS) + 1 or not all(re.fullmatch(r"[0-9]+", value) for value in values):
            return None
        numbers = [int(value) for value in values]
        return (":".join(values[:-1]), dict(zip(FIELDS, numbers[:-1], strict=True)), numbers[-1],
                program if PROGRAM_NAME.fullmatch(program) else "")

    def condition(self, marker, program):
        """True in tmux while all 11 pane fields are those of `marker`, `program` is in front of the pane and the
        server still has the owner tag."""
        gate = self.gate
        return (f"#{{&&:#{{==:{PANE_FORMAT}:{PROGRAM_FORMAT},{marker}:{program}}},"
                f"#{{==:#{{{gate.tag_option}}},{gate.probe_tag}}}}}")

    def ended_or(self, word):
        """`ended` when another program is in front of the pane, else `word`."""
        return "ended" if self.gate.agent_ended() else word

    def pane_pid(self):
        pid = getattr(self.gate, "pane_pid", None)
        return pid if type(pid) is int else self.gate.automatic.get("pane_pid")

    # The idle check

    def look(self):
        """A `Look` at an idle pane, or one reason word: `off`, `busy`, `unknown`, `unavailable` or `ended`."""
        gate = self.gate
        if not isinstance(getattr(gate, "automatic", None), dict):
            return "unknown"
        if not gate.owner_current():
            return self.ended_or("unavailable")
        if not gate.enabled():
            return "off"
        try:
            tag = self.call("show-options", "-s", "-v", gate.tag_option).decode().strip()
            if tag != gate.probe_tag:
                return "unknown"
            before = self.read_pane()
        except self.TMUX_ERRORS:
            return "unavailable"
        if before is None:
            return "unknown"
        marker, pane, width, program = before
        if pane["pane_dead"] or pane["pane_pid"] != self.pane_pid():
            return "unavailable"
        if not gate.program_accepted(program):
            return "ended"
        if pane["pane_in_mode"] or pane["pane_input_off"]:
            return "unknown"
        try:
            screen = self.call("capture-pane", "-e", "-p", "-t", gate.pane)
            after = self.read_pane()
        except self.TMUX_ERRORS:
            return "unknown"
        # All 11 fields, the width and the program: an attached client, a moved cursor and a grown history all
        # show here.
        if after != before or not gate.owner_current():
            return self.ended_or("unknown")
        lines = plain_rows(screen)
        cursor_x, cursor_y = pane["cursor_x"], pane["cursor_y"]
        reason = self.screen_word(lines, cursor_x, cursor_y)
        if reason != "ready":
            return reason
        # The prompt and the line must lie on one row, with the cursor after the last character.
        if cursor_y >= len(lines) or cursor_x + len(WAKE_LINE) >= width:
            return "unknown"
        prefix = lines[cursor_y][:cursor_x].ljust(cursor_x)
        plain = "".join(line + "\n" for line in lines).encode()
        return Look(marker, hashlib.sha256(plain).hexdigest(), pane, prefix, program)

    def screen_word(self, lines, cursor_x, cursor_y):
        """`ready` for an idle, empty composer. A draft, a dialog and a turn are all `busy` to a wake."""
        found = [self.gate.classify_screen(lines, cursor_x, cursor_y)]
        if found[0] == "ready":
            # The anchors of the reviewed idle profiles, where the owner's registration has them.
            found = [classify(lines, cursor_x, cursor_y, composer) for composer in self.anchored()] or found
        if "dialog" in found:
            return "busy"
        if "ready" in found:
            return "ready"
        if "draft" in found or "busy" in found:
            return "busy"
        return "unknown"

    def anchored(self):
        """The composers of the idle profiles that name the rows above and below the prompt."""
        profiles = self.gate.automatic.get("profiles")
        composers = []
        if isinstance(profiles, dict):
            for reviewed in profiles.values():
                if not isinstance(reviewed, dict) or reviewed.get("phase", "idle") != "idle":
                    continue
                composer = reviewed.get("composer")
                if isinstance(composer, dict) and "above" in composer and "below" in composer:
                    composers.append(composer)
        return composers

    # The transcript

    def open_transcript(self):
        """The transcript, open for the receipt, or None. The endpoint's gate gives its pinned file."""
        pinned = getattr(self.gate, "open_pinned", None)
        if callable(pinned):
            fd = pinned()
            if fd is None:
                new = getattr(self.gate, "no_file_yet", None)
                return FirstFile(self.gate) if callable(new) and new() else None
            return os.fdopen(fd, "rb")
        try:
            fd = os.open(self.gate.transcript, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError:
            return None
        try:
            info = os.fstat(fd)
            if stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and info.st_nlink > 0:
                return os.fdopen(fd, "rb")
        except OSError:
            pass
        os.close(fd)
        return None

    def received(self, source, sent_at):
        """True when the transcript gained the line as an operator record of this attempt, inside the deadline."""
        total = 0
        while MONOTONIC() < self.deadline and total < MAX_TRANSCRIPT_DELTA:
            offset = source.tell()
            line = source.readline(MAX_TRANSCRIPT_DELTA - total)
            if not line.endswith(b"\n"):
                source.seek(offset)
                time.sleep(RECEIPT_POLL)
                continue
            total += len(line)
            try:
                row = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if matches_receipt(row, self.gate.provider, WAKE_LINE, sent_at):
                return True
        return False

    # The paste

    def paste(self, take_stamp, give_back_stamp):
        self.deadline = MONOTONIC() + DEADLINE
        try:
            held = self.gate.lock()
        except BlockingIOError:
            # A browser send or another wake holds `input_lock`: the loser is refused, not queued.
            return Pasted("refused", "busy")
        except OSError:
            return Pasted("refused", "unavailable")
        with held:
            try:
                return self.steps(take_stamp, give_back_stamp)
            except Stop as stop:
                return Pasted("unconfirmed", stop.word) if self.typed else Pasted("refused", stop.word)
            except Exception:  # Whatever failed: a clean "no" only while nothing was typed.
                return Pasted("unconfirmed", "error") if self.typed else Pasted("refused", "unknown")

    def steps(self, take_stamp, give_back_stamp):
        gate = self.gate
        # Step 1: the state.
        first = self.look()
        if not isinstance(first, Look):
            raise Stop(first)
        source = self.open_transcript()
        if source is None:
            raise Stop("unavailable")
        with source:
            buffer = f"parlor-room-wake-{os.getpid()}"
            self.call("load-buffer", "-b", buffer, "-", data=WAKE_LINE.encode())
            try:
                # Step 2: look again.
                second = self.look()
                if not isinstance(second, Look):
                    raise Stop(second)
                if ((second.marker, second.screen_hash, second.program)
                        != (first.marker, first.screen_hash, first.program)):
                    raise Stop("busy")
                self.left()
                # Step 3: the stamp, then the paste without Enter.
                try:
                    taken = take_stamp()
                except Exception as error:
                    raise Stop("unavailable") from error
                if getattr(taken, "allowed", None) is not True:
                    raise Stop(getattr(taken, "reason", None) or "unavailable")
                try:
                    timeout = self.left()
                    source.seek(0, os.SEEK_END)
                except (TimeoutError, OSError) as error:
                    self.give_back(give_back_stamp, taken)
                    raise Stop("unknown") from error
                sent_at = CLOCK()
                self.typed = True  # From here every failure is `unconfirmed`.
                answer = gate.call("if-shell", "-F", "-t", gate.pane, self.condition(first.marker, first.program),
                                   f"paste-buffer -p -b {buffer} -t {gate.pane} ; display-message -p pasted",
                                   "display-message -p stale", timeout=timeout).strip()
                if answer == b"stale":
                    # tmux ran the other branch: nothing was typed, so the place is free again.
                    self.typed = False
                    self.give_back(give_back_stamp, taken)
                    raise Stop(self.ended_or("stale"))
                if answer != b"pasted":
                    raise Stop("paste")
                # Step 4: read the composer.
                marker = self.composer(first)
                # Step 5: Enter alone.
                answer = self.call("if-shell", "-F", "-t", gate.pane, self.condition(marker, first.program),
                                   f"send-keys -t {gate.pane} Enter ; display-message -p entered",
                                   "display-message -p stale").strip()
                if answer != b"entered":
                    raise Stop("enter")
                if not self.received(source, sent_at):
                    raise Stop("receipt")
                return Pasted("accepted")
            finally:
                try:
                    gate.call("delete-buffer", "-b", buffer, timeout=0.2)
                except (OSError, subprocess.SubprocessError):
                    audit("gate_buffer_cleanup", "failed")

    @staticmethod
    def give_back(give_back_stamp, taken):
        try:
            give_back_stamp(taken.line)
        except Exception:  # The place stays used: one wake fewer, never one more.
            audit("wake_stamp", "give_back_failed")

    def readable(self, lines, row):
        """True when each row that can hold a dialog is plain text. On any other screen the classifiers say
        `unknown` before they look for a dialog, so such a screen must not get Enter."""
        start = row - 3  # as in `classify_terminal`
        for composer in self.anchored():
            band = composer.get("band")
            if isinstance(band, (list, tuple)) and band and type(band[0]) is int:
                start = min(start, row + band[0])
        return all(line.replace("\u00a0", " ").isprintable() and "\ufffd" not in line
                   for line in lines[max(0, start):])

    def composer(self, first):
        """Step 4. The marker of the pane whose composer row holds the prompt and the line, with the cursor at
        the end. It raises `Stop` on a dialog, a busy marker, a changed pane and at the deadline."""
        gate = self.gate
        wanted = first.prefix + WAKE_LINE
        cursor_x = first.pane["cursor_x"] + len(WAKE_LINE)
        while True:
            before = self.read_pane()
            screen = self.call("capture-pane", "-e", "-p", "-t", gate.pane)
            after = self.read_pane()
            if before is None or after is None:
                raise Stop("pane")
            marker, pane, _, program = before
            if (program != first.program or pane["pane_dead"] or pane["pane_in_mode"] or pane["pane_input_off"]
                    or pane["pane_pid"] != first.pane["pane_pid"]
                    or pane["session_attached"] != first.pane["session_attached"] or not gate.owner_current()):
                raise Stop("pane")
            if before == after:
                lines = plain_rows(screen)
                row = pane["cursor_y"]
                words = [gate.classify_screen(lines, pane["cursor_x"], row)]
                # A reviewed profile can look for a dialog higher above the prompt than `classify_screen` does.
                words += [classify(lines, pane["cursor_x"], row, composer) for composer in self.anchored()]
                if "dialog" in words:
                    raise Stop("dialog")
                if "busy" in words or screen_busy(lines, cursor_y=row if row < len(lines) else None):
                    raise Stop("busy")
                if (row == first.pane["cursor_y"] and pane["cursor_x"] == cursor_x and row < len(lines)
                        and lines[row].rstrip() == wanted and self.readable(lines, row)):
                    return marker
            if self.deadline - MONOTONIC() <= POLL:
                raise Stop("composer")
            time.sleep(POLL)


def inspect_for_wake(gate):
    """`(marker, screen_hash)` of an idle pane, or a reason word. It types nothing; the caller holds
    `input_lock`."""
    found = Wake(gate).look()
    return (found.marker, found.screen_hash) if isinstance(found, Look) else found


def paste(gate, take_stamp, give_back_stamp):
    """Paste the wake line in five steps; a `Pasted`. `take_stamp()` gives a `Taken` and is called once, after
    both idle checks and before the paste; `give_back_stamp(line)` is called only when tmux answered `stale`."""
    return Wake(gate).paste(take_stamp, give_back_stamp)
