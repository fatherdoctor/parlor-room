import fcntl
import json
import os
import pty
import re
import secrets
import shutil
import signal
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr
from io import StringIO
from unittest.mock import patch
from pathlib import Path

from probes.owner_gate import DeliveryUnconfirmed, Gate, Handler, PANE_FORMAT
from parlor_room.claude_terminal import ClaudeGate, PictureSend
from parlor_room.pictures import Attempt
from parlor_room.terminal_gate import AgentEnded
from parlor_room.terminal_owner import pane_descendants, process_stat
from parlor_room.transcript import TranscriptAdapter, process_start, user_text


STOP_TURN = "turn-0001-aaaa"
STOP_PROMPT = "an invented prompt"
# A stand-in for an agent at work: a rule, an empty box with the cursor in it, a rule and a busy footer. It reads
# single bytes and appends each to `<transcript>.keys`. Escape ends its turn and puts the prompt back into the
# box, as Claude Code does in the first seconds of a turn; Ctrl+U empties the box; any other byte is typed.
WORKING_AGENT = r'''import os, sys, tty
box = ""
def draw(footer):
    rows = ["Agent ready", "----", "> " + box, "----", footer]
    sys.stdout.write("\x1b[2J\x1b[H" + "\r\n".join(rows) + "\x1b[3;%dH" % (3 + len(box)))
    sys.stdout.flush()
tty.setraw(0)
draw("Working")
while True:
    data = os.read(0, 1)
    if not data:
        break
    with open(sys.argv[1] + ".keys", "ab") as out:
        out.write(data)
    if data == b"\x1b":
        box = "''' + STOP_PROMPT + r'''"
    elif data == b"\x15":
        box = ""
    else:
        box += data.decode("latin-1")
    draw("Ready")
'''

# A stand-in for an agent with a question open: the question for a new file as Claude Code 2.1.356 draws it
# (docs/designs/stop-a-turn.md, section 6), with the cursor on the sign of the chosen row. It appends each byte
# that it gets to `<transcript>.keys`. "q" draws the question again; every other byte closes it and draws the
# empty box, as an answer in the terminal and Escape do. It writes bytes, so the locale plays no part.
QUESTION_AGENT = r'''import os, sys, tty
QUESTION = ["Agent ready", "────", " Create file", " chosen.txt", "", " Do you want to create chosen.txt?",
            " ❯ 1. Yes", "   2. No", "", " tab to amend · esc to cancel"]
BOX = ["Agent ready", "────", "> ", "────", "Ready"]
def draw(rows, row, column):
    os.write(1, ("\x1b[2J\x1b[H" + "\r\n".join(rows) + "\x1b[%d;%dH" % (row, column)).encode("utf-8"))
tty.setraw(0)
draw(QUESTION, 7, 2)
while True:
    data = os.read(0, 1)
    if not data:
        break
    with open(sys.argv[1] + ".keys", "ab") as out:
        out.write(data)
    if data == b"q":
        draw(QUESTION, 7, 2)
    else:
        draw(BOX, 3, 3)
'''


# A stand-in that writes down each byte that it gets, in `<transcript>.keys`. With ASKS it asks the terminal for
# bracketed paste, as Claude Code and Antigravity CLI do. A carriage return outside the marks of a paste is Enter
# and ends a message: the text before it goes into the record, with a line feed for each carriage return of the paste.
RECORDING_AGENT = r'''import json, os, sys, tty
START, END = b"\x1b[200~", b"\x1b[201~"
tty.setraw(0)
sys.stdout.write(("\x1b[?2004h" if ASKS else "") + "Agent ready\r\n")
sys.stdout.flush()
got = b""
while True:
    data = os.read(0, 1)
    if not data:
        break
    with open(sys.argv[1] + ".keys", "ab") as out:
        out.write(data)
    got += data
    if data == b"\r" and got.count(START) == got.count(END):
        text = got[:-1].replace(START, b"").replace(END, b"").replace(b"\r", b"\n").decode()
        with open(sys.argv[1], "a", encoding="utf-8") as out:
            out.write(json.dumps({"type": "user", "message": {"role": "user", "content": text}}) + "\n")
        got = b""
'''
PASTE_START, PASTE_END = b"\x1b[200~", b"\x1b[201~"


