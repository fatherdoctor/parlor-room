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

from parlor_room.claude_terminal import ClaudeGate, ClaudeHandler
from parlor_room.terminal_gate import FIELDS, DeliveryUnconfirmed
from parlor_room.transcript import process_start


COMPOSER = {"cursor_x": 2, "empty_rows": ["> "], "above": ["────"], "below": ["────"],
            "band": [-1, 2], "modal_markers": ["Do you want to proceed?"]}
INTERRUPT = "[Request interrupted by user]"


class FakeTerminal:
    """A synthetic tagged tmux pane in front of a synthetic Claude transcript."""

    def __init__(self, pid, tag, transcript):
        self.pid, self.tag, self.transcript = pid, tag, transcript
        self.status_line = "Ready"
        self.draft = ""
        self.dialog = False
        self.stale = False
        self.buffer = None
        self.queued = []
        self.pasted = []
        # Claude Code can absorb typed input into the running turn at its next step.
        self.absorb = False

    def record(self, text, uuid=None):
        row = {"type": "user", "uuid": uuid or secrets.token_hex(8) + "-0000",
               "timestamp": datetime.now(timezone.utc).isoformat(),
               "message": {"role": "user", "content": text}}
        with self.transcript.open("a", encoding="utf-8") as out:
            out.write(json.dumps(row) + "\n")

    def absorbed(self, text):
        row = {"type": "attachment", "uuid": secrets.token_hex(8) + "-0000",
               "timestamp": datetime.now(timezone.utc).isoformat(),
               "attachment": {"type": "queued_command", "prompt": text, "commandMode": "prompt"}}
        with self.transcript.open("a", encoding="utf-8") as out:
            out.write(json.dumps(row) + "\n")

    def finish_turn(self):
        self.status_line = "Ready"
        for text in self.queued:
            self.record(text)
        self.queued.clear()

    def screen(self):
        middle = "Do you want to proceed?" if self.dialog else "────"
        return ["────", "> " + self.draft, middle, self.status_line]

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
                if self.status_line == "Working" and self.absorb:
                    self.absorbed(text)
                elif self.status_line == "Working":
                    self.queued.append(text)
                else:
                    self.record(text)
                    self.status_line = "Working"
            else:
                raise AssertionError("unexpected terminal input")
            return b"sent\n"
        raise AssertionError(f"unexpected tmux command {command}")


