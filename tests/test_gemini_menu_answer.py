"""The answer to a permission menu of Antigravity CLI: the limits of docs/designs/gemini-permission-menu.md, sections 4
and 5.

The screens are the raw captures in probes/screens/. The stand-in works out the conditions of the gate over the
screen that it shows. The tests at the end also ask a real tmux.
"""

import contextlib
import io
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room.gemini_menu import load_menus
from parlor_room.gemini_terminal import GeminiGate, GeminiHandler, MenuAnswers, process_version
from parlor_room.permission_relay import PermissionRelay
from parlor_room.terminal_gate import FIELDS
from parlor_room.transcript import process_start


# Named here and not taken from the package: the release check runs the tests against an installed package.
SCREENS = Path(__file__).resolve().parent.parent / "probes" / "screens"
KNOWN = "1.5.30"
WAIT = 10
TOUCH = "   touch alpha.txt"


def capture(name, *keys):
    look = json.loads((SCREENS / f"agy-{KNOWN}-menus" / f"{name}.json").read_text(encoding="utf-8"))
    for key in keys:
        look = look[key]
    return SimpleNamespace(rows=look["rows"], cursor=tuple(look["cursor"]), size=(look["columns"], look["height"]))


def step(name):
    return capture("04-before-after-timing", "steps", name)


def changed(look, old, *new):
    """The same screen with its last row `old` replaced."""
    at = len(look.rows) - 1 - look.rows[::-1].index(old)
    return SimpleNamespace(rows=[*look.rows[:at], *new, *look.rows[at + 1:]], cursor=look.cursor, size=look.size)


def with_text(look, text):
    """The same message box with a text in it, and the cursor behind the text."""
    x, y = look.cursor
    rows = list(look.rows)
    rows[y] = "> " + text
    return SimpleNamespace(rows=rows, cursor=(x + len(text), y), size=look.size)


BOX = step("busy_before_menu")
MENU = step("command_menu_open")
AFTER = step("right_after_1")
OTHER = changed(MENU, TOUCH, "   touch kite.txt")


class Terminal:
    """A tagged tmux pane that shows one screen. It knows the formats that the gate uses, and no other command."""

    def __init__(self, pid, tag):
        self.pid, self.tag = pid, tag
        self.program = "agy"
        self.keys = []
        self.steady = True
        self.looks = 0
        self.before_press = None  # runs once, between the last look and the key
        self.at_press = {}  # key -> what the program does then
        self.show(BOX)

    def show(self, look):
        self.look = look

    def variable(self, name):
        x, y = self.look.cursor
        self.looks += name == "history_size"
        known = {**dict.fromkeys(FIELDS, 1), "pane_pid": self.pid, "pane_dead": 0, "pane_in_mode": 0,
                 "pane_input_off": 0, "cursor_x": x, "cursor_y": y, "history_size": 0 if self.steady else self.looks,
                 "pane_width": self.look.size[0], "pane_height": self.look.size[1],
                 "pane_current_command": self.program, "@parlor_room_owner": self.tag}
        return str(known[name])

    @staticmethod
    def scan(text, at, stop):
        """The place of the first sign `stop` that is no part of an inner format and is not escaped."""
        depth = 0
        while at < len(text):
            if text.startswith("#{", at):
                depth, at = depth + 1, at + 2
            elif text[at] == "#":
                at += 2
            elif depth == 0 and text[at] == stop:
                return at
            else:
                depth -= text[at] == "}"
                at += 1
        raise AssertionError(f"no {stop} in {text}")

    def expand(self, text):
        out, at = "", 0
        while at < len(text):
            if text.startswith("#{", at):
                end = self.scan(text, at + 2, "}")
                out, at = out + self.value(text[at + 2:end]), end + 1
            elif text[at] == "#":
                out, at = out + text[at + 1], at + 2
            else:
                out, at = out + text[at], at + 1
        return out

    def value(self, body):
        if body.startswith("C/r:"):
            pattern = self.expand(body[4:])
            return str(next((at for at, row in enumerate(self.look.rows, 1) if re.search(pattern, row.rstrip())), 0))
        if body.startswith(("==:", "&&:")):
            comma = self.scan(body, 3, ",")
            left, right = self.expand(body[3:comma]), self.expand(body[comma + 1:])
            return str(int(left == right if body[0] == "=" else all(part not in ("", "0") for part in (left, right))))
        return self.variable(body)

    def call(self, command, *args, data=None, timeout=0.6):
        if command == "show-options":
            return self.tag.encode() + b"\n"
        if command == "display-message":
            return self.expand(args[-1]).encode() + b"\n"
        if command == "capture-pane":
            return ("\n".join(self.look.rows) + "\n").encode()
        if command != "if-shell":
            raise AssertionError(f"unexpected tmux command {command}")
        condition, yes, no = args[3:]
        key = re.fullmatch(r"send-keys (?:-l -t %1 ([1-9])|-t %1 (C-u)) ; display-message -p \w+", yes)
        if key is None and yes != "display-message -p stands":
            raise AssertionError(f"unexpected key: {yes}")
        if key and self.before_press is not None:
            happens, self.before_press = self.before_press, None
            happens()
        holds = self.expand(condition) not in ("", "0")
        if holds and key:
            typed = key[1] or key[2]
            self.keys.append(typed)
            self.at_press.get(typed, lambda: None)()
        return (yes if holds else no).split()[-1].encode() + b"\n"


