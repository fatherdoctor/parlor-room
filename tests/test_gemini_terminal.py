import json
import os
import re
import secrets
import socket
import socketserver
import tempfile
import threading
import unittest
from contextlib import redirect_stderr
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from parlor_room.gemini_terminal import GeminiGate, GeminiHandler
from parlor_room.messages import TERMINAL_MULTILINE, MessageError
from parlor_room.terminal_gate import FIELDS, DeliveryUnconfirmed
from parlor_room.terminal_readiness import queued_messages
from parlor_room.transcript import TranscriptAdapter, process_start, user_text
from parlor_room import sessions


COMPOSER = {"cursor_x": 2, "empty_rows": ["❯ "], "above": ["────"], "below": ["────"],
            "band": [-1, 2], "modal_markers": ["Upgrade to Antigravity CLI"]}
INTERRUPT = "Step was canceled"
WIDTH = 100


def footer(left, right):
    """A footer as Antigravity draws it: left text, then right text aligned to the pane width."""
    return left + " " * (WIDTH - len(left) - len(right)) + right


IDLE_FOOTER = footer("? for shortcuts", "auto · Gemini 4 Neon · high · /tasks")
BUSY_FOOTER = footer("esc to cancel", "auto · Gemini 4 Neon · high · /tasks")
IDLE_WITH_TASK = footer("? for shortcuts", "auto · Gemini 4 Neon · high · 1 task(s) · /tasks")
BUSY_WITH_TASK = footer("esc to cancel", "auto · Gemini 4 Neon · high · 1 task(s) · /tasks")
TASK_ROW = "  ● [10:41:07] python3 -c 'import time; time.sleep(90)' running"