@unittest.skipIf(os.getuid() == 0, "requires non-root probe")
class ScratchScreenTests(unittest.TestCase):
    def test_scratch_gate_still_checks_the_prompt_and_cursor(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            gate = Gate({"tmux_socket": root / "tmux", "gate_socket": root / "gate",
                         "transcript": root / "log", "input_lock": root / "lock",
                         "pane": "%1", "probe_tag": "a" * 32, "caller_uid": os.getuid(),
                         "automatic": {"pane_pid": 10, "enable_file": root / "enable"}})
            marker = b"10:0:0:0:0:1:1:1:2:1:0"
            for screen, after in (("────\n> \n────\nWorking", marker),
                                  ("────\n> \n────", b"10:0:0:0:0:1:1:1:3:1:0")):
                answers = [gate.probe_tag.encode(), marker, screen.encode(), after]
                with patch.object(gate, "call", side_effect=answers), patch.object(gate, "enabled", return_value=True):
                    self.assertIsNone(gate.verify_submission())


@unittest.skipUnless(shutil.which("tmux") and os.getuid(), "requires non-root tmux")
class OwnerGateTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="parlor-room-gate-test-")
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.socket = root / "parlor-room-test"
        self.transcript = root / "transcript.jsonl"
        self.transcript.touch()
        fixture = root / "fixture.py"
        fixture.write_text('import json, sys\nprint("Fixture ready", flush=True)\n'
                           'for line in sys.stdin:\n'
                           '    with open(sys.argv[1], "a", encoding="utf-8") as out:\n'
                           '        json.dump({"type": "user", "message": {"role": "user", "content": line.rstrip("\\n")}}, out)\n'
                           '        out.write("\\n")\n', encoding="utf-8")
        self.tmux("new-session", "-d", "-s", "fixture", sys.executable, str(fixture), str(self.transcript))
        self.addCleanup(self.tmux_try, "kill-server")
        tag = secrets.token_hex(16)
        self.tmux("set-option", "-s", "@parlor_room_probe", tag)
        pane = self.tmux("list-panes", "-t", "fixture", "-F", "#{pane_id}").strip()
        self.gate = Gate({"tmux_socket": str(self.socket), "gate_socket": str(root / "gate.sock"),
                          "transcript": str(self.transcript), "input_lock": str(root / "input.lock"),
                          "ticket": str(root / "ticket.json"), "pane": pane, "probe_tag": tag, "caller_uid": os.getuid(),
                          "prompt_row": 0, "prompt_line": "Fixture ready"})
        for _ in range(30):
            if self.tmux("capture-pane", "-p", "-t", pane).startswith("Fixture ready"):
                break
            time.sleep(0.02)
        self.gate.arm()

    def tmux_try(self, *args):
        return subprocess.run(["/usr/bin/tmux", "-S", str(self.socket), "-f", "/dev/null", *args],
                              capture_output=True, text=True, timeout=2)

    def tmux(self, *args):
        result = self.tmux_try(*args)
        result.check_returncode()
        return result.stdout

    def request(self, text):
        info = self.transcript.stat()
        return {"type": "send", "text": text, "transcript": f"{info.st_dev}:{info.st_ino}",
                "owner_generation": self.gate.generation}

    def test_one_literal_message_requires_a_transcript_receipt(self):
        candidate = self.request("fixture ; literal $value")
        self.assertTrue(self.gate.send(candidate, os.getuid()))
        self.assertIn("fixture ; literal $value", self.transcript.read_text())
        with self.assertRaises(FileNotFoundError):
            self.gate.send(candidate, os.getuid())
        self.assertEqual(len(self.transcript.read_text().splitlines()), 1)

    def test_a_failure_after_the_paste_is_never_a_refusal(self):
        with patch.object(self.gate, "received", side_effect=OSError("the record went away")):
            with self.assertRaises(DeliveryUnconfirmed):
                self.gate.send(self.request("fixture"), os.getuid())

    def test_gate_refuses_terminal_controls_and_command_prefixes(self):
        messages = ("\x1b[201~probe", "two\rlines", "two\x03parts",
                    " /example", " !example", " #example", " @example")
        for message in messages:
            self.assertFalse(self.gate.send(self.request(message), os.getuid()), repr(message))
            self.assertTrue(self.gate.ticket.exists())
            self.assertEqual(self.transcript.read_text(), "")

    def test_changed_terminal_draft_consumes_ticket_without_sending(self):
        self.tmux("send-keys", "-l", "-t", self.gate.pane, "a local draft")
        self.assertFalse(self.gate.send(self.request("fixture"), os.getuid()))
        self.assertEqual(self.transcript.read_text(), "")

    def test_shared_lock_and_wrong_peer_do_not_send(self):
        with self.gate.lock() as relay:
            fcntl.flock(relay, fcntl.LOCK_EX)
            with self.assertRaises(BlockingIOError):
                self.gate.send(self.request("fixture"), os.getuid())
        self.assertFalse(self.gate.send(self.request("fixture"), os.getuid() + 1))
        self.assertTrue(self.gate.ticket.exists())
        self.assertEqual(self.transcript.read_text(), "")

    def test_automatic_gate_checks_owner_switch_and_mid_turn_profile(self):
        switch = self.socket.parent / "enabled"
        pid = int(self.tmux("display-message", "-p", "-t", self.gate.pane, "#{pane_pid}"))
        profile = {"cursor_x": 0, "empty_rows": [">"], "above": ["────"], "below": ["────"],
                   "band": [-1, 2], "modal_markers": ["Allow once?"]}
        self.gate.automatic = {"pane_pid": pid, "phase_offset": 2, "queues_while_busy": False,
                               "profiles": {"Working": {"composer": profile, "phase": "busy"}}}
        self.gate.enable_path = switch
        self.assertEqual(self.gate.status()["reason"], "off")
        switch.write_text("enabled\n")
        switch.chmod(0o644)
        self.assertEqual(self.gate.status()["reason"], "off")
        switch.chmod(0o600)

        native_call = self.gate.call
        marker = native_call("display-message", "-p", "-t", self.gate.pane, PANE_FORMAT)
        original = marker.decode().strip().split(":")
        original[4] = "1"
        original[8:10] = ["0", "1"]

        screen_text = "────\n>\n────\nWorking\n"

        def call(command, *args, **kwargs):
            if command == "capture-pane":
                # Only -e gives the attributes, as in the real tmux.
                return (screen_text if "-e" in args else re.sub(r"\x1b\[[0-9;]*m", "", screen_text)).encode()
            if command == "display-message":
                return ":".join(original).encode()
            return native_call(command, *args, **kwargs)

        with patch.object(self.gate, "call", side_effect=call):
            self.assertEqual(self.gate.status()["reason"], "busy")
            self.assertFalse(self.gate.send(self.request("not queued"), os.getuid()))
            self.gate.automatic["queues_while_busy"] = True
            self.assertEqual(self.gate.status()["reason"], "busy")
            self.assertFalse(self.gate.status()["ready"])
            self.assertEqual(self.gate.status()["phase"], "busy")
            screen_text = "────────────\n>\n────────────\n? for shortcuts · 2 task(s)\n"
            self.assertTrue(self.gate.status()["ready"])
            self.assertEqual(self.gate.status()["phase"], "idle")
            # A dim suggestion changes neither the word nor the fingerprint; typed text is a draft.
            empty = self.gate.inspect()
            screen_text = screen_text.replace(">", "> \x1b[2mTry this\x1b[0m")
            self.assertEqual(self.gate.inspect(), empty)
            screen_text = screen_text.replace("\x1b[2m", "")
            self.assertEqual(self.gate.status()["reason"], "draft")
            original[0] = str(pid + 1)
            self.assertEqual(self.gate.status()["reason"], "unavailable")
            self.assertFalse(self.gate.send(self.request("stale provider"), os.getuid()))
            original[0] = str(pid)
            switch.write_text("disabled\n")
            self.assertEqual(self.gate.status()["reason"], "off")
        self.assertEqual(self.transcript.read_text(), "")

    def test_gemini_receipt_requires_explicit_user_input(self):
        self.assertEqual(user_text({"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Test"}, "gemini"), "Test")
        self.assertIsNone(user_text({"type": "PLANNER_RESPONSE", "source": "MODEL", "content": "Test"}, "gemini"))
        row = {"type": "USER_INPUT", "source": "USER_EXPLICIT",
               "content": "<USER_REQUEST>\nTest\n</USER_REQUEST>\n<ADDITIONAL_METADATA>context</ADDITIONAL_METADATA>"}
        self.assertEqual(user_text(row, "gemini"), "Test")
        base = row["content"]
        row["content"] = base + "\n<USER_SETTINGS_CHANGE>changed</USER_SETTINGS_CHANGE>"
        self.assertEqual(user_text(row, "gemini"), "Test")
        row["content"] = base.removesuffix("</ADDITIONAL_METADATA>")
        self.assertIsNone(user_text(row, "gemini"))

    def test_atomic_condition_checks_again_after_the_last_inspection(self):
        native_call = self.gate.call

        def call(command, *args, **kwargs):
            if command == "if-shell":
                self.tmux("set-option", "-s", "@parlor_room_probe", secrets.token_hex(16))
            return native_call(command, *args, **kwargs)

        with patch.object(self.gate, "call", side_effect=call):
            self.assertFalse(self.gate.send(self.request("stale fixture"), os.getuid()))
        self.assertEqual(self.transcript.read_text(), "")

    def test_gate_refuses_an_unregistered_transcript(self):
        request = {**self.request("fixture"), "transcript": "0:0"}
        self.assertFalse(self.gate.send(request, os.getuid()))
        self.assertEqual(self.transcript.read_text(), "")

    def test_gate_refuses_an_extra_pane(self):
        self.tmux("split-window", "-d", "-t", self.gate.pane, "/bin/cat")
        self.assertEqual(self.gate.inspect()[0], "unknown")

    def test_automatic_gate_rejects_a_stale_owner_generation(self):
        self.gate.automatic = {}
        request = {**self.request("fixture"), "owner_generation": "0" * 32}
        with patch.object(self.gate, "verify_submission", return_value=None) as inspect:
            self.assertFalse(self.gate.send(request, os.getuid()))
        inspect.assert_not_called()

    def test_server_without_matching_probe_tag_cannot_receive(self):
        self.tmux("set-option", "-s", "@parlor_room_probe", secrets.token_hex(16))
        with self.assertRaises(RuntimeError):
            self.gate.send(self.request("fixture"), os.getuid())
        self.assertEqual(self.transcript.read_text(), "")

    def test_preview_adapter_accepts_scratch_gate_receipt(self):
        with socketserver.UnixStreamServer(str(self.gate.endpoint), Handler) as server:
            server.gate = self.gate
            worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
            worker.start()
            try:
                adapter = TranscriptAdapter(self.transcript, str(self.gate.endpoint), input_uid=os.getuid())
                snapshot = adapter.snapshot()
                self.assertTrue(snapshot["send"])
                adapter.send("owner gate integration fixture", snapshot["generation"])
                self.assertEqual(adapter.snapshot()["events"][0]["text"], "owner gate integration fixture")
                with patch.object(self.gate, "send", side_effect=DeliveryUnconfirmed):
                    adapter.send("confirm through transcript", snapshot["generation"])
                    self.assertEqual(adapter.snapshot()["delivery"], "pending")
                    with self.assertRaisesRegex(ValueError, "previous message"):
                        adapter.send("confirm through transcript", snapshot["generation"])
                row = {"type": "user", "message": {"role": "user", "content": "confirm through transcript"}}
                with self.transcript.open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps({**row, "timestamp": "2000-01-01T00:00:00Z"}) + "\n")
                self.assertEqual(adapter.snapshot()["delivery"], "pending")
                with self.transcript.open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps(row) + "\n")
                self.assertEqual(adapter.snapshot()["delivery"], "confirmed")
            finally:
                server.shutdown()
                worker.join(3)

    def test_owner_restart_changes_view_without_resend(self):
        adapter = TranscriptAdapter(self.transcript, str(self.gate.endpoint), input_uid=os.getuid())
        old_owner = self.gate.generation
        new_owner = "f" * 32
        with patch.object(adapter, "exchange", return_value={"ready": True, "generation": old_owner}):
            old = adapter.snapshot()["generation"]
        with patch.object(adapter, "exchange", return_value={"reason": "unconfirmed"}):
            adapter.send("Pending message", old)
        with patch.object(adapter, "exchange", side_effect=ConnectionRefusedError):
            snapshot = adapter.snapshot()
        self.assertFalse(snapshot["send"])
        self.assertEqual(snapshot["delivery"], "unconfirmed")
        self.assertEqual(snapshot["status"], "Terminal unavailable.")
        with patch.object(adapter, "exchange", return_value={"ready": True, "generation": new_owner}) as exchange:
            new = adapter.snapshot()
            self.assertTrue(new["send"])
            self.assertNotEqual(new["generation"], old)
            with self.assertRaisesRegex(ValueError, "transcript changed"):
                adapter.send("Stale draft", old)
            exchange.assert_called_once_with({"type": "status"}, timeout=0.7)

    def test_unconfirmed_receipt_waits_for_continuous_idle(self):
        adapter = TranscriptAdapter(self.transcript, str(self.gate.endpoint), input_uid=os.getuid())
        with patch.object(adapter, "exchange", return_value={"ready": True, "phase": "idle"}):
            snapshot = adapter.snapshot()
        with patch.object(adapter, "exchange", return_value={"reason": "unconfirmed"}):
            adapter.send("No user record", snapshot["generation"])
        with patch("parlor_room.transcript.time.monotonic") as clock:
            with patch.object(adapter, "exchange", return_value={"ready": True, "phase": "idle"}):
                clock.return_value = 10
                self.assertFalse(adapter.snapshot()["send"])
            with patch.object(adapter, "exchange", return_value={"ready": True, "phase": "busy"}):
                clock.return_value = 20
                self.assertEqual(adapter.snapshot()["delivery"], "pending")
            with patch.object(adapter, "exchange", return_value={"ready": True, "phase": "idle"}):
                clock.return_value = 25
                self.assertEqual(adapter.snapshot()["delivery"], "pending")
                for observed in range(30, 35):
                    clock.return_value = observed
                    self.assertEqual(adapter.snapshot()["delivery"], "pending")
                clock.return_value = 35
                snapshot = adapter.snapshot()
                self.assertEqual(snapshot["delivery"], "unconfirmed")
                self.assertTrue(snapshot["send"])

    def test_attached_terminal_is_reported_and_refuses_browser_send(self):
        master, slave = pty.openpty()
        client = subprocess.Popen(["/usr/bin/tmux", "-S", str(self.socket), "attach-session", "-t", "fixture"],
                                  stdin=slave, stdout=slave, stderr=slave, env={**os.environ, "TERM": "xterm"})
        try:
            for _ in range(30):
                if self.gate.status()["reason"] == "terminal_attached":
                    break
                time.sleep(0.02)
            with socketserver.UnixStreamServer(str(self.gate.endpoint), Handler) as server:
                server.gate = self.gate
                worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
                worker.start()
                try:
                    adapter = TranscriptAdapter(self.transcript, str(self.gate.endpoint), input_uid=os.getuid())
                    snapshot = adapter.snapshot()
                    self.assertFalse(snapshot["send"])
                    self.assertEqual(snapshot["status"], "Terminal attached. Send from there or detach it.")
                    with self.assertRaises(ValueError):
                        adapter.send("must not reach terminal", snapshot["generation"])
                    self.assertEqual(self.transcript.read_text(), "")
                finally:
                    server.shutdown()
                    worker.join(3)
        finally:
            client.terminate()
            client.wait(timeout=2)
            os.close(slave)
            os.close(master)


