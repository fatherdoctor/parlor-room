import json
import os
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
from parlor_room.terminal_gate import FIELDS, DeliveryUnconfirmed
from parlor_room.transcript import TranscriptAdapter, process_start
from parlor_room import server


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
        self.status_line = "auto · Gemini 4 Neon · high"
        self.draft = ""
        self.dialog = False
        self.running_command = False
        self.activity_row = None
        self.task_rows = []
        self.task_rule = False
        self.stale = False
        self.buffer = None
        self.queued = []
        self.pasted = []
        self.step = 0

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
        for text in self.queued:
            self.record(text)
        self.queued.clear()

    def task_block(self):
        return list(self.task_rows) + (["────"] if self.task_rule else [])

    def screen(self):
        if self.running_command:
            return ["Command output", "Still working", *self.task_block(), self.status_line,
                    "Upgrade to Antigravity CLI" if self.dialog else ""]
        middle = "Upgrade to Antigravity CLI" if self.dialog else "────"
        rows = ["────", "❯ " + self.draft, middle, *self.task_block()]
        if self.activity_row is not None:
            rows.append(self.activity_row)
        rows.append(self.status_line)
        return rows

    def marker(self):
        values = dict.fromkeys(FIELDS, 0)
        values.update(pane_pid=self.pid, session_attached=1, server_sessions=1, session_windows=1,
                      window_panes=1, cursor_x=2 + len(self.draft), cursor_y=1)
        return ":".join(str(values[name]) for name in FIELDS)

    def call(self, command, *args, data=None, timeout=0.6):
        if command == "show-options":
            return (self.tag + "\n").encode()
        if command == "display-message":
            return (self.marker() + "\n").encode()
        if command == "capture-pane":
            return ("\n".join(self.screen()) + "\n").encode()
        if command == "load-buffer":
            self.buffer = data
            return b""
        if command == "delete-buffer":
            return b""
        if command == "if-shell":
            submit = args[4]
            if self.stale:
                return b"stale\n"
            if "paste-buffer" in submit:
                text = self.buffer.decode()
                self.pasted.append(text)
                if self.status_line.startswith("esc to cancel"):
                    self.queued.append(text)
                else:
                    self.record(text)
                    self.status_line = ("esc to cancel · auto · Gemini 4 Neon · high"
                                        if self.status_line == "auto · Gemini 4 Neon · high" else
                                        "esc to cancel" + self.status_line[len("? for shortcuts"):])
            else:
                raise AssertionError("unexpected terminal input")
            return b"sent\n"
        raise AssertionError(f"unexpected tmux command {command}")


