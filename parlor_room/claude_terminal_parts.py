"""Picture delivery for the Claude terminal gate."""

import contextlib
import hashlib
import json
import os
import re
import secrets
import subprocess
import time
import unicodedata
from pathlib import Path
from types import SimpleNamespace

from . import pictures
from .audit import audit
from .terminal_gate import CURSOR_FORMAT, DeliveryUnconfirmed, VIM_BADGES
from .terminal_gate_parts import BOX_VERBS, box_rows_condition, guarded_box_key
from .terminal_owner import RegisteredGate
from .terminal_readiness import PROMPT_PREFIXES, SEQUENCE, box_top, cells, is_rule_line, picture_box, plain_rows, screen_busy, shows
from .transcript import HistoryScan, MAX_HISTORY_SCAN, NEW, complete_lines_backwards, picture_record, proofs
from .transcript_parts import claude_typed, line_feeds, same_text


# Separate waits let a picture sign and pasted text be verified independently.
TEXT_WAIT = 1.5
SIGN_WAIT = TEXT_WAIT
# How long a clear waits for a pane that still moves after a picture was pasted, and how long the gate expects the sign
# of a picture that it did not see while the box stays empty. Both in seconds.
STILL_WAIT = 0.25
LATE_SIGN_GRACE = 10
# The cells of a pane that no text of the box takes: two before a row, and two that Claude Code 2.1.358 leaves free at
# its end (measured at 80, 120 and 200 columns).
BOX_MARGIN = 4
# The sign of a picture at the end of the box, its row breaks taken out. Claude Code counts the pictures of its whole
# life, also those that were never sent, so the number says nothing about this message.
IMAGE_NUMBER = re.compile(r"\[Image #(\d+)\]")
LAST_SIGN = re.compile(r"\[Image ?#([0-9]{1,6})\] ?\Z")
# The sign of a folded text at the end of the box, its white space taken out. It shares the counter of the pictures.
PASTED_SIGN = re.compile(r"\[Pastedtext#([0-9]+)(?:\+[0-9]+lines?)?\]\Z")
FOLDED_TEXT = re.compile(PASTED_SIGN.pattern.removesuffix(r"\Z"))
# What stands in the box of the agent (`AgentBox.box`). One request, from the first look to the answer: the server
# waits 5 seconds.
BOX_DEADLINE = 4
# The most keys of one clear. Antigravity CLI takes a draft away line by line, with two keys for a line.
BOX_KEYS = 64
# The value that the page makes for a look, and the fingerprint that the look answers with.
BOX_MARK = re.compile(r"[a-f0-9]{32}")
# Claude Code 2.1.358 ends the line over its box with these words while a draft is put aside. The trial read them in
# a pane of 100 columns. A narrower pane cuts the line, and nobody tried how: there the gate presses no key.
STASH_COLUMNS = 100
# The sign of a picture in the box of Claude Code. It holds no pixel, and its number names no picture. The end of a row
# can break it at any place, and a broken sign is still a picture.
IMAGE_SIGN = re.compile(r"\[\n?I\n?m\n?a\n?g\n?e[ \n]{0,2}#\n?[0-9](?:\n?[0-9]){0,5}\n?\] ?")


def last_number(box):
    """The number of the picture sign at the end of the box, or None."""
    found = LAST_SIGN.search(box.replace("\n", ""))
    return found[1] if found else None


def shown_number(box):
    """The number the box shows for the pictures of the session: the picture sign or the folded text sign at its end,
    and `0` when it shows none. One sign can stand at the end of a box, so one search is enough."""
    found = LAST_SIGN.search(box.replace("\n", "")) or PASTED_SIGN.search(bare(box))
    return int(found[1]) if found else 0


def bare(text):
    """A text with no white space, to compare what a terminal wrapped or spaced."""
    return "".join(text.split())


def join_box_rows(text, width):
    """Recover draft lines from the displayed rows, after removing the two prompt cells. `width` is what a row can hold.
    Claude Code 2.1.358 moves a word and its space down also when both would just fill the row, and it cuts only a word
    that is longer than a row. Without a width the rows stay as they are."""
    if width is None:
        return text

    def display_cells(row):
        return cells("".join(char for char in row if unicodedata.category(char) not in ("Mn", "Me")))

    rows = text.split("\n")
    draft = [rows[0]]
    for previous, current in zip(rows, rows[1:]):
        used, words = display_cells(previous), current.split()
        gap = "\n"
        if previous.strip() and words and used + 1 + display_cells(words[0]) >= width:
            full = used + display_cells(words[0][0]) > width
            long = display_cells(previous.split()[-1]) + display_cells(words[0]) > width
            gap = "" if full and long else " "
        draft.extend((gap, current))
    return "".join(draft)


