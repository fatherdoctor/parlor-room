"""The synthetic pane of test_claude_terminal.py, split so that each file stays under 600 working lines.

It holds no test. `ClaudeGateTests` stays whole in the first file, which imports `FakeTerminal` from here, so other
test files still take both from there.
"""
import json
import re
import secrets
import subprocess
from datetime import datetime, timezone

from parlor_room.terminal_gate import FIELDS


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