@unittest.skipUnless(os.path.isdir("/proc/self") and os.geteuid(), "requires Linux and an unprivileged account")
class AnswerTests(unittest.TestCase):
    def setUp(self):
        self.server = os.geteuid() + 1
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.enterContext(patch("parlor_room.terminal_owner.foreground_in_pane", return_value=True))
        self.enterContext(patch("parlor_room.gemini_terminal.peer_uid", lambda channel: self.server))
        self.version = self.enterContext(patch("parlor_room.gemini_terminal.process_version", return_value=KNOWN))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="menu-", dir="/tmp"))).resolve()
        native = self.enterContext(contextlib.closing(socket.socket(socket.AF_UNIX)))
        native.bind(str(self.root / "native.sock"))
        self.transcript = self.root / "view.jsonl"
        self.transcript.touch()
        self.switch = self.root / "enable"
        self.fresh()

    def fresh(self, answers=True, wanted=None):
        """A new gate with its relay, in front of a message box."""
        self.switch.write_text("enabled\n")
        self.switch.chmod(0o600)
        pid, ticks, tag = os.getpid(), process_start(os.getpid()), secrets.token_hex(16)
        self.terminal = Terminal(pid, tag)
        self.gate = GeminiGate({
            "provider": "gemini", "owner_tag": tag, "owner_process": {"pid": pid, "start_ticks": ticks},
            "session_name": "rivet", "tmux_socket": str(self.root / "native.sock"),
            "gate_socket": str(self.root / "gate.sock"), "transcript": str(self.transcript),
            "input_lock": str(self.root / "input.lock"), "caller_uid": self.server, "pane": "%1",
            "automatic": {"pane_pid": pid, "pane_start_ticks": ticks, "enable_file": str(self.switch)}})
        self.gate.call = self.terminal.call
        self.gate.permissions = PermissionRelay(self.gate, wanted)
        if answers:
            menus = self.gate.menu_answers = MenuAnswers(self.gate, self.gate.permissions, SCREENS)
            menus.lock_seconds, menus.after_seconds = 0.05, 0.1

    def ask(self, kind, **more):
        """One request of the server through the handler of the gate."""
        near, far = socket.socketpair()
        with near, far:
            near.settimeout(WAIT)
            near.sendall(json.dumps({"id": secrets.token_hex(16), "type": kind, **more}).encode() + b"\n")
            GeminiHandler(far, "test", SimpleNamespace(gate=self.gate))
            far.close()
            with near.makefile("rb") as stream:
                return json.loads(stream.readline())

    def look(self, screen=None):
        """What the page is offered after one look at this screen."""
        if screen is not None:
            self.terminal.show(screen)
        before, asked = set(threading.enumerate()), self.version.call_count
        self.ask("status")
        started = set(threading.enumerate()) - before
        if started or self.version.call_count != asked:  # The first menu: the version is asked beside the look.
            for thread in started:
                thread.join(WAIT)
            self.ask("status")
        return self.ask("permission_list").get("permissions", [])

    def card(self, screen=MENU):
        self.look(BOX)
        entry, = self.look(screen)
        return entry

    def closed(self, entry):
        return self.ask("permission_list")["closed"].get(entry["id"])

    def answer(self, entry, choice="allow"):
        return self.ask("permission_answer", permission=entry["id"], choice=choice,
                        owner_generation=self.gate.generation)["result"]

    def send(self):
        info = self.transcript.stat()
        return self.ask("send", text="a new message", transcript=f"{info.st_dev}:{info.st_ino}",
                        owner_generation=self.gate.generation)

    def shows(self, screen):
        return lambda: self.terminal.show(screen)

    def test_an_answer_types_the_number_of_its_row_and_no_other_key(self):
        menus = {"command": ("agy Command", "Command", TOUCH, "1", "4"),
                 "create_file": ("agy Create file", "File", "beta.txt", "1", "2"),
                 "edit_file": ("agy Pending edit", "File", "gamma.txt", "1", "2"),
                 "outside_file": ("agy File access", "File", "note.txt", "1", "3")}
        for menu, (tool, part, text, allow, deny) in menus.items():
            for columns in ("120", "80"):
                for choice, number in (("allow", allow), ("deny", deny)):
                    with self.subTest(menu=menu, columns=columns, choice=choice):
                        self.fresh()
                        entry = self.card(capture("01-four-menus-widths", "menus", menu, columns))
                        self.assertEqual((entry["context"]["Tool"], [row["id"] for row in entry["choices"]]),
                                         (tool, ["allow", "deny"]))
                        self.assertIn(text, entry["context"][part])
                        self.terminal.at_press[number] = self.shows(AFTER)
                        self.assertEqual(self.answer(entry, choice), "applied")
                        self.assertEqual((self.terminal.keys, self.closed(entry)), ([number], "applied"))

    def test_a_screen_that_changed_gets_no_number(self):
        def program():
            self.terminal.program = "sh"

        moved = SimpleNamespace(rows=MENU.rows, cursor=(0, 24), size=MENU.size)
        smaller = SimpleNamespace(rows=MENU.rows, cursor=MENU.cursor, size=(120, 39))
        changes = {"another question": self.shows(OTHER), "the menu closed": self.shows(AFTER),
                   "the cursor moved": self.shows(moved), "another size": self.shows(smaller),
                   "a shell in front": program}
        for name, change in changes.items():
            for when in ("before the look", "between look and number"):
                if (name, when) == ("the cursor moved", "before the look"):
                    continue  # The cursor is compared with the last look, and the question is the same.
                with self.subTest(name, when=when):
                    self.fresh()
                    entry = self.card()
                    if when == "before the look":
                        change()
                    else:
                        self.terminal.before_press = change
                    self.assertEqual((self.answer(entry), self.terminal.keys), ("gone", []))
        self.fresh()
        entry = self.card()
        with self.gate.lock():  # A send is on its way.
            self.assertEqual((self.answer(entry), self.terminal.keys), ("gone", []))

    def test_the_program_checked_is_the_one_in_the_condition(self):
        entry = self.card()
        self.terminal.program = "gemini"
        with patch.object(self.gate, "program", side_effect=["gemini", "agy"]):
            self.assertEqual((self.answer(entry), self.terminal.keys), ("gone", []))

    def test_the_answer_look_counts_for_the_episode(self):
        entry = self.card()
        self.transcript.write_text("{}\n")
        self.assertEqual(self.answer(entry), "gone")
        self.assertEqual(self.look(OTHER), [])
        self.assertEqual(self.terminal.keys, [])

    def test_a_box_at_answer_time_starts_a_new_episode(self):
        entry = self.card()
        self.terminal.show(AFTER)
        self.assertEqual(self.answer(entry), "gone")
        new, = self.look(MENU)
        self.assertNotEqual(new["id"], entry["id"])
        self.assertEqual(self.terminal.keys, [])

    def test_an_unconfirmed_key_and_a_closed_menu_do_not_prove_an_answer(self):
        entry = self.card()

        def failed():
            self.terminal.show(AFTER)
            raise OSError("no reply from tmux")

        self.terminal.before_press = failed
        self.assertEqual((self.answer(entry), self.closed(entry)), ("uncertain", "uncertain"))
        self.assertEqual(self.terminal.keys, [])

    def test_turning_approvals_off_prevents_a_later_clear(self):
        wanted = [True]
        self.fresh(wanted=lambda: wanted[0])
        entry = self.card()
        self.terminal.at_press["1"] = self.shows(OTHER)
        self.assertEqual(self.answer(entry), "uncertain")
        wanted[0] = False
        self.look(with_text(AFTER, "1"))
        self.assertEqual(self.terminal.keys, ["1"])
        self.assertEqual(self.send().get("reason"), "draft")

    def test_a_changed_question_comes_as_a_new_card(self):
        entry = self.card()
        self.terminal.before_press = self.shows(OTHER)
        self.assertEqual(self.answer(entry), "gone")
        new, = self.look()
        self.assertNotEqual(new["id"], entry["id"])
        self.assertIn("kite.txt", new["context"]["Command"])

    def test_two_answers_give_one_number(self):
        entry = self.card()
        typed, go_on = threading.Event(), threading.Event()

        def slow():
            typed.set()
            go_on.wait(WAIT)
            self.terminal.show(AFTER)

        self.terminal.at_press["1"] = slow
        with ThreadPoolExecutor(1) as pool:
            first = pool.submit(self.answer, entry)
            try:
                self.assertTrue(typed.wait(WAIT))
                self.assertEqual(self.answer(entry, "deny"), "uncertain")
            finally:
                go_on.set()
            self.assertEqual(first.result(WAIT), "applied")
        self.assertEqual(self.answer(entry, "deny"), "uncertain")
        self.assertEqual(self.terminal.keys, ["1"])

    def test_turning_approvals_off_during_input_lock_wait_prevents_the_digit(self):
        wanted = [True]
        self.fresh(wanted=lambda: wanted[0])
        entry = self.card()
        hold = self.gate.menu_answers.hold

        def turn_off():
            held = hold()
            wanted[0] = False
            return held

        with patch.object(self.gate.menu_answers, "hold", side_effect=turn_off):
            self.assertEqual((self.answer(entry), self.terminal.keys), ("gone", []))

    def test_what_each_look_without_a_number_does(self):
        def grown():
            with self.transcript.open("a") as out:
                out.write("{}\n")

        def shaking():
            self.terminal.steady = False

        question = changed(MENU, "Run this command?", "Run that command?")
        # What happens, the word for the first card, and whether there is a card then.
        cases = {
            "the same menu": (lambda: None, None, True),
            "another menu": (self.shows(OTHER), "gone", True),
            "the same menu, and the record grew": (grown, "ended", False),
            "no menu": (self.shows(AFTER), "gone", False),
            "a screen that does not fit": (self.shows(question), "ended", False),
            "a look that is not steady": (shaking, "ended", False),
        }
        for name, (happens, word, there) in cases.items():
            with self.subTest(name):
                self.fresh()
                entry = self.card()
                happens()
                now = self.look()
                self.assertEqual((len(now), self.closed(entry)), (int(there), word))
                if there:
                    self.assertEqual(now[0]["id"] == entry["id"], word is None)
                if happens is grown:
                    self.assertEqual(self.look(OTHER), [], "no card until the episode ends")
                self.terminal.steady = True
                self.assertNotEqual(self.card()["id"], entry["id"], "a new episode has a new card")
                self.assertEqual(self.terminal.keys, [])

    def test_what_each_look_after_a_number_does(self):
        digit, more = with_text(AFTER, "1"), with_text(AFTER, "1 and more")

        def typed_at_once(replacement):
            def replace():
                self.terminal.show(digit)
                self.terminal.before_press = self.shows(replacement)
            return replace

        # What the terminal does at the number; the word of the answer and of the closed card, the keys, and whether the
        # next send is refused because of the digit.
        cases = {
            "the box as it was": (self.shows(AFTER), "applied", "applied", ["1"], False),
            "the digit alone in the box": (self.shows(digit), "gone", "gone", ["1", "C-u"], False),
            "another text in the box": (self.shows(more), "uncertain", "uncertain", ["1"], True),
            "the draft grows before clearing": (typed_at_once(more), "uncertain", "uncertain", ["1"], True),
            "the digit is replaced before clearing": (
                typed_at_once(with_text(AFTER, "x")), "uncertain", "uncertain", ["1"], True),
        }
        for name, (happens, word, closed, keys, draft) in cases.items():
            with self.subTest(name):
                self.fresh()
                entry = self.card()
                self.terminal.at_press = {"1": happens, "C-u": self.shows(AFTER)}
                self.assertEqual((self.answer(entry), self.closed(entry)), (word, closed))
                self.assertEqual(self.terminal.keys, keys)
                if draft:
                    self.assertEqual({**self.send(), "id": None}, {"id": None, "accepted": False, "reason": "draft"})
                    self.look()
                    self.assertEqual(self.send().get("reason"), "draft")
                self.terminal.show(AFTER)
                self.assertIsNotNone(self.gate.verify_submission(), "an empty box takes a message")
                self.assertEqual(self.terminal.keys, keys)
                self.assertNotEqual(self.card()["id"], entry["id"])

    def test_a_menu_after_a_number_has_no_card_until_a_look_shows_the_box(self):
        digit = with_text(AFTER, "1")
        for name, screen in (("the same menu", MENU), ("another menu", OTHER)):
            for box, word, keys in ((AFTER, "uncertain", ["1"]), (digit, "gone", ["1", "C-u"])):
                with self.subTest(name, box=box.rows[box.cursor[1]]):
                    self.fresh()
                    entry = self.card()
                    self.terminal.at_press = {"1": self.shows(screen), "C-u": self.shows(AFTER)}
                    self.assertEqual(self.answer(entry), "uncertain")
                    for again in (screen, OTHER, MENU):
                        self.assertEqual(self.look(again), [])
                    self.assertEqual(self.answer(entry), "uncertain")
                    self.assertEqual(self.terminal.keys, ["1"])
                    self.assertEqual(self.look(box), [])
                    self.assertEqual((self.closed(entry), self.terminal.keys), (word, keys))
                    self.assertEqual(len(self.look(OTHER)), 1)

    def test_a_new_draft_after_the_empty_box_was_seen_can_take_a_send(self):
        entry = self.card()
        self.terminal.at_press["1"] = self.shows(AFTER)
        self.assertEqual(self.answer(entry), "applied")
        self.terminal.show(with_text(AFTER, "new draft"))
        self.assertIsNotNone(self.gate.verify_submission())

    def test_only_a_listed_row_with_this_digit_is_pressed(self):
        self.terminal.show(MENU)
        self.gate.inspect()
        state, size = (self.gate.pane_fields(), self.gate.generation, "agy"), self.gate.pane_size()
        header = len(MENU.rows) - 1 - MENU.rows[::-1].index("Command")
        first = MENU.rows.index("> 1. Yes, run command")

        def press(place, number):
            return self.gate.press_number(state, size, (header,), place, number, time.monotonic() + WAIT)

        for place, number in ((first + 1, "2"), (first + 2, "3"), (first, "4"), (first + 3, "1"), (header, "1"),
                              (len(MENU.rows), "1"), (first, "0"), (first, "11"), (first, ""), (first, "Enter"),
                              (first, "1 Enter"), (first, 1), (first, None)):
            with self.subTest(place=place, number=number):
                self.assertEqual((press(place, number), self.terminal.keys), ("stale", []))
        self.assertEqual((press(first + 3, "4"), self.terminal.keys), ("pressed", ["4"]))

    def test_no_request_where_the_limits_do_not_hold(self):
        def off():
            self.switch.unlink()

        def gemini():
            self.terminal.program = "gemini"

        # Three parts with dots between them, made here.
        hidden = ".".join(("eyJ" + "x" * 20, "eyJ" + "x" * 20, "x" * 43))
        prefix = "glpat" + "-" + "x" * 20
        hidden_label = SimpleNamespace(
            rows=[row.replace("'touch'", f"'{prefix}'") for row in MENU.rows], cursor=MENU.cursor, size=MENU.size)
        cases = {
            "a version without a list": {"version": "1.6.4"},
            "no answer about the version": {"version": None},
            "the other program": {"before": gemini},
            "the messages are off": {"before": off},
            "the owner has it off": {"wanted": lambda: False},
            "nobody turned the answers on": {"answers": False},
            "a sign that tmux reads": {"screen": changed(MENU, TOUCH, "   echo #(touch kite.txt)")},
            "a text that the page may not show": {"screen": changed(MENU, TOUCH, "   echo " + hidden)},
            "a label with masked text": {"screen": hidden_label},
            "no message box was seen": {"box": False},
        }
        for name, case in cases.items():
            with self.subTest(name):
                self.version.return_value = case.get("version", KNOWN)
                self.fresh(answers=case.get("answers", True), wanted=case.get("wanted"))
                if case.get("box", True):
                    self.look(BOX)
                case.get("before", lambda: None)()
                self.assertEqual(self.look(case.get("screen", MENU)), [])
                self.assertEqual(self.look(), [])
                self.assertNotIn("permissions", self.ask("status"))
                self.assertEqual(self.terminal.keys, [])