@unittest.skipIf(os.geteuid() == 0, "the owner gate must run without root")
class ClaudeGateTests(unittest.TestCase):
    def setUp(self):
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

    def config(self, queues=True, stop=True, provider="claude", profiles=None):
        pid = os.getpid()
        ticks = process_start(pid)
        automatic = {
            "pane_pid": pid, "pane_start_ticks": ticks, "enable_file": str(self.switch),
            "phase_offset": 2, "queues_while_busy": queues,
            "profiles": profiles if profiles is not None else {
                "Ready": {"phase": "idle", "composer": COMPOSER},
                "Working": {"phase": "busy", "composer": COMPOSER}},
        }
        if stop:
            automatic["stop"] = {"interrupt_prefixes": [INTERRUPT[:-1]]}
        return {"provider": provider, "owner_tag": self.tag,
                "owner_process": {"pid": pid, "start_ticks": ticks},
                "tmux_socket": str(self.root / "native.sock"), "gate_socket": str(self.root / "bridge.sock"),
                "transcript": str(self.transcript), "input_lock": str(self.root / "input.lock"),
                "caller_uid": os.geteuid(), "pane": "%1", "automatic": automatic}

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

    def test_registration_needs_claude_and_reviewed_profiles(self):
        with self.assertRaises(ValueError):
            ClaudeGate(self.config(provider="gemini"))
        with self.assertRaises(ValueError):
            ClaudeGate(self.config(profiles={"Working": {"phase": "busy", "composer": COMPOSER}}))
        with self.assertRaises(ValueError):
            ClaudeGate(self.config(profiles={"Ready": {"phase": "idle", "composer": COMPOSER}}))
        with self.assertRaises(ValueError):
            ClaudeGate(self.config(profiles={"Ready": {"phase": "waiting", "composer": COMPOSER}}))
        bad_stop = self.config()
        bad_stop["automatic"]["stop"] = {"interrupt_prefixes": [""]}
        with self.assertRaises(ValueError):
            ClaudeGate(bad_stop)
        quiet = ClaudeGate(self.config(queues=False, stop=False,
                                       profiles={"Ready": {"phase": "idle", "composer": COMPOSER}}))
        self.assertEqual(quiet.controls(), {"send": True, "queue": False, "stop": False, "edit": False,
                                            "delete": False, "run": False, "steer": False})

    def test_one_literal_send_with_receipt(self):
        self.assertTrue(self.send("check ; literal $value"))
        self.assertEqual(self.terminal.pasted, ["check ; literal $value"])
        self.assertEqual([row["message"]["content"] for row in self.rows()], ["check ; literal $value"])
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
        self.assertEqual(sum(row["message"]["content"] == "queued note" for row in self.rows()), 1)

    def test_mid_turn_send_confirms_from_queued_command(self):
        turn = self.start_turn()
        self.terminal.absorb = True
        self.assertTrue(self.send("mid-turn note"))
        status = self.gate.status()
        self.assertEqual((status["queued"], status["turn"]), (0, turn))
        self.assertEqual(self.terminal.pasted, ["mid-turn note"])

    def test_pending_queued_send_settles_on_mid_turn_record(self):
        self.start_turn()
        with self.assertRaises(DeliveryUnconfirmed):
            self.send("late note")
        self.assertEqual(self.gate.status()["queued"], 1)
        self.terminal.absorbed("late note")
        self.assertEqual(self.gate.status()["queued"], 0)

    def test_busy_send_refused_until_queueing_is_proven(self):
        self.gate = self.make_gate(queues=False)
        self.start_turn()
        self.assertEqual(self.gate.status()["reason"], "busy")
        self.assertFalse(self.send("not queued"))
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

    def test_ambiguous_prompt_refuses_send(self):
        self.start_turn()
        cases = (("draft", lambda t: setattr(t, "draft", "a local draft")),
                 ("dialog", lambda t: setattr(t, "dialog", True)),
                 ("unknown", lambda t: setattr(t, "status_line", "Compacting conversation")))
        for reason, change in cases:
            with self.subTest(reason):
                self.terminal.draft, self.terminal.dialog, self.terminal.status_line = "", False, "Working"
                change(self.terminal)
                self.assertEqual(self.gate.status()["reason"], reason)
                self.assertFalse(self.send("blocked"))
        self.terminal.draft, self.terminal.dialog, self.terminal.status_line = "", False, "Working"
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

    def test_handler_refuses_stop_without_dispatching_terminal_input(self):
        server = socketserver.UnixStreamServer(str(self.gate.endpoint), ClaudeHandler)
        server.gate = self.gate
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.shutdown)

        def ask(request):
            with socket.socket(socket.AF_UNIX) as client:
                client.connect(str(self.gate.endpoint))
                client.sendall(json.dumps({"id": secrets.token_hex(16), **request}).encode() + b"\n")
                return json.loads(client.makefile("rb").readline())

        turn = self.start_turn()
        with redirect_stderr(StringIO()) as log:
            for action in ("edit", "delete", "run", "steer"):
                self.assertEqual(ask({"type": action, "text": "x"})["reason"], "unsupported")
            status = ask({"type": "status"})
            with patch.object(self.gate, "call") as terminal_call:
                reply = ask({"type": "stop", "turn": turn, "transcript": self.identity(),
                             "owner_generation": self.gate.generation})
                terminal_call.assert_not_called()
        self.assertFalse(status["controls"]["stop"])
        self.assertEqual(status["turn"], turn)
        self.assertFalse(reply["accepted"])
        self.assertEqual(reply["reason"], "unsupported")
        self.assertFalse(any(status["controls"][key] for key in ("edit", "delete", "run", "steer")))
        self.assertIn('"action":"gate_edit","result":"unsupported"', log.getvalue())
        self.assertIn('"action":"gate_stop","result":"unsupported"', log.getvalue())
        self.assertEqual(self.terminal.pasted, [])


if __name__ == "__main__":
    unittest.main()