class PictureBoxRedrawing(ValueError):
    """The composer is visible but its cursor does not agree with its text."""


class PictureBoxMoving(ValueError):
    """The composer can be read, but the pane changed between the two reads around the capture."""


class PictureWaitExpired(ValueError):
    """The expected composer did not become readable and ready in time."""


def drawn_row(rows, y):
    """The last text row of the drawn composer, or None. The cursor can still stand on a row of the box from before,
    but a cursor on a prompt outside the composer belongs to something else."""
    if box_top(rows, y) is not None:
        return y
    last = next((at for at in range(len(rows) - 2, 0, -1) if is_rule_line(rows[at + 1])), None)
    top = None if last is None else box_top(rows, last)
    if top is None or (not top < y <= last and y < len(rows) and rows[y].lstrip().startswith(PROMPT_PREFIXES)):
        return None
    return last


def claude_screen_for_send(gate, state, *, require_steady=True):
    """Look at the screen under `input_lock`, refuse an open Claude menu, and return `(cursor_x, cursor_y)` or None."""
    gate.menu_refusal = None
    _, seen = gate.inspect()
    if (seen != state[:2] or gate.look is None or gate.program() != state[2]
            or not gate.program_accepted(state[2]) or not gate.owner_current()):
        return None
    menu = gate.open_menu()
    if menu is not None:
        gate.menu_refusal = menu
        return None
    if require_steady and not gate.cursor_steady:
        return None
    _, _, cursor_x, cursor_y, _ = gate.look
    return cursor_x, cursor_y


def read_agent_box(gate, reader, salt, wait):
    """One verified look: `(box, fingerprint, aside, place)`. The fingerprint is of the pane, the generation, the
    rows of the box with the two rows over it, and the cursor, with the value of the look. `aside` says that
    Claude Code shows a draft that is put aside. `place` is what the tmux command of a key compares. A turn at
    work, a menu and a box that cannot be read whole raise `ValueError`."""
    box, state, x, y = reader.read_draft(min(reader.deadline, time.monotonic() + wait))
    rows = gate.look[1]
    top = box_top(rows, y)
    # The draft can hold the words of a turn at work, so only the rows outside the box count.
    if screen_busy([*rows[:top + 1], ">", *rows[y + 1:]], cursor_y=top + 1):
        reader.attempt.reason = "picture_later"
        raise ValueError
    above = rows[max(0, top - 2):top]
    aside = gate.provider == "claude" and any(row.rstrip().endswith("draft stashed") for row in above)
    size = gate.pane_size()
    identity = gate.box_identity()
    shown = json.dumps([salt, identity, state, size, rows[max(0, top - 3):], x, y])
    condition = box_screen_condition(gate, reader, rows, top, y)
    return box, hashlib.sha256(shown.encode()).hexdigest()[:32], aside, (state, x, y, size, condition)


def box_screen_condition(gate, reader, rows, top, bottom):
    # Recover the literal screen row for an empty prompt with a dim suggestion.
    captured = gate.call("capture-pane", "-e", "-p", "-t", gate.pane, timeout=gate.remaining(reader.deadline))
    normalized = plain_rows(captured)
    if normalized != rows or normalized.hints != rows.hints:
        raise ValueError
    literal = [SEQUENCE.sub("", row).rstrip(" ") for row in captured.decode().splitlines()]
    end = len(literal)
    while end > bottom + 1 and not literal[end - 1]:
        end -= 1

    def named(at):
        # tmux names only the first row that fits. A blank row that also stands higher cannot be named, and neither can
        # a repeated row of the conversation over the box: the fingerprint alone holds those. A text in the box, a
        # row under it and the sign of a saved draft or of pictures stay required, so a repeated one refuses the key.
        # Typing in an unnamed blank draft row and returning the cursor between the fingerprint check and key can escape detection.
        row = literal[at]
        inside = top < at <= bottom
        if is_rule_line(row) and not inside:
            return False
        sign = row.endswith("draft stashed") or "media attached" in row
        return literal.index(row) == at or bool(row.strip()) and (inside or at > bottom or sign)

    return box_rows_condition(literal, [at for at in range(max(0, top - 3), end) if named(at)])


