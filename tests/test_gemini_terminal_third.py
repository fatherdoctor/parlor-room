"""Screen, status, restart and handler tests split from test_gemini_terminal.py so each file stays under 600 working lines."""
import json
import os
import secrets
import socket
import socketserver
import threading
import unittest
from contextlib import redirect_stderr
from io import StringIO
from unittest.mock import patch

from parlor_room.gemini_terminal import GeminiHandler
from parlor_room.terminal_gate import FIELDS
from parlor_room.transcript import TranscriptAdapter, process_start
from parlor_room import sessions

try:
    from . import test_gemini_terminal as base
except ImportError:  # `discover -s tests` loads each file as a top-level module.
    import test_gemini_terminal as base

BUSY_FOOTER, BUSY_WITH_TASK = base.BUSY_FOOTER, base.BUSY_WITH_TASK
COMPOSER, INTERRUPT, TASK_ROW, WIDTH = base.COMPOSER, base.INTERRUPT, base.TASK_ROW, base.WIDTH
IDLE_FOOTER, IDLE_WITH_TASK, footer = base.IDLE_FOOTER, base.IDLE_WITH_TASK, base.footer


@unittest.skipIf(os.geteuid() == 0, "the owner gate must run without root")
class GeminiGateMoreTests(base.GeminiGateCase, unittest.TestCase):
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
            with patch("parlor_room.gemini_terminal.peer_identity", return_value=(os.getpid(), os.geteuid() + 1)):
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
