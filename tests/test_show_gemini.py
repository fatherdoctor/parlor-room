"""An invented agy record, real child processes and the socket of the session."""

import json
import os
import socket
import socketserver
import subprocess
import sys
import threading
import unittest
from unittest.mock import patch

import test_show
from parlor_room import pictures, sessions
from parlor_room.gemini_terminal import GeminiHandler
from parlor_room.local_socket import peer_identity
from parlor_room.transcript import MAX_RECORD, process_start
from test_gemini_terminal import GeminiGateCase
from test_pictures import GIF
from test_room_images import JPEG, WEBP, png


@unittest.skipUnless(hasattr(socket, "SO_PEERCRED") and os.geteuid(), "needs an unprivileged socket peer")
class GeminiShow(GeminiGateCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.own = self.root / "own"
        self.enterContext(patch.dict(os.environ, {pictures.FOLDER_VARIABLE: str(self.own)}))
        self.server = socketserver.UnixStreamServer(str(self.gate.endpoint), GeminiHandler)
        self.server.gate = self.gate
        self.addCleanup(self.server.server_close)
        threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(self.server.shutdown)
        self.file = self.root / "shelf"

    def record(self, step, kind, status="DONE", **fields):
        self.terminal.record_raw(dict(source="MODEL", type=kind, status=status, step_index=step, **fields))

    def snapshot(self, name="moss"):
        config = {"id": name, "provider": "gemini", "label": "Moss", "send": True,
                  "transcript": str(self.transcript), "input_socket": str(self.gate.endpoint),
                  "input_uid": os.geteuid()}
        session = sessions.Session(config, pictures.Pictures(self.root))
        return [e for e in json.loads(session.snapshot())["events"] if e.get("pictures")]

    def direct(self, nested=False):
        # Ignore discovery and address the outer socket even when another gate is nearer.
        script = """
import sys
from parlor_room import show
try:
    show.ask(sys.argv[1], show.read_picture(sys.argv[2]), 'Shelf')
except show.Failed as error:
    sys.exit(error.status)
"""
        command = [sys.executable, "-B", "-c", script, str(self.gate.endpoint), str(self.file)]
        if not nested:
            return subprocess.run(command, timeout=10).returncode
        wrapper = "import subprocess, sys; input(); sys.exit(subprocess.call(sys.argv[1:]))"
        with subprocess.Popen([sys.executable, "-B", "-c", wrapper, *command], stdin=subprocess.PIPE) as child:
            other = self.make_gate(gate_socket=str(self.root / "inner.sock"),
                                   owner_process={"pid": child.pid, "start_ticks": process_start(child.pid)})
            other.announce()
            child.communicate(b"run\n", timeout=10)
            return child.returncode

    def test_command(self):
        cases = (
            ("switch off", png(), 3), ("one", png(), 0), ("running", WEBP, 0), ("after wake", JPEG, 0),
            ("no call", png(), 3), ("two", png(), 3), ("ended", png(), 3), ("previous turn", png(), 3),
            ("quoted example", png(), 3), ("other tool", png(), 3), ("cut", png(), 3), ("long", png(), 3),
            ("unrelated", png(), 3), ("nested", png(), 3), ("other account", png(), 3), ("GIF", GIF, 2),
        )
        for case, data, expected in cases:
            with self.subTest(case):
                self.file.write_bytes(data)
                self.transcript.write_text("")
                self.terminal.record("Show the shelf", step=1)
                self.gate.show_tried = case != "switch off"
                self.gate.announce()
                command = f'parlor-room show {self.file} "Shelf"'
                if case == "quoted example":
                    command = "echo " + command
                args = {"CommandLine": json.dumps(command)}
                if case == "after wake":
                    self.record(2, "SYSTEM_MESSAGE", content="Picture ready")
                    args["BypassSandbox"] = "true"
                call = {"name": "read_file" if case == "other tool" else "run_command", "args": args}
                count = {"no call": 0, "two": 2}.get(case, 1)
                self.record(3, "PLANNER_RESPONSE", tool_calls=[{"name": "read_file"}, *([call] * count)])
                self.record(4, "GENERIC", content="Ready")
                if case == "running":
                    self.record(5, "GENERIC", "RUNNING")
                elif case == "ended":
                    self.record(5, "GENERIC", exit_code=0)
                elif case == "previous turn":
                    self.terminal.record("Another question", step=6)
                elif case == "cut":
                    with self.transcript.open("ab") as out:
                        out.write(b'{"step_index":5')
                elif case == "long":
                    self.record(6, "GENERIC", content="x" * MAX_RECORD)
                elif case == "switch off":
                    self.assertIsNone(pictures.Owner().gate(os.getpid()))
                    self.assertEqual(self.direct(), expected)
                    continue
                elif case == "nested":
                    self.assertEqual(self.direct(nested=True), expected)
                    continue
                elif case == "unrelated":
                    with subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE) as child:
                        process = {"pid": child.pid, "start_ticks": process_start(child.pid)}
                        other = self.make_gate(owner_process=process)
                        try:
                            with patch.object(self.server, "gate", other):
                                self.assertTrue(other.owner_current())
                                self.assertEqual(self.direct(), expected)
                        finally:
                            child.communicate(b"end\n", timeout=10)
                    continue

                # A separate console may redeem a receipt but cannot issue one.
                if case == "other account":
                    console = os.geteuid() + 1
                    with patch.object(self.gate, "caller_uid", console), patch(
                            "parlor_room.gemini_terminal.peer_identity",
                            lambda channel: (peer_identity(channel)[0], console)):
                        self.assertEqual(self.direct(), expected)
                    continue
                console = os.geteuid() + 1 if case == "one" else os.geteuid()
                with patch.object(self.gate, "caller_uid", console):
                    done = test_show.ShowTests.run_show(self, str(self.file), "Shelf")
                self.assertEqual(done.returncode, expected, done.stderr)
                if case == "GIF":
                    self.assertRegex(done.stderr, "PNG.*JPEG.*WebP")
                if expected:
                    self.assertFalse(done.stdout)
                    continue
                self.record(5, "GENERIC", content=done.stdout, exit_code=0)
                self.record(6, "PLANNER_RESPONSE", content=done.stdout, tool_calls=[
                    {"name": "run_command", "args": {"CommandLine": json.dumps("cat shelf.txt")}}])
                self.record(7, "GENERIC", content=done.stdout, exit_code=0)
                if case == "one":
                    with patch.object(self.gate, "session_id", "kite"):
                        self.assertFalse(self.snapshot("kite"))
                self.assertEqual([(e["call_id"], e["text"]) for e in self.snapshot()], [("step-5", "Shelf")])
                if case == "one":
                    old = self.transcript.rename(self.root / "old")
                    self.transcript.write_bytes(old.read_bytes())
                    self.assertFalse(self.snapshot())
