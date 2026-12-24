"""Antigravity (the `agy` CLI) as a live room member: the wake endpoint over its `GeminiGate` subclass.

Here the endpoint runs with its real parts: the request handler, the stamp file, the idle check, the 5-step paste
and the watch. Only the pane is synthetic: the pane of `tests/test_room_wake_paste.py` with the footers, the
dialogs and the transcript records of `tests/test_gemini_terminal.py`. `ScratchTmuxTests` puts a small stand-in
whose command name is `agy` in a real tmux server of its own, and is skipped without tmux.

No test starts the real `agy`. So these tests say what the endpoint does with a screen of the known form; they do
not say that a current `agy` build draws a pasted line in one row. One real wake, made by hand, proves that.

Every session, path and line of a transcript is invented. Each file and each socket lies in the test's own
temporary folder.
"""

import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room.room import wake_owner, wake_paste
from parlor_room.room.wake_owner import GeminiWakeGate, WakeConfig, WakeHandler
from parlor_room.room.wake_paste import WAKE_LINE
from parlor_room.room.wake_watch import Watch
from parlor_room.terminal_owner import PANE_LIST_FORMAT
from parlor_room.transcript import gemini_user_text, process_start
from test_gemini_terminal import (BUSY_FOOTER, BUSY_WITH_TASK, COMPOSER, IDLE_FOOTER, IDLE_WITH_TASK, TASK_ROW,
                                  WIDTH)
from test_room_wake_paste import OPTION, Pane, is_enter, is_load, is_paste


NOW = 1797724800.0
WAKE_ID = "a1" * 16
TAG = "c4" * 16
ACCEPTED = {"accepted": True}
UPGRADE = "Upgrade to Antigravity CLI"
QUESTIONS = ("Allow?", "Allow once?", "Do you want to proceed?")
PROFILES = {IDLE_FOOTER: {"phase": "idle", "composer": COMPOSER},
            BUSY_FOOTER: {"phase": "busy", "composer": COMPOSER}}


def refused(reason, **fields):
    return {"accepted": False, "reason": reason, **fields}


def envelope(text):
    """An operator's text as `agy` records it."""
    return (f"<USER_REQUEST>\n{text}\n</USER_REQUEST>\n"
            "<ADDITIONAL_METADATA>\nAn invented note.\n</ADDITIONAL_METADATA>")


class AgyPane(Pane):
    """The synthetic pane with an `agy` screen, and the tmux commands with which a gate finds its session again."""

    def __init__(self, pid, tag, transcript):
        super().__init__(pid, tag, transcript, "gemini")
        self.width = WIDTH
        self.status_line = IDLE_FOOTER
        self.task_rows = []  # between the composer and the footer
        self.panes = []      # the answer of list-panes: one tuple for each pane

    def screen(self):
        rows = super().screen()
        return [*rows[:-1], *self.task_rows, rows[-1]]

    def run(self, commands):
        answer = super().run(commands)
        if "send-keys" in commands:
            self.status_line = BUSY_FOOTER
        return answer

    def call(self, command, *args, data=None, timeout=0.6):
        if command == "list-panes" and args == ("-a", "-F", PANE_LIST_FORMAT):
            return "".join("\t".join(map(str, row)) + "\n" for row in self.panes).encode()
        if command == "show-options" and args == ("-s", "-q", "-v", OPTION):
            return (self.tag + "\n").encode()
        return super().call(command, *args, data=data, timeout=timeout)


