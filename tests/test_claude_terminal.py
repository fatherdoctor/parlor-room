"""The synthetic Claude terminal fixture, shared gate setup, and core Claude gate tests.

Additional Claude gate tests live in tests/test_claude_terminal_more.py so each file stays at 600 working lines
or fewer.
"""

import json
import os
import re
import secrets
import socket
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from parlor_room.claude_terminal import ClaudeGate
from parlor_room.terminal_gate import AgentEnded, DeliveryUnconfirmed, FIELDS
from parlor_room.transcript import process_start


COMPOSER = {"cursor_x": 2, "empty_rows": ["> "], "above": ["────"], "below": ["────"],
            "band": [-1, 2], "modal_markers": ["Do you want to proceed?"]}
INTERRUPT = "[Request interrupted by user]"

# The questions of Claude Code 2.1.356 that Stop answers with no, as the trial drew them at 120 and 44 columns
# (docs/designs/stop-a-turn.md, section 6), with invented text: the word of `classify_terminal`, and the screen as
# `(rows, cursor)`. The cursor stands on the sign of the chosen row.
WIDE, NARROW, DOTS = "─" * 120, "─" * 44, "╌" * 44


def asked(word, cursor_x, *bottom):
    rows = ["  Rivet asked for a file.", "", *bottom]
    cursor_y = next(at for at, row in enumerate(rows) if row[cursor_x:cursor_x + 1] == "❯")
    return word, (rows, (cursor_x, cursor_y))


def chosen(screen, number):
    """The same question with the choice `number` chosen, as after the arrow keys."""
    rows, (cursor_x, cursor_y) = screen
    rows = list(rows)
    at = next(at for at, row in enumerate(rows)
              if row[cursor_x + 2:].startswith(f"{number}. ") and not row[:cursor_x].strip())
    rows[cursor_y] = rows[cursor_y].replace("❯", " ", 1)
    rows[at] = rows[at][:cursor_x] + "❯" + rows[at][cursor_x + 1:]
    return rows, (cursor_x, at)


QUESTIONS = {
    "a command": asked(
        "dialog", 1, WIDE, " Bash command", "", "   touch chosen.txt", "   Make an empty file", "",
        " Do you want to proceed?", " ❯ 1. Yes", "   2. Yes, and don't ask again for: touch *", "   3. No", "",
        " tab to amend · esc to cancel"),
    "a new file": asked(
        "busy", 1, NARROW, " Create file", " chosen.txt", "", DOTS, "  1 blue", DOTS, "",
        " Do you want to create chosen.txt?", " ❯ 1. Yes", "   2. Yes, and switch to accept edits",
        "      (auto-approve file edits and common", "      file commands) for this session", "      (shift+tab)",
        "   3. No", "", " tab to amend · esc to cancel"),
    "a tool of a connector": asked(
        "dialog", 1, WIDE, " Tool use", "", '   notes - list_notes(folder: "desk") (MCP)', "   List the notes", "",
        " Do you want to proceed?", " ❯ 1. Yes", "   2. Yes, and don't ask again for notes - list_notes commands",
        "   3. No", "", " tab to amend · esc to cancel"),
    "a web page": asked(
        "busy", 1, NARROW, " example.com", "", DOTS, " url: https://example.com/", " prompt: Title?", DOTS, "",
        " Do you want to allow Claude to fetch this", " content?", " ❯ 1. Yes",
        "   2. Yes, and don't ask again for", "      example.com", "   3. No, and tell Claude what to do",
        "      differently", "", " enter to confirm · esc to cancel"),
    "a question of the agent": asked(
        "busy", 2, NARROW, "  Ask · Color", "", "  Blue or green?", "  ❯ 1. Blue", "       The first",
        "    2. Green", "       The second", "    3. Type something else", "",
        "  enter to select · esc to cancel"),
    "a question of the agent, at 120 columns": asked(
        "busy", 2, WIDE, "  Ask · Color", "", "  Blue or green?", "  ❯ 1. Blue", "       The first",
        "    2. Green", "       The second", "    3. Type something else", "",
        "  ↑/↓ to navigate · enter to select · esc to cancel"),
}
# Screens with a list and the same last row that are no such question. The trial did not capture these two; they
# are built from the rule: no row "Do you want to", and no turn.
MODEL_MENU = ([NARROW, " Select model", " Switch between models for this session.", "", " ❯ 1. Default",
               "   2. Smaller and faster", "", " enter to confirm · esc to cancel"], (1, 4))
