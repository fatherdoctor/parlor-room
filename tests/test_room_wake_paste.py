"""The idle check and the 5-step paste of the wake line (design section 4.4; task 56).

Two kinds of pane stand behind a merged gate class here. `Pane` is a synthetic tmux pane, as in the Claude and
Gemini gate tests: it answers the tmux commands of the gate, evaluates the formats and the `if-shell -F`
conditions that it is given, and lets a test change the pane between two commands. `ScratchTmuxTests` runs a
small composer in a real tmux server of its own, as `tests/test_owner_gate.py` does, and is skipped without
tmux.

The tests that type the line, `ScratchTmuxTests` among them, are in `test_room_wake_paste_typing.py`.

Every session, path and line of a transcript is invented. Each file and each socket lies in the test's own
temporary folder.
"""

import fcntl
import hashlib
import json
import os
import re
import secrets
import shlex
import socket
import subprocess
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from parlor_room.claude_terminal import ClaudeGate
from parlor_room.messages import validate_message
from parlor_room.room import wake_paste
from parlor_room.room.wake_paste import WAKE_LINE, inspect_for_wake, paste
from parlor_room.room.wake_stamp import Taken
from parlor_room.terminal_gate import FIELDS, PANE_FORMAT
from parlor_room.transcript import (claude_operator_text, claude_user_text, gemini_user_text, matches_receipt,
                                    process_start)


OPTION = "@parlor_room_owner"
COMPOSER = {"cursor_x": 2, "empty_rows": ["> "], "above": ["────"], "below": ["────"],
            "band": [-1, 2], "modal_markers": ["Do you want to proceed?"]}
STAMP_LINE = "1797724800.0 a"


def is_paste(command, args):
    return command == "if-shell" and "paste-buffer" in args[4]


def is_enter(command, args):
    return command == "if-shell" and "send-keys" in args[4]


def is_load(command, args):
    return command == "load-buffer"


def is_capture(command, args):
    return command == "capture-pane"


def tmux_fails():
    raise subprocess.TimeoutExpired("tmux", 0.6)