class EndpointCase(unittest.TestCase):
    """The owner's files of one wake endpoint, and one request to it through its own handler."""

    def new_folder(self):
        folder = tempfile.TemporaryDirectory(prefix="parlor-room-agy-test-")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.transcript = self.root / "transcript.jsonl"
        self.transcript.touch()
        self.stamp_file = self.root / "wake.stamp"
        self.wake_switch = self.write("wake.enabled", "enabled\n")

    def record_audits(self):
        self.audits = []
        for module in ("room.wake_owner", "room.wake_paste", "terminal_owner"):
            self.enterContext(patch(f"parlor_room.{module}.audit",
                                    lambda action, result, **fields: self.audits.append((action, result))))

    def write(self, name, text):
        path = self.root / name
        path.write_text(text, encoding="utf-8")
        path.chmod(0o600)
        return path

    def make_gate(self, pid, *, tmux_socket, tag, pane, session_name, profiles=None, member_file=None):
        """The gate that `wake_owner.main` would serve for a registration with `provider: "gemini"`."""
        ticks = process_start(pid)
        automatic = {"pane_pid": pid, "pane_start_ticks": ticks, "enable_file": str(self.root / "send.enabled")}
        if profiles is not None:
            automatic["profiles"] = profiles
        registration = self.write("agy-c.json", json.dumps({
            "provider": "gemini", "owner_tag": tag, "session_name": session_name,
            "owner_process": {"pid": pid, "start_ticks": ticks}, "tmux_socket": str(tmux_socket),
            "gate_socket": str(self.root / "send.sock"), "transcript": str(self.transcript),
            "input_lock": str(self.root / "input.lock"), "caller_uid": os.geteuid(), "pane": pane,
            "automatic": automatic}))
        wake_file = self.write("wake.json", json.dumps({
            "registration": str(registration), "wake_socket": str(self.root / "wake.sock"),
            "caller_uid": os.geteuid(), "enable_file": str(self.wake_switch), "stamp_file": str(self.stamp_file),
            "member_file": member_file}))
        gate = WakeConfig.read(wake_file).gate()
        self.addCleanup(gate.end_watch)
        return gate

    def wake(self, cause="auto"):
        """Send the exact wake request; the answer without its ID."""
        client, served = socket.socketpair()
        with client, served:
            client.settimeout(5)
            client.sendall(json.dumps({"type": "wake", "id": WAKE_ID, "cause": cause}).encode() + b"\n")
            WakeHandler(served, None, SimpleNamespace(gate=self.gate))
            served.close()
            with client.makefile("rb") as stream:
                answer = json.loads(stream.readline())
        self.assertEqual(answer.pop("id"), WAKE_ID)
        return answer

    def wakes(self):
        return [result for action, result in self.audits if action == "gate_wake"]

    def records(self):
        return [gemini_user_text(json.loads(line))
                for line in self.transcript.read_text(encoding="utf-8").splitlines()]


@unittest.skipIf(os.geteuid() == 0, "the owner gate must run without root")
class AgyCase(EndpointCase):
    def setUp(self):
        self.enterContext(patch("parlor_room.terminal_owner.foreground_in_pane", return_value=True))
        self.record_audits()
        self.now = NOW
        self.enterContext(patch.object(wake_owner, "CLOCK", lambda: self.now))
        self.ticks = 0.0
        self.enterContext(patch.object(wake_owner.wake_watch, "Watch", self.make_watch))
        self.start()

    def start(self, profiles=None):
        """A new idle `agy` pane with an empty transcript and no stamp file, and its endpoint."""
        self.new_folder()
        self.audits.clear()
        self.watches = []
        native = socket.socket(socket.AF_UNIX)
        self.addCleanup(native.close)
        native.bind(str(self.root / "native.sock"))
        member = self.write("desk.json", json.dumps({"id": "agy-c", "room": "desk", "kind": "local"}))
        self.pane = AgyPane(os.getpid(), TAG, self.transcript)
        self.addCleanup(lambda pane=self.pane: self.assertEqual(pane.problems, []))
        self.gate = self.make_gate(os.getpid(), tmux_socket=self.root / "native.sock", tag=TAG, pane="%1",
                                   session_name="agy-desk", profiles=profiles, member_file=str(member))
        self.gate.call = self.pane.call

    def make_watch(self, transcript_fd, is_idle, signal):
        """The real watch without its thread: a test makes each look itself."""
        watch = Watch(transcript_fd, is_idle, signal, clock=lambda: self.ticks)
        watch.start = lambda: None
        self.watches.append(watch)
        return watch

    def short(self):
        """A shorter deadline, for the wakes that must run into it."""
        self.enterContext(patch.object(wake_paste, "DEADLINE", 0.8))

    def stamp(self):
        """The text of the stamp file, or None when no wake reached it."""
        return self.stamp_file.read_text() if self.stamp_file.exists() else None

    def assert_nothing_typed(self, stamp=None):
        self.assertEqual((self.pane.pasted, self.pane.entered, self.pane.buffers), ([], [], {}))
        self.assertEqual(self.transcript.read_text(), "")
        self.assertEqual(self.stamp(), stamp)

    def assert_no_enter(self):
        """The line reached the pane, no Enter followed it, and the wake keeps its place in the stamp file."""
        self.assertEqual((self.pane.pasted, self.pane.entered, self.pane.buffers), ([WAKE_LINE], [], {}))
        self.assertEqual(self.transcript.read_text(), "")
        self.assertEqual(self.stamp(), f"{NOW} a\n")


