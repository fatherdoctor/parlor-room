"""Picture delivery for the Claude terminal gate."""

import contextlib
import json
import os
import re
import secrets
import subprocess
import time
from pathlib import Path

from . import pictures
from .terminal_gate import CURSOR_FORMAT, VIM_BADGES
from .terminal_readiness import PROMPT_PREFIXES, box_top, cells, is_rule_line, picture_box, shows
from .transcript import HistoryScan, MAX_HISTORY_SCAN, NEW, complete_lines_backwards, picture_record, proofs


# Separate waits let a picture sign and pasted text be verified independently.
TEXT_WAIT = 1.5
SIGN_WAIT = 5
LATE_SIGN_GRACE = 10
CLEAR_RESERVE = 1  # Kept from the wait for a further picture, to take out the signs before it.
# The sign of a picture at the end of the box, its row breaks taken out. Claude Code counts the pictures of its whole
# life, also those that were never sent, so the number says nothing about this message.
LAST_SIGN = re.compile(r"\[Image ?#([0-9]{1,6})\] ?\Z")
# The sign of a folded text at the end of the box, its white space taken out. It shares the counter of the pictures.
PASTED_SIGN = re.compile(r"\[Pastedtext#([0-9]+)(?:\+[0-9]+lines?)?\]\Z")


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


class PictureBoxRedrawing(ValueError):
    """The composer is visible but its cursor does not agree with its text."""


class PictureBoxMoving(ValueError):
    """The pane changed during the look, as it does while the agent writes."""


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


class PictureSend:
    """One locked sequence. Every wait accepts only the previous box or the expected next box.

    We wait through movement when confirming a change or checking for a late picture, while checks before a paste
    or key require a steady box.
    """

    def __init__(self, gate, state, deadline, attempt):
        self.gate, self.state, self.deadline, self.attempt = gate, state, deadline, attempt
        self.ours = ""
        self.pasted = False
        self.paste_uncertain = False
        self.unseen_picture = self.late = False
        self.picture_number = None
        self.picture_sign = None
        self.wait_until = deadline
        self.pane = gate.pane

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
        while time.monotonic() < until:
            try:
                look = self.look(off)
            except (PictureBoxRedrawing, PictureBoxMoving) as error:
                if isinstance(error, PictureBoxMoving) and not moving:
                    raise
                pause = until - time.monotonic()
                if pause > 0:
                    time.sleep(min(0.025, pause))
            else:
                if time.monotonic() < until:
                    return look
                break
        raise PictureWaitExpired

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
            self.paste_uncertain = True
            result = gate.call("if-shell", "-F", "-t", self.pane, condition,
                               f"paste-buffer {flags} -b {name} -t {self.pane} ; display-message -p pasted",
                               "display-message -p stale", timeout=timeout)
            self.paste_uncertain = result.strip() not in (b"pasted", b"stale")
            if result.strip() != b"pasted":
                raise ValueError
            self.pasted = True
            self.unseen_picture = picture_number is not None
            self.picture_number = picture_number
            self.picture_sign = wanted if self.unseen_picture else None
        finally:
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                gate.call("delete-buffer", "-b", name, timeout=0.2)
        plain = self.ours + value
        previous = (self.ours, plain, f"{self.ours} {value}")
        try:
            self.expect(wanted, previous, wait)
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
                stale_sign = picture_number is not None and self.new_sign(-1)(box)
                if fits or bare(box) in (bare(self.ours), bare(plain)) or stale_sign:
                    seen = box
                if bare(box) != bare(self.ours):
                    self.unseen_picture = False
                    self.late = picture_number is not None and fits
            finally:
                self.ours = seen
            raise

    def guarded(self, key):
        gate = self.gate
        box, state, x, y = self.whole_box(min(self.wait_until, time.monotonic() + TEXT_WAIT))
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
            time.sleep(min(0.1, gate.remaining(self.deadline) / 2))
            # Keep the retry well inside the independent input restore timer.
            box, state, x, y = self.whole_box(min(self.wait_until, time.monotonic() + 0.5), off=True)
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

    def starting_box(self):
        gate = self.gate
        pending = gate.late_picture
        if pending is not None and pending[:2] != (self.pane, self.state):
            gate.late_picture = pending = None
        if pending is not None:
            _, _, number, since, aside = pending
            self.attempt.aside = aside
        until = min(self.deadline, time.monotonic() + TEXT_WAIT)
        box, state, x, y = self.whole_box(until)
        if pending is None or not box:
            if pending is not None and time.monotonic() - since > LATE_SIGN_GRACE:
                gate.late_picture = None
            return box, state, x, y, shown_number(box)
        sign = LAST_SIGN.fullmatch(box)
        if not sign or int(sign[1]) <= number or box.endswith(" "):
            self.attempt.reason = "draft"
            raise ValueError
        self.ours = box
        if not self.guarded("C-u"):
            raise ValueError
        self.expect(("",), (box,))
        gate.late_picture = None
        # The next paste checks the empty box again before touching the pane.
        return "", state, x, y, int(sign[1])

    def type_message(self, message, *, text_only=False):
        attempt = self.attempt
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
            for path in pictures.checked_paths(attempt):
                if not path.isprintable():
                    return False
                left = self.deadline - time.monotonic() - (CLEAR_RESERVE if self.ours else 0)
                self.paste(path, self.new_sign(number), min(SIGN_WAIT, left), picture_number=number)
                number = shown_number(self.ours)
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
                            self.gate.late_picture = (self.pane, self.state, self.picture_number,
                                                      time.monotonic(), attempt.aside)
                        with contextlib.suppress(Exception):
                            if self.gate.program() == self.state[2]:
                                attempt.reason = "attached"

    def look_on(self):
        """Wait in the empty box until the deadline for the sign of a picture that was pasted."""
        self.ours, self.late = "", True
        while True:
            try:
                self.expect(self.new_sign(self.picture_number), ("",), self.deadline - time.monotonic())
                self.unseen_picture = False
                return
            except PictureBoxMoving:
                time.sleep(0.025)

    def emptied(self):
        """Take out what is ours, and say whether the box is empty."""
        if self.unseen_picture:
            box = self.whole_box(self.deadline, moving=True)[0]
            if self.picture_sign(box):
                self.ours, self.unseen_picture, self.late = box, False, True
        elif self.ours is None:
            # Without an identified paste, only an already empty box permits restoring a draft.
            box = self.look()[0]
        else:
            box = self.whole_box(min(self.deadline, time.monotonic() + TEXT_WAIT))[0]
        while box and box == self.ours and time.monotonic() < self.deadline:
            if not self.guarded("C-u"):
                return False
            previous = box
            self.expect(lambda seen: seen != previous, (previous,))
            box = self.ours
            if not bare(previous).startswith(bare(box)):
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
            self.look_on()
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