@unittest.skipUnless(os.path.exists("/usr/bin/tmux") and os.getuid(), "requires non-root tmux")
class ShellPaneTests(unittest.TestCase):
    """An agent that a real shell started, in a tmux server of the test's own. When it ends, the shell is back."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="parlor-room-shell-test-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.socket = self.root / "tmux.sock"
        self.transcript = self.root / "view.jsonl"
        self.transcript.touch()
        self.switch = self.root / "enable"
        self.switch.write_text("enabled\n")
        self.switch.chmod(0o600)

    def tmux_try(self, *args):
        return subprocess.run(["/usr/bin/tmux", "-S", str(self.socket), "-f", "/dev/null", *args],
                              capture_output=True, text=True, timeout=2)

    def tmux(self, *args):
        result = self.tmux_try(*args)
        result.check_returncode()
        return result.stdout.strip()

    def until(self, done, what):
        limit = time.monotonic() + 20  # a new shell and a new Python can take seconds on a busy machine
        while time.monotonic() < limit:
            if done():
                return
            time.sleep(0.02)
        self.fail(f"the scratch pane never showed {what}: {self.tmux_try('capture-pane', '-p', '-t', self.pane).stdout[-400:]}")

    def program(self):
        return self.tmux("display-message", "-p", "-t", self.pane, "#{pane_current_command}")

    def start(self, program="claude", script="agent.py", wrapped=False, source_text=None):
        """Start the agent from the shell; `wrapped` puts a script between them that runs it and waits."""
        # A link gives the interpreter the name that the process then has in tmux.
        command = self.root / program
        command.symlink_to(os.path.realpath(sys.executable))
        source = self.root / script
        source.write_text(source_text or (
                          'import json, sys\nprint("Agent ready", flush=True)\n'
                          'for line in sys.stdin:\n'
                          '    with open(sys.argv[1], "a", encoding="utf-8") as out:\n'
                          '        row = {"type": "user", "message": {"role": "user", "content": line.rstrip("\\n")}}\n'
                          '        out.write(json.dumps(row) + "\\n")\n'), encoding="utf-8")
        self.tmux("new-session", "-d", "-s", "desk", "-x", "200", "-y", "20", "/bin/sh", "-i")
        self.addCleanup(self.tmux_try, "kill-server")
        tag = secrets.token_hex(16)
        self.tmux("set-option", "-s", "@parlor_room_owner", tag)
        self.pane = self.tmux("list-panes", "-t", "desk", "-F", "#{pane_id}")
        # Keys that come before the prompt are shown before it, and the agent's first line then stands behind the prompt.
        self.until(lambda: self.tmux("capture-pane", "-p", "-t", self.pane), "a prompt")
        line = f"{command} {source} {self.transcript}"
        if wrapped:
            wrapper = self.root / "wrapper.sh"
            # The line after the agent keeps the shell from giving its own process to the agent.
            wrapper.write_text(f"{line}\nexit 0\n", encoding="utf-8")
            line = f"/bin/sh {wrapper}"
        self.tmux("send-keys", "-t", self.pane, line, "Enter")
        self.until(lambda: "Agent ready" in self.tmux("capture-pane", "-p", "-t", self.pane).splitlines(), "the agent")
        self.assertEqual(self.program(), "sh" if wrapped else program)
        self.shell = shell_pid = int(self.tmux("display-message", "-p", "-t", self.pane, "#{pane_pid}"))
        # The agent is the last process of the chain: the shell, the script if there is one, the agent.
        self.agent, _, depth = max(pane_descendants(shell_pid, os.geteuid()), key=lambda entry: entry[2])
        self.assertEqual(depth, 2 if wrapped else 1)
        self.gate = ClaudeGate({
            "provider": "claude", "owner_tag": tag,
            "owner_process": {"pid": self.agent, "start_ticks": process_start(self.agent)},
            "tmux_socket": str(self.socket), "gate_socket": str(self.root / "gate.sock"),
            "transcript": str(self.transcript), "input_lock": str(self.root / "input.lock"),
            "caller_uid": os.geteuid(), "pane": self.pane,
            "automatic": {"pane_pid": shell_pid, "pane_start_ticks": process_start(shell_pid),
                          "enable_file": str(self.switch)}})

    def end_agent(self):
        os.kill(self.agent, signal.SIGKILL)
        # A script has the shell's name too, so look at the process group in front.
        self.until(lambda: process_stat(self.shell, os.geteuid())[3] == self.shell, "the shell")

    def send(self, text):
        info = self.transcript.stat()
        return self.gate.send({"type": "send", "text": text, "transcript": f"{info.st_dev}:{info.st_ino}",
                               "owner_generation": self.gate.generation}, os.geteuid())

    def assert_the_shell_ran_nothing(self, wrong, pasted=False):
        # The shell reads its input in order: once it ran this line, an earlier one would have run too.
        after = self.root / "after"
        # A pasted text with no Enter may stand on the shell's line.
        clear = ("C-u",) if pasted else ()
        self.tmux("send-keys", "-t", self.pane, *clear, f"touch {after}", "Enter")
        self.until(after.exists, "the shell's own command")
        self.assertFalse(wrong.exists())
        if not pasted:
            self.assertNotIn(str(wrong), self.tmux("capture-pane", "-p", "-t", self.pane))
        self.assertEqual(self.transcript.read_text(), "")
        self.assertEqual(self.tmux_try("list-buffers").stdout, "")

    def picture_guard(self):
        self.start(source_text=WORKING_AGENT.replace('box = ""', 'box = "[Image #1]"', 1))
        delivery = PictureSend(self.gate, self.gate.verify_submission(), time.monotonic() + 8, Attempt([]))
        delivery.ours = "[Image #1]"
        return delivery

    def test_picture_enter_excludes_a_local_edit(self):
        delivery = self.picture_guard()
        original = self.gate.call
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        client = subprocess.Popen(["/usr/bin/tmux", "-S", str(self.socket), "attach-session", "-t", "desk"],
                                  stdin=slave, stdout=slave, stderr=slave, env={**os.environ, "TERM": "xterm"})
        self.addCleanup(client.wait, 3)
        self.addCleanup(client.terminate)
        self.until(lambda: self.gate.attached(), "attached")
        time.sleep(0.1)

        def call(command, *args, **kwargs):
            freeze = command == "if-shell" and "select-pane -d" in args[4]
            if freeze and before:
                os.write(master, b"K")
                self.until(lambda: self.bytes_received() == b"K", "local edit")
            result = original(command, *args, **kwargs)
            if freeze and not before:
                os.write(master, b"M")
            return result

        self.gate.call = call
        before = True
        self.assertFalse(delivery.guarded("Enter"))
        self.assertEqual(self.bytes_received(), b"K")
        before = False
        # The person removes the local edit and types the original box again.
        os.write(master, b"\x15[Image #1]")
        self.until(lambda: self.bytes_received().endswith(b"]"), "restored box")
        time.sleep(0.05)
        self.assertTrue(delivery.guarded("Enter"))
        os.write(master, b"P")
        self.until(lambda: self.bytes_received().endswith(b"P"), "edit after Enter")
        self.assertEqual(self.bytes_received(), b"K\x15[Image #1]\rP")

    def test_picture_cleanup_restores_two_lines_after_a_guarded_clear(self):
        agent = WORKING_AGENT.replace('box = ""', 'box = "[Image #1]"', 1)
        agent = agent.replace('    if data == b"\\x1b":', r'''    if data == b"\x13" and not box:
        box = "Moss\r\n  Kite"
    elif data == b"\x1b":''')
        self.start(source_text=agent)
        current = Attempt([], aside=True)
        delivery = PictureSend(self.gate, self.gate.verify_submission(), time.monotonic() + 8, current)
        delivery.ours = "[Image #1]"
        delivery.cleanup()
        self.until(lambda: "Moss\n  Kite" in self.tmux("capture-pane", "-p", "-t", self.pane), "the draft")
        self.assertEqual(self.bytes_received(), b"\x15\x13")
        self.assertFalse(current.aside)

    def test_the_pane_recovers_when_the_picture_gate_exits(self):
        delivery = self.picture_guard()
        original = self.gate.call

        def call(command, *args, **kwargs):
            answer = original(command, *args, **kwargs)
            if answer.strip() == b"frozen":
                os._exit(0)
            return answer

        child = os.fork()
        if not child:
            try:
                self.gate.call = call
                delivery.guarded("Enter")
            finally:
                os._exit(1)
        self.assertEqual(os.waitpid(child, 0)[1], 0)

        def disabled():
            return self.tmux("display-message", "-p", "-t", self.pane, "#{pane_input_off}")

        self.assertEqual(disabled(), "1")
        time.sleep(2.15)
        self.assertEqual(disabled(), "0")
        self.assertEqual(self.bytes_received(), b"")

    def test_the_agent_takes_a_message_under_its_own_name(self):
        self.start()
        self.assertTrue(self.send("an invented message"))
        self.assertIn("an invented message", self.transcript.read_text())

    def test_the_agent_takes_a_message_under_the_name_of_its_interpreter(self):
        self.start(program="node", script="claude")
        self.assertTrue(self.send("an invented message"))
        self.assertIn("an invented message", self.transcript.read_text())

    def test_an_agent_that_ended_before_the_look(self):
        self.start()
        self.end_agent()
        wrong = self.root / "wrong"
        with self.assertRaises(AgentEnded):
            self.send(f"touch {wrong}")
        self.assert_the_shell_ran_nothing(wrong)

    def test_an_agent_that_ended_between_the_look_and_the_paste(self):
        self.start()
        wrong = self.root / "wrong"
        native_call = self.gate.call

        def call(command, *args, **kwargs):
            if command == "if-shell":
                self.end_agent()
            return native_call(command, *args, **kwargs)

        with patch.object(self.gate, "call", side_effect=call), self.assertRaises(AgentEnded):
            self.send(f"touch {wrong}")
        self.assert_the_shell_ran_nothing(wrong)

    def test_an_agent_in_a_script_takes_a_message_once(self):
        self.start(wrapped=True)
        self.assertTrue(self.send("an invented message"))
        rows = [json.loads(line) for line in self.transcript.read_text().splitlines()]
        self.assertEqual([row["message"]["content"] for row in rows], ["an invented message"])

    def test_an_agent_in_a_script_that_ended_between_the_paste_and_enter(self):
        self.start(wrapped=True)
        wrong = self.root / "wrong"
        native_call = self.gate.call
        pastes = []

        def call(command, *args, **kwargs):
            answer = native_call(command, *args, **kwargs)
            if command == "if-shell" and "paste-buffer" in args[4]:
                pastes.append(answer.strip())
                self.end_agent()
            return answer

        with patch.object(self.gate, "call", side_effect=call), self.assertRaises(AgentEnded):
            self.send(f"touch {wrong}")
        self.assertEqual(pastes, [b"pasted"])
        self.assert_the_shell_ran_nothing(wrong, pasted=True)

    # Several lines: a stand-in that writes down each byte, in a real tmux.

    def tmux_pastes(self, asks):
        """What tmux itself writes for a buffer of two lines, with no gate: the bytes for each form of the paste."""
        self.start(source_text=RECORDING_AGENT.replace("ASKS", str(asks)))
        log = Path(f"{self.transcript}.keys")
        self.tmux("set-buffer", "-b", "lines", "one\ntwo")
        got = {}
        for flags in (("-p",), ("-p", "-r")):
            log.unlink(missing_ok=True)
            self.tmux("paste-buffer", *flags, "-b", "lines", "-t", self.pane)
            # The shortest form has the seven bytes of the text.
            self.until(lambda: len(self.bytes_received()) >= (19 if asks else 7), "the paste")
            got[flags] = self.bytes_received()
        return got

    def test_tmux_marks_the_paste_for_a_program_that_asked(self):
        # One message: the marks around it, and a carriage return for the line feed unless `-r` keeps it.
        self.assertEqual(self.tmux_pastes(True), {("-p",): PASTE_START + b"one\rtwo" + PASTE_END,
                                                  ("-p", "-r"): PASTE_START + b"one\ntwo" + PASTE_END})

    def test_tmux_writes_no_marks_for_a_program_that_did_not_ask(self):
        # Without marks, only raw paste keeps the line feed separate from Enter.
        self.assertEqual(self.tmux_pastes(False), {("-p",): b"one\rtwo", ("-p", "-r"): b"one\ntwo"})

    def lines_through_the_gate(self, asks):
        """Texts of one and of several lines through the real gate and the real tmux. Returns the bytes that the
        program got and the bytes that it may have got: every accepted text as one paste and one Enter."""
        self.start(source_text=RECORDING_AGENT.replace("ASKS", str(asks)))
        marks = (PASTE_START, PASTE_END) if asks else (b"", b"")
        expected, recorded = b"", []
        for text in ("one line", "one\ntwo\nthree", "\none  \n\n\ttwo\n/three", "\n".join(f"line {number}" for number in range(40)),
                     "the last line"):
            with self.subTest(asks=asks, text=text[:12]):
                self.assertTrue(self.send(text))
                typed = text.replace("\t", "    ")
                expected += marks[0] + typed.encode() + marks[1] + b"\r"
                recorded.append(typed)
        rows = [json.loads(line)["message"]["content"] for line in self.transcript.read_text().splitlines()]
        # The bytes arrive in their order: the last line would stand behind a byte of a refused text.
        self.assertEqual((self.bytes_received(), rows), (expected, recorded))
        self.assertEqual(self.tmux_try("list-buffers").stdout, "")

    def test_a_program_with_bracketed_paste_gets_several_lines_as_one_paste_and_one_enter(self):
        self.lines_through_the_gate(True)

    def test_a_program_without_bracketed_paste_gets_several_lines_before_one_enter(self):
        self.lines_through_the_gate(False)

    # Stop: a stand-in that draws a turn at work over an empty box and writes down each byte that it gets.

    def start_turn(self, source_text=WORKING_AGENT):
        self.start(source_text=source_text)
        with self.transcript.open("a", encoding="utf-8") as out:
            out.write(json.dumps({"type": "user", "uuid": STOP_TURN,
                                  "message": {"role": "user", "content": STOP_PROMPT}}) + "\n")
        # The pause after the start of the gate is over.
        self.gate.last_escape -= 5

    def stop(self):
        info = self.transcript.stat()
        return self.gate.stop({"type": "stop", "turn": STOP_TURN, "transcript": f"{info.st_dev}:{info.st_ino}",
                               "owner_generation": self.gate.generation}, os.geteuid())

    def bytes_received(self):
        log = Path(f"{self.transcript}.keys")
        return log.read_bytes() if log.exists() else b""

    def test_a_stop_is_one_escape_byte_and_the_returned_message_is_cleared(self):
        self.start_turn()
        with redirect_stderr(StringIO()):
            self.assertEqual(self.stop(), {"accepted": True, "result": "pressed", "text_left": False})
            self.until(lambda: self.bytes_received() == b"\x1b\x15", "Escape and Ctrl+U")
            self.until(lambda: ">" in self.tmux("capture-pane", "-p", "-t", self.pane).splitlines(), "the empty box")
            # The turn is over: a second request sends nothing.
            self.gate.last_escape -= 5
            self.assertEqual(self.stop(), {"accepted": False, "reason": "ended"})
        self.assertEqual(self.bytes_received(), b"\x1b\x15")

    def test_a_key_typed_between_the_second_look_and_ctrl_u_stays(self):
        self.start_turn()
        native_call = self.gate.call
        box = len("> " + STOP_PROMPT)

        def call(command, *args, **kwargs):
            if command == "if-shell" and " C-u " in args[4]:
                self.tmux("send-keys", "-l", "-t", self.pane, "x")
                self.until(lambda: self.tmux("display-message", "-p", "-t", self.pane, "#{cursor_x}") == str(box + 1),
                           "the typed key")
            return native_call(command, *args, **kwargs)

        with patch.object(self.gate, "call", side_effect=call), redirect_stderr(StringIO()):
            self.assertEqual(self.stop(), {"accepted": True, "result": "pressed", "text_left": True})
        self.assertEqual(self.bytes_received(), b"\x1bx")
        self.assertIn(f"> {STOP_PROMPT}x", self.tmux("capture-pane", "-p", "-t", self.pane).splitlines())

    def test_a_stop_at_a_question_is_one_escape_byte_and_none_after_an_answer_in_the_terminal(self):
        self.start_turn(QUESTION_AGENT)
        native_call = self.gate.call

        def cursor():
            return self.tmux("display-message", "-p", "-t", self.pane, "#{cursor_x}:#{cursor_y}")

        def call(command, *args, **kwargs):
            if command == "if-shell":
                # Between the look and the key, a person says yes in the terminal.
                self.tmux("send-keys", "-l", "-t", self.pane, "1")
                self.until(lambda: cursor() == "2:2", "the empty box")
            return native_call(command, *args, **kwargs)

        self.until(lambda: cursor() == "1:6", "the question")
        with redirect_stderr(StringIO()):
            self.assertTrue(self.gate.status()["controls"]["stop"])
            with patch.object(self.gate, "call", side_effect=call):
                self.assertEqual(self.stop(), {"accepted": False, "reason": "unknown"})
            self.assertEqual(self.bytes_received(), b"1")
            # The question is open again. The pause stays after a refusal.
            self.tmux("send-keys", "-l", "-t", self.pane, "q")
            self.until(lambda: cursor() == "1:6", "the question")
            self.gate.last_escape -= 5
            self.assertEqual(self.stop(), {"accepted": True, "result": "pressed", "text_left": False})
            self.until(lambda: cursor() == "2:2", "the empty box")
        # One Escape byte, and no Ctrl+U behind it.
        self.assertEqual(self.bytes_received(), b"1q\x1b")

    def test_an_agent_that_ended_gets_no_escape(self):
        self.start_turn()
        native_call = self.gate.call
        answers = []

        def call(command, *args, **kwargs):
            if command == "if-shell":
                # Between the look and the key.
                self.end_agent()
                answers.append(native_call(command, *args, **kwargs))
                return answers[-1]
            return native_call(command, *args, **kwargs)

        with patch.object(self.gate, "call", side_effect=call), redirect_stderr(StringIO()):
            self.assertEqual(self.stop(), {"accepted": False, "reason": "ended"})
            self.assertEqual([answer.strip() for answer in answers], [b"stale"])
            # Before the look: the shell is in front, and no command with a key goes to tmux.
            self.assertEqual(self.stop(), {"accepted": False, "reason": "ended"})
        self.assertEqual((len(answers), self.bytes_received()), (1, b""))