class IdleTests(AgyCase):
    """Only an idle `agy` composer takes the line."""

    def test_a_gemini_registration_serves_an_agy_session(self):
        self.assertIsInstance(self.gate, GeminiWakeGate)
        self.assertEqual(self.pane.program, "agy")
        self.assertIn("agy", self.gate.owner_commands)

    def test_an_idle_composer_takes_the_line_and_enter_once(self):
        def with_task():
            self.pane.task_rows, self.pane.status_line = [TASK_ROW], IDLE_WITH_TASK

        idle = {"an empty composer": lambda: None, "a background task": with_task,
                "a dim suggestion": lambda: setattr(self.pane, "suggestion", "Ask anything")}
        for profiles in (None, PROFILES):
            for name, change in idle.items():
                with self.subTest(pane=name, reviewed=profiles is not None):
                    self.start(profiles)
                    change()
                    self.assertEqual(self.wake(), ACCEPTED)
                    self.assertEqual((self.pane.pasted, self.pane.entered), ([WAKE_LINE], [WAKE_LINE]))
                    self.assertEqual(self.records(), [WAKE_LINE])
                    self.assertEqual(self.stamp(), f"{NOW} a\n")
                    self.assertEqual((self.wakes(), self.watches), (["accepted"], []))

    def test_an_operator_wake_counts_as_one_when_the_member_file_pins_local(self):
        self.assertEqual(self.wake("operator"), ACCEPTED)
        self.assertEqual(self.stamp(), f"{NOW} o\n")

    def test_the_upgrade_dialog_and_a_permission_question_answer_busy(self):
        for profiles in (None, PROFILES):
            for text in (UPGRADE, *QUESTIONS):
                for place in ("dialog", "above_line"):
                    with self.subTest(text=text, place=place, reviewed=profiles is not None):
                        self.start(profiles)
                        setattr(self.pane, place, text)
                        self.assertEqual(self.wake(), refused("busy"))
                        self.assert_nothing_typed()
                        self.assertEqual((self.wakes(), len(self.watches)), (["busy"], 1))

    def test_a_turn_and_a_draft_answer_busy(self):
        def turn_with_task():
            self.pane.task_rows, self.pane.status_line = [TASK_ROW], BUSY_WITH_TASK

        def command_without_composer():
            self.pane.prompt, self.pane.status_line = "Still working", BUSY_FOOTER

        busy = {"a turn": lambda: setattr(self.pane, "status_line", BUSY_FOOTER),
                "a turn with a task": turn_with_task, "a command": command_without_composer,
                "a spinner": lambda: setattr(self.pane, "above_line", "⠋ Thinking..."),
                "a draft": lambda: setattr(self.pane, "draft", "half a line")}
        for profiles in (None, PROFILES):
            for name, change in busy.items():
                with self.subTest(pane=name, reviewed=profiles is not None):
                    self.start(profiles)
                    change()
                    self.assertEqual(self.wake(), refused("busy"))
                    self.assert_nothing_typed()

    def test_a_pane_that_cannot_take_the_line_as_known_answers_unknown(self):
        footer = {"phase": "idle", "composer": {**COMPOSER, "below": ["────", IDLE_FOOTER]}}
        cases = {"a pane too narrow for one row": (None, "width", 59),
                 "a shell after agy ended": (None, "program", "bash"),
                 "a screen that is not the reviewed one": ({IDLE_FOOTER: footer}, "status_line", "A newer footer")}
        for name, (profiles, field, value) in cases.items():
            with self.subTest(pane=name):
                self.start(profiles)
                setattr(self.pane, field, value)
                self.assertEqual(self.wake(), refused("unknown"))
                self.assert_nothing_typed()
        # The reviewed screen itself takes the line.
        self.start({IDLE_FOOTER: footer})
        self.assertEqual(self.wake(), ACCEPTED)

    def test_the_wake_switch_off_answers_off(self):
        self.wake_switch.write_text("disabled\n")
        self.assertEqual(self.wake("operator"), refused("off"))
        self.assert_nothing_typed()
        self.assertEqual(self.pane.log, [])

    def test_the_idle_note_goes_once_when_the_dialog_is_closed(self):
        self.pane.dialog = UPGRADE
        self.assertEqual(self.wake(), refused("busy"))
        watch, sent = self.watches[0], []
        with patch.object(wake_owner.cli, "load_member", lambda path, shared: SimpleNamespace(id=None, path=path)), \
                patch.object(wake_owner.cli, "call", lambda member, verb, **fields: sent.append((member.path, verb))):
            self.assertIs(watch.step(), True)
            self.ticks += 2
            self.assertIs(watch.step(), True)
            self.assertEqual(sent, [])
            self.pane.dialog = None
            self.ticks += 10
            self.assertIs(watch.step(), False)
            self.assertIs(watch.step(), False)
        self.assertEqual(sent, [(str(self.root / "desk.json"), "idle")])
        self.assert_nothing_typed()