class PictureSend:
    """One locked sequence. Every wait accepts only the previous box or the expected next box. A box that moves is waited
    for only in `expect`, after our own paste or key, and every look before a paste or a key refuses it at once.

    The terminal can draw the sign of a pasted picture after the send gave up. The send looks for it until its time
    limit and clears it. What it did not see or could not clear stays in `gate.late_picture` for the next send."""

    def __init__(self, gate, state, deadline, attempt):
        self.gate, self.state, self.deadline, self.attempt = gate, state, deadline, attempt
        self.ours = ""
        self.pasted = self.paste_uncertain = False
        # A picture was pasted and no look saw its sign; its sign came after the wait for it; the number that the box
        # showed before it; and the function that knows the box with its sign.
        self.unseen_picture = self.late = False
        self.picture_number = self.picture_sign = self.picture_pasted_at = None
        self.wait_until = deadline
        self.pane = gate.pane
        self.placement = None

    def look(self, off=False):
        gate = self.gate
        gate.remaining(self.deadline)
        if not gate.owner_current() or gate.program() != self.state[2]:
            raise ValueError
        reason, seen = gate.inspect(input_off=off)
        marker = self.state[0].rsplit(":", 1)[0] + f":{int(off)}"
        menu = gate.open_menu()
        if menu is not None and not self.pasted:
            self.attempt.reason = menu
        if (seen != (marker, self.state[1]) or not gate.look
                or gate.pane != self.pane or reason == "dialog" or menu is not None
                or not gate.program_accepted(self.state[2])
                or gate.program() != self.state[2] or not gate.owner_current() or not gate.enabled()):
            raise ValueError
        _, rows, x, y, steady = gate.look
        # The session name and draft can contain status words. Scan outside the composer.
        last = drawn_row(rows, y)
        top = box_top(rows, last) if last is not None else None
        above = rows[max(0, top - 2):top] if top is not None else rows[:1]
        band = "\n".join(above + rows[(y if last is None else last) + 1:])
        if any(badge in band for badge in VIM_BADGES) or "compacting" in band.casefold():
            raise ValueError
        aside = r"stashed|saved prompt|prompt saved|ctrl\+s.*(?:restore|bring back|swap)|draft.*aside"
        if not self.attempt.aside and re.search(aside, band, re.I):
            self.attempt.reason = "draft"
            raise ValueError
        _, empty, cursor = gate.screen_hints()
        box = picture_box(rows, x, y, empty_rows=empty, prompt_cursor_x=cursor)
        if box is None:
            # A cursor at the drawn end can identify the composer for polling only.
            if last is not None and picture_box(rows, cells(rows[last]) or 2, last,
                                                empty_rows=empty, prompt_cursor_x=cursor) is not None:
                raise PictureBoxRedrawing
            raise ValueError
        if not steady:
            raise PictureBoxMoving
        return box, (marker, *self.state[1:]), x, y

    def whole_box(self, until, *, off=False, moving=False):
        waited = (PictureBoxRedrawing, PictureBoxMoving) if moving else PictureBoxRedrawing
        while time.monotonic() < until:
            try:
                look = self.look(off)
            except waited:
                pause = until - time.monotonic()
                if pause > 0:
                    time.sleep(min(0.025, pause))
            else:
                if time.monotonic() < until:
                    return look
                break
        raise PictureWaitExpired

    def read_draft(self, until):
        """Read a draft only when all its text is visible."""
        seen = self.whole_box(until, moving=True)
        if self.gate.provider == "claude" and FOLDED_TEXT.search(bare(seen[0])):
            raise ValueError
        return seen

    def text_fits(self, box, before, message):
        """True when the box holds `before` and the text, with at most one space between them: Claude Code 2.1.358 puts
        one there. It folds a long text into a sign with the number of its line breaks."""
        gaps = ("", " ") if before else ("",)
        if any(shows(box, before + gap + message) for gap in gaps):
            return True
        folded = PASTED_SIGN.search(bare(box))
        if not folded or int(folded[1]) <= shown_number(before):
            return False
        breaks = message.count("\n")
        lines = f" +{breaks} line{'s' if breaks > 1 else ''}" if breaks else ""
        sign = f"[Pasted text #{folded[1]}{lines}]"
        return any(shows(box, before + gap + sign) for gap in gaps)

    def new_sign(self, number):
        """A box that holds what we typed, one space at most before it, and one picture sign whose number is larger
        than `number`, and nothing else. Claude Code counts the pictures of its whole session, so the gate takes the
        number that the box shows."""
        ours = self.ours

        def fits(box):
            found = LAST_SIGN.search(box.replace("\n", ""))
            if found is None or int(found[1]) <= number:
                return False
            return (shows(box, ours + found[0])
                    or (bool(ours) and not ours.endswith(" ") and shows(box, ours + " " + found[0])))

        return fits

    def expect(self, wanted, previous, wait=TEXT_WAIT):
        """Wait for the next box. `wanted` holds the boxes that fit, or is a function that knows one."""
        fits = wanted if callable(wanted) else lambda box: any(shows(box, value) for value in wanted)
        until = min(self.wait_until, time.monotonic() + wait)
        while time.monotonic() < until:
            box = self.whole_box(until, moving=True)[0]
            if fits(box):
                self.ours = box
                return
            if not any(shows(box, value) for value in previous):
                raise ValueError
            time.sleep(min(0.025, max(0, until - time.monotonic())))
        raise PictureWaitExpired

    def paste(self, value, wanted, wait=TEXT_WAIT, picture_number=None):
        """Paste `value` and wait for the box that `wanted` knows. `picture_number` is the number that the box showed
        before a picture, and None for a text."""
        gate = self.gate
        name = "parlor-" + secrets.token_hex(8)
        gate.call("load-buffer", "-b", name, "-", data=value.encode(), timeout=gate.remaining(self.deadline))
        try:
            box, state, x, y = self.whole_box(min(self.wait_until, time.monotonic() + TEXT_WAIT))
            if box != self.ours:
                raise ValueError
            condition = gate.pane_condition(CURSOR_FORMAT, f"{state[0]}:{x}:{y}", state[2])
            flags = "-p -r" if "\n" in value else "-p"
            timeout = gate.remaining(self.deadline)
            pasted_at = time.monotonic()
            self.paste_uncertain = True
            result = gate.call("if-shell", "-F", "-t", self.pane, condition,
                               f"paste-buffer {flags} -b {name} -t {self.pane} ; display-message -p pasted",
                               "display-message -p stale", timeout=timeout)
            self.paste_uncertain = result.strip() not in (b"pasted", b"stale")
            if result.strip() != b"pasted":
                if result.strip() == b"stale" and not self.pasted:
                    gate.inspect()
                    self.attempt.reason = gate.open_menu() or self.attempt.reason
                raise ValueError
            self.pasted = True
            if picture_number is not None:
                self.unseen_picture, self.picture_number, self.picture_sign = True, picture_number, wanted
                self.picture_pasted_at = pasted_at
        finally:
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                gate.call("delete-buffer", "-b", name, timeout=0.2)
        plain = self.ours + value
        try:
            self.expect(wanted, (self.ours, plain, f"{self.ours} {value}"), wait)
            self.unseen_picture = False
        except (ValueError, OSError, subprocess.SubprocessError) as error:
            # What stands there now is ours when it is the box from before, with or without what was pasted. Claude Code
            # can add white space, and a path can stay a path. The one sign of a pasted picture is ours with any number.
            # Any other box is not ours, and `cleanup` leaves it alone.
            seen = None
            try:
                if isinstance(error, PictureWaitExpired):
                    box = self.whole_box(min(self.deadline, time.monotonic() + TEXT_WAIT))[0]
                else:
                    box = self.look()[0]
                fits = wanted(box) if callable(wanted) else any(shows(box, value) for value in wanted)
                old_sign = picture_number is not None and self.new_sign(-1)(box)
                if fits or bare(box) in (bare(self.ours), bare(plain)) or old_sign:
                    seen = box
                if bare(box) != bare(self.ours):
                    self.unseen_picture = False
                    self.late = picture_number is not None and fits
            finally:
                self.ours = seen
            raise

    def take_sign(self, box):
        """The box is ours too when it is what we left there with the sign of the one picture that no look saw yet.
        The terminal can draw that sign between two looks of a clear."""
        if self.unseen_picture and self.ours is not None and self.new_sign(self.picture_number)(box):
            self.ours, self.unseen_picture, self.late = box, False, True

    def guarded(self, key):
        gate = self.gate
        box, state, x, y = self.whole_box(min(self.wait_until, time.monotonic() + TEXT_WAIT))
        if key == "C-u":
            self.take_sign(box)
        if box != self.ours or not box:
            return False
        condition = gate.pane_condition(CURSOR_FORMAT, f"{state[0]}:{x}:{y}", state[2])
        enable = f"select-pane -e -t {self.pane}"
        # Arm the independent timer first, in the same tmux command that disables input.
        freeze = (f'run-shell -b -d 2 -C "{enable}" ; select-pane -d -t {self.pane} ; '
                  'display-message -p frozen')
        if gate.call("if-shell", "-F", "-t", self.pane, condition, freeze, "display-message -p stale",
                     timeout=gate.remaining(self.deadline)).strip() != b"frozen":
            return False
        restored = False
        try:
            time.sleep(0.1)
            # Keep the retry well inside the independent input restore timer.
            box, state, x, y = self.whole_box(min(self.wait_until, time.monotonic() + 0.5), off=True)
            if key == "C-u":
                self.take_sign(box)
            if box != self.ours:
                return False
            gate.remaining(self.deadline)
            if key == "Enter":
                self.attempt.state = "unsure"
            result = gate.guarded_key(state, x, y, key, self.deadline, enable=True)
            restored = result in (b"sent", b"cleared", b"stale")
            if result == b"stale":
                self.attempt.state = "unsent"
            return result == (b"sent" if key == "Enter" else b"cleared")
        finally:
            if not restored:
                gate.call("select-pane", "-e", "-t", self.pane)

    def leftover(self, submission):
        if self.placement is None or self.ours is None:
            return None
        identity, signs = self.placement
        if tuple(map(int, IMAGE_NUMBER.findall(self.ours))) == signs:
            return submission, identity, self.ours
        return None

    def starting_box(self):
        """The first look of a send: `(box, state, x, y, number)`, with the number that the box shows. When the send
        before left a picture that came late, and its one sign is all that stands in the box, it is cleared here.
        Anything else in the box of such a send is not ours: nothing is typed."""
        gate = self.gate
        pending = gate.late_picture
        if pending is not None and pending[:2] != (self.pane, self.state):
            gate.late_picture = pending = None
        if pending is not None:
            _, _, before, since, self.attempt.aside = pending
        box, state, x, y = self.whole_box(min(self.wait_until, time.monotonic() + TEXT_WAIT))
        if pending is not None:
            expires = since + LATE_SIGN_GRACE
            # An empty box can still acquire the old sign. Give it time to appear before pasting anything new.
            until = min(self.wait_until, expires)
            while not box and (left := until - time.monotonic()) > 0:
                time.sleep(min(0.025, left))
                box, state, x, y = self.whole_box(min(self.wait_until, time.monotonic() + TEXT_WAIT), moving=True)
        if pending is not None and time.monotonic() >= expires and not IMAGE_SIGN.search(box):
            # The picture did not come. With a draft aside, this send still refuses a box that holds another one.
            gate.late_picture = None
            pending = pending if self.attempt.aside else None
        if pending is None or not box:
            return box, state, x, y, shown_number(box)
        sign = LAST_SIGN.fullmatch(box)
        if not sign or int(sign[1]) <= before or box.endswith(" "):
            self.attempt.reason = "draft"
            raise ValueError
        self.ours = box
        if not self.guarded("C-u"):
            raise ValueError
        self.expect(("",), (box,))
        gate.late_picture = None
        # The next paste looks at the empty box again before it touches the pane.
        return "", state, x, y, int(sign[1])

    def type_message(self, message, *, text_only=False):
        attempt = self.attempt
        # Claude Code counts the pictures of its whole session, so the sign of this send takes the number that comes
        # after the number that the box shows before it.
        box, state, x, y, number = self.starting_box()
        try:
            if box:
                attempt.reason = "draft"
                if (text_only or "[Image #" in box
                        or self.gate.guarded_key(state, x, y, "C-s", self.deadline) != b"swapped"):
                    return False
                attempt.aside = True
                self.expect(("",), (box,))
                attempt.reason = ""
            signs = []
            for path in pictures.checked_paths(attempt):
                if not path.isprintable():
                    return False
                self.paste(path, self.new_sign(number), SIGN_WAIT, picture_number=number)
                number = shown_number(self.ours)
                signs.append(number)
            if signs and len(signs) == len(attempt.files):
                self.placement = self.gate.box_identity(), tuple(signs)
            if message:
                before = self.ours
                self.paste(message, lambda box: self.text_fits(box, before, message))
            sent = self.guarded("Enter")
            if sent:
                attempt.aside = False
            return sent
        finally:
            if attempt.state == "unsent":
                try:
                    self.cleanup()
                finally:
                    if self.pasted:
                        if self.unseen_picture or self.late:
                            self.gate.late_picture = (self.pane, self.state, self.picture_number, self.picture_pasted_at,
                                                      attempt.aside)
                        with contextlib.suppress(Exception):
                            if self.gate.program() == self.state[2]:
                                attempt.reason = "attached"

    def emptied(self):
        """Take out what is ours, and say whether the box is empty."""
        if self.ours is not None:
            box = self.whole_box(min(self.deadline, time.monotonic() + TEXT_WAIT))[0]
            self.take_sign(box)
        elif self.unseen_picture:
            # No look could read the box after the paste. What it shows now is ours only with the sign of the picture.
            box = self.whole_box(min(self.deadline, time.monotonic() + STILL_WAIT), moving=True)[0]
            if self.picture_sign(box):
                self.ours, self.unseen_picture, self.late = box, False, True
        else:
            # Without an identified paste, only an already empty box permits restoring a draft.
            box = self.look()[0]
        while box and box == self.ours and time.monotonic() < self.deadline:
            if not self.guarded("C-u"):
                return False
            previous = self.ours
            self.expect(lambda seen: seen != previous, (previous,))
            box = self.ours
            if not bare(previous).startswith(bare(box)):
                # Only the sign that comes into the box right after the clear is still ours.
                self.ours = ""
                self.take_sign(box)
                if self.ours != box:
                    self.ours = None
                    return False
        return not box

    def cleanup(self):
        self.wait_until = self.deadline
        if time.monotonic() >= self.deadline or (not self.pasted and not self.attempt.aside):
            return
        if not self.emptied():
            return
        if self.unseen_picture:
            # The box is empty and the sign can still come. A draft that is aside stays there until then, or the sign
            # would land in it. Without the sign this ends with an error, and the next send knows of the picture.
            self.ours, self.late = "", True
            self.expect(self.new_sign(self.picture_number), ("",), self.deadline - time.monotonic())
            self.unseen_picture = False
            if not self.emptied():
                return
        self.pasted = False
        if self.attempt.aside:
            box, state, x, y = self.whole_box(min(self.deadline, time.monotonic() + TEXT_WAIT))
            if not box and self.gate.guarded_key(state, x, y, "C-s", self.deadline) == b"swapped":
                self.attempt.aside = False

    def receipt(self, request, start, sent_at, message):
        expected = [Path(path).name for path, _ in self.attempt.files]
        hashes = {pictures.digest(message), pictures.digest(message.strip())}
        last = start
        while time.monotonic() < self.deadline:
            try:
                source = self.gate.open_transcript(None if request["transcript"] == NEW else request)
            except FileNotFoundError:
                source = None
            if source:
                with source:
                    info = os.fstat(source.fileno())
                    if info.st_uid != self.gate.uid:
                        return
                    size = info.st_size
                    if size > last:
                        last = size
                        records = []
                        for offset, _, line in complete_lines_backwards(source, size, HistoryScan(MAX_HISTORY_SCAN)):
                            if offset < start:
                                break
                            row = json.loads(line)
                            if isinstance(row, dict) and (record := picture_record(row)):
                                records.append(record)
                        for value, proof in proofs(records[::-1]).items():
                            if (proof["names"] == expected and proof["hash"] in hashes
                                    and sent_at - 2 <= proof["time"] <= time.time() + 2):
                                self.gate.late_picture = None
                                self.attempt.state, self.attempt.message = "delivered", value
                                return
            if not self.gate.owner_current() or not self.gate.enabled() or self.gate.agent_ended():
                return
            time.sleep(0.05)