TRUST = ([NARROW, " Accessing workspace:", "", " Claude Code may read and change the files here.",
          " Do you trust the files in this folder?", " ❯ 1. Yes, proceed", "   2. No, exit", "",
          " enter to confirm · esc to cancel"], (1, 5))
# Another menu that a person opened, with the key row of the agent's own question.
OTHER_MENU = ([NARROW, " Pick a theme", "", " ❯ 1. Dark · the default", "   2. Light", "",
               " enter to select · esc to cancel"], (1, 3))
# A reply that quotes a question, over a turn at work with the cursor in the empty box.
QUOTED_QUESTION = ([" Do you want to proceed?", " ❯ 1. Yes", "   2. No", "", " tab to amend · esc to cancel",
                    "✶ Pondering… (esc to interrupt)", "", "────", "> ", "────", "  ? for shortcuts"], (2, 8))


class FakeTerminal:
    """A synthetic tagged tmux pane in front of a synthetic Claude transcript."""

    def __init__(self, pid, tag, transcript):
        self.pid, self.tag, self.transcript = pid, tag, transcript
        self.pane_id = "%1"
        self.dead = False
        self.width = 4
        self.history = 0
        self.above_line = None
        self.status_line = "Ready"
        self.draft = ""
        self.suggestion = ""   # dim text in the empty composer
        self.dialog = False
        self.stale = False
        self.buffer = None
        self.pasted = []
        self.typed = ""           # pasted, with no Enter yet
        self.entered = []         # the text of each Enter
        self.panes = None
        self.program = "claude"   # the program in front of the pane
        self.silent = False       # tmux does not answer
        self.before_paste = None  # runs between the last look and the paste
        self.after_paste = None   # runs between the paste and the look before Enter
        self.before_enter = None  # runs between that look and Enter
        self.rows = None          # another screen than the composer, with `cursor` as (x, y)
        self.cursor = None
        self.keys = []            # each Escape and Ctrl+U that reached the pane
        self.before_escape = None  # runs between the look and Escape
        self.on_escape = None     # what the program does with Escape
        self.before_clear = None  # runs between the second look and Ctrl+U

    def record(self, text, uuid=None):
        row = {"type": "user", "uuid": uuid or secrets.token_hex(8) + "-0000",
               "timestamp": datetime.now(timezone.utc).isoformat(),
               "message": {"role": "user", "content": text}}
        with self.transcript.open("a", encoding="utf-8") as out:
            out.write(json.dumps(row) + "\n")

    def finish_turn(self):
        self.status_line = "Ready"
        self.above_line = None

    def screen(self):
        if self.rows is not None:
            return list(self.rows)
        rule = "─" * self.width
        middle = "Do you want to proceed?" if self.dialog else rule
        shown = self.draft or (f"\x1b[2m{self.suggestion}\x1b[0m" if self.suggestion else "")
        rows = [rule, "> " + shown, middle, self.status_line]
        if self.above_line is not None:
            rows.insert(0, self.above_line)
        return rows

    def values(self):
        values = dict.fromkeys(FIELDS, 0)
        cursor = self.cursor or (2 + len(self.draft), 2 if self.above_line is not None else 1)
        values.update(pane_pid=self.pid, pane_dead=1 if self.dead else 0,
                      session_attached=1, server_sessions=1, session_windows=1,
                      window_panes=1, history_size=self.history, cursor_x=cursor[0], cursor_y=cursor[1])
        return values

    def marker(self):
        values = self.values()
        return ":".join(str(values[name]) for name in FIELDS)

    def condition_holds(self, condition):
        """What tmux answers to the condition of `if-shell -F`: the pane fields and the program that it names
        are the present ones, and the owner tag is this server's."""
        found = re.fullmatch(r"#\{&&:#\{==:([^,]*),([^,{}]*)\},#\{==:#\{@parlor_room_owner\},([a-f0-9]*)\}\}",
                             condition)
        if not found:
            return False
        values = {**self.values(), "pane_current_command": self.program}
        shown = re.sub(r"#\{(\w+)\}", lambda name: str(values[name[1]]), found[1])
        return shown == found[2] and found[3] == self.tag

    def call(self, command, *args, data=None, timeout=0.6):
        if self.silent:
            raise subprocess.TimeoutExpired("tmux", timeout)
        if command == "show-options":
            return (self.tag + "\n").encode()
        if command == "list-panes":
            rows = self.panes if self.panes is not None else [
                f"{self.pane_id}\t{self.pid}\t{1 if self.dead else 0}\tclaude-desk\tclaude-01\tclaude"
            ]
            return ("\n".join(rows) + "\n").encode()
        if command == "display-message":
            if "-t" in args and args[args.index("-t") + 1] != self.pane_id:
                raise OSError("can't find pane")
            if args[-1] == "#{pane_current_command}":
                return (self.program + "\n").encode()
            return (self.marker() + "\n").encode()
        if command == "capture-pane":
            if "-t" in args and args[args.index("-t") + 1] != self.pane_id:
                raise OSError("can't find pane")
            text = "\n".join(self.screen()) + "\n"
            # Only -e gives the attributes, as in the real tmux.
            return (text if "-e" in args else re.sub(r"\x1b\[[0-9;]*m", "", text)).encode()
        if command == "load-buffer":
            self.buffer = data
            return b""
        if command == "delete-buffer":
            return b""
        if command == "if-shell":
            submit = args[4]
            pastes = "paste-buffer" in submit
            key = re.match(rf"send-keys -t {self.pane_id} (\S+) ; display-message -p \w+$", submit)
            key = key[1] if key else None
            if pastes == (key is not None) or key not in (None, "Enter", "Escape", "C-u"):
                raise AssertionError("unexpected terminal input")
            before = (self.before_paste if pastes else
                      {"Enter": self.before_enter, "Escape": self.before_escape, "C-u": self.before_clear}[key])
            if before is not None:
                before()
            if self.silent:
                raise subprocess.TimeoutExpired("tmux", timeout)
            if self.stale or ":#{pane_current_command}," not in args[3] or not self.condition_holds(args[3]):
                return b"stale\n"
            if key == "Escape":
                self.keys.append(key)
                if self.on_escape is not None:
                    self.on_escape()
                return b"pressed\n"
            if key == "C-u":
                self.keys.append(key)
                self.draft = ""
                return b"cleared\n"
            if pastes:
                self.typed = self.buffer.decode()
                self.pasted.append(self.typed)
                if self.after_paste is not None:
                    self.after_paste()
                return b"pasted\n"
            self.entered.append(self.typed)
            self.record(self.typed)
            self.typed = ""
            self.status_line = "Working"
            return b"sent\n"
        raise AssertionError(f"unexpected tmux command {command}")