class PasteTests(AgyCase):
    """What the idle check saw must still hold at the paste and at Enter."""

    def test_the_line_stands_in_one_row_when_enter_comes(self):
        seen = []
        self.pane.before(is_enter, lambda: seen.extend(
            self.pane.call("capture-pane", "-p", "-t", "%1").decode().splitlines()))
        self.assertEqual(self.wake(), ACCEPTED)
        self.assertEqual(seen.count("❯ " + WAKE_LINE), 1)

    def test_a_dialog_drawn_before_the_paste_gets_no_text(self):
        for text in (UPGRADE, *QUESTIONS):
            with self.subTest(text=text):
                self.start()
                self.pane.before(is_load, lambda text=text: setattr(self.pane, "dialog", text))
                self.assertEqual(self.wake(), refused("busy"))
                self.assert_nothing_typed()

    def test_a_dialog_that_moves_the_cursor_at_the_paste_gives_the_place_back(self):
        def draw():
            self.pane.dialog, self.pane.cursor_shift = "Allow once?", 20

        self.pane.before(is_paste, draw)
        self.assertEqual(self.wake(), refused("busy"))
        self.assert_nothing_typed(stamp="")

    def test_a_dialog_drawn_after_the_paste_gets_no_enter(self):
        for text in (UPGRADE, *QUESTIONS):
            with self.subTest(text=text):
                self.start()
                self.pane.after_paste = lambda text=text: setattr(self.pane, "dialog", text)
                self.assertEqual(self.wake(), refused("unconfirmed"))
                self.assert_no_enter()
                self.assertEqual((self.wakes(), self.watches), (["unconfirmed"], []))

    def test_a_build_that_does_not_draw_the_line_in_one_row_gets_no_enter(self):
        self.short()
        drawn = {"a placeholder": "[Pasted text #1]", "the first row of two": WAKE_LINE[:30]}
        for name, shown in drawn.items():
            with self.subTest(drawn=name):
                self.start()
                self.pane.render = lambda text, shown=shown: shown
                self.assertEqual(self.wake(), refused("unconfirmed"))
                self.assert_no_enter()