class Pane:
    """A synthetic tagged tmux pane with a composer, in front of a synthetic transcript."""

    def __init__(self, pid, tag, transcript, provider):
        self.pid, self.tag, self.transcript, self.provider = pid, tag, transcript, provider
        self.pane_id = "%1"
        self.program = "claude" if provider == "claude" else "agy"
        self.prompt = "> " if provider == "claude" else "❯ "
        self.width = 80
        self.top = []          # rows far above the composer
        self.above_line = None
        self.status_line = "Ready"
        self.dialog = None
        self.draft = ""
        self.suggestion = ""   # dim text that the composer shows while it is empty
        self.hint_code = "2"   # how that text is drawn: dim, or 90 for the gray of a fresh Antigravity composer
        self.dead =self.in_mode = self.input_off = False
        self.attached = 1
        self.history = 0
        self.cursor_shift = 0
        self.buffers = {}
        self.loaded = []       # the data of each load-buffer
        self.pasted = []       # each text that tmux pasted
        self.entered = []      # the composer text at each Enter
        self.arriving = None   # a pasted text that the composer has not drawn yet
        self.redraw_delay = 0  # the captures before a pasted text shows
        self.render = lambda text: text
        self.after_paste = None
        self.records = True    # an Enter writes the operator record
        self.record_time = None
        self.step = 0
        self.hooks = []
        self.checks = []       # each shell check of the process that tmux ran
        self.in_front = True   # what that check finds; the real one has its tests in a real tmux
        self.log = []
        self.problems = []

    # What a test changes

    def before(self, match, action):
        """Run `action` once, just before the first command that `match` accepts."""
        self.hooks.append((match, action))

    def problem(self, text):
        self.problems.append(text)
        raise AssertionError(text)

    def record(self, text, timestamp=None):
        stamp = timestamp or datetime.now(timezone.utc).isoformat()
        if self.provider == "claude":
            row = {"type": "user", "uuid": secrets.token_hex(8) + "-0000", "timestamp": stamp,
                   "message": {"role": "user", "content": text}}
        else:
            self.step += 1
            row = {"step_index": self.step, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE",
                   "created_at": stamp,
                   "content": (f"<USER_REQUEST>\n{text}\n</USER_REQUEST>\n"
                               "<ADDITIONAL_METADATA>\nAn invented note.\n</ADDITIONAL_METADATA>")}
        with self.transcript.open("a", encoding="utf-8") as out:
            out.write(json.dumps(row) + "\n")

    # The pane

    def screen(self):
        """The rows with their attributes, as `capture-pane -e` gives them."""
        rule = "\x1b[38;5;2m" + "─" * 20
        composer = (self.prompt + self.draft).rstrip(" ")
        if self.suggestion and not self.draft:
            composer = f"{self.prompt}\x1b[{self.hint_code}m{self.suggestion}\x1b[0m"
        rows = [rule, "\x1b[39m" + composer, self.dialog or rule, "\x1b[39m" + self.status_line]
        if self.above_line is not None:
            rows.insert(0, self.above_line)
        return self.top + rows

    def values(self):
        values = dict.fromkeys(FIELDS, 0)
        values.update(pane_pid=self.pid, pane_dead=int(self.dead), pane_in_mode=int(self.in_mode),
                      pane_input_off=int(self.input_off), session_attached=self.attached, server_sessions=1,
                      session_windows=1, window_panes=1, history_size=self.history,
                      cursor_x=len(self.prompt) + len(self.draft) + self.cursor_shift,
                      cursor_y=len(self.top) + (2 if self.above_line is not None else 1))
        values["pane_width"] = self.width
        values["pane_current_command"] = self.program
        values[OPTION] = self.tag
        return values

    def evaluate(self, text):
        values = self.values()
        return re.sub(r"#\{(@?[a-z_]+)\}", lambda found: str(values[found.group(1)]), text)

    def holds(self, condition):
        """An `if-shell -F` condition of the one form that the gates use: two comparisons, both true."""
        found = re.fullmatch(r"#\{&&:#\{==:([^,{}]*),([^,{}]*)\},#\{==:([^,{}]*),([^,{}]*)\}\}",
                             self.evaluate(condition))
        if found is None:
            self.problem(f"unexpected condition {condition}")
        return found[1] == found[2] and found[3] == found[4]

    def redraw(self):
        if self.arriving is None:
            return
        if self.arriving[1] > 0:
            self.arriving[1] -= 1
            return
        self.draft += self.render(self.arriving[0])
        self.arriving = None

    def run(self, commands):
        if commands.startswith("if-shell "):
            return self.run_nested(shlex.split(commands))
        answer = b""
        for part in commands.split(" ; "):
            words = part.split()
            if words[:3] == ["paste-buffer", "-p", "-b"] and words[4:] == ["-t", self.pane_id]:
                text = self.buffers[words[3]].decode()
                self.pasted.append(text)
                self.arriving = [text, self.redraw_delay]
                if not self.redraw_delay:
                    self.redraw()
                if self.after_paste is not None:
                    self.after_paste()
            elif words == ["send-keys", "-t", self.pane_id, "Enter"]:
                self.entered.append(self.draft)
                if self.records:
                    self.record(self.draft, self.record_time)
                self.draft = ""
                self.status_line = "Working"
            elif words[:2] == ["display-message", "-p"] and len(words) == 3:
                answer = words[2].encode() + b"\n"
            else:
                self.problem(f"unexpected terminal input: {part}")
        return answer

    def run_nested(self, words):
        """The two inner commands of `Wake.press`: the shell check of the process, then the condition again."""
        if words[:4] == ["if-shell", "-F", "-t", self.pane_id] and len(words) == 7:
            return self.run(words[5] if self.holds(words[4]) else words[6])
        if len(words) != 4:
            self.problem(f"unexpected nested command {words}")
        self.checks.append(words[1])
        return self.run(words[2] if self.in_front else words[3])

    def call(self, command, *args, data=None, timeout=0.6):
        self.log.append((command, args))
        for hook in list(self.hooks):
            if hook[0](command, args):
                self.hooks.remove(hook)
                hook[1]()
        if command == "show-options" and args == ("-s", "-v", OPTION):
            return (self.tag + "\n").encode()
        if command == "display-message" and args[:3] == ("-p", "-t", self.pane_id) and len(args) == 4:
            return (self.evaluate(args[3]) + "\n").encode()
        if command == "capture-pane" and args in (("-p", "-t", self.pane_id), ("-e", "-p", "-t", self.pane_id)):
            self.redraw()
            text = "\n".join(self.screen()) + "\n"
            return (text if "-e" in args else re.sub(r"\x1b\[[0-9;]*m", "", text)).encode()
        if command == "load-buffer" and args[0] == "-b" and args[2:] == ("-",):
            self.buffers[args[1]] = data
            self.loaded.append(data)
            return b""
        if command == "delete-buffer" and args[0] == "-b" and len(args) == 2:
            self.buffers.pop(args[1], None)
            return b""
        if command == "if-shell" and args[:3] == ("-F", "-t", self.pane_id) and len(args) == 6:
            return self.run(args[4] if self.holds(args[3]) else args[5])
        self.problem(f"unexpected tmux command {command} {args}")


