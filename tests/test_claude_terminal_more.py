"""Additional Claude gate tests split from tests/test_claude_terminal.py so each file stays at 600 working lines
or fewer.
"""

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

from parlor_room import sessions
from parlor_room.claude_terminal import ClaudeHandler
from parlor_room.messages import MessageError
from parlor_room.terminal_gate import AgentEnded, DeliveryUnconfirmed
from parlor_room.terminal_owner import process_stat
from parlor_room.transcript import TranscriptAdapter, process_start

try:
    from . import test_claude_terminal
except ImportError:  # `discover -s tests` loads each file as a top-level module.
    import test_claude_terminal


@unittest.skipIf(os.geteuid() == 0, "the owner gate must run without root")
class ClaudeGateMoreTests(test_claude_terminal.ClaudeGateFixture, unittest.TestCase):
    def test_a_program_that_ended_gets_no_text(self):
        def end():
            self.terminal.program = "bash"

        for name, when in (("before the look", end), ("after the look", None)):
            with self.subTest(name):
                self.terminal.program = "claude"
                self.terminal.before_paste = None if when else end
                if when:
                    when()
                with self.assertRaises(AgentEnded):
                    self.send("echo must not run")
                self.assertEqual((self.terminal.pasted, self.rows()), ([], []))

    def test_a_change_between_the_paste_and_enter_gets_no_enter(self):
        alive = True

        def another_program():
            self.terminal.program = "vim"

        def process_gone():
            nonlocal alive
            alive = False

        def other_ticks():
            self.gate.owner_ticks += 1

        def other_tag():
            self.terminal.tag = "0" * 32

        def no_answer():
            self.terminal.silent = True

        # tmux itself sees a change of the program and of the tag, so these also stop an Enter after the look.
        cases = (
            ("another program", "claude", "after_paste", another_program, AgentEnded),
            ("the shell's name, no process", "bash", "after_paste", process_gone, AgentEnded),
            ("other start ticks", "claude", "after_paste", other_ticks, DeliveryUnconfirmed),
            ("another owner tag", "claude", "after_paste", other_tag, DeliveryUnconfirmed),
            ("no answer of tmux", "claude", "after_paste", no_answer, DeliveryUnconfirmed),
            ("another program", "claude", "before_enter", another_program, AgentEnded),
            ("another owner tag", "claude", "before_enter", other_tag, DeliveryUnconfirmed),
            ("no answer of tmux", "claude", "before_enter", no_answer, DeliveryUnconfirmed),
        )
        with redirect_stderr(StringIO()), \
                patch("parlor_room.terminal_owner.process_command",
                      side_effect=lambda pid, uid: ("claude", ["claude"]) if alive else None), \
                patch("parlor_room.terminal_owner.process_stat",
                      side_effect=lambda pid, uid: process_stat(pid, uid) if alive else None):
            for name, program, moment, change, error in cases:
                with self.subTest(name, moment=moment):
                    alive = True
                    self.terminal = test_claude_terminal.FakeTerminal(os.getpid(), self.tag, self.transcript)
                    self.gate = self.make_gate()
                    self.terminal.program = program
                    setattr(self.terminal, moment, change)
                    with self.assertRaises(error):
                        self.send("echo must not run")
                    self.assertEqual((self.terminal.pasted, self.terminal.entered, self.rows()),
                                     (["echo must not run"], [], []))

    def test_the_name_of_an_interpreter_counts_only_for_the_provider(self):
        for program, command, accepted in (
            ("Claude", None, True),
            ("node", ("node", ["node", "--no-warnings", "/opt/bin/claude"]), True),
            ("node", ("claude", ["node", "/opt/cli.js"]), True),
            ("node", ("node", ["node", "/opt/server.js"]), False),
            ("node", None, False),
            # A script that started the provider and waits for it shows as its shell.
            ("bash", ("claude", ["claude"]), True),
            ("bash", ("bash", ["bash"]), False),
            ("fish", ("claude", ["claude"]), False),
            ("", ("claude", ["claude"]), False),
        ):
            with self.subTest(program=program, command=command), patch(
                    "parlor_room.terminal_owner.process_command", return_value=command):
                self.assertIs(self.gate.program_accepted(program), accepted)

    def test_a_shell_in_front_of_a_stopped_provider_does_not_count(self):
        with patch("parlor_room.terminal_owner.process_command", return_value=("claude", ["claude"])), patch(
                "parlor_room.terminal_owner.foreground_in_pane", return_value=False):
            self.assertFalse(self.gate.program_accepted("bash"))

    def test_a_program_name_with_tmux_format_characters_is_never_compared(self):
        self.gate.owner_commands = ("claude", "x}},1")
        self.terminal.program = "x}},1"
        self.assertEqual(self.gate.program(), "")
        with self.assertRaises(AgentEnded):
            self.send("must not be typed")
        self.assertEqual(self.terminal.pasted, [])

    def test_the_handler_names_an_ended_agent_and_the_page_keeps_the_text(self):
        server = socketserver.UnixStreamServer(str(self.gate.endpoint), ClaudeHandler)
        server.gate = self.gate
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(server.shutdown)
        adapter = TranscriptAdapter(self.transcript, str(self.gate.endpoint), provider="claude",
                                    input_uid=os.geteuid())
        generation = adapter.snapshot()["generation"]
        self.terminal.before_paste = lambda: setattr(self.terminal, "program", "bash")
        with redirect_stderr(StringIO()) as log:
            reply = adapter.exchange({"type": "send", "transcript": self.identity(), "text": "echo must not run",
                                      "owner_generation": self.gate.generation}, timeout=3)
            self.assertEqual((reply["accepted"], reply["reason"]), (False, "ended"))
            # The server answers a MessageError with its own words, and the page shows them beside the text.
            with self.assertRaisesRegex(MessageError, r"^The agent has ended\.$"):
                adapter.send("echo must not run", generation)
        self.assertIn('"action":"gate_send","result":"refused"', log.getvalue())
        self.assertIsNone(adapter.receipt)
        self.assertEqual(self.terminal.pasted, [])

    def test_a_process_that_ended_before_the_send_has_the_same_words(self):
        pid = os.getpid()
        adapter = TranscriptAdapter(self.transcript, str(self.gate.endpoint), provider="claude",
                                    input_uid=os.geteuid(),
                                    owner_process={"pid": pid, "start_ticks": process_start(pid) + 1})
        with patch.object(adapter, "exchange") as exchange, \
                self.assertRaisesRegex(MessageError, "The agent has ended"):
            adapter.send("echo must not run", "0" * 32)
        exchange.assert_not_called()

    def test_claude_read_and_send_before_and_after_restart(self):
        self.gate = self.make_gate(session_name="claude-desk", session_id="claude-01")
        sock_server = socketserver.UnixStreamServer(str(self.gate.endpoint), ClaudeHandler)
        sock_server.gate = self.gate
        self.addCleanup(sock_server.server_close)
        thread = threading.Thread(target=sock_server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(sock_server.shutdown)

        adapter = TranscriptAdapter(self.transcript, str(self.gate.endpoint), provider="claude",
                                    input_uid=os.geteuid())
        with patch.dict(sessions.ADAPTERS, {"claude": lambda cfg: adapter}):
            session = sessions.Session({"id": "claude-1", "provider": "claude", "label": "Claude", "send": True})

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
            f"%1\t{pid}\t1\tclaude-desk\tclaude-01\tclaude",
            f"%2\t{pid}\t0\tclaude-desk\tclaude-01\tclaude",
            f"%3\t{pid + 100}\t0\tother\tother-01\tbash",
        ]
        self.gate.owner_ticks = ticks + 1

        with patch("parlor_room.terminal_owner.pane_descendants", return_value=[(pid, ticks, 0)]), \
                patch("parlor_room.terminal_owner.process_command", return_value=("claude", ["claude"])):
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

    def test_handler_refuses_edit_delete_run_and_steer_without_terminal_input(self):
        # Stop has its own tests in test_stop_turn.py.
        server = socketserver.UnixStreamServer(str(self.gate.endpoint), ClaudeHandler)
        server.gate = self.gate
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(server.shutdown)

        def ask(request):
            with socket.socket(socket.AF_UNIX) as client:
                client.connect(str(self.gate.endpoint))
                client.sendall(json.dumps({"id": secrets.token_hex(16), **request}).encode() + b"\n")
                return json.loads(client.makefile("rb").readline())

        turn = self.start_turn()
        with redirect_stderr(StringIO()) as log:
            status = ask({"type": "status"})
            with patch.object(self.gate, "call") as terminal_call:
                for action in ("edit", "delete", "run", "steer"):
                    reply = ask({"type": action, "turn": turn, "transcript": self.identity(), "text": "x",
                                 "owner_generation": self.gate.generation})
                    # The same answer as for any other word that the gate does not know.
                    reply.pop("id")
                    self.assertEqual(reply, {"accepted": False})
                    self.assertNotIn(f'"action":"gate_{action}"', log.getvalue())
                self.assertEqual(log.getvalue().count('"action":"gate_request","result":"invalid"'), 4)
                terminal_call.assert_not_called()
        self.assertEqual(status["turn"], turn)
        self.assertFalse(any(status["controls"][key] for key in ("edit", "delete", "run", "steer")))
        self.assertEqual((self.terminal.pasted, self.terminal.keys), ([], []))


if __name__ == "__main__":
    unittest.main()