class ReceiptTests(AgyCase):
    """The receipt is the line as a new `USER_INPUT` record of the session's transcript."""

    def record_at_enter(self, **fields):
        """Write one record of the test's own in place of the one that the pane writes at Enter."""
        def append():
            row = {"step_index": 1, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE",
                   "created_at": datetime.now(timezone.utc).isoformat(), "content": envelope(WAKE_LINE), **fields}
            with self.transcript.open("a", encoding="utf-8") as out:
                out.write(json.dumps(row) + "\n")

        self.pane.records = False
        self.pane.before(is_enter, append)

    def test_the_user_input_record_confirms_the_wake(self):
        for content in (envelope(WAKE_LINE), WAKE_LINE):
            with self.subTest(content=content):
                self.start()
                self.record_at_enter(content=content)
                self.assertEqual(self.wake(), ACCEPTED)

    def test_no_other_record_confirms_the_wake(self):
        self.short()
        others = {"a record of the model": {"source": "MODEL"},
                  "another type": {"type": "PLANNER_RESPONSE"},
                  "other text": {"content": envelope("an invented message")},
                  "the line and more": {"content": envelope(WAKE_LINE + "\nand more")},
                  "a cut envelope": {"content": envelope(WAKE_LINE).removesuffix("</ADDITIONAL_METADATA>")},
                  "an old record": {"created_at": "2000-01-01T00:00:00Z"}}
        for name, fields in others.items():
            with self.subTest(record=name):
                self.start()
                self.record_at_enter(**fields)
                self.assertEqual(self.wake(), refused("unconfirmed"))
                # Enter was sent, so the wake keeps its place and is not repeated.
                self.assertEqual((self.pane.pasted, self.pane.entered), ([WAKE_LINE], [WAKE_LINE]))
                self.assertEqual(self.stamp(), f"{NOW} a\n")

    def test_each_wake_needs_its_own_record(self):
        self.assertEqual(self.wake(), ACCEPTED)
        # The turn that the wake started.
        self.assertEqual(self.wake(), refused("busy"))
        self.pane.status_line = IDLE_FOOTER
        self.assertEqual(self.wake(), refused("floor", retry_after=10.0))
        self.now += 10
        self.assertEqual(self.wake(), ACCEPTED)
        self.assertEqual(self.records(), [WAKE_LINE] * 2)
        self.short()
        self.now += 400
        self.pane.status_line, self.pane.records = IDLE_FOOTER, False
        self.assertEqual(self.wake(), refused("unconfirmed"))
        self.assertEqual(self.wakes(), ["accepted", "busy", "floor", "accepted", "unconfirmed"])