class Stamp:
    """The two calls that the endpoint binds to its stamp file."""

    def __init__(self, pane):
        self.pane = pane
        self.answer = Taken(True, line=STAMP_LINE)
        self.error = None
        self.give_back_error = None
        self.taken = 0
        self.given_back = []

    def take(self):
        self.taken += 1
        self.pane.log.append(("take_stamp", ()))
        if self.error is not None:
            raise self.error
        return self.answer

    def give_back(self, line):
        self.given_back.append(line)
        if self.give_back_error is not None:
            raise self.give_back_error


@unittest.skipIf(os.geteuid() == 0, "the owner gate must run without root")
class PaneCase(unittest.TestCase):
    provider = "claude"
    gate_class = ClaudeGate

    def setUp(self):
        self.enterContext(patch("parlor_room.terminal_owner.foreground_in_pane", return_value=True))
        folder = tempfile.TemporaryDirectory(prefix="parlor-room-wake-paste-test-")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.native = socket.socket(socket.AF_UNIX)
        self.addCleanup(self.native.close)
        self.native.bind(str(self.root / "native.sock"))
        self.switch = self.root / "wake.enabled"
        self.audits = []
        self.enterContext(patch.object(wake_paste, "audit",
                                       lambda action, result, **fields: self.audits.append((action, result))))
        self.start()

    def start(self, profiles=None):
        """A new idle pane with an empty transcript, and a gate of the merged class in front of it."""
        self.transcript = self.root / "view.jsonl"
        self.transcript.unlink(missing_ok=True)
        self.transcript.touch()
        self.switch.write_text("enabled\n")
        self.switch.chmod(0o600)
        pid = os.getpid()
        ticks = process_start(pid)
        self.pane = Pane(pid, "c4" * 16, self.transcript, self.provider)
        self.addCleanup(lambda pane=self.pane: self.assertEqual(pane.problems, []))
        self.stamp = Stamp(self.pane)
        automatic = {"pane_pid": pid, "pane_start_ticks": ticks, "enable_file": str(self.switch)}
        if profiles is not None:
            automatic["profiles"] = profiles
        self.gate = self.gate_class({
            "provider": self.provider, "owner_tag": self.pane.tag, "session_name": "desk-helper",
            "owner_process": {"pid": pid, "start_ticks": ticks},
            "tmux_socket": str(self.root / "native.sock"), "gate_socket": str(self.root / "send.sock"),
            "transcript": str(self.transcript), "input_lock": str(self.root / "input.lock"),
            "caller_uid": os.geteuid(), "pane": "%1", "automatic": automatic})
        self.gate.call = self.pane.call

    def wake(self):
        return paste(self.gate, self.stamp.take, self.stamp.give_back)

    def short(self, seconds=0.5):
        """A short deadline, for a test whose wake must run into it."""
        self.enterContext(patch.object(wake_paste, "DEADLINE", seconds))

    def assert_proven(self, args, typed):
        """The key goes only behind the shell check of the registered process and a second look at the condition."""
        outer, script, inner, stale = shlex.split(args[4])
        self.assertEqual((outer, stale), ("if-shell", "display-message -p stale"))
        gate = self.gate
        for number in (f"/proc/{gate.owner_pid}/stat", f"= {gate.owner_ticks} ]", f"/proc/{gate.pane_pid}/stat",
                       f"= {gate.pane_ticks} ]"):
            self.assertIn(number, script)
        self.assertEqual(shlex.split(inner)[:5], ["if-shell", "-F", "-t", "%1", args[3]])
        self.assertRegex(shlex.split(inner)[5], f"^{typed}$")

    def commands(self):
        return [command for command, _ in self.pane.log]

    def hold_lock(self):
        held = os.open(self.gate.lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        self.addCleanup(os.close, held)
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def assert_nothing_typed(self, stamps=0):
        self.assertEqual((self.pane.pasted, self.pane.entered), ([], []))
        self.assertNotIn("send-keys", " ".join(str(args) for _, args in self.pane.log))
        self.assertEqual(self.pane.buffers, {})
        self.assertEqual(self.stamp.taken, stamps)
        self.assertEqual(self.transcript.read_text(), "")

    def assert_no_enter(self):
        """The line is in the composer, and no Enter followed it."""
        self.assertEqual((self.pane.pasted, self.pane.entered), ([WAKE_LINE], []))
        self.assertEqual(self.pane.buffers, {})
        self.assertEqual((self.stamp.taken, self.stamp.given_back), (1, []))
        self.assertEqual(self.transcript.read_text(), "")


class LineTests(unittest.TestCase):
    def test_the_line_is_one_short_plain_line(self):
        self.assertIsNone(validate_message(WAKE_LINE, multiline=False))
        self.assertLessEqual(len(WAKE_LINE), 60)
        self.assertTrue(WAKE_LINE.isascii() and WAKE_LINE.isprintable())
        self.assertEqual(WAKE_LINE, WAKE_LINE.strip())

    def test_both_receipt_readers_take_the_line_as_operator_text(self):
        self.assertTrue(claude_operator_text(WAKE_LINE))
        claude = {"type": "user", "message": {"role": "user", "content": WAKE_LINE}}
        self.assertEqual(claude_user_text(claude), WAKE_LINE)
        gemini = {"source": "USER_EXPLICIT", "type": "USER_INPUT", "content": WAKE_LINE}
        self.assertEqual(gemini_user_text(gemini), WAKE_LINE)
        wrapped = {**gemini, "content": f"<USER_REQUEST>\n{WAKE_LINE}\n</USER_REQUEST>\n"
                                        "<ADDITIONAL_METADATA>\nAn invented note.\n</ADDITIONAL_METADATA>"}
        self.assertEqual(gemini_user_text(wrapped), WAKE_LINE)
        now = time.time()
        self.assertTrue(matches_receipt(claude, "claude", WAKE_LINE, now))
        self.assertTrue(matches_receipt(wrapped, "gemini", WAKE_LINE, now))


# What makes a pane not idle, and the word of the refusal. Each takes the test case.
NOT_IDLE = (
    ("a turn", lambda case: setattr(case.pane, "status_line", "Working"), "busy"),
    ("a spinner", lambda case: setattr(case.pane, "above_line", "✳ Churning…"), "busy"),
    ("an interrupt hint", lambda case: setattr(case.pane, "status_line", "esc to interrupt"), "busy"),
    ("a dialog", lambda case: setattr(case.pane, "dialog", "Do you want to proceed?"), "busy"),
    ("a draft", lambda case: setattr(case.pane, "draft", "a local draft"), "busy"),
    ("a screen that cannot be read", lambda case: setattr(case.pane, "status_line", "\ufffd"), "unknown"),
    ("no composer", lambda case: setattr(case.pane, "prompt", "$ "), "unknown"),
    ("copy mode", lambda case: setattr(case.pane, "in_mode", True), "unknown"),
    ("input off", lambda case: setattr(case.pane, "input_off", True), "unknown"),
    ("another server tag", lambda case: setattr(case.pane, "tag", "0" * 32), "unknown"),
    ("a narrow pane", lambda case: setattr(case.pane, "width", 59), "unknown"),
    ("a dead pane", lambda case: setattr(case.pane, "dead", True), "unavailable"),
    ("another pane process", lambda case: setattr(case.pane, "pid", case.pane.pid + 1), "unavailable"),
    ("a provider that restarted", lambda case: setattr(case.gate, "owner_ticks", case.gate.owner_ticks + 1),
     "unavailable"),
    ("the wake switch off", lambda case: case.switch.write_text("disabled\n"), "off"),
    ("a shell in front", lambda case: setattr(case.pane, "program", "bash"), "ended"),
    ("a provider that ended", lambda case: (setattr(case.gate, "owner_ticks", case.gate.owner_ticks + 1),
                                            setattr(case.pane, "program", "bash")), "ended"),
)
# What changes a pane between two commands without drawing anything new.
MOVES = (
    ("a moved cursor", lambda pane: setattr(pane, "cursor_shift", 1)),
    ("an attached client", lambda pane: setattr(pane, "attached", 2)),
    ("a detached client", lambda pane: setattr(pane, "attached", 0)),
    ("a grown history", lambda pane: setattr(pane, "history", pane.history + 1)),
)


class IdleCheckTests(PaneCase):
    def test_an_idle_pane_gives_the_full_marker_and_the_hash_of_the_plain_screen(self):
        found = inspect_for_wake(self.gate)
        screen = self.pane.call("capture-pane", "-p", "-t", "%1")
        self.assertNotIn(b"\x1b", screen)
        self.assertEqual(found, (self.pane.evaluate(PANE_FORMAT), hashlib.sha256(screen).hexdigest()))
        self.assertEqual(len(found[0].split(":")), 11)

    def test_a_suggestion_leaves_the_pane_idle_and_its_hash_the_same(self):
        self.pane.prompt = "❯\u00a0"
        empty = inspect_for_wake(self.gate)
        self.assertIsInstance(empty, tuple)
        for suggestion in ('Try "fix typecheck errors"', "Try another thing"):
            with self.subTest(suggestion=suggestion):
                self.pane.suggestion = suggestion
                self.assertIn(suggestion.encode(), self.pane.call("capture-pane", "-p", "-t", "%1"))
                self.assertEqual(inspect_for_wake(self.gate), empty)

    def test_the_check_reads_and_types_nothing(self):
        inspect_for_wake(self.gate)
        self.assertEqual(self.commands(), ["show-options", "display-message", "capture-pane", "display-message"])
        self.assertEqual(self.pane.buffers, {})
        self.assertEqual(self.transcript.read_text(), "")

    def test_the_check_reads_all_eleven_fields_before_and_after_the_capture(self):
        inspect_for_wake(self.gate)
        reads = [args[3] for command, args in self.pane.log if command == "display-message"]
        self.assertEqual(len(reads), 2)
        for asked in reads:
            self.assertTrue(asked.startswith(PANE_FORMAT))
            self.assertIn("#{pane_width}", asked)

    def test_a_pane_that_is_not_idle_gives_its_word(self):
        for name, change, word in NOT_IDLE:
            with self.subTest(pane=name):
                self.start()
                change(self)
                self.assertEqual(inspect_for_wake(self.gate), word)
                self.assertNotIn("if-shell", self.commands())
                self.assertNotIn("load-buffer", self.commands())

    def test_a_pane_that_changes_during_the_capture_is_unknown(self):
        for name, change in MOVES:
            with self.subTest(change=name):
                self.start()
                self.pane.before(is_capture, lambda change=change: change(self.pane))
                self.assertEqual(inspect_for_wake(self.gate), "unknown")

    def test_a_pane_that_is_resized_during_the_capture_is_unknown(self):
        self.pane.before(is_capture, lambda: setattr(self.pane, "width", 120))
        self.assertEqual(inspect_for_wake(self.gate), "unknown")

    def test_the_line_must_fit_on_the_row_of_the_prompt(self):
        # The prompt takes 2 columns and the line 57: the cursor needs a 60th.
        for width, idle in ((40, False), (58, False), (59, False), (60, True), (200, True)):
            with self.subTest(width=width):
                self.start()
                self.pane.width = width
                found = inspect_for_wake(self.gate)
                self.assertEqual(isinstance(found, tuple), idle)
                if not idle:
                    self.assertEqual(found, "unknown")

    def test_a_tmux_that_does_not_answer_is_no_idle_pane(self):
        for match, word in ((lambda command, args: command == "show-options", "unavailable"),
                            (lambda command, args: command == "display-message", "unavailable"),
                            (is_capture, "unknown")):
            with self.subTest(word=word):
                self.start()
                self.pane.before(match, tmux_fails)
                self.assertEqual(inspect_for_wake(self.gate), word)

    def test_the_caller_holds_the_lock_and_the_check_takes_none(self):
        self.hold_lock()
        self.assertIsInstance(inspect_for_wake(self.gate), tuple)

    def test_the_anchors_of_a_reviewed_idle_profile_must_match(self):
        self.start(profiles={"Ready": {"phase": "idle", "composer": COMPOSER}})
        self.assertIsInstance(inspect_for_wake(self.gate), tuple)
        footer = {**COMPOSER, "below": ["────", "? for shortcuts"]}
        self.start(profiles={"? for shortcuts": {"phase": "idle", "composer": footer}})
        self.assertEqual(inspect_for_wake(self.gate), "unknown")
        self.pane.status_line = "? for shortcuts"
        self.assertIsInstance(inspect_for_wake(self.gate), tuple)

    def test_a_profile_of_a_busy_screen_is_no_anchor_of_the_idle_check(self):
        footer = {**COMPOSER, "below": ["────", "esc to cancel"]}
        self.start(profiles={"esc to cancel": {"phase": "busy", "composer": footer}})
        self.assertIsInstance(inspect_for_wake(self.gate), tuple)
        self.pane.status_line = "esc to cancel"
        self.assertEqual(inspect_for_wake(self.gate), "busy")


# The hint of a fresh Antigravity composer, drawn in color 90 (docs/designs/stop-a-turn.md, section 6).
HINT = "Auto mode: edits & safe commands auto-approved (shift+tab to cycle)"

# What makes the screen of a turn not open for the line, and the word of the refusal. Each takes the test case.
NOT_OPEN = (
    ("a draft", lambda case: setattr(case.pane, "draft", "half a"), "busy"),
    ("a permission menu", lambda case: setattr(case.pane, "dialog", "Do you want to proceed?"), "busy"),
    ("a menu that lost its keys to the box",
     lambda case: setattr(case.pane, "top", ["Send or clear your message to answer"]), "busy"),
    ("a question that still draws the box",
     lambda case: setattr(case.pane, "top", ["Claude has a question for you"]), "busy"),
    ("a menu with no known word", lambda case: setattr(case.pane, "dialog", "  2. Green"), "busy"),
    ("compacting", lambda case: setattr(case.pane, "status_line", "Compacting conversation… (esc to interrupt)"),
     "busy"),
    ("a moved cursor", lambda case: setattr(case.pane, "cursor_shift", 1), "busy"),
    ("an unreadable row", lambda case: setattr(case.pane, "status_line", "esc to interrupt \ufffd"), "unknown"),
    ("a narrow pane", lambda case: setattr(case.pane, "width", 59), "busy"),
    ("copy mode", lambda case: setattr(case.pane, "in_mode", True), "unknown"),
    ("the wake switch off", lambda case: case.switch.write_text("disabled\n"), "off"),
    ("a shell in front", lambda case: setattr(case.pane, "program", "bash"), "ended"),
)


def turn_ends(pane):
    pane.status_line = "Ready"


def menu_opens(pane):
    pane.dialog = "Do you want to proceed?"


def key_is_typed(pane):
    pane.draft += "x"


# A composer for a real pane: a rule, the prompt with the draft, a rule or a dialog, and a status row. It reads
# its keys raw, writes one operator record at Enter, and turns its dialog on and off at Ctrl-D.
FIXTURE = r'''
import json, os, sys, time, tty

transcript, mode = sys.argv[1], sys.argv[2]
draft, dialog = "", False


def draw():
    shown = draft or ("\x1b[2mTry this\x1b[0m" if mode == "suggestion" else "")
    rows = ["-" * 20, "> " + shown, "Do you want to proceed?" if dialog else "-" * 20, "Ready"]
    out = "\x1b[2J"
    for index, row in enumerate(rows):
        out += "\x1b[%d;1H%s" % (index + 1, row)
    out += "\x1b[2;%dH" % (3 + len(draft))
    os.write(1, out.encode())


tty.setraw(0)
draw()
while True:
    data = os.read(0, 4096)
    if not data:
        break
    for char in data.decode("utf-8", "replace"):
        if char in "\r\n":
            with open(transcript, "a", encoding="utf-8") as out:
                out.write(json.dumps({"type": "user", "message": {"role": "user", "content": draft}}) + "\n")
            draft = ""
        elif char == "\x04":
            dialog = not dialog
        elif char.isprintable():
            draft += char
    if mode == "slow":
        time.sleep(0.4)
    if mode == "dialog" and draft:
        dialog = True
    draw()
'''


if __name__ == "__main__":
    unittest.main()