class AgentBox:
    """What stands in the box of the agent, for a `RegisteredGate`. The steps are the same for both programs. The keys
    are those of the hand trials: Claude Code 2.1.358 puts the whole draft aside with one Ctrl+S, and never gets Ctrl+C,
    which would stop an agent at work. The keys of Antigravity CLI are in `GeminiGate.box_key`."""

    # The value of the last look, and `(submission, box)` of a send of this gate whose pictures stayed in the box.
    box_salt = box_left = None
    # `(pane, state, number, time, aside)` of a picture that a send of this gate pasted and did not take out of the box:
    # its sign has a larger number than `number`, and `aside` says that a draft still waits for the empty box.
    late_picture = None

    def paste(self, message, state, deadline):
        """A text after a picture that came late takes the guarded steps of a send with pictures: they clear its sign
        first, and press Enter only on a box that holds just the text."""
        if self.late_picture is None or self.trial.word is not None:
            return super().paste(message, state, deadline)
        attempt = pictures.Attempt([])
        delivery = PictureSend(self, state, deadline, attempt)
        sent, failure = False, None
        try:
            sent = delivery.type_message(message, text_only=True)
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            failure = error
        if not sent and (attempt.state == "unsure" or delivery.pasted or delivery.paste_uncertain):
            raise DeliveryUnconfirmed from failure
        return sent or self.refused()

    def received(self, source, message, sent_at, deadline):
        seen = super().received(source, message, sent_at, deadline)
        if seen:
            self.late_picture = None
        return seen

    def box_reader(self, state, deadline, attempt, request):
        """The verified capture of the box: the one of a send with pictures."""
        return PictureSend(self, state, deadline, attempt)

    def box_parts(self, box, width):
        """`(text, pictures)` of a box as its reader gives it. The rows are joined while the signs still fill them."""
        return IMAGE_SIGN.sub("", join_box_rows(box, width)), len(IMAGE_SIGN.findall(box))

    def box_key(self, box):
        """The key that takes the next part out of a box that holds something."""
        return "C-s"

    def has_attached(self, look=None):
        """True when the last look shows pictures over the box. Claude Code puts their signs into the box itself."""
        return False

    def box_waits(self):
        """True when something stands in the box, by the look that `status` already made. It captures nothing and
        presses no key. The word of a look is `unknown` also for a draft of several rows, where the row of the cursor
        has no prompt sign: then the whole box is read with the hints of a look at the box."""
        look = self.look
        if look is None:
            return False
        reason, rows, x, y, _ = look
        if reason not in ("draft", "unknown"):
            return False
        # A provider can classify a busy composer as a draft when it still holds text or pictures.
        bottom = drawn_row(rows, y)
        top = None if bottom is None else box_top(rows, bottom)
        if top is not None and screen_busy([*rows[:top + 1], ">", *rows[bottom + 1:]], cursor_y=top + 1):
            return False
        if reason == "draft" or self.has_attached(look):
            return True
        _, empty, cursor = self.screen_hints()
        return bool(picture_box(rows, x, y, empty_rows=empty, prompt_cursor_x=cursor))

    def keep_left(self, submission, attempt, delivery):
        self.box_left = delivery.leftover(submission) if attempt.state == "unsent" and attempt.reason == "attached" else None

    def box_identity(self):
        return self.pane, self.generation, self.owner_pid, self.owner_ticks

    def box_refusal(self, attempt):
        """The word of a look that gave no box."""
        if attempt.reason == "picture_later":
            return "busy"
        menu = attempt.reason in ("question", "plan") or (self.look is not None and self.look[0] == "dialog")
        return "menu" if menu else "unreadable"

    def box(self, request, uid):
        """One request about the box of the agent, under the input lock.

        `box_look` types nothing. Its `mark` is a value of the page, and it answers `{"accepted": True, "text",
        "pictures", "fingerprint", "aside", "clear", "restore"}`, with `submission` when the box is exactly the one
        that a send of this gate left. `box_clear` and `box_restore` name the fingerprint of a look as their `mark`,
        and answer `{"accepted": True, "fingerprint", "aside"}` when the look after the keys proves the change.

        Every other answer is `{"accepted": False, "reason": word}`: `busy` (a turn at work, or a send holds the
        lock), `menu`, `unreadable`, `stale` (the box is not the one of the look; no key left), `empty`, `draft`,
        `aside` (another draft is put aside, and a second one would delete it), `narrow`, `off`, `unknown`, or
        `unconfirmed` (a key may have left, and the box may hold all or a part of what it held).

        A clear and a restore write one `gate_box` record with the word, and nothing of the box."""
        verb, mark = request.get("type"), request.get("mark")
        attempt = SimpleNamespace(aside=True, reason="", state="unsent", armed=False)
        word = "unknown"
        try:
            if (uid == self.caller_uid and verb in BOX_VERBS and isinstance(mark, str)
                    and BOX_MARK.fullmatch(mark)):
                if hasattr(self, "helper"):
                    self.helper.keep_up()
                with self.lock():
                    word = self.try_box(request, verb, mark, attempt)
        except BlockingIOError:
            word = "busy"
        except Exception:  # Whatever failed: a clean "no" only while no key can have left.
            word = "unconfirmed" if attempt.armed else self.box_refusal(attempt)
        done = isinstance(word, dict)
        if verb != "box_look":
            audit("gate_box", "pressed" if done else "unconfirmed" if word == "unconfirmed" else "refused",
                  code={"box_clear": "cleared", "box_restore": "restored"}.get(verb, "unknown") if done else word)
        return {"accepted": True, **word} if done else {"accepted": False, "reason": word}

    def try_box(self, request, verb, mark, attempt):
        """The steps of `box`: the answer of a look or of a proven change, or the word of a refusal."""
        if not self.enabled():
            return "off"
        # A relink on trial takes one plain line and no other key.
        if request.get("owner_generation") != self.generation or self.trial.word is not None:
            return "unknown"
        deadline = time.monotonic() + BOX_DEADLINE
        state = RegisteredGate.verify_submission(self)
        if state is None:
            return "unknown"
        reader = self.box_reader(state, deadline, attempt, request)
        salt = mark if verb == "box_look" else self.box_salt
        box, fingerprint, aside, place = read_agent_box(self, reader, salt, TEXT_WAIT)
        wide = self.provider != "claude" or (place[3] or (0, 0))[0] >= STASH_COLUMNS
        restore = verb == "box_restore"
        if verb == "box_look":
            self.box_salt = mark
            text, count = self.box_parts(box, place[3][0] - BOX_MARGIN if place[3] else None)
            left = self.box_left
            if left and left[1:] != (self.box_identity(), box):
                self.box_left = left = None
            unavailable = "narrow" if not wide else "unreadable" if place[4] is None else None
            return {"text": text, "pictures": count,
                    "fingerprint": fingerprint, "aside": aside,
                    "clear": bool(box) and not aside and wide and place[4] is not None,
                    "restore": not box and aside and wide and place[4] is not None,
                    **({"reason": unavailable} if unavailable else {}),
                    **({"submission": left[0]} if count and left else {})}
        if salt is None or not secrets.compare_digest(fingerprint, mark):
            return "stale"
        # A clear needs something in the box and nothing aside. A restore needs the empty box and the draft aside:
        # with a text in the box, Ctrl+S would put that text in the place of the saved draft.
        if bool(box) == restore:
            return "draft" if restore else "empty"
        if aside != restore:
            return "empty" if restore else "aside"
        if not wide:
            return "narrow"
        if place[4] is None:
            return "unreadable"
        sent = 0
        while bool(box) != restore and sent < (1 if self.provider == "claude" else BOX_KEYS):
            attempt.armed = True
            pressed = guarded_box_key(self, place, "C-s" if restore else self.box_key(box), deadline)
            if pressed == b"stale" and not sent:
                attempt.armed = False
                return "stale"
            if pressed != b"pressed":
                return "unconfirmed"
            sent += 1
            reader.ours = before = box
            reader.expect(lambda seen: seen != before, (before,))
            box, fingerprint, aside, place = read_agent_box(self, reader, salt, TEXT_WAIT)
            # Each key of a clear only takes away: what is left stood at the start or at the end of the box before it.
            if not restore and not (bare(before).startswith(bare(box)) or bare(before).endswith(bare(box))):
                return "unconfirmed"
        # The proof of Claude Code: the empty box with the words of the saved draft, or the draft with no such words.
        if bool(box) != restore or (self.provider == "claude" and aside == restore):
            return "unconfirmed"
        self.box_left = None
        if self.late_picture is not None:
            self.late_picture = (*self.late_picture[:-1], aside)
        return {"fingerprint": fingerprint, "aside": aside}


def queued_text_contains(content, message):
    """Check for the complete message among the lines returned to the composer."""
    if not isinstance(content, str):
        return False
    lines = f"\n{line_feeds(content)}\n"
    return any(f"\n{text}\n" in lines for text in (message, claude_typed(message)))


def follow_queue_operation(sent, row, match):
    """Track a sent message while Claude holds it in its terminal queue."""
    operation, content = row.get("operation"), row.get("content")
    if operation == "popAll":
        # The whole queue went back into the box: a row for each message, one row for all of them, or no text.
        if sent.queued and (content is None or queued_text_contains(claude_typed(content), sent.message)):
            sent.taken_back = True
    elif not same_text(content, sent.message, "claude"):
        return
    elif operation == "enqueue" and match(row, "claude", sent.message, sent.sent_at):
        sent.queued, sent.taken_back = True, False
    elif sent.queued and operation == "remove" and row.get("reason") != "absorbed_mid_turn":
        sent.taken_back = True