class RediscoverTests(AgyCase):
    """After a restart of the session the endpoint finds the one pane whose command is `agy`."""

    def restart(self, command=("agy", ["agy"]), other=("bash", ["bash"]), session="agy-desk"):
        """The registered process is gone. The session has a dead pane, the pane of the new process, and one
        more live pane."""
        pid = os.getpid()
        child = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE)
        self.addCleanup(child.communicate)
        commands = {pid: command, child.pid: other}
        change = patch("parlor_room.terminal_owner.process_command", lambda found, uid: commands.get(found))
        change.start()
        self.addCleanup(change.stop)
        self.gate.owner_ticks += 1
        self.pane.pane_id, self.pane.program = "%2", command[0]
        self.pane.panes = [("%1", pid, 1, "agy-desk", "", "agy"), ("%2", pid, 0, session, "", command[0]),
                           ("%3", child.pid, 0, "agy-desk", "", other[0])]

    def test_a_pane_whose_command_is_agy_is_found_and_woken(self):
        for command in (("agy", ["agy"]), ("agy", ["/opt/bin/agy", "--sandbox"]), ("node", ["node", "/opt/bin/agy"])):
            with self.subTest(command=command):
                self.start()
                self.restart(command)
                self.assertIs(self.gate.owner_current(), False)
                self.assertEqual(self.wake(), ACCEPTED)
                self.assertEqual((self.gate.pane, self.gate.owner_pid), ("%2", os.getpid()))
                self.assertIs(self.gate.owner_current(), True)
                self.assertEqual((self.pane.entered, self.records()), ([WAKE_LINE], [WAKE_LINE]))
                self.assertEqual(self.audits, [("gate_rediscover", "accepted"), ("gate_wake", "accepted")])

    def test_the_transcript_is_pinned_anew_with_the_pane(self):
        before = self.gate.transcript_identity
        os.replace(self.write("newer.jsonl", ""), self.transcript)
        self.assertEqual(self.wake(), refused("unavailable"))
        self.assert_nothing_typed()
        self.restart()
        self.assertEqual(self.wake(), ACCEPTED)
        self.assertNotEqual(self.gate.transcript_identity, before)
        self.assertEqual(self.records(), [WAKE_LINE])

    def test_no_other_pane_is_taken_for_the_session(self):
        cases = {"a shell": {"command": ("bash", ["bash"])},
                 "an editor of a file named agy": {"command": ("vim", ["vim", "agy"])},
                 "another script": {"command": ("node", ["node", "/opt/server.js"])},
                 "agy in another session": {"session": "other-desk"},
                 "two agy panes": {"other": ("agy", ["agy"])}}
        for name, options in cases.items():
            with self.subTest(pane=name):
                self.start()
                self.restart(**options)
                self.assertEqual(self.wake(), refused("unavailable"))
                self.assert_nothing_typed()
                self.assertEqual((self.gate.pane, self.audits), ("%1", [("gate_wake", "unavailable")]))

    def test_a_search_by_the_clock_takes_no_pane_for_a_transcript_without_a_pin(self):
        self.restart()
        self.gate.transcript_identity = None
        self.assertEqual(self.gate.search(), "none")
        self.assertEqual((self.gate.pane, self.gate.owner_current()), ("%1", False))
        self.assert_nothing_typed()

    def test_a_wake_after_a_relink_with_no_record_is_the_only_line_until_its_receipt(self):
        self.restart()
        self.short()
        self.pane.records = False
        self.assertEqual(self.wake(), refused("unconfirmed"))
        # The process lives and its screen is idle, and nothing more is typed.
        self.pane.status_line = IDLE_FOOTER
        self.now += 400
        self.assertEqual(self.wake(), refused("unavailable"))
        self.assertEqual((self.pane.pasted, self.gate.status().get("away")), ([WAKE_LINE], "no_receipt"))

    def test_a_server_of_another_owner_is_not_searched(self):
        self.restart()
        self.pane.tag = "0" * 32
        self.assertEqual(self.wake(), refused("unavailable"))
        self.assert_nothing_typed()

    def test_an_agy_that_is_not_in_the_foreground_is_not_found(self):
        self.restart()
        with patch("parlor_room.terminal_owner.foreground_in_pane", return_value=False):
            self.assertEqual(self.wake(), refused("unavailable"))
        self.assert_nothing_typed()


# A stand-in for `agy` in a real pane: a composer that reads its keys raw, writes one USER_INPUT record at Enter,
# and turns a permission question on and off at Ctrl-D. It is no copy of the real program's screen.
STAND_IN = r'''
import json, os, sys, tty
from datetime import datetime, timezone

draft, asks, step = "", False, 0


def draw():
    rows = ["-" * 20, "> " + draft, "Allow once?" if asks else "-" * 20, "? for shortcuts"]
    out = "\x1b[2J"
    for index, row in enumerate(rows):
        out += "\x1b[%d;1H%s" % (index + 1, row)
    os.write(1, (out + "\x1b[2;%dH" % (3 + len(draft))).encode())


tty.setraw(0)
draw()
while True:
    data = os.read(0, 4096)
    if not data:
        break
    for char in data.decode("utf-8", "replace"):
        if char in "\r\n":
            step += 1
            row = {"step_index": step, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE",
                   "created_at": datetime.now(timezone.utc).isoformat(),
                   "content": "<USER_REQUEST>\n" + draft + "\n</USER_REQUEST>\n"
                              "<ADDITIONAL_METADATA>\nAn invented note.\n</ADDITIONAL_METADATA>"}
            with open(sys.argv[1], "a", encoding="utf-8") as out:
                out.write(json.dumps(row) + "\n")
            draft = ""
        elif char == "\x04":
            asks = not asks
        elif char.isprintable():
            draft += char
    draw()
'''