@unittest.skipUnless(os.path.isdir("/proc/self") and os.geteuid(), "requires Linux and an unprivileged account")
class RealProgramTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="menu-", dir="/tmp"))).resolve()

    def until(self, done, what):
        deadline = time.monotonic() + 20
        while not done():
            self.assertLess(time.monotonic(), deadline, what)
            time.sleep(0.02)

    def test_the_version_comes_from_the_file_of_the_running_process(self):
        # The interpreter has this name in the process, and the script has the name of the program.
        python, script = self.root / "python3", self.root / "agy"
        python.symlink_to(os.path.realpath(sys.executable))
        script.write_text("import sys, time\nprint('1.5.30' if '--version' in sys.argv else 'ready', flush=True)\n"
                          "time.sleep(0 if '--version' in sys.argv else 60)\n")
        time.sleep(1.5)  # The start of the system is known in whole seconds.
        with subprocess.Popen([python, script], stdout=subprocess.PIPE) as process:
            try:
                self.assertEqual(process.stdout.readline(), b"ready\n")
                ticks = process_start(process.pid)
                self.assertEqual(process_version(process.pid, ticks, os.geteuid()), KNOWN)
                self.assertIsNone(process_version(process.pid, ticks + 1, os.geteuid()), "another process")
                time.sleep(1.5)
                script.touch()
                self.assertIsNone(process_version(process.pid, ticks, os.geteuid()), "a newer file")
            finally:
                process.kill()

    def real_pane(self, columns, height):
        program, script, typed = self.root / "agy", self.root / "menu.py", self.root / "typed"
        screen = self.root / "screen"
        screen.touch()
        program.symlink_to(os.path.realpath(sys.executable))
        script.write_text(
            "import os, select, tty\nfrom pathlib import Path\ntty.setraw(0)\n"
            "previous = b''\n"
            f"with open({str(typed)!r}, 'ab', buffering=0) as out:\n"
            "    while True:\n"
            f"        shown = Path({str(screen)!r}).read_bytes()\n"
            "        if shown != previous:\n"
            "            os.write(1, shown)\n"
            "            previous = shown\n"
            "        if select.select([0], [], [], 0.01)[0]:\n"
            "            out.write(os.read(0, 1))\n")

        def tmux(*args, check=True):
            return subprocess.run(["/usr/bin/tmux", "-S", str(self.root / "tmux.sock"), "-f", "/dev/null", *args],
                                  capture_output=True, text=True, timeout=5, check=check).stdout.rstrip("\n")

        tmux("new-session", "-d", "-s", "desk", "-x", str(columns), "-y", str(height), str(program), str(script))
        self.addCleanup(tmux, "kill-server", check=False)
        tag = secrets.token_hex(16)
        tmux("set-option", "-s", "@parlor_room_owner", tag)
        pane, pid = tmux("list-panes", "-t", "desk", "-F", "#{pane_id} #{pane_pid}").split()
        self.until(typed.exists, "the program did not start")
        switch = self.root / "enable"
        switch.write_text("enabled\n")
        switch.chmod(0o600)
        ticks = process_start(int(pid))
        gate = GeminiGate({
            "provider": "gemini", "owner_tag": tag, "owner_process": {"pid": int(pid), "start_ticks": ticks},
            "tmux_socket": str(self.root / "tmux.sock"), "gate_socket": str(self.root / "gate.sock"),
            "transcript": str(self.root / "view.jsonl"), "input_lock": str(self.root / "input.lock"),
            "caller_uid": os.geteuid() + 1, "pane": pane,
            "automatic": {"pane_pid": int(pid), "pane_start_ticks": ticks, "enable_file": str(switch)}})
        def paint(rows, cursor):
            x, y = cursor
            frame = "\x1b[2J\x1b[H" + "\r\n".join(rows) + f"\x1b[{y + 1};{x + 1}H"
            pending = screen.with_suffix(".next")
            pending.write_text(frame, encoding="utf-8")
            pending.replace(screen)
            self.until(lambda: (tmux("capture-pane", "-p", "-t", pane).splitlines()[:len(rows)],
                                tmux("display-message", "-p", "-t", pane, "#{cursor_x}:#{cursor_y}"))
                       == (rows, f"{x}:{y}"), "the screen did not come")

        return gate, typed, paint

    @unittest.skipUnless(os.path.exists("/usr/bin/tmux"), "requires tmux")
    def test_a_real_tmux_compares_the_rows_and_types_one_digit(self):
        rows = [r"""   printf 'a.b [c] (d, e} {f | g $h \ ^i *j k+ l? m; n: 50% ~ "o"'""", "", "> 1. Yes, run command", "  4. No, cancel"]
        gate, typed, paint = self.real_pane(100, 12)
        paint(rows, (0, 3))
        gate.inspect()
        self.assertIsNotNone(gate.look)
        self.assertEqual((gate.look[1][:4], gate.pane_size()[0]), (rows, 100))
        state, size = (gate.pane_fields(), gate.generation, "agy"), gate.pane_size()

        def press():
            return gate.press_number(state, size, (0,), 2, "1", time.monotonic() + WAIT)

        self.assertTrue(gate.menu_stands(state, size, (0, 2, 3)))
        look = gate.look
        for old, new in ((".", "x"), ("[c]", "c"), ("}", ")")):
            with self.subTest(changed=old):
                gate.look = (look[0], [look[1][0].replace(old, new), *look[1][1:]], *look[2:])
                self.assertFalse(gate.menu_stands(state, size, (0, 2, 3)))
                self.assertEqual(press(), "stale")
        gate.look = look
        self.assertEqual(press(), "pressed")
        self.until(typed.read_bytes, "the digit did not come")
        time.sleep(0.2)
        self.assertEqual(typed.read_bytes(), b"1")

    @unittest.skipUnless(os.path.exists("/usr/bin/tmux"), "requires tmux")
    def test_a_real_tmux_guards_the_menu_after_a_decline(self):
        gate, typed, paint = self.real_pane(120, 140)
        menus = MenuAnswers(gate, PermissionRelay(gate, None), SCREENS)
        menus.after_seconds = 0
        menus.asked = gate.owner_pid, gate.owner_ticks
        menus.version, menus.menus = KNOWN, load_menus(KNOWN, SCREENS)

        def after_decline(screen, header):
            return [header, "  ⎿  User declined the tool call", *screen.rows[2:]]

        command = after_decline(MENU, "Command")
        create = after_decline(capture("01-four-menus-widths", "menus", "create_file", "120"), "Create file")
        at = command.index(TOUCH)
        taller = [*command[:at - 5], *command[at - 4:at], "   touch kite.txt", *command[at:]]
        long_rows = [*command[:at], *(f"   {n:03} " + "x" * 110 for n in range(100)), *command[at:]]
        cases = (
            ("command allow", command, None, "allow", b"1"),
            ("command deny", command, None, "deny", b"4"),
            ("file allow", create, None, "allow", b"1"),
            ("file deny", create, None, "deny", b"2"),
            ("question repeated", [*command[:2], "Run this command?", *command[3:]], None, None, b""),
            ("number repeated", [*command[:2], command[at + 4], *command[3:]], None, None, b""),
            ("rule repeated", [*command[:2], command[at - 3], *command[3:]], None, None, b""),
            ("header alone", ["Command"], None, None, b""),
            ("header out of place", [*command[:at - 4], "", *command[at - 3:]], None, None, b""),
            ("condition too large", long_rows, None, None, b""),
            ("text changes", command, [*command[:at], "   touch kite.txt", *command[at + 1:]], "allow", b""),
            ("menu grows", command, taller, "allow", b""),
            ("menu shrinks", taller, command, "allow", b""),
        )
        call = gate.call

        def replace_before_number(command, *args, **kwargs):
            if command == "if-shell" and args[4].startswith("send-keys"):
                paint(replacement, cursor)
            return call(command, *args, **kwargs)

        for name, rows, replacement, choice, digit in cases:
            with self.subTest(name):
                menus.begin("")
                typed.write_bytes(b"")
                cursor = (0, len(rows) - 1)
                paint(rows, cursor)
                gate.inspect()
                shown = menus.shown()
                self.assertEqual(shown is not None and menus.pressable(shown), choice is not None)
                if choice is not None:
                    send = call if replacement is None else replace_before_number
                    with patch.object(gate, "call", send):
                        result = menus.press(f"{menus.episode}:{shown.name}", choice)
                    self.assertEqual(result, "uncertain" if digit else "gone")
                if digit:
                    self.until(typed.read_bytes, "the digit did not come")
                self.assertEqual(typed.read_bytes(), digit)


if __name__ == "__main__":
    unittest.main()
