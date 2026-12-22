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

Steps 3 and 5 also prove the registered process in tmux itself, as late as tmux can (`Wake.press`): the condition,
then a short shell check that the process has its PID and start time and is in front of the pane, then the
condition again in the same step as the key. tmux knows the name of a program but not its start time, so one rest
stays: the time between the end of that check and the key, about a millisecond. A process that ends in it, with
another one of the same name in front of the same unchanged pane, is not seen.

Then the transcript must hold the line as a new operator record. Everything that fails before the paste of step 3
is a clean refusal; everything after it is `unconfirmed`, and no key is sent to clear the composer.

The caller holds `input_lock` for `inspect_for_wake`. `paste` takes it itself through `gate.lock()`, which gives
the endpoint's own held lock back when the endpoint already has it.

**The second way: a session at work** (`paste_turn`; room design "rooms from the page", section 6). The operator's
message may reach an agent in a turn, so the same fixed line may go into a composer that is open while the turn
runs (`terminal_readiness.open_for_wake`). The steps are the same five. What differs:

- The two looks compare the composer's rows, the cursor, the width, the first 4 pane fields and the program. The
  rest of a busy screen moves, and so does the history.
- The two tmux conditions compare what tmux can: those 4 fields, `cursor_x`, `cursor_y`, the program and the tag.
  A key typed after a look moves the cursor, and then nothing is pasted and no Enter follows.
- Enter follows only when the row holds the prompt and the line and nothing else, a rule line is still under it,
  and no dialog word is drawn. `open_for_wake` cannot prove that no menu without a known word is open, so the
  paste alone must be harmless (try T3 of docs/designs/send-during-a-turn.md), and Enter needs this read.
- The receipt is the row that Claude Code writes at once when it queues a line (`queue-operation`, `enqueue`), or
  the operator record when the turn ended in between.
- A first look that finds no turn takes the idle way, once and inside the same deadline. A turn that ends later
  leaves the composer as it is: when the row then holds the line alone, it is a normal prompt and gets Enter.