class FakeGeminiTerminal:
    """A synthetic tagged tmux pane in front of a synthetic Gemini (agy) transcript."""

    def __init__(self, pid, tag, transcript):
        self.pid, self.tag, self.transcript = pid, tag, transcript
        self.pane_id = "%1"
        self.dead = False
        self.width = 4
        self.above_line = None
        self.status_line = "auto · Gemini 4 Neon · high"
        self.draft = ""
        self.suggestion = ""   # dim text in the empty composer
        self.dialog = False
        self.running_command = False
        self.activity_row = None
        self.task_rows = []
        self.task_rule = False
        self.stale = False
        self.buffer = None
        self.pasted = []
        self.typed = ""           # pasted, with no Enter yet
        self.panes = None
        self.program = "agy"      # the program in front of the pane
        self.waiting = None       # a list: a pasted message waits in it, as Antigravity CLI 1.5.30 shows it
        self.before_paste = None  # runs between the last look and the paste
        self.step = 0
        self.recorded = lambda text: text  # what the program writes into its record for a typed text
        self.queue_row = lambda text: " ".join(text.split()) if "\n" in text else text  # one row for a message
        self.rows = self.cursor = None  # a whole screen, in place of the one that `screen` draws
        self.keys = []            # every key but Enter
        self.before_escape = None  # runs between the last look and Escape
        self.on_escape = None     # what the program does at Escape

    def record(self, text, step=None):
        if step is None:
            self.step += 1
            step = self.step
        row = {
            "step_index": step,
            "source": "USER_EXPLICIT",
            "type": "USER_INPUT",
            "status": "DONE",
            "created_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "content": (
                f"<USER_REQUEST>\n{text}\n</USER_REQUEST>\n"
                "<ADDITIONAL_METADATA>\nThe current local time is: 2026-12-17T06:40:00-06:00.\n</ADDITIONAL_METADATA>"
            ),
        }
        with self.transcript.open("a", encoding="utf-8") as out:
            out.write(json.dumps(row) + "\n")
        return f"step-{step}"

    def record_raw(self, row):
        with self.transcript.open("a", encoding="utf-8") as out:
            out.write(json.dumps(row) + "\n")

    def finish_turn(self):
        self.status_line = "auto · Gemini 4 Neon · high"
        self.above_line = None

    def task_block(self):
        rule = "─" * self.width
        return list(self.task_rows) + ([rule] if self.task_rule else [])

    def screen(self):
        if self.rows is not None:
            return list(self.rows)
        if self.running_command:
            return ["Command output", "Still working", *self.task_block(), self.status_line,
                    "Upgrade to Antigravity CLI" if self.dialog else ""]
        rule = "─" * self.width
        if self.waiting is not None:
            footer = "  Press up to edit queued messages" if self.waiting else "  esc to cancel"
            return ["> An earlier prompt", "⣷  Reading the tide table... 6s",
                    *(f"▸ {text} (alt+m to send immediately)" for text in self.waiting), rule, ">", rule,
                    footer + "          auto · Gemini Neon · high", "", ""]
        middle = "Upgrade to Antigravity CLI" if self.dialog else rule
        shown = self.draft or (f"\x1b[2m{self.suggestion}\x1b[0m" if self.suggestion else "")
        rows = [rule, "❯ " + shown, middle, *self.task_block()]
        if self.above_line is not None:
            rows.insert(0, self.above_line)
        if self.activity_row is not None:
            rows.append(self.activity_row)
        rows.append(self.status_line)
        return rows

    def marker(self):
        values = dict.fromkeys(FIELDS, 0)
        cursor_y = 2 if self.above_line is not None else 1
        values.update(pane_pid=self.pid, pane_dead=1 if self.dead else 0,
                      session_attached=1, server_sessions=1, session_windows=1,
                      window_panes=1, cursor_x=2 + len(self.draft), cursor_y=cursor_y)
        if self.cursor is not None:
            values["cursor_x"], values["cursor_y"] = self.cursor
        return ":".join(str(values[name]) for name in FIELDS)

    def call(self, command, *args, data=None, timeout=0.6):
        if command == "show-options":
            return (self.tag + "\n").encode()
        if command == "list-panes":
            rows = self.panes if self.panes is not None else [
                f"{self.pane_id}\t{self.pid}\t{1 if self.dead else 0}\tgemini-desk\tgemini-01\tagy"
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
            key = re.search(r"send-keys -t \S+ (\S+)", submit)
            if key and key[1] != "Enter":
                return self.press(key[1], args[3])
            pastes, enters = "paste-buffer" in submit, "send-keys" in submit
            if pastes == enters:
                raise AssertionError("unexpected terminal input")
            if pastes and self.before_paste is not None:
                self.before_paste()
            # The condition compares `#{pane_current_command}` with the name at the end of the marker.
            if (self.stale or ":#{pane_current_command}," not in args[3]
                    or f":{self.program}}}," not in args[3]):
                return b"stale\n"
            if pastes:
                self.typed = self.buffer.decode()
                self.pasted.append(self.typed)
                return b"pasted\n"
            if self.waiting is not None:
                limit = self.width - len("▸  (alt+m to send immediately)")
                shown = self.queue_row(self.typed)
                self.waiting.append(shown if len(shown) <= limit else shown[:limit - 3] + "...")
                self.typed = ""
                return b"sent\n"
            self.record(self.recorded(self.typed))
            self.typed = ""
            self.status_line = ("esc to cancel · auto · Gemini 4 Neon · high"
                                if self.status_line == "auto · Gemini 4 Neon · high" else
                                "esc to cancel" + self.status_line[len("? for shortcuts"):])
            return b"sent\n"
        raise AssertionError(f"unexpected tmux command {command}")

    def press(self, key, condition):
        """One key of a stop. tmux compares the program and the owner tag in the same command."""
        if self.before_escape is not None:
            self.before_escape()
        if self.stale or f":{self.program}}}," not in condition or f",{self.tag}}}" not in condition:
            return b"stale\n"
        self.keys.append(key)
        if key == "Escape" and self.on_escape is not None:
            self.on_escape()
        return b"pressed\n" if key == "Escape" else b"cleared\n"


class Stubborn(list):
    """A queue that takes nothing more."""

    def append(self, _):
        pass


@unittest.skipIf(os.geteuid() == 0, "the owner gate must run without root")
class GeminiGateTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("parlor_room.terminal_owner.foreground_in_pane", return_value=True))
        directory = tempfile.TemporaryDirectory(prefix="parlor-room-gemini-test-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.native = socket.socket(socket.AF_UNIX)
        self.addCleanup(self.native.close)
        self.native.bind(str(self.root / "native.sock"))
        self.transcript = self.root / "transcript.jsonl"
        self.transcript.touch()
        self.switch = self.root / "enable"
        self.switch.write_text("enabled\n")
        self.switch.chmod(0o600)
        self.tag = secrets.token_hex(16)
        pid = os.getpid()
        self.terminal = FakeGeminiTerminal(pid, self.tag, self.transcript)
        self.gate = self.make_gate()

    def config(self, queues=False, stop=True, provider="gemini", profiles=None, **extra):
        pid = os.getpid()
        ticks = process_start(pid)
        automatic = {
            "pane_pid": pid, "pane_start_ticks": ticks, "enable_file": str(self.switch),
            "queues_while_busy": queues,
        }
        if profiles is not None:
            automatic["profiles"] = profiles
        if stop:
            automatic["stop"] = {"interrupt_prefixes": [INTERRUPT]}
        return {"provider": provider, "owner_tag": self.tag,
                "owner_process": {"pid": pid, "start_ticks": ticks},
                "tmux_socket": str(self.root / "native.sock"), "gate_socket": str(self.root / "bridge.sock"),
                "transcript": str(self.transcript), "input_lock": str(self.root / "input.lock"),
                "caller_uid": os.geteuid(), "pane": "%1", "automatic": automatic, **extra}

    def make_gate(self, **options):
        gate = GeminiGate(self.config(**options))
        gate.call = self.terminal.call
        return gate

    def identity(self):
        info = self.transcript.stat()
        return f"{info.st_dev}:{info.st_ino}"

    def send(self, text):
        return self.gate.send({"type": "send", "text": text, "transcript": self.identity(),
                               "owner_generation": self.gate.generation}, os.geteuid())

    def start_turn(self):
        self.terminal.record("an earlier prompt", step=1)
        turn = self.terminal.record("the current prompt", step=5)
        self.terminal.status_line = "esc to cancel · auto · Gemini 4 Neon · high"
        return turn

    def rows(self):
        return [json.loads(line) for line in self.transcript.read_text(encoding="utf-8").splitlines()]

    def test_registration_needs_gemini_and_valid_stop_config(self):
        with self.assertRaises(ValueError):
            GeminiGate(self.config(provider="claude"))
        bad_stop = self.config()
        bad_stop["automatic"]["stop"] = {"interrupt_prefixes": ["   "]}
        with self.assertRaises(ValueError):
            GeminiGate(bad_stop)
        quiet = GeminiGate(self.config(queues=False, stop=False))
        self.assertEqual(quiet.controls(), {"send": True, "queue": False, "stop": False, "edit": False,
                                            "delete": False, "run": False, "steer": False})

    def test_one_literal_send_with_receipt(self):
        self.assertTrue(self.send("check ; literal $value"))
        self.assertEqual(self.terminal.pasted, ["check ; literal $value"])
        self.assertIn("check ; literal $value", self.rows()[0]["content"])
        self.assertNotIn("queued", self.gate.status())

    def test_a_message_that_the_screen_shows_in_the_queue_is_received(self):
        self.terminal.waiting = []
        self.terminal.width = 100
        self.assertTrue(self.send("Say only the word blue."))
        self.assertTrue(self.gate.queued)
        self.assertEqual(self.rows(), [], "the record has nothing yet")

    def test_a_first_message_that_waits_in_the_queue_is_received_with_no_file(self):
        self.transcript.unlink(missing_ok=True)
        self.terminal.waiting = []
        self.terminal.width = 100
        self.assertTrue(self.gate.send({"type": "send", "text": "Say only the word blue.", "transcript": "new",
                                        "owner_generation": self.gate.generation}, os.geteuid()))
        self.assertTrue(self.gate.queued)

    def test_the_queue_sign_never_guesses(self):
        cut = "A long message about the tides. " * 8
        for label, waiting, text in (("cut on the screen", [], cut.strip()), ("an equal one from before", None, "Yes")):
            with self.subTest(label=label), patch("parlor_room.terminal_gate.time.sleep"), \
                    patch("parlor_room.terminal_gate.time.monotonic", side_effect=(at / 10 for at in range(10_000))):
                self.terminal.waiting = waiting if waiting is not None else [text]
                if waiting is None:
                    # The program does not take the new one: only the older one stays on the screen.
                    self.terminal.waiting = Stubborn([text])
                with self.assertRaises(DeliveryUnconfirmed):
                    self.send(text)
                self.assertFalse(self.gate.queued)

    # A text of several lines

    SEVERAL = (
        ("two lines", "one\ntwo"),
        ("forty lines", "\n".join(f"line {number}" for number in range(40))),
        ("a blank line in the middle", "one\n\ntwo"),
        ("spaces at the end of a line", "one  \ntwo \nthree"),
        ("a tab", "one\ttwo"),
        ("command signs on later lines", "one\n/help\n!ls\n# note\n@file"),
        ("a blank first line", "\none\ntwo"),
        ("the end mark of the record's own frame", "one\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\ntwo"),
    )

    def fresh(self):
        self.terminal = FakeGeminiTerminal(os.getpid(), self.tag, self.transcript)
        self.gate = self.make_gate()
        self.transcript.write_text("")

    def test_a_text_of_several_lines_is_one_paste_and_one_record(self):
        for name, text in (*self.SEVERAL, ("CR LF from the page", "one\r\ntwo\r\n")):
            with self.subTest(name):
                self.fresh()
                typed = text.replace("\r\n", "\n").replace("\t", "    ")
                self.assertTrue(self.send(text))
                self.assertEqual(self.terminal.pasted, [typed])
                self.assertEqual([user_text(row, "gemini") for row in self.rows()], [typed])

    def test_no_text_holds_escape_or_the_end_mark_of_a_paste(self):
        end_mark = "[201~"
        self.fresh()
        for text in (f"one\n\x1b{end_mark}two", f"one\n\u009b{end_mark[1:]}two", "one\rtwo"):
            with self.subTest(text=ascii(text)):
                self.assertFalse(self.send(text))
        self.assertEqual((self.terminal.pasted, self.rows()), ([], []))

    def test_the_receipt_of_several_lines_is_the_record_of_that_text(self):
        text = "one  \n\n\ttwo three\nfour"
        for name, recorded, matches in (
                ("as it was typed", lambda typed: typed, True),
                ("CR LF in the record", lambda typed: typed.replace("\n", "\r\n"), True),
                # Other blanks can be another message, so these are not sure.
                ("the ends of the lines cut", lambda typed: "\n".join(line.rstrip(" ") for line in typed.split("\n")), False),
                ("spaces are recorded as a tab", lambda typed: typed.replace("    ", "\t"), False),
                ("a longer message with an end mark after this text",
                 lambda typed: typed + "\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\nfive", False),
                ("a line is missing", lambda typed: typed.replace("\nfour", ""), False),
                ("only the first line", lambda typed: typed.split("\n")[0], False)):
            with self.subTest(name):
                self.fresh()
                self.terminal.recorded = recorded
                self.gate.send_seconds = 0.5
                if matches:
                    self.assertTrue(self.send(text))
                else:
                    with self.assertRaises(DeliveryUnconfirmed):
                        self.send(text)
                self.assertEqual(self.terminal.pasted, [text.replace("\t", "    ")])

    def test_one_switch_takes_gemini_back_to_one_line(self):
        with patch.dict(TERMINAL_MULTILINE, gemini=False):
            adapter = TranscriptAdapter(self.transcript, "synthetic", provider="gemini", input_uid=os.geteuid())
            self.assertIs(adapter.multiline, False, "what the page reads")
            with self.assertRaises(MessageError):
                adapter.send("one\ntwo", "0" * 32)
            self.assertFalse(self.send("one\ntwo"))
            self.assertTrue(self.send("one line"))
            self.assertIs(TranscriptAdapter(self.transcript, provider="claude").multiline, True)
        self.assertEqual(self.terminal.pasted, ["one line"])

    def test_several_lines_in_the_queue_wait_for_the_record(self):
        # A folded row can also be the message `other`, so the queue never confirms; the record does, later.
        text = "Say the word blue.  \n\nThen say green."
        other = "Say the word blue. Then say green."
        for name, width, queue_row in (
                ("the whole text on one row", 100, lambda typed: other),
                ("a row that is cut", 40, lambda typed: other),
                ("a row with only the first line", 100, lambda typed: typed.split("\n")[0])):
            with self.subTest(name):
                self.fresh()
                self.gate.send_seconds = 0.4
                adapter = TranscriptAdapter(self.transcript, "synthetic", provider="gemini", input_uid=os.geteuid())
                adapter.exchange = lambda request, **kwargs: (
                    self.gate.status() if request["type"] == "status" else
                    {"accepted": self.gate.send(request, os.geteuid())})
                generation = adapter.snapshot()["generation"]
                self.terminal.waiting, self.terminal.width, self.terminal.queue_row = [], width, queue_row
                self.assertEqual(adapter.send(text, generation), "pending")
                self.assertEqual((self.gate.queued, self.terminal.pasted, self.rows()), (False, [text], []))
                self.terminal.record(other)
                self.assertEqual(adapter.snapshot()["delivery"], "pending")
                self.terminal.record(text)
                self.assertEqual(adapter.snapshot()["delivery"], "confirmed")

    def test_a_folded_row_from_an_open_send_cannot_confirm_another_message(self):
        multiline, single = "one\ntwo", "one two"
        self.terminal.waiting = []
        self.terminal.width = 100
        self.gate.send_seconds = 0.4
        with self.assertRaises(DeliveryUnconfirmed):
            self.send(multiline)

        # The old row comes into view during the new send. The queue accepts no new entry.
        self.terminal.waiting = Stubborn()
        self.terminal.before_paste = lambda: list.append(self.terminal.waiting, single)
        adapter = TranscriptAdapter(self.transcript, "synthetic", provider="gemini", input_uid=os.geteuid())
        adapter.exchange = lambda request, **kwargs: (
            self.gate.status() if request["type"] == "status" else
            {"accepted": self.gate.send(request, os.geteuid())})
        generation = adapter.snapshot()["generation"]
        self.assertEqual(adapter.send(single, generation), "pending")
        self.assertFalse(self.gate.queued)

        self.terminal.record(multiline)
        self.assertEqual(adapter.snapshot()["delivery"], "pending")
        self.terminal.record(single)
        self.assertEqual(adapter.snapshot()["delivery"], "confirmed")
        self.terminal.waiting = []
        self.terminal.before_paste = None
        self.assertTrue(self.send(single))

    def test_only_the_box_of_the_queue_is_read(self):
        rule = "─" * 40
        queue = ["▸ First (alt+m to send immediately)", "▸ Second (alt+m to send immediately)"]
        hint = "  Press up to edit queued messages     auto"
        self.assertEqual(queued_messages(["talk", *queue, rule, ">", rule, hint, ""]), ["Second", "First"])
        for rows in ([*queue, rule, ">", rule, "  esc to cancel"], [*queue, "talk", rule, ">", rule, hint], [*queue, ">", rule, hint],
                     [*queue, rule, "text", rule, hint], [hint], [], ["▸ Cut... (alt+m to send immediately)", rule, ">", rule, hint]):
            self.assertEqual(queued_messages(rows), [], rows)

    def test_busy_spinner_and_markers_allow_send(self):
        turn = self.start_turn()
        for label, setup in (
            ("busy_footer", lambda t: setattr(t, "status_line", BUSY_FOOTER)),
            ("busy_with_task", lambda t: setattr(t, "status_line", BUSY_WITH_TASK)),
            ("spinner_above", lambda t: (setattr(t, "status_line", IDLE_FOOTER), setattr(t, "above_line", "⠋ Thinking..."))),
            ("spinner_below", lambda t: setattr(t, "status_line", "✳ Working…")),
        ):
            with self.subTest(label=label):
                self.terminal.above_line = None
                self.terminal.status_line = IDLE_FOOTER
                setup(self.terminal)
                status = self.gate.status()
                self.assertEqual((status["reason"], status["phase"], status["turn"]), ("busy", "busy", turn))
                self.assertTrue(status["ready"])
        self.assertTrue(self.send("during work"))
        self.assertEqual(self.terminal.pasted, ["during work"])

    def test_moving_screen_does_not_change_the_paste_guard(self):
        original = self.gate.call

        def move(command, *args, **kwargs):
            self.terminal.draft += "x"
            if command == "if-shell":
                self.assertNotIn("cursor", args[3])
                self.assertNotIn("history_size", args[3])
                self.assertIn("pane_pid", args[3])
            return original(command, *args, **kwargs)

        with patch.object(self.gate, "call", side_effect=move):
            self.assertTrue(self.send("moving"))
        self.assertEqual(self.terminal.pasted, ["moving"])

    def test_running_command_without_composer_sends_once(self):
        self.start_turn()
        self.terminal.running_command = True
        session = self.session_for()
        snapshot = json.loads(session.snapshot())
        self.assertEqual(snapshot["status"], "Working")
        self.assertTrue(snapshot["send"])
        session.send("during work", snapshot["generation"])
        self.assertEqual(self.terminal.pasted, ["during work"])
        self.terminal.running_command = False
        self.terminal.finish_turn()
        session.snapshot()
        self.assertEqual(self.terminal.pasted, ["during work"])

    def test_running_command_prompt_keeps_dialog_state(self):
        self.start_turn()
        self.terminal.running_command = True
        self.terminal.dialog = True
        status = self.gate.status()
        self.assertEqual(status["reason"], "dialog")
        self.assertIsNone(status["phase"])
        # The word refuses a send: no person has tried a paste into the menus of `agy`.
        self.assertFalse(self.send("dialog input"))
        self.assertEqual(self.terminal.pasted, [])

    def test_activity_row_above_idle_composer_is_idle_and_sends(self):
        # A background task does not make Antigravity busy: its idle composer takes input.
        idle_footer = "? for shortcuts ... auto · Gemini 4"
        profiles = {
            idle_footer: {"phase": "idle", "composer": COMPOSER},
            "esc to cancel · auto · Gemini 4 Neon · high": {"phase": "busy", "composer": COMPOSER},
        }
        self.gate = self.make_gate(profiles=profiles)
        self.terminal.status_line = idle_footer
        self.terminal.activity_row = "● [22:52:34] sudo -u gemini tee ..."
        status = self.gate.status()
        self.assertEqual((status["reason"], status["phase"]), ("ready", "idle"))
        self.assertTrue(status["ready"])
        self.assertTrue(self.send("Send during a background wait"))
        self.assertEqual(self.terminal.pasted, ["Send during a background wait"])

    def test_activity_row_above_idle_footer_without_composer_is_busy_and_sends(self):
        idle_footer = "? for shortcuts ... auto · Gemini 4"
        profiles = {
            idle_footer: {"phase": "idle", "composer": COMPOSER},
            "esc to cancel · auto · Gemini 4 Neon · high": {"phase": "busy", "composer": COMPOSER},
        }
        self.gate = self.make_gate(profiles=profiles)
        self.terminal.running_command = True
        self.terminal.status_line = idle_footer
        for block in ([TASK_ROW], [TASK_ROW, "────"]):
            with self.subTest(block=block), patch.object(
                    self.terminal, "screen", return_value=["Command output", *block, idle_footer]):
                status = self.gate.status()
                self.assertEqual((status["reason"], status["phase"]), ("busy", "busy"))
                self.assertTrue(status["ready"])
                self.assertTrue(self.send("without composer"))
        self.assertEqual(self.terminal.pasted, ["without composer"] * 2)

    def task_gate(self):
        self.gate = self.make_gate(profiles={
            IDLE_FOOTER: {"phase": "idle", "composer": COMPOSER},
            BUSY_FOOTER: {"phase": "busy", "composer": COMPOSER},
        })
        self.terminal.task_rows = [TASK_ROW]
        self.terminal.task_rule = True

    def session_for(self):
        adapter = TranscriptAdapter(self.transcript, "synthetic", provider="gemini", input_uid=os.geteuid())
        adapter.exchange = lambda request, **kwargs: (
            self.gate.status() if request["type"] == "status" else
            {"accepted": self.gate.send(request, os.geteuid())})
        with patch.dict(sessions.ADAPTERS, {"gemini": lambda config: adapter}):
            return sessions.Session({"id": "demo", "provider": "gemini", "label": "Demo", "send": True})

    def test_working_gemini_with_background_task_reads_busy_and_sends(self):
        self.task_gate()
        turn = self.start_turn()
        self.terminal.status_line = BUSY_WITH_TASK
        session = self.session_for()
        status = self.gate.status()
        self.assertEqual((status["reason"], status["phase"], status["turn"]), ("busy", "busy", turn))
        self.assertTrue(status["ready"])
        snapshot = json.loads(session.snapshot())
        self.assertEqual(snapshot["status"], "Working")
        self.assertTrue(snapshot["send"])
        session.send("during command", snapshot["generation"])
        self.assertEqual(self.terminal.pasted, ["during command"])
        # The turn ends while the task is still listed: back to idle with no reload.
        self.terminal.finish_turn()
        self.terminal.status_line = IDLE_WITH_TASK
        status = self.gate.status()
        self.assertEqual((status["reason"], status["phase"]), ("ready", "idle"))
        session.refreshed = 0
        self.assertNotEqual(json.loads(session.snapshot())["status"], "Working")

    def test_working_gemini_with_task_and_hidden_composer_is_busy(self):
        self.task_gate()
        self.start_turn()
        self.terminal.running_command = True
        self.terminal.status_line = BUSY_WITH_TASK
        status = self.gate.status()
        self.assertEqual((status["reason"], status["phase"]), ("busy", "busy"))
        self.assertTrue(self.send("without composer"))
        self.assertEqual(self.terminal.pasted, ["without composer"])

    def test_idle_gemini_with_background_task_and_changed_width_sends(self):
        self.task_gate()
        for width, count in ((40, 1), (100, 2), (180, 5)):
            with self.subTest(width=width, count=count):
                self.terminal.width = width
                self.terminal.status_line = f"? for shortcuts   auto · Gemini 4 Neon · high · {count} task(s) · /tasks"
                self.terminal.task_rows, self.terminal.task_rule = [TASK_ROW], True
                status = self.gate.status()
                self.assertEqual((status["reason"], status["phase"]), ("ready", "idle"))
        self.terminal.task_rows, self.terminal.task_rule = [], False
        self.assertEqual(self.gate.status()["reason"], "ready")
        self.terminal.task_rows, self.terminal.task_rule = [TASK_ROW], True
        self.assertTrue(self.send("idle with a task"))
        self.assertEqual(self.terminal.pasted, ["idle with a task"])
        self.assertIn("idle with a task", self.rows()[-1]["content"])

    def test_a_dim_suggestion_in_the_empty_composer_is_idle(self):
        self.terminal.suggestion = "Ask anything"
        self.assertIn(b"\x1b[2mAsk", self.terminal.call("capture-pane", "-e", "-p", "-t", "%1"))
        self.assertIn("❯ Ask".encode(), self.terminal.call("capture-pane", "-p", "-t", "%1"))
        status = self.gate.status()
        self.assertEqual((status["reason"], status["phase"]), ("ready", "idle"))
        self.terminal.dialog = True
        self.assertEqual(self.gate.status()["reason"], "dialog")
        self.terminal.dialog, self.terminal.draft = False, "half a line"
        self.assertEqual(self.gate.status()["reason"], "draft")

    def test_context_comes_from_the_last_row_and_changes_no_word(self):
        two = {"permission_mode": "auto", "model": "Gemini 4 Neon"}
        three = {**two, "effort": "high"}
        idle, busy = ("ready", "idle"), ("busy", "busy")
        long_name = "\U0001f600" * 40
        for label, row, word, expected in (
                ("idle", IDLE_FOOTER, idle, three),
                ("a turn", BUSY_FOOTER, busy, three),
                ("a task", IDLE_WITH_TASK, idle, three),
                ("a turn with a task", BUSY_WITH_TASK, busy, three),
                ("at the start of the row", "auto · Gemini 4 Neon · high", idle, three),
                ("no effort", footer("? for shortcuts", "auto · Gemini 4 Neon"), idle, two),
                ("no effort, with a task", footer("? for shortcuts", "auto · Gemini 4 Neon · 1 task(s) · /tasks"), idle, two),
                ("the keys of a menu", "  ↑/↓ Navigate · enter Select · esc Close", idle, None),
                ("the keys of a menu that reads as a turn", "enter to select · esc to cancel", busy, None),
                ("a cut row", "? for shortcuts      auto · Gemini 4 Ne…", idle, None),
                ("a cut effort", "? for shortcuts      auto · Gemini 4 Neon · hi", idle, None),
                ("no gap left", "? for shortcuts auto · Gemini 4 Neon · high", idle, None),
                ("an answer", "The first · the second · ", idle, None),
                ("one part", footer("? for shortcuts", "auto"), idle, None),
                ("a long part", footer("? for shortcuts", "auto · " + "x" * 41), idle, None),
                ("too many bytes", f"{long_name} · {long_name}", idle, None)):
            with self.subTest(label):
                self.terminal.status_line = row
                with patch.object(self.gate, "call", wraps=self.terminal.call) as calls:
                    status = self.gate.status()
                self.assertEqual((status["reason"], status["phase"]), word)
                self.assertTrue(status["ready"])
                self.assertEqual(status.get("context"), expected)
                self.assertEqual([call.args[0] for call in calls.call_args_list].count("capture-pane"), 1)
                self.assertLess(len(json.dumps({"id": "0" * 32, **status})) + 1, 1024)
        self.terminal.status_line = IDLE_FOOTER
        self.assertEqual(json.loads(self.session_for().snapshot())["context"], three)
        self.terminal.dialog = True
        status = self.gate.status()
        self.assertEqual((status["reason"], status["phase"], status.get("context")), ("dialog", None, None))
        self.terminal.dialog, self.terminal.dead = False, True
        self.assertNotIn("context", self.gate.status(), "the row of an earlier look")

    def test_dead_pane_refuses_send(self):
        self.terminal.dead = True
        status = self.gate.status()
        self.assertEqual(status["reason"], "unavailable")
        self.assertFalse(status["available"])
        self.assertFalse(self.send("dead pane"))
        self.assertEqual(self.terminal.pasted, [])

    def test_activity_row_dialog_and_garbled_screens_stay_safe(self):
        self.terminal.activity_row = "● [22:52:34] sudo -u gemini tee ..."
        self.terminal.dialog = True
        status = self.gate.status()
        self.assertEqual(status["reason"], "dialog")
        self.assertIsNone(status["phase"])
        self.assertFalse(self.send("dialog input"), "the word refuses a send")
        self.assertEqual(self.terminal.pasted, [])
        self.terminal.dialog = False
        self.terminal.activity_row = "\ufffd"
        result = self.gate.status()
        self.assertEqual(result["reason"], "unknown")
        self.assertIsNone(result["phase"])
        self.assertTrue(result["detail"])

    def test_unrecognized_running_pane_stays_unknown_with_reason(self):
        self.start_turn()
        self.terminal.running_command = True
        self.terminal.status_line = "Unrecognized screen"
        status = self.gate.status()
        self.assertEqual(status["reason"], "unknown")
        self.assertTrue(status["detail"])
        adapter = TranscriptAdapter(self.transcript, "synthetic", provider="gemini", input_uid=os.geteuid())
        adapter.exchange = lambda request, **kwargs: status
        snapshot = adapter.snapshot()
        self.assertIsNone(snapshot["phase"])
        self.assertTrue(snapshot["send"])

    def test_busy_detection_needs_a_readable_stable_pane(self):
        self.start_turn()
        self.terminal.running_command = True
        with patch.object(self.terminal, "screen", return_value=["\ufffd", self.terminal.status_line]):
            self.assertEqual(self.gate.status()["reason"], "unknown")
        for values in ({"pane_in_mode": 1}, {"pane_input_off": 1}):
            marker = dict(zip(FIELDS, map(int, self.terminal.marker().split(":"))))
            marker.update(values)
            with self.subTest(values=values), patch.object(
                    self.terminal, "marker", return_value=":".join(str(marker[name]) for name in FIELDS)):
                self.assertEqual(self.gate.status()["reason"], "unknown")
        original_call = self.gate.call
        captures = 0

        def changing_pane(command, *args, **kwargs):
            nonlocal captures
            if command == "capture-pane":
                captures += 1
            result = original_call(command, *args, **kwargs)
            if command == "display-message" and captures >= 1:
                return b"changed"
            return result

        with patch.object(self.gate, "call", side_effect=changing_pane):
            self.assertEqual(self.gate.status()["reason"], "unknown")

    def test_running_command_keeps_identity_and_switch_checks(self):
        self.start_turn()
        self.terminal.running_command = True
        with patch.object(self.gate, "probe_tag", "0" * 32):
            self.assertEqual(self.gate.status()["reason"], "unknown")
        self.gate.owner_ticks += 1
        self.assertEqual(self.gate.status()["reason"], "unavailable")
        self.gate.owner_ticks -= 1
        self.switch.write_text("disabled\n")
        self.assertEqual(self.gate.status()["reason"], "off")

    def test_undecodable_row_clears_current_turn(self):
        self.start_turn()
        with self.transcript.open("a", encoding="utf-8") as out:
            out.write("{corrupt json line\n")
        self.assertIsNone(self.gate.status()["turn"])

    def test_busy_send_ignores_legacy_queue_option(self):
        self.gate = self.make_gate(queues=False)
        self.start_turn()
        self.assertEqual(self.gate.status()["reason"], "busy")
        self.assertTrue(self.send("direct"))
        self.assertEqual(self.terminal.pasted, ["direct"])

    def test_model_and_tool_records_do_not_replace_operator_turn(self):
        turn = self.start_turn()
        for row in (
            {"step_index": 6, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE", "content": "working"},
            {"step_index": 7, "source": "MODEL", "type": "GENERIC", "status": "DONE", "content": "tool out"},
        ):
            self.terminal.record_raw(row)
        self.assertEqual(self.gate.status()["turn"], turn)

    def test_canceled_or_interrupt_record_clears_current_turn(self):
        self.start_turn()
        self.terminal.record_raw({"step_index": 8, "source": "MODEL", "type": "GENERIC",
                                  "status": "CANCELED", "content": INTERRUPT})
        self.assertIsNone(self.gate.status()["turn"])

    def test_screen_content_does_not_block_send(self):
        # One word refuses: `dialog`. No person has tried a paste into the menus of `agy`, so a send there takes
        # nothing. Every other word of the screen takes the text, as before.
        cases = (("draft", lambda t: setattr(t, "draft", "a local draft"), True),
                 ("dialog", lambda t: setattr(t, "dialog", True), False),
                 ("busy", lambda t: setattr(t, "status_line", "Compacting conversation"), True),
                 ("unknown", lambda t: setattr(t, "status_line", "\ufffd"), True))
        for reason, change, takes in cases:
            with self.subTest(reason):
                self.terminal.draft = ""
                self.terminal.dialog = False
                self.terminal.status_line = "auto · Gemini 4 Neon · high"
                change(self.terminal)
                self.assertEqual(self.gate.status()["reason"], reason)
                self.assertEqual(self.send(reason), takes)
        self.terminal.draft = ""
        self.terminal.dialog = False
        self.terminal.status_line = "auto · Gemini 4 Neon · high"
        self.terminal.stale = True
        self.assertFalse(self.send("changed at the last check"))
        self.assertEqual(self.terminal.pasted, [reason for reason, _, takes in cases if takes])

    def test_a_dialog_refuses_a_send_until_a_trial_says_otherwise(self):
        # No person has tried a paste into the menus of `agy`, so a send takes no text and no key while the look
        # says `dialog`. Each screen of the table reads as `dialog`; the idle screen that follows takes the text.
        rule = "─" * WIDTH
        menus = (
            ("the upgrade question", [rule, "❯ ", "Upgrade to Antigravity CLI", rule, IDLE_FOOTER], (2, 1)),
            ("a permission for a command", ["> Run the tide table", "● Running (sleep 60)", rule,
                                            "Do you want to proceed?", "> 1. Yes", "  2. No", BUSY_FOOTER], (0, 3)),
            ("a permission with one answer", ["● touch chosen", "Allow once?", "> 1. Yes", "  2. No", rule,
                                              IDLE_FOOTER], (2, 1)),
        )
        for name, rows, cursor in menus:
            with self.subTest(name):
                self.terminal.status_line = "auto · Gemini 4 Neon · high"
                self.terminal.rows, self.terminal.cursor = rows, cursor
                # The send makes its own look under the input lock, so the look of an earlier request says nothing.
                self.assertFalse(self.send("an invented message"))
                self.assertEqual((self.terminal.pasted, self.terminal.keys), ([], []))
                self.assertEqual(self.gate.status()["reason"], "dialog")
                # The menu is gone, and the idle screen takes the text.
                self.terminal.rows = self.terminal.cursor = None
                self.assertTrue(self.send("an invented message"))
                self.assertEqual(self.terminal.pasted, ["an invented message"])
                self.terminal.pasted.clear()

    def test_both_command_names_and_an_interpreter_take_a_message(self):
        for program in ("agy", "gemini", "node"):
            with self.subTest(program), patch("parlor_room.terminal_owner.process_command",
                                              return_value=("node", ["node", "/opt/bin/gemini"])):
                self.terminal.program = program
                self.assertTrue(self.send(program))
        self.assertEqual(self.terminal.pasted, ["agy", "gemini", "node"])

    def test_a_program_that_ended_gets_no_text_and_the_handler_names_it(self):
        server = socketserver.UnixStreamServer(str(self.gate.endpoint), GeminiHandler)
        server.gate = self.gate
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(server.shutdown)
        adapter = TranscriptAdapter(self.transcript, str(self.gate.endpoint), provider="gemini",
                                    input_uid=os.geteuid())
        request = {"type": "send", "transcript": self.identity(), "text": "echo must not run",
                   "owner_generation": self.gate.generation}

        def end():
            self.terminal.program = "bash"

        with redirect_stderr(StringIO()):
            for name, before_paste in (("after the look", end), ("before the look", None)):
                with self.subTest(name):
                    self.terminal.program = "agy" if before_paste else "bash"
                    self.terminal.before_paste = before_paste
                    reply = adapter.exchange(request, timeout=3)
                    self.assertEqual((reply["accepted"], reply["reason"]), (False, "ended"))
        self.assertEqual((self.terminal.pasted, self.rows()), ([], []))

    def test_gemini_read_and_send_before_and_after_restart(self):
        self.gate = self.make_gate(session_name="gemini-desk", session_id="gemini-01")
        sock_server = socketserver.UnixStreamServer(str(self.gate.endpoint), GeminiHandler)
        sock_server.gate = self.gate
        self.addCleanup(sock_server.server_close)
        thread = threading.Thread(target=sock_server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(sock_server.shutdown)

        adapter = TranscriptAdapter(self.transcript, str(self.gate.endpoint), provider="gemini",
                                    input_uid=os.geteuid())
        with patch.dict(sessions.ADAPTERS, {"gemini": lambda cfg: adapter}):
            session = sessions.Session({"id": "gemini-1", "provider": "gemini", "label": "Gemini", "send": True})

        # Before restart: read and send.
        before = json.loads(session.snapshot())
        self.assertTrue(before["send"])
        session.send("before restart", before["generation"])
        self.terminal.finish_turn()
        session.refreshed = 0
        after_first = json.loads(session.snapshot())
        self.assertEqual([ev["text"] for ev in after_first["events"]], ["before restart"])

        # Restart: old pane dies, new pane %2 starts alongside unrelated bash pane %3.
        pid = os.getpid()
        ticks = process_start(pid)
        self.terminal.pane_id = "%2"
        self.terminal.panes = [
            f"%1\t{pid}\t1\tgemini-desk\tgemini-01\tagy",
            f"%2\t{pid}\t0\tgemini-desk\tgemini-01\tagy",
            f"%3\t{pid + 100}\t0\tother\tother-01\tbash",
        ]
        self.gate.owner_ticks = ticks + 1

        with patch("parlor_room.terminal_owner.pane_descendants", return_value=[(pid, ticks, 0)]), \
                patch("parlor_room.terminal_owner.process_command", return_value=("agy", ["agy"])):
            session.refreshed = 0
            restarted = json.loads(session.snapshot())
            self.assertTrue(restarted["send"])
            self.assertEqual(self.gate.pane, "%2")
            self.assertNotEqual(restarted["generation"], before["generation"])
            with self.assertRaises(ValueError):
                session.send("stale draft", before["generation"])
            session.send("after restart", restarted["generation"])
        self.terminal.finish_turn()
        session.refreshed = 0
        final = json.loads(session.snapshot())
        self.assertEqual([ev["text"] for ev in final["events"]], ["before restart", "after restart"])

    def test_foreground_loss_and_stale_generation_block_input(self):
        with patch("parlor_room.terminal_owner.foreground_in_pane", return_value=False):
            self.assertFalse(self.send("wrong foreground"))
        self.assertFalse(self.gate.send({"type": "send", "text": "old draft", "transcript": self.identity(),
                                        "owner_generation": "stale"}, os.geteuid()))
        self.assertEqual(self.terminal.pasted, [])

    def test_stale_process_refuses_send(self):
        self.start_turn()
        self.gate.owner_ticks += 1
        self.assertEqual(self.gate.status()["reason"], "unavailable")
        self.assertFalse(self.send("stale provider"))
        self.gate.owner_ticks -= 1
        self.terminal.pid += 1
        self.assertEqual(self.gate.status()["reason"], "unavailable")
        self.assertFalse(self.send("stale pane"))
        self.assertEqual(self.terminal.pasted, [])

    def test_owner_switch_off_refuses(self):
        self.start_turn()
        self.switch.write_text("disabled\n")
        self.assertEqual(self.gate.status()["reason"], "off")
        self.assertFalse(self.send("disabled"))

    def test_handler_refuses_wrong_peer_and_unsupported_controls(self):
        server = socketserver.UnixStreamServer(str(self.gate.endpoint), GeminiHandler)
        server.gate = self.gate
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(server.shutdown)

        def ask(request):
            with socket.socket(socket.AF_UNIX) as client:
                client.connect(str(self.gate.endpoint))
                client.sendall(json.dumps({"id": secrets.token_hex(16), **request}).encode() + b"\n")
                return client.makefile("rb").readline()

        turn = self.start_turn()
        with redirect_stderr(StringIO()) as log:
            # Wrong peer UID is rejected without sending a reply and audited.
            with patch("parlor_room.gemini_terminal.peer_uid", return_value=os.geteuid() + 1):
                try:
                    self.assertEqual(ask({"type": "status"}), b"")
                except (ConnectionResetError, BrokenPipeError):
                    pass
            for action in ("edit", "delete", "run", "steer"):
                # The same answer as for any other word that the gate does not know.
                reply = json.loads(ask({"type": action, "text": "x"}))
                reply.pop("id")
                self.assertEqual(reply, {"accepted": False})
                self.assertNotIn(f'"action":"gate_{action}"', log.getvalue())
            status = json.loads(ask({"type": "status"}))
            # The first 5 seconds of the gate are over.
            self.gate.last_escape -= 5
            reply = json.loads(ask({"type": "stop", "turn": turn, "transcript": self.identity(),
                                    "owner_generation": self.gate.generation}))
        self.assertTrue(status["controls"]["stop"])
        self.assertEqual(status["turn"], turn)
        self.assertEqual((reply["accepted"], reply["result"], self.terminal.keys), (True, "pressed", ["Escape"]))
        self.assertFalse(any(status["controls"][key] for key in ("edit", "delete", "run", "steer")))
        self.assertIn('"action":"gate_request","result":"peer_refused"', log.getvalue())
        self.assertEqual(log.getvalue().count('"action":"gate_request","result":"invalid"'), 4)
        self.assertEqual(log.getvalue().count('"action":"gate_stop"'), 1)
        self.assertIn('"action":"gate_stop","result":"pressed"', log.getvalue())
        self.assertEqual(self.terminal.pasted, [])


if __name__ == "__main__":
    unittest.main()