class ClaudeGateFixture:
    def setUp(self):
        self.enterContext(patch("parlor_room.terminal_owner.foreground_in_pane", return_value=True))
        directory = tempfile.TemporaryDirectory(prefix="parlor-room-claude-test-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.native = socket.socket(socket.AF_UNIX)
        self.addCleanup(self.native.close)
        self.native.bind(str(self.root / "native.sock"))
        self.transcript = self.root / "view.jsonl"
        self.transcript.touch()
        self.switch = self.root / "enable"
        self.switch.write_text("enabled\n")
        self.switch.chmod(0o600)
        self.tag = secrets.token_hex(16)
        pid = os.getpid()
        self.terminal = FakeTerminal(pid, self.tag, self.transcript)
        self.gate = self.make_gate()

    def config(self, queues=False, stop=True, provider="claude", profiles=None, **extra):
        pid = os.getpid()
        ticks = process_start(pid)
        automatic = {
            "pane_pid": pid, "pane_start_ticks": ticks, "enable_file": str(self.switch),
            "queues_while_busy": queues,
        }
        if profiles is not None:
            automatic["profiles"] = profiles
        if stop:
            automatic["stop"] = {"interrupt_prefixes": [INTERRUPT[:-1]]}
        return {"provider": provider, "owner_tag": self.tag,
                "owner_process": {"pid": pid, "start_ticks": ticks},
                "tmux_socket": str(self.root / "native.sock"), "gate_socket": str(self.root / "bridge.sock"),
                "transcript": str(self.transcript), "input_lock": str(self.root / "input.lock"),
                "caller_uid": os.geteuid(), "pane": "%1", "automatic": automatic, **extra}

    def make_gate(self, **options):
        gate = ClaudeGate(self.config(**options))
        gate.call = self.terminal.call
        return gate

    def identity(self):
        info = self.transcript.stat()
        return f"{info.st_dev}:{info.st_ino}"

    def send(self, text):
        return self.gate.send({"type": "send", "text": text, "transcript": self.identity(),
                               "owner_generation": self.gate.generation}, os.geteuid())

    def start_turn(self, uuid="turn-0001-aaaa"):
        self.terminal.record("an earlier prompt", "turn-0000-aaaa")
        self.terminal.record(INTERRUPT)
        self.terminal.record("the current prompt", uuid)
        self.terminal.status_line = "Working"
        return uuid

    def rows(self):
        return [json.loads(line) for line in self.transcript.read_text().splitlines()]


@unittest.skipIf(os.geteuid() == 0, "the owner gate must run without root")
class ClaudeGateTests(ClaudeGateFixture, unittest.TestCase):
    def test_registration_needs_claude_and_valid_stop_config(self):
        with self.assertRaises(ValueError):
            ClaudeGate(self.config(provider="gemini"))
        bad_stop = self.config()
        bad_stop["automatic"]["stop"] = {"interrupt_prefixes": [""]}
        with self.assertRaises(ValueError):
            ClaudeGate(bad_stop)
        quiet = ClaudeGate(self.config(queues=False, stop=False))
        self.assertEqual(quiet.controls(), {"send": True, "queue": False, "stop": False, "edit": False,
                                            "delete": False, "run": False, "steer": False})

    def test_one_literal_send_with_receipt(self):
        self.assertTrue(self.send("check ; literal $value"))
        self.assertEqual(self.terminal.pasted, ["check ; literal $value"])
        self.assertEqual([row["message"]["content"] for row in self.rows()], ["check ; literal $value"])
        self.assertNotIn("queued", self.gate.status())

    # A text of several lines

    SEVERAL = (
        ("two lines", "one\ntwo"),
        ("forty lines", "\n".join(f"line {number}" for number in range(40))),
        ("a blank line in the middle", "one\n\ntwo"),
        ("spaces at the end of a line", "one  \ntwo \nthree"),
        ("a tab", "one\ttwo"),
        ("command signs on later lines", "one\n/help\n!ls\n# note\n@file"),
        ("a blank first line", "\none\ntwo"),
    )
    MARKS = '<pasted_content id="{0}">\n{1}\n</pasted_content id="{0}">'

    def fresh(self):
        self.terminal = FakeTerminal(os.getpid(), self.tag, self.transcript)
        self.gate = self.make_gate()
        self.transcript.write_text("")

    def test_a_text_of_several_lines_is_one_paste_one_enter_and_one_record(self):
        for name, text in (*self.SEVERAL, ("CR LF from the page", "one\r\ntwo\r\n")):
            with self.subTest(name):
                self.fresh()
                typed = text.replace("\r\n", "\n").replace("\t", "    ")
                self.assertTrue(self.send(text))
                self.assertEqual((self.terminal.pasted, self.terminal.entered), ([typed], [typed]))
                self.assertEqual([row["message"]["content"] for row in self.rows()], [typed])

    def test_no_text_holds_escape_or_the_end_mark_of_a_paste(self):
        end_mark = "[201~"
        for text in (f"one\n\x1b{end_mark}two", f"one\x1b{end_mark}", f"one\n\u009b{end_mark[1:]}two", "one\rtwo",
                     "one\n\x03two"):
            with self.subTest(text=ascii(text)):
                self.assertFalse(self.send(text))
        self.assertEqual((self.terminal.pasted, self.terminal.entered, self.rows()), ([], [], []))

    def test_the_receipt_of_several_lines_is_the_record_of_that_text(self):
        text = "one  \n\n\ttwo three\nfour"
        long = "\n".join(f"line {number}  " for number in range(40))
        marks = self.MARKS
        for name, sent, recorded, matches in (
                # The paste of "one\ntwo" has the same record, so it does not prove the text with the marks.
                ("the paste of the text inside the marks", marks.format("a1", "one\ntwo"), lambda typed: typed, False),
                ("a text with marks of its own, in the marks of its paste", marks.format("a1", "one\ntwo"),
                 lambda typed: marks.format("b2", typed), True),
                ("the paste of a text with marks of its own", "one\ntwo",
                 lambda typed: marks.format("b2", marks.format("a1", typed)), False),
                ("as it was typed", text, lambda typed: typed, True),
                # Other blanks can be another message, so these are not sure.
                ("the ends of the lines cut", text,
                 lambda typed: "\n".join(line.rstrip(" ") for line in typed.split("\n")), False),
                ("spaces are recorded as a tab", text, lambda typed: typed.replace("    ", "\t"), False),
                ("another indent", "one\n    two", lambda typed: "one\n  two", False),
                ("a carriage return for each line feed", text, lambda typed: typed.replace("\n", "\r"), True),
                ("a long text that the box showed as pasted text", long, lambda typed: marks.format("a1", typed), True),
                ("a line is missing", text, lambda typed: typed.replace("\nfour", ""), False),
                ("the blank line is missing", text, lambda typed: typed.replace("\n\n", "\n"), False),
                ("only the first line", text, lambda typed: typed.split("\n")[0], False),
                ("another text", text, lambda typed: typed.replace("four", "five"), False)):
            with self.subTest(name):
                self.fresh()
                write = self.terminal.record
                self.terminal.record = lambda typed, uuid=None: write(recorded(typed), uuid)
                self.gate.send_seconds = 0.5
                if matches:
                    self.assertTrue(self.send(sent))
                else:
                    # It is typed, and nobody knows: never "sent".
                    with self.assertRaises(DeliveryUnconfirmed):
                        self.send(sent)
                self.assertEqual(self.terminal.entered, [sent.replace("\t", "    ")])

    def test_several_lines_sent_during_a_turn_are_confirmed_by_the_queue_in_the_record(self):
        self.start_turn()
        text = "one\n\ntwo  \n/three"

        def queue(typed, uuid=None):
            row = {"type": "queue-operation", "operation": "enqueue", "timestamp": datetime.now(timezone.utc).isoformat(),
                   "content": self.MARKS.format("a1", typed)}
            with self.transcript.open("a", encoding="utf-8") as out:
                out.write(json.dumps(row) + "\n")

        self.terminal.record = queue
        self.assertTrue(self.send(text))
        self.assertEqual((self.terminal.pasted, self.terminal.entered), ([text], [text]))

    def test_several_lines_get_no_enter_when_the_program_ends_after_the_paste(self):
        self.terminal.after_paste = lambda: setattr(self.terminal, "program", "vim")
        with redirect_stderr(StringIO()), self.assertRaises(AgentEnded):
            self.send("one\ntwo")
        self.assertEqual((self.terminal.pasted, self.terminal.entered, self.rows()), (["one\ntwo"], [], []))

    def test_a_send_names_the_file_that_is_there(self):
        # The rule for a file that exists is the one of before: its own device and inode, and no other word.
        other = self.root / "other.jsonl"
        other.touch()
        info = other.stat()
        for named in ("new", f"{info.st_dev}:{info.st_ino}", "", None):
            with self.subTest(named=named):
                self.assertFalse(self.gate.send({"type": "send", "text": "Hello, Rivet", "transcript": named,
                                                 "owner_generation": self.gate.generation}, os.geteuid()))
        self.assertEqual((self.terminal.pasted, self.rows()), ([], []))
        self.assertTrue(self.send("Hello, Rivet"))
        # A file that is gone is not a new conversation for a page that showed the old one.
        gone = self.identity()
        self.transcript.unlink()
        self.assertFalse(self.gate.send({"type": "send", "text": "Hello, Moss", "transcript": gone,
                                         "owner_generation": self.gate.generation}, os.geteuid()))
        self.assertEqual(self.terminal.pasted, ["Hello, Rivet"])

    def test_busy_spinner_and_markers_allow_send(self):
        turn = self.start_turn()
        for label, setup in (
            ("status_word", lambda t: setattr(t, "status_line", "Working")),
            ("spinner_below", lambda t: setattr(t, "status_line", "⠋ Thinking...")),
            ("spinner_above", lambda t: (setattr(t, "status_line", "Ready"), setattr(t, "above_line", "✳ Churning…"))),
            ("interrupt_hint", lambda t: setattr(t, "status_line", "esc to interrupt")),
            ("compacting", lambda t: setattr(t, "status_line", "Compacting conversation")),
        ):
            with self.subTest(label=label):
                self.terminal.above_line = None
                self.terminal.status_line = "Ready"
                setup(self.terminal)
                status = self.gate.status()
                self.assertEqual((status["reason"], status["phase"], status["turn"]), ("busy", "busy", turn))
                self.assertTrue(status["ready"])
        self.assertTrue(self.send("during work"))
        self.assertEqual(self.terminal.pasted, ["during work"])

    def test_moving_screen_does_not_change_the_paste_guard(self):
        original = self.gate.call
        conditions = []

        def move(command, *args, **kwargs):
            # Scrolling output in a busy turn moves history_size, while the cursor stays on the composer.
            self.terminal.history += 1
            if command == "if-shell":
                conditions.append((args[3], args[4]))
                self.assertNotIn("history_size", args[3])
                self.assertIn("pane_pid", args[3])
                if "paste-buffer" in args[4]:
                    self.assertIn("cursor_x", args[3])
                    self.assertIn("cursor_y", args[3])
                else:
                    self.assertNotIn("cursor", args[3])
            return original(command, *args, **kwargs)

        with patch.object(self.gate, "call", side_effect=move):
            self.assertTrue(self.send("moving"))
        self.assertEqual(self.terminal.pasted, ["moving"])
        self.assertEqual(len(conditions), 2)

    def test_changed_width_and_background_counts_allow_idle_send(self):
        for width, footer in (
            (40, "? for shortcuts · 1 task(s)"),
            (120, "? for shortcuts                2 background tasks"),
            (200, "auto · 4 task(s) · /tasks"),
        ):
            with self.subTest(width=width, footer=footer):
                self.terminal.width = width
                self.terminal.status_line = footer
                status = self.gate.status()
                self.assertEqual((status["reason"], status["phase"]), ("ready", "idle"))
                self.assertTrue(status["ready"])
        self.assertTrue(self.send("idle after resize"))
        self.assertEqual(self.terminal.pasted, ["idle after resize"])

    def test_a_dim_suggestion_in_the_empty_composer_is_idle(self):
        self.terminal.suggestion = 'Try "fix typecheck errors"'
        self.assertIn(b"\x1b[2mTry", self.terminal.call("capture-pane", "-e", "-p", "-t", "%1"))
        self.assertIn(b'> Try "fix', self.terminal.call("capture-pane", "-p", "-t", "%1"))
        status = self.gate.status()
        self.assertEqual((status["reason"], status["phase"]), ("ready", "idle"))
        self.terminal.status_line = "\x1b[2mWorking…\x1b[0m"
        self.assertEqual(self.gate.status()["reason"], "busy")
        self.terminal.status_line, self.terminal.draft = "Ready", "half a line"
        self.assertEqual(self.gate.status()["reason"], "draft")

    def test_dead_pane_refuses_send(self):
        self.terminal.dead = True
        status = self.gate.status()
        self.assertEqual(status["reason"], "unavailable")
        self.assertFalse(status["available"])
        self.assertFalse(self.send("dead pane"))
        self.assertEqual(self.terminal.pasted, [])

    def test_text_and_image_prompt_replaces_old_turn(self):
        for image_first in (False, True):
            with self.subTest(image_first=image_first):
                self.start_turn()
                content = [{"type": "text", "text": "describe this picture"},
                           {"type": "image", "source": {"type": "base64",
                            "media_type": "image/png", "data": "synthetic"}}]
                if image_first:
                    content.reverse()
                new_turn = "turn-0002-bbbb"
                self.terminal.record(content, new_turn)
                self.assertEqual(self.gate.status()["turn"], new_turn)

    def test_image_only_prompt_replaces_old_turn(self):
        self.start_turn()
        self.terminal.record([{"type": "image"}], "turn-0002-bbbb")
        self.assertEqual(self.gate.status()["turn"], "turn-0002-bbbb")

    def test_provider_records_do_not_replace_operator_turn(self):
        turn = self.start_turn()
        records = [
            {"type": "user", "message": {"role": "user", "content": [
                {"type": "tool_result", "content": "result"}]}},
            {"type": "user", "message": {"role": "user", "content": [
                {"type": "text", "text": "<system-reminder>notice"}]}},
            {"type": "user", "isMeta": True, "message": {"role": "user", "content": [
                {"type": "text", "text": "hidden"}, {"type": "image"}]}},
        ]
        for row in records:
            with self.subTest(row=row):
                with self.transcript.open("a") as out:
                    out.write(json.dumps({"uuid": "turn-0002-bbbb", **row}) + "\n")
                self.assertEqual(self.gate.status()["turn"], turn)

    def test_multimodal_prompt_without_valid_id_clears_old_turn(self):
        self.start_turn()
        self.terminal.record([{"type": "text", "text": "describe"},
                              {"type": "image"}], "invalid id!")
        self.assertIsNone(self.gate.status()["turn"])

    def test_interrupt_record_clears_current_turn(self):
        self.start_turn()
        self.terminal.record(INTERRUPT)
        self.assertIsNone(self.gate.status()["turn"])

    def test_stop_refuses_after_an_interruption_with_escaped_user_fields(self):
        turn = self.start_turn()
        self.gate.last_escape -= 5
        self.assertEqual(self.gate.status()["turn"], turn)
        row = {"type": "user", "message": {"role": "user", "content": INTERRUPT}}
        with self.transcript.open("a", encoding="utf-8") as out:
            out.write(json.dumps(row).replace('"user"', r'"\u0075ser"') + "\n")
        self.assertIsNone(self.gate.status()["turn"])
        with redirect_stderr(StringIO()):
            answer = self.gate.stop({"type": "stop", "turn": turn, "transcript": self.identity(),
                                     "owner_generation": self.gate.generation}, os.geteuid())
        self.assertEqual((answer["accepted"], self.terminal.keys), (False, []))

    def test_stop_refuses_a_rewritten_turn_after_new_results(self):
        turn = self.start_turn()
        self.gate.last_escape -= 5
        result = [{"type": "tool_result", "tool_use_id": "tool", "content": "word " * 1000}]
        self.terminal.record(result)
        self.assertEqual(self.gate.status()["turn"], turn)
        self.transcript.write_bytes(self.transcript.read_bytes().replace(turn.encode(), b"turn-0009-ffff"))
        self.terminal.record(result)
        with redirect_stderr(StringIO()):
            answer = self.gate.stop({"type": "stop", "turn": turn, "transcript": self.identity(),
                                     "owner_generation": self.gate.generation}, os.geteuid())
        self.assertEqual((answer["accepted"], self.terminal.keys), (False, []))

    def test_stop_in_a_turn_with_many_tool_results(self):
        def press(turn):
            with redirect_stderr(StringIO()):
                return self.gate.stop({"type": "stop", "turn": turn, "transcript": self.identity(),
                                       "owner_generation": self.gate.generation}, os.geteuid())["accepted"]

        picture = [{"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "x" * 900_000}},
                   {"type": "text", "text": "what is this?"}]
        # name, the prompt, how many results stand behind it, the words of one result.
        for name, content, count, words in (
                ("1 MB", "the long prompt", 10, 20_000),
                ("20 MB", "the long prompt", 200, 20_000),
                ("a prompt with a picture", picture, 10, 20_000),
                ("a prompt that is a very long row", "word " * 100_000, 10, 20_000),
                ("very long rows behind it", "the long prompt", 4, 150_000)):
            with self.subTest(name):
                self.fresh()
                self.gate.last_escape -= 5
                self.gate.clear_wait = 0
                older = self.start_turn()
                turn = "turn-0002-bbbb"
                self.terminal.record(content, turn)
                result = [{"type": "tool_result", "tool_use_id": "tool", "content": "word " * words}]
                for _ in range(count):
                    self.terminal.record(result)
                status = self.gate.status()
                self.assertEqual((status["turn"], status["controls"]["stop"]), (turn, True))
                self.assertEqual([press(older), press(turn), press(turn)], [False, True, False])
                self.assertEqual(self.terminal.keys, ["Escape"])

    def test_screen_content_does_not_block_send(self):
        cases = (("draft", lambda t: setattr(t, "draft", "a local draft")),
                 ("dialog", lambda t: setattr(t, "dialog", True)),
                 ("busy", lambda t: setattr(t, "status_line", "Compacting conversation")),
                 ("unknown", lambda t: setattr(t, "status_line", "\ufffd")))
        for reason, change in cases:
            with self.subTest(reason):
                self.terminal.draft, self.terminal.dialog, self.terminal.status_line = "", False, "Ready"
                change(self.terminal)
                self.assertEqual(self.gate.status()["reason"], reason)
                self.assertTrue(self.send(reason))
        self.terminal.draft, self.terminal.dialog, self.terminal.status_line = "", False, "Ready"
        self.terminal.stale = True
        self.assertFalse(self.send("changed at the last check"))
        self.assertEqual(self.terminal.pasted, [reason for reason, _ in cases])


if __name__ == "__main__":
    unittest.main()
