"""The synthetic Claude terminal fixture and shared gate setup for tests/test_claude_terminal_more.py and other
Claude terminal tests. Its test methods moved to tests/test_claude_terminal_more.py so each file stays at 600
working lines or fewer.
"""

import json
import os
import re
import secrets
import socket
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from parlor_room.claude_terminal import ClaudeGate
from parlor_room.terminal_gate import FIELDS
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
                      window_panes=1, cursor_x=cursor[0], cursor_y=cursor[1])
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


@unittest.skipIf(os.geteuid() == 0, "the owner gate must run without root")
class ClaudeGateTests(unittest.TestCase):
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