@unittest.skipUnless(os.path.exists("/usr/bin/tmux") and os.geteuid(), "requires non-root tmux")
class ScratchTmuxTests(EndpointCase):
    """The endpoint against a tmux server of the test's own, with nothing patched but the audit log."""

    def setUp(self):
        self.record_audits()
        # tmux prints the tabs of a pane list as written only to a client with a UTF-8 locale.
        self.enterContext(patch.dict(os.environ, {"LC_ALL": "C.UTF-8"}))
        self.new_folder()
        self.socket = self.root / "tmux.sock"
        # The link gives the interpreter the command name `agy`, in tmux and in /proc.
        command = self.root / "agy"
        command.symlink_to(os.path.realpath(sys.executable))
        self.command = (str(command), str(self.write("stand_in.py", STAND_IN)), str(self.transcript))
        self.tmux("new-session", "-d", "-s", "agy-desk", "-x", "100", "-y", "12", *self.command)
        self.addCleanup(self.tmux_try, "kill-server")
        tag = secrets.token_hex(16)
        self.tmux("set-option", "-s", OPTION, tag)
        self.pane = self.tmux("list-panes", "-t", "agy-desk", "-F", "#{pane_id}").strip()
        self.wait_for("? for shortcuts")
        self.pid = self.pane_pid()
        self.gate = self.make_gate(self.pid, tmux_socket=self.socket, tag=tag, pane=self.pane,
                                   session_name="agy-desk")

    def tmux_try(self, *args):
        return subprocess.run(["/usr/bin/tmux", "-S", str(self.socket), "-f", "/dev/null", *args],
                              capture_output=True, text=True, timeout=2)

    def tmux(self, *args):
        result = self.tmux_try(*args)
        result.check_returncode()
        return result.stdout

    def pane_pid(self):
        return int(self.tmux("display-message", "-p", "-t", self.pane, "#{pane_pid}"))

    def wait_for(self, shown):
        """Wait until the pane shows a row and its cursor stands in the empty composer."""
        for _ in range(100):
            rows = [row.rstrip() for row in self.tmux("capture-pane", "-p", "-t", self.pane).splitlines()]
            cursor = self.tmux("display-message", "-p", "-t", self.pane, "#{cursor_x}:#{cursor_y}").strip()
            if shown in rows and cursor == "2:1":
                return
            time.sleep(0.02)
        self.fail(f"the scratch pane never showed {shown!r}")

    def test_an_idle_agy_pane_is_woken(self):
        self.assertEqual(self.wake(), ACCEPTED)
        self.assertEqual(self.records(), [WAKE_LINE])

    def test_a_permission_question_gets_no_text(self):
        self.tmux("send-keys", "-t", self.pane, "C-d")
        self.wait_for("Allow once?")
        self.assertEqual(self.wake(), refused("busy"))
        self.assertEqual((self.records(), self.stamp_file.exists()), ([], False))
        # The composer is still empty.
        self.wait_for(">")

    def test_a_restarted_agy_is_found_by_its_command_and_woken(self):
        self.tmux("respawn-pane", "-k", "-t", self.pane, *self.command)
        self.wait_for("? for shortcuts")
        restarted = self.pane_pid()
        self.assertNotEqual(restarted, self.pid)
        # tmux hangs the old process up; it may need a moment to end.
        for _ in range(100):
            if not self.gate.owner_current():
                break
            time.sleep(0.02)
        self.assertIs(self.gate.owner_current(), False)
        self.assertEqual(self.wake(), ACCEPTED)
        self.assertEqual(self.gate.owner_pid, restarted)
        self.assertEqual(self.records(), [WAKE_LINE])
        self.assertEqual(self.audits, [("gate_rediscover", "accepted"), ("gate_wake", "accepted")])

    def test_a_pane_where_a_shell_took_the_place_of_agy_gets_no_text(self):
        self.tmux("respawn-pane", "-k", "-t", self.pane, "/bin/sh")
        self.assertEqual(self.wake(), refused("unavailable"))
        self.assertEqual((self.records(), self.stamp_file.exists()), ([], False))


if __name__ == "__main__":
    unittest.main()