This way also sends no key but Enter, and nothing that clears the composer.
"""

import hashlib
import json
import os
import re
import secrets
import stat
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from ..audit import audit
from ..terminal_gate import (CURSOR_FORMAT, FIELDS, MAX_TRANSCRIPT_DELTA, PANE_FORMAT, PROGRAM_FORMAT,
                             PROGRAM_NAME)
from ..terminal_readiness import (OPEN_DIALOG_WORDS, classify, has_dialog_word, is_rule_line, open_for_wake,
                                  plain_rows, screen_busy)
from ..transcript import RECEIPT_CLOCK_MARGIN, claude_user_text, matches_receipt, recorded_time


BUILT = True

CLOCK = time.time
MONOTONIC = time.monotonic

# The only text a wake ever types, but for the number of `FIRST_MARK`. 57 characters.
WAKE_LINE = 'Run "parlor-room member read" now and answer in the room.'

# What follows the line when it is the first message of a session. The number is new for each attempt, so a row that
# holds it was made by this attempt and by no other (`FirstFile`).
FIRST_MARK = " (wake {})"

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


class Wake:
    """The helpers of the calls below, over one gate."""

    FORMAT = PANE_FORMAT + ":#{pane_width}:" + PROGRAM_FORMAT
    TMUX_ERRORS = (OSError, subprocess.SubprocessError, ValueError)

    def __init__(self, gate):
        self.gate = gate
        self.deadline = None
        self.typed = False
        self.line = WAKE_LINE  # what this attempt types
        self.open = False  # the last idle look said `busy` and found a composer that is open in a turn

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

    def condition(self, marker, program, pane_format=PANE_FORMAT):
        """True in tmux while the pane fields of `pane_format` (all 11 for the idle way) are those of `marker`,
        `program` is in front of the pane and the server still has the owner tag."""
        gate = self.gate
        return (f"#{{&&:#{{==:{pane_format}:{PROGRAM_FORMAT},{marker}:{program}}},"
                f"#{{==:#{{{gate.tag_option}}},{gate.probe_tag}}}}}")

    def process_check(self):
        """A shell command for tmux that is true while the registered process lives, with its start time, in front of
        the terminal of the registered pane process, as `RegisteredGate.owner_current` finds it. It holds numbers
        and no other value. tmux reads `####` as `##`."""
        gate = self.gate
        numbers = (gate.owner_pid, gate.owner_ticks, gate.pane_pid, gate.pane_ticks)
        if any(type(number) is not int or number <= 0 for number in numbers):
            raise ValueError("The registered process is not known")
        owner, owner_ticks, pane, pane_ticks = numbers
        # After the name in brackets: 1 the state, 3 the group, 5 the terminal, 6 the group in front, 20 the start.
        return ("set -f; "
                f"read -r s </proc/{owner}/stat && set -- ${{s####*) }} && [ \"$1\" != Z ] && [ \"$1\" != X ] && "
                f"[ \"$3\" = \"$6\" ] && [ \"$5\" -gt 0 ] && [ \"${{20}}\" = {owner_ticks} ] && t=$5 && "
                f"read -r s </proc/{pane}/stat && set -- ${{s####*) }} && [ \"$5\" = \"$t\" ] && "
                f"[ \"${{20}}\" = {pane_ticks} ]")

    def press(self, condition, command, done, timeout=None):
        """One guarded tmux command that types: `done`, or `stale` when nothing was typed. tmux runs the shell check
        between two looks at `condition`, and the second look and the command are one step in tmux."""
        pane, stale = self.gate.pane, "display-message -p stale"
        typed = f'if-shell -F -t {pane} "{condition}" "{command} ; display-message -p {done}" "{stale}"'
        proven = f"if-shell '{self.process_check()}' '{typed}' '{stale}'"
        return self.gate.call("if-shell", "-F", "-t", pane, condition, proven, stale,
                              timeout=self.left() if timeout is None else timeout).strip()

    def ended_or(self, word):
        """`ended` when another program is in front of the pane, else `word`."""
        return "ended" if self.gate.agent_ended() else word

    def pane_pid(self):
        pid = getattr(self.gate, "pane_pid", None)
        return pid if type(pid) is int else self.gate.automatic.get("pane_pid")

    # The idle check

    def pane_first(self):
        """The pane before a capture, as `read_pane` gives it, or the reason word that ends the look: `off`,
        `unknown`, `unavailable` or `ended`."""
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
        _, pane, _, program = before
        if pane["pane_dead"] or pane["pane_pid"] != self.pane_pid():
            return "unavailable"
        if not gate.program_accepted(program):
            return "ended"
        if pane["pane_in_mode"] or pane["pane_input_off"]:
            return "unknown"
        return before

    def look(self):
        """A `Look` at an idle pane, or one reason word: `off`, `busy`, `unknown`, `unavailable` or `ended`."""
        gate = self.gate
        self.open = False
        before = self.pane_first()
        if isinstance(before, str):
            return before
        marker, pane, width, program = before
        try:
            screen = self.call("capture-pane", "-e", "-p", "-t", gate.pane)
            after = self.read_pane()
        except self.TMUX_ERRORS:
            return "unknown"
        # All 11 fields, the width and the program: an attached client, a moved cursor and a grown history all
        # show here.
        if after != before or not gate.owner_current():
            return self.ended_or("unknown")
        cursor_x, cursor_y = pane["cursor_x"], pane["cursor_y"]
        # Without the gray hint of a fresh composer: it is no draft while the cursor stands right after the sign.
        lines = plain_rows(screen, (cursor_x, cursor_y))
        reason = self.screen_word(lines, cursor_x, cursor_y)
        if reason != "ready":
            # The same capture also says whether the line could go into the turn. Nothing is typed here.
            self.open = reason == "busy" and self.open_screen(lines, cursor_x, cursor_y, width)
            return reason
        # The prompt and the line must lie on one row, with the cursor after the last character.
        if cursor_y >= len(lines) or cursor_x + len(self.line) >= width:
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

    # The look at a session at work

    def band(self):
        """How far above the prompt a dialog word is looked for: 3 rows as in `classify_terminal`, or more when a
        reviewed profile says so."""
        start = -3
        for composer in self.anchored():
            band = composer.get("band")
            if isinstance(band, (list, tuple)) and band and type(band[0]) is int:
                start = min(start, band[0])
        return start

    def open_screen(self, lines, cursor_x, cursor_y, width):
        """True when the screen of a turn is open for the line: the word of the gate is `busy`, `open_for_wake`
        holds with the gate's own dialog words and empty rows, and the line fits on the row of the prompt."""
        gate = self.gate
        try:
            if gate.classify_screen(lines, cursor_x, cursor_y) != "busy":
                return False
            markers, empty_rows, prompt_cursor_x = gate.screen_hints()
            return (open_for_wake(lines, cursor_x, cursor_y, modal_markers=markers, empty_rows=empty_rows,
                                  prompt_cursor_x=prompt_cursor_x, band=self.band())
                    and cursor_x + len(WAKE_LINE) < width)
        except (AttributeError, TypeError, ValueError):
            return False

    @staticmethod
    def steady(read):
        """What must not move during a capture of a busy pane: the first 4 pane fields, the cursor, the width and
        the program. The history and the clients are left out: output moves them."""
        _, pane, width, program = read
        return (*(pane[name] for name in FIELDS[:4]), pane["cursor_x"], pane["cursor_y"], width, program)

    def look_turn(self):
        """A `TurnLook` at a pane whose composer is open while a turn runs, or one reason word: `idle` (no turn
        runs, and the screen is that of an empty prompt), `off`, `busy`, `unknown`, `unavailable` or `ended`."""
        gate = self.gate
        before = self.pane_first()
        if isinstance(before, str):
            return before
        _, pane, width, program = before
        try:
            screen = self.call("capture-pane", "-e", "-p", "-t", gate.pane)
            after = self.read_pane()
        except self.TMUX_ERRORS:
            return "unknown"
        if after is None or self.steady(after) != self.steady(before) or not gate.owner_current():
            return self.ended_or("unknown")
        cursor_x, cursor_y = pane["cursor_x"], pane["cursor_y"]
        lines = plain_rows(screen, (cursor_x, cursor_y))
        word = self.screen_word(lines, cursor_x, cursor_y)
        if word == "ready":
            return "idle"
        if word != "busy" or not self.open_screen(lines, cursor_x, cursor_y, width):
            return word
        composer = lines[cursor_y:cursor_y + 2]
        if cursor_y and is_rule_line(lines[cursor_y - 1]):
            composer = [lines[cursor_y - 1], *composer]
        plain = "".join(line + "\n" for line in composer).encode()
        marker = ":".join(str(value) for value in self.steady(before)[:6])
        prefix = lines[cursor_y][:cursor_x].ljust(cursor_x)
        return TurnLook(marker, hashlib.sha256(plain).hexdigest(), pane, prefix, program, width)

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
            return os.fdopen(fd, "rb") if fd is not None else None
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

    def received(self, source, sent_at, queued=False):
        """True when the transcript gained the line as an operator record of this attempt, inside the deadline.
        With `queued`, the row of a line that waits in the queue of a turn counts too."""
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
            if isinstance(source, FirstFile):
                if source.ours(row, self.line, sent_at):
                    return True
                continue
            if matches_receipt(row, self.gate.provider, WAKE_LINE, sent_at):
                return True
            if queued and self.gate.provider == "claude" and queued_line(row, sent_at):
                return True
        return False

    # The paste

    def paste(self, take_stamp, give_back_stamp, turn=False):
        """The steps of one way under `input_lock`; a `Pasted`. After the idle way, `gate.turn_open` says whether
        the refusal `busy` came from a screen whose composer is open in a turn."""
        self.deadline = MONOTONIC() + DEADLINE
        self.gate.turn_open = False
        try:
            held = self.gate.lock()
        except BlockingIOError:
            # A browser send or another wake holds `input_lock`: the loser is refused, not queued.
            return Pasted("refused", "busy")
        except OSError:
            return Pasted("refused", "unavailable")
        with held:
            try:
                if turn:
                    try:
                        return self.steps_turn(take_stamp, give_back_stamp)
                    except Stop as stop:
                        if stop.word != "idle" or self.typed:
                            raise
                    # No turn runs, and nothing was typed: the idle way, once, inside the same deadline.
                return self.steps(take_stamp, give_back_stamp)
            except Stop as stop:
                if self.typed:
                    return Pasted("unconfirmed", stop.word)
                if not turn and stop.word == "busy" and self.open:
                    # A note beside the answer and no part of it: the record `Pasted` keeps its two fields.
                    self.gate.turn_open = True
                return Pasted("refused", stop.word)
            except Exception:  # Whatever failed: a clean "no" only while nothing was typed.
                return Pasted("unconfirmed", "error") if self.typed else Pasted("refused", "unknown")

    def no_file_yet(self):
        """True when the gate is an endpoint whose session has said nothing yet."""
        new = getattr(self.gate, "no_file_yet", None)
        return callable(new) and new()

    def steps(self, take_stamp, give_back_stamp):
        gate = self.gate
        first_message = self.no_file_yet()
        if first_message:
            self.line = WAKE_LINE + FIRST_MARK.format(secrets.token_hex(5))
        # Step 1: the state.
        first = self.look()
        if not isinstance(first, Look):
            raise Stop(first)
        source = FirstFile(gate) if first_message else self.open_transcript()
        if source is None:
            raise Stop("unavailable")
        with source:
            buffer = f"parlor-room-wake-{os.getpid()}"
            self.call("load-buffer", "-b", buffer, "-", data=self.line.encode())
            try:
                # Step 2: look again.
                second = self.look()
                if not isinstance(second, Look):
                    raise Stop(second)
                if ((second.marker, second.screen_hash, second.program)
                        != (first.marker, first.screen_hash, first.program)):
                    raise Stop("busy")
                # Step 3: the stamp, then the paste without Enter.
                sent_at = self.stamp_and_paste(source, buffer, self.condition(first.marker, first.program),
                                               take_stamp, give_back_stamp)
                # Step 4: read the composer.
                marker = self.composer(first)
                # Step 5: Enter alone.
                answer = self.press(self.condition(marker, first.program), f"send-keys -t {gate.pane} Enter",
                                    "entered")
                if answer != b"entered":
                    raise Stop("enter")
                if not self.received(source, sent_at):
                    raise Stop("receipt")
                return Pasted("accepted")
            finally:
                self.delete_buffer(buffer)

    def steps_turn(self, take_stamp, give_back_stamp):
        """The five steps for a session at work. `Stop("idle")` comes from the first look only and means that no
        turn runs."""
        gate = self.gate
        if self.no_file_yet():
            # A turn starts with a message, and a message makes the file: this screen is not read right.
            raise Stop("busy")
        # Step 1: the state.
        first = self.look_turn()
        if not isinstance(first, TurnLook):
            raise Stop(first)
        source = self.open_transcript()
        if source is None:
            raise Stop("unavailable")
        with source:
            buffer = f"parlor-room-wake-{os.getpid()}"
            self.call("load-buffer", "-b", buffer, "-", data=self.line.encode())
            try:
                # Step 2: look again. The turn can have ended, a menu can have opened, a key can have come.
                second = self.look_turn()
                if not isinstance(second, TurnLook):
                    # A turn that ended between the looks: nothing is typed, and the next plain wake finds the
                    # idle session.
                    raise Stop("busy" if second == "idle" else second)
                if not second.same(first):
                    raise Stop("busy")
                # Step 3: the stamp, then the paste without Enter. tmux compares the cursor of the looks.
                sent_at = self.stamp_and_paste(
                    source, buffer, self.condition(first.marker, first.program, CURSOR_FORMAT),
                    take_stamp, give_back_stamp)
                # Step 4: read the composer.
                marker = self.composer_turn(first)
                # Step 5: Enter alone, with the cursor of step 4 in the condition.
                answer = self.press(self.condition(marker, first.program, CURSOR_FORMAT),
                                    f"send-keys -t {gate.pane} Enter", "entered")
                if answer != b"entered":
                    raise Stop("enter")
                if not self.received(source, sent_at, queued=True):
                    raise Stop("receipt")
                return Pasted("accepted")
            finally:
                self.delete_buffer(buffer)

    def stamp_and_paste(self, source, buffer, condition, take_stamp, give_back_stamp):
        """Step 3 of both ways: take the stamp, then paste without Enter under `condition`. Returns the time of
        the paste. `stale` gives the stamp line back, and from the paste on `typed` is true."""
        gate = self.gate
        self.left()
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
        answer = self.press(condition, f"paste-buffer -p -b {buffer} -t {gate.pane}", "pasted", timeout)
        if answer == b"stale":
            # tmux ran the other branch: nothing was typed, so the place is free again.
            self.typed = False
            self.give_back(give_back_stamp, taken)
            raise Stop(self.ended_or("stale"))
        if answer != b"pasted":
            raise Stop("paste")
        return sent_at

    def delete_buffer(self, buffer):
        try:
            self.gate.call("delete-buffer", "-b", buffer, timeout=0.2)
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
        wanted = first.prefix + self.line
        cursor_x = first.pane["cursor_x"] + len(self.line)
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

    def composer_turn(self, first):
        """Step 4 for a session at work. The 6 fields of the pane whose composer row holds the prompt and the
        line and nothing else, with the cursor at the end and a rule line still under the row.

        The turn may go on or may have ended: both leave a composer that takes Enter. It raises `Stop` on a
        dialog word, on "compacting", on a changed pane and at the deadline, and then no Enter follows. The word
        "compacting" and the two screens of try T3 that keep a box are looked for on the whole screen, as in
        `open_for_wake`.
        """
        gate = self.gate
        wanted = first.prefix + self.line
        cursor_x = first.pane["cursor_x"] + len(self.line)
        row = first.pane["cursor_y"]
        markers = gate.screen_hints()[0]
        band = self.band()
        while True:
            before = self.read_pane()
            screen = self.call("capture-pane", "-e", "-p", "-t", gate.pane)
            after = self.read_pane()
            if before is None or after is None:
                raise Stop("pane")
            _, pane, width, program = before
            if (program != first.program or width != first.width or pane["pane_dead"] or pane["pane_in_mode"]
                    or pane["pane_input_off"] or pane["pane_pid"] != first.pane["pane_pid"]
                    or not gate.owner_current()):
                raise Stop("pane")
            if self.steady(before) == self.steady(after):
                lines = plain_rows(screen)
                controls = lines[max(0, row + band):]
                words = [gate.classify_screen(lines, pane["cursor_x"], pane["cursor_y"])]
                words += [classify(lines, pane["cursor_x"], pane["cursor_y"], composer)
                          for composer in self.anchored()]
                drawn = [line.casefold() for line in lines if isinstance(line, str)]
                if ("dialog" in words or has_dialog_word(controls, markers)
                        or any(word in line for line in drawn for word in OPEN_DIALOG_WORDS)):
                    raise Stop("dialog")
                if any("compacting" in line for line in drawn):
                    raise Stop("busy")
                if (pane["cursor_y"] == row and pane["cursor_x"] == cursor_x and row + 1 < len(lines)
                        and lines[row].rstrip() == wanted and is_rule_line(lines[row + 1])
                        and self.readable(lines, row)):
                    return ":".join(str(value) for value in self.steady(before)[:6])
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
    both idle checks and before the paste; `give_back_stamp(line)` is called only when tmux answered `stale`.

    It sets `gate.turn_open`: true when the answer is the refusal `busy` and the look found a composer that is
    open while a turn runs. Nothing is typed there; `paste_turn` is the call for it."""
    return Wake(gate).paste(take_stamp, give_back_stamp)


def paste_turn(gate, take_stamp, give_back_stamp):
    """Paste the wake line into a session at work, in the same five steps; a `Pasted`. Only the endpoint calls
    it, and only for a request of the operator that asks for it. A pane that is idle by then gets the idle
    paste. A screen that is not open is a clean refusal, and after the paste every failure is `unconfirmed`."""
    return Wake(gate).paste(take_stamp, give_back_stamp, turn=True)