@unittest.skipIf(os.geteuid() == 0, "the owner gate must run without root")
class GeminiGateTests(unittest.TestCase):
    def setUp(self):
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

    def config(self, queues=True, stop=True, provider="gemini", profiles=None):
        pid = os.getpid()
        ticks = process_start(pid)
        automatic = {
            "pane_pid": pid, "pane_start_ticks": ticks, "enable_file": str(self.switch),
            "phase_offset": 2, "queues_while_busy": queues,
            "profiles": profiles if profiles is not None else {
                "auto · Gemini 4 Neon · high": {"phase": "idle", "composer": COMPOSER},
                "esc to cancel · auto · Gemini 4 Neon · high": {"phase": "busy", "composer": COMPOSER}},
        }
        if stop:
            automatic["stop"] = {"interrupt_prefixes": [INTERRUPT]}
        return {"provider": provider, "owner_tag": self.tag,
                "owner_process": {"pid": pid, "start_ticks": ticks},
                "tmux_socket": str(self.root / "native.sock"), "gate_socket": str(self.root / "bridge.sock"),
                "transcript": str(self.transcript), "input_lock": str(self.root / "input.lock"),
                "caller_uid": os.geteuid(), "pane": "%1", "automatic": automatic}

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

    def test_registration_needs_gemini_and_reviewed_profiles(self):
        with self.assertRaises(ValueError):
            GeminiGate(self.config(provider="claude"))
        with self.assertRaises(ValueError):
            GeminiGate(self.config(profiles={"esc to cancel · auto · Gemini 4 Neon · high": {"phase": "busy", "composer": COMPOSER}}))
        with self.assertRaises(ValueError):
            GeminiGate(self.config(profiles={"auto · Gemini 4 Neon · high": {"phase": "idle", "composer": COMPOSER}}))
        with self.assertRaises(ValueError):
            GeminiGate(self.config(profiles={"auto · Gemini 4 Neon · high": {"phase": "waiting", "composer": COMPOSER}}))
        bad_stop = self.config()
        bad_stop["automatic"]["stop"] = {"interrupt_prefixes": ["   "]}
        with self.assertRaises(ValueError):
            GeminiGate(bad_stop)
        quiet = GeminiGate(self.config(queues=False, stop=False,
                                       profiles={"auto · Gemini 4 Neon · high": {"phase": "idle", "composer": COMPOSER}}))
        self.assertEqual(quiet.controls(), {"send": True, "queue": False, "stop": False, "edit": False,
                                            "delete": False, "run": False, "steer": False})

    def test_one_literal_send_with_receipt(self):
        self.assertTrue(self.send("check ; literal $value"))
        self.assertEqual(self.terminal.pasted, ["check ; literal $value"])
        self.assertIn("check ; literal $value", self.rows()[0]["content"])
        self.assertEqual(self.gate.status()["queued"], 0)

    def test_queued_send_waits_for_its_record(self):
        turn = self.start_turn()
        status = self.gate.status()
        self.assertTrue(status["ready"])
        self.assertEqual((status["phase"], status["turn"]), ("busy", turn))
        with self.assertRaises(DeliveryUnconfirmed):
            self.send("queued note")
        self.assertEqual(self.terminal.queued, ["queued note"])
        self.assertEqual(self.gate.status()["queued"], 1)
        self.terminal.finish_turn()
        self.assertEqual(self.gate.status()["queued"], 0)
        self.assertEqual(sum("queued note" in row["content"] for row in self.rows()), 1)

    def test_running_command_without_composer_is_busy_and_send_is_held(self):
        self.start_turn()
        self.terminal.running_command = True
        adapter = TranscriptAdapter(self.transcript, "synthetic", provider="gemini", input_uid=os.geteuid())
        adapter.exchange = lambda request, **kwargs: self.gate.status()
        with patch.dict(server.ADAPTERS, {"gemini": lambda config: adapter}):
            session = server.Session({"id": "demo", "provider": "gemini", "label": "Demo", "send": True})
        status = self.gate.status()
        self.assertEqual((status["reason"], status["phase"]), ("busy", "busy"))
        self.assertFalse(status["ready"])
        snapshot = json.loads(session.snapshot())
        self.assertEqual(snapshot["status"], "Working")
        self.assertTrue(snapshot["hold"])
        session.send("Hold this message", snapshot["generation"])
        held = json.loads(session.snapshot())
        self.assertEqual(held["controls"]["queued"], ["Hold this message"])
        self.assertEqual(self.terminal.pasted, [])
        self.assertFalse(self.send("No native input without a composer"))
        self.assertEqual(self.terminal.pasted, [])
        self.terminal.running_command = False
        self.terminal.finish_turn()
        session.refreshed = 0
        with patch.object(adapter, "send") as deliver:
            session.snapshot()
            deliver.assert_called_once_with("Hold this message", snapshot["generation"])

    def test_running_command_prompt_keeps_dialog_state(self):
        self.start_turn()
        self.terminal.running_command = True
        self.terminal.dialog = True
        status = self.gate.status()
        self.assertEqual(status["reason"], "dialog")
        self.assertIsNone(status["phase"])
        self.assertFalse(self.send("Do not answer the prompt"))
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

    def test_activity_row_above_idle_footer_without_composer_is_busy_and_held(self):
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
                self.assertFalse(status["ready"])
                self.assertFalse(self.send("No native input without a composer"))
        self.assertEqual(self.terminal.pasted, [])

    def task_gate(self):
        self.gate = self.make_gate(profiles={
            IDLE_FOOTER: {"phase": "idle", "composer": COMPOSER},
            BUSY_FOOTER: {"phase": "busy", "composer": COMPOSER},
        })
        self.terminal.task_rows = [TASK_ROW]
        self.terminal.task_rule = True

    def session_for(self):
        adapter = TranscriptAdapter(self.transcript, "synthetic", provider="gemini", input_uid=os.geteuid())
        adapter.exchange = lambda request, **kwargs: self.gate.status()
        with patch.dict(server.ADAPTERS, {"gemini": lambda config: adapter}):
            return server.Session({"id": "demo", "provider": "gemini", "label": "Demo", "send": True})

    def test_working_gemini_with_background_task_reads_busy_and_queues(self):
        # The screen of the field report: a turn runs, one task row and its rule sit
        # between the composer and the footer, and the footer counts the task.
        self.task_gate()
        turn = self.start_turn()
        self.terminal.status_line = BUSY_WITH_TASK
        session = self.session_for()
        status = self.gate.status()
        self.assertEqual((status["reason"], status["phase"], status["turn"]), ("ready", "busy", turn))
        self.assertEqual(json.loads(session.snapshot())["status"], "Working")
        with self.assertRaises(DeliveryUnconfirmed):
            self.send("queued behind the command")
        self.assertEqual(self.terminal.queued, ["queued behind the command"])
        self.assertEqual(self.gate.status()["queued"], 1)
        # The turn ends while the task is still listed: back to idle with no reload.
        self.terminal.finish_turn()
        self.terminal.status_line = IDLE_WITH_TASK
        status = self.gate.status()
        self.assertEqual((status["reason"], status["phase"], status["queued"]), ("ready", "idle", 0))
        session.refreshed = 0
        self.assertNotEqual(json.loads(session.snapshot())["status"], "Working")

    def test_working_gemini_with_task_and_hidden_composer_is_busy(self):
        self.task_gate()
        self.start_turn()
        self.terminal.running_command = True
        self.terminal.status_line = BUSY_WITH_TASK
        status = self.gate.status()
        self.assertEqual((status["reason"], status["phase"]), ("busy", "busy"))
        self.assertFalse(self.send("No native input without a composer"))
        self.assertEqual(self.terminal.pasted, [])

    def test_idle_gemini_with_background_task_reads_idle_and_sends(self):
        self.task_gate()
        self.terminal.status_line = IDLE_WITH_TASK
        for rows, rule in (([TASK_ROW], True), ([TASK_ROW, TASK_ROW], True), ([TASK_ROW], False)):
            with self.subTest(rows=len(rows), rule=rule):
                self.terminal.task_rows, self.terminal.task_rule = rows, rule
                status = self.gate.status()
                self.assertEqual((status["reason"], status["phase"]), ("ready", "idle"))
        # The count can also show while no task row is drawn.
        self.terminal.task_rows, self.terminal.task_rule = [], False
        self.assertEqual(self.gate.status()["reason"], "ready")
        self.terminal.task_rows, self.terminal.task_rule = [TASK_ROW], True
        self.assertTrue(self.send("idle with a task"))
        self.assertEqual(self.terminal.pasted, ["idle with a task"])
        self.assertIn("idle with a task", self.rows()[-1]["content"])

    def test_task_layouts_nobody_reviewed_stay_unknown(self):
        self.task_gate()
        right = "auto · Gemini 4 Neon · high"
        footers = (
            footer("? for shortcuts", "auto · Gemini 4 Neon · low · 1 task(s) · /tasks"),
            footer("? for shortcutz", right + " · 1 task(s) · /tasks"),
            footer("? for shortcuts", right + " · 0 task(s) · /tasks"),
            footer("? for shortcuts", right + " · 1000 task(s) · /tasks"),
            footer("? for shortcuts", right + " · 1 tasks · /tasks"),
            footer("? for shortcuts", right + " · 1 task(s) · /tasks · 1 task(s) · /tasks"),
            footer("? for shortcuts", "1 task(s) · " + right + " · /tasks"),
            footer("? for shortcuts", right + " · 1 task(s) · /tasks \ufffd"),
            "? for shortcuts " + right + " · 1 task(s) · /tasks",
        )
        for line in footers:
            with self.subTest(footer=line):
                self.terminal.status_line = line
                result = self.gate.status()
                self.assertEqual(result["reason"], "unknown")
                self.assertIsNone(result["phase"])
                self.assertFalse(self.send("blocked"))
        self.terminal.status_line = IDLE_WITH_TASK
        blocks = (
            ([TASK_ROW] * 9, True),
            (["  ● not a task row"], True),
            ([TASK_ROW, "garbled line"], True),
            ([TASK_ROW + "\ufffd"], True),
            ([TASK_ROW, "────", "────"], False),
            (["────"], False),
        )
        for rows, rule in blocks:
            with self.subTest(rows=rows, rule=rule):
                self.terminal.task_rows, self.terminal.task_rule = rows, rule
                result = self.gate.status()
                self.assertEqual(result["reason"], "unknown")
                self.assertFalse(self.send("blocked"))
        self.terminal.task_rows, self.terminal.task_rule = [TASK_ROW] * 9, True
        self.terminal.running_command = True
        self.assertEqual(self.gate.status()["reason"], "unknown")
        self.assertEqual(self.terminal.pasted, [])

    def test_task_count_never_picks_between_two_reviewed_footers(self):
        right = "auto · Gemini 4 Neon · high"
        self.gate = self.make_gate(profiles={
            footer("? for shortcuts", right): {"phase": "idle", "composer": COMPOSER},
            footer("? for shortcuts", right + " · /tasks"): {"phase": "busy", "composer": COMPOSER},
        })
        self.terminal.status_line = footer("? for shortcuts", right + " · 1 task(s) · /tasks")
        self.assertEqual(self.gate.status()["reason"], "unknown")
        # A reviewed line that already holds a count is matched exactly, never widened.
        self.gate = self.make_gate(profiles={
            footer("? for shortcuts", right + " · 1 task(s)"): {"phase": "idle", "composer": COMPOSER},
            footer("esc to cancel", right): {"phase": "busy", "composer": COMPOSER},
        })
        self.terminal.status_line = footer("? for shortcuts", right + " · 2 task(s)")
        self.assertEqual(self.gate.status()["reason"], "unknown")
        self.terminal.status_line = footer("? for shortcuts", right + " · 1 task(s)")
        self.assertEqual(self.gate.status()["reason"], "ready")

    def test_row_below_the_footer_stays_unknown(self):
        self.task_gate()
        self.terminal.status_line = IDLE_WITH_TASK
        rows = self.terminal.screen() + ["something under the footer"]
        with patch.object(self.terminal, "screen", return_value=rows):
            self.assertEqual(self.gate.status()["reason"], "unknown")
            self.assertFalse(self.send("blocked"))
        self.assertEqual(self.terminal.pasted, [])

    def test_activity_row_dialog_and_garbled_screens_stay_safe(self):
        self.terminal.activity_row = "● [22:52:34] sudo -u gemini tee ..."
        self.terminal.dialog = True
        status = self.gate.status()
        self.assertEqual(status["reason"], "dialog")
        self.assertIsNone(status["phase"])
        self.assertFalse(self.send("Do not answer the prompt"))
        self.terminal.dialog = False
        for row in ("● not a wait row", "● [22:52:34]", "● [25:00:00] bad hour", "garbled line", "\ufffd"):
            with self.subTest(row=row):
                self.terminal.activity_row = row
                result = self.gate.status()
                self.assertEqual(result["reason"], "unknown")
                self.assertIsNone(result["phase"])
                self.assertTrue(result["detail"])
        self.terminal.activity_row = "● [22:52:34] sudo -u gemini tee ..."
        self.terminal.status_line = "Unrecognized footer"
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
        self.assertFalse(snapshot["send"])
        self.assertIn(status["detail"], snapshot["status"])

    def test_busy_detection_needs_a_readable_stable_pane_and_modal_profile(self):
        self.start_turn()
        self.terminal.running_command = True
        for rows in (["\ufffd", self.terminal.status_line],
                     [self.terminal.status_line, "Unrecognized footer"]):
            with self.subTest(rows=rows), patch.object(self.terminal, "screen", return_value=rows):
                self.assertEqual(self.gate.status()["reason"], "unknown")
        for values in ({"pane_in_mode": 1}, {"pane_input_off": 1}, {"window_panes": 2}):
            marker = dict(zip(FIELDS, map(int, self.terminal.marker().split(":"))))
            marker.update(values)
            with self.subTest(values=values), patch.object(
                    self.terminal, "marker", return_value=":".join(str(marker[name]) for name in FIELDS)):
                self.assertEqual(self.gate.status()["reason"], "unknown")
        with patch.dict(self.gate.automatic["profiles"], {
                self.terminal.status_line: {"phase": "busy", "composer": {}}}):
            self.assertEqual(self.gate.status()["reason"], "unknown")
        original_call = self.gate.call
        captures = 0

        def changing_pane(command, *args, **kwargs):
            nonlocal captures
            if command == "capture-pane":
                captures += 1
            result = original_call(command, *args, **kwargs)
            if command == "display-message" and captures >= 2:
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

    def test_duplicate_queued_sends_require_two_receipts_across_polls(self):
        self.start_turn()
        for _ in range(2):
            with self.assertRaises(DeliveryUnconfirmed):
                self.send("same note")
        self.assertEqual(self.gate.status()["queued"], 2)
        # Poll 1: one receipt settles only the first of the two identical queued sends.
        self.terminal.record("same note")
        self.assertEqual(self.gate.status()["queued"], 1)
        # Poll 2 (no new receipt): the first receipt must NOT be reused to clear the second send.
        self.assertEqual(self.gate.status()["queued"], 1)
        # Poll 3: second distinct receipt settles the remaining queued send.
        self.terminal.record("same note")
        self.assertEqual(self.gate.status()["queued"], 0)

    def test_undecodable_row_clears_current_turn(self):
        self.start_turn()
        with self.transcript.open("a", encoding="utf-8") as out:
            out.write("{corrupt json line\n")
        self.assertIsNone(self.gate.status()["turn"])

    def test_busy_send_refused_until_queueing_is_proven(self):
        self.gate = self.make_gate(queues=False)
        self.start_turn()
        self.assertEqual(self.gate.status()["reason"], "busy")
        self.assertFalse(self.send("not queued"))
        self.assertEqual(self.terminal.pasted, [])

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

    def test_ambiguous_prompt_refuses_send(self):
        self.start_turn()
        cases = (("draft", lambda t: setattr(t, "draft", "a local draft")),
                 ("dialog", lambda t: setattr(t, "dialog", True)),
                 ("unknown", lambda t: setattr(t, "status_line", "Compacting conversation")))
        for reason, change in cases:
            with self.subTest(reason):
                self.terminal.draft = ""
                self.terminal.dialog = False
                self.terminal.status_line = "esc to cancel · auto · Gemini 4 Neon · high"
                change(self.terminal)
                self.assertEqual(self.gate.status()["reason"], reason)
                self.assertFalse(self.send("blocked"))
        self.terminal.draft = ""
        self.terminal.dialog = False
        self.terminal.status_line = "esc to cancel · auto · Gemini 4 Neon · high"
        self.terminal.stale = True
        self.assertFalse(self.send("changed at the last check"))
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
        thread = threading.Thread(target=server.serve_forever, daemon=True)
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
                self.assertEqual(json.loads(ask({"type": action, "text": "x"}))["reason"], "unsupported")
            status = json.loads(ask({"type": "status"}))
            with patch.object(self.gate, "call") as terminal_call:
                reply = json.loads(ask({"type": "stop", "turn": turn, "transcript": self.identity(),
                                        "owner_generation": self.gate.generation}))
                terminal_call.assert_not_called()
        self.assertFalse(status["controls"]["stop"])
        self.assertEqual(status["turn"], turn)
        self.assertFalse(reply["accepted"])
        self.assertEqual(reply["reason"], "unsupported")
        self.assertFalse(any(status["controls"][key] for key in ("edit", "delete", "run", "steer")))
        self.assertIn('"action":"gate_request","result":"peer_refused"', log.getvalue())
        self.assertIn('"action":"gate_edit","result":"unsupported"', log.getvalue())
        self.assertIn('"action":"gate_stop","result":"unsupported"', log.getvalue())
        self.assertEqual(self.terminal.pasted, [])


if __name__ == "__main__":
    unittest.main()
