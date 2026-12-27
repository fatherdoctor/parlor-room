"""Reconnect the registered thread without replaying input, and wait for the end of an old app-server."""
import contextlib
import io
import os
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from parlor_room.codex_adapter import CodexAdapter, MAX_FRAME, TOO_LARGE_ID
from parlor_room.onboard import attend, member_files
from test_codex_adapter import ScriptedWebSocket, THREAD


# The stand-in for an app-server: it listens at the path until it is ended.
LISTENER = """
import socket, sys, time
server = socket.socket(socket.AF_UNIX)
server.bind(sys.argv[1])
server.listen()
print("ready", flush=True)
time.sleep(120)
"""


class ReconnectTest(unittest.TestCase):
    def setUp(self):
        self.first = ScriptedWebSocket("/fixture")
        self.second = ScriptedWebSocket("/fixture")
        self.first.turns = self.second.turns = [{"id": "turn-1", "status": "inProgress"}]
        self.adapter = CodexAdapter("/fixture", THREAD, allow_send=True)
        self.addCleanup(self.adapter.close)
        sockets = patch("parlor_room.codex_adapter.UnixWebSocket", side_effect=[self.first, self.second])
        self.connect = sockets.start()
        self.addCleanup(sockets.stop)
        self.old = self.adapter.snapshot()["generation"]

    def test_read_reconnects_and_invalidates_old_controls(self):
        with patch.object(self.first, "receive", side_effect=ConnectionResetError()):
            fresh = self.adapter.snapshot()
        self.assertTrue(self.first.closed)
        self.assertTrue(fresh["send"])
        self.assertNotEqual(fresh["generation"], self.old)
        self.assertEqual(self.connect.call_count, 2)
        self.assertEqual(self.second.writes[2]["params"]["threadId"], THREAD)
        with self.assertRaises(ValueError):
            self.adapter.send("stale", self.old)

    def test_ambiguous_write_is_not_replayed(self):
        receive = self.first.receive

        def broken(deadline):
            if self.first.writes[-1]["method"] == "turn/steer":
                raise ConnectionResetError()
            return receive(deadline)

        with patch.object(self.first, "receive", side_effect=broken), self.assertRaises(RuntimeError):
            self.adapter.send("once", self.old)
        self.assertEqual(self.connect.call_count, 1)
        self.assertTrue(self.adapter.snapshot()["send"])
        sent = [row["method"] for row in self.first.writes + self.second.writes
                if row["method"] in ("turn/steer", "thread/queue/add")]
        self.assertEqual(sent, ["turn/steer"])

    def test_a_frame_over_the_limit_reconnects_and_keeps_the_thread(self):
        huge = "x" * (MAX_FRAME + 1_000_000)
        history = [{"turnId": "turn-1", "item": {"id": "huge", "type": "imageGeneration", "result": huge}},
                   {"turnId": "turn-1", "item": {"id": "after", "type": "agentMessage", "text": "Older line"}}]
        self.first.history = self.second.history = history
        fakes = []
        for _ in range(4):
            fake = ScriptedWebSocket("/fixture")
            fake.history, fake.turns = history, [{"id": "turn-1", "status": "inProgress"}]
            fakes.append(fake)
        with patch("parlor_room.codex_adapter.UnixWebSocket", side_effect=fakes):
            view = self.adapter.snapshot()
        self.assertEqual([any(row.get("method") == "initialize" for row in fake.writes) for fake in fakes],
                         [True] * 4, "each smaller page, and the item without its picture, on a connection of its own")
        self.assertEqual(view["generation"], self.old, "a recovery from a frame limit is not a new conversation")
        self.assertEqual([(row["id"], row["kind"]) for row in view["events"]],
                         [("after", "message"), (TOO_LARGE_ID, "notice")])

    def test_read_and_send_before_and_after_restart_stay_on_existing_thread(self):
        # Before restart: read and send on the registered thread.
        before = self.adapter.snapshot()
        self.assertTrue(before["send"])
        self.adapter.send("before restart", before["generation"])
        self.assertTrue(any(row.get("method") == "turn/steer"
                            and row["params"]["threadId"] == THREAD
                            for row in self.first.writes))

        # After restart: reconnect on the same thread, reject stale generation, then read and send.
        with patch.object(self.first, "receive", side_effect=ConnectionResetError()):
            after = self.adapter.snapshot()
        self.assertTrue(after["send"])
        self.assertNotEqual(after["generation"], before["generation"])
        with self.assertRaises(ValueError):
            self.adapter.send("stale draft", before["generation"])
        self.adapter.send("after restart", after["generation"])
        self.assertTrue(any(row.get("method") == "turn/steer"
                            and row["params"]["threadId"] == THREAD
                            for row in self.second.writes))
        self.assertFalse(any(row.get("method") == "thread/resume" for row in self.second.writes))


@unittest.skipUnless(hasattr(socket, "SO_PEERCRED") and os.path.exists("/proc/self/stat"),
                     "requires /proc and SO_PEERCRED")
class WaitEndTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="wait-end-"))).resolve()
        environ = {key: value for key, value in os.environ.items() if key != "PARLOR_ROOM_HOME"}
        self.enterContext(patch.dict(os.environ, {**environ, "HOME": str(self.root)}, clear=True))
        self.path = self.root / "app.sock"
        self.notes = {}
        for name, app_socket in (("codex-moss", self.path), ("codex-fern", self.root / "other.sock")):
            folder = member_files.agents_folder() / name
            folder.mkdir(mode=0o700, parents=True)
            member_files.put(folder / "session.json", {"provider": "codex", "app_socket": str(app_socket)})
            self.notes[name] = folder / "app_server.json"

    def listener(self):
        process = subprocess.Popen([sys.executable, "-c", LISTENER, str(self.path)], stdout=subprocess.PIPE)
        self.addCleanup(process.stdout.close)
        self.addCleanup(process.wait, 10)
        self.addCleanup(process.kill)
        self.assertEqual(process.stdout.readline(), b"ready\n")
        return process

    def test_the_wait_for_the_end_and_its_note(self):
        # Whether a server listens, the seconds to its end, the limit, and the status.
        cases = [("it ends inside the limit", True, 0.3, 20, 0), ("it does not end", True, None, 0.3, 1),
                 ("a free path", False, None, 0.3, 0)]
        for name, listens, ends, limit, status in cases:
            with self.subTest(name):
                self.path.unlink(missing_ok=True)
                self.notes["codex-fern"].unlink(missing_ok=True)
                member_files.put(self.notes["codex-moss"], {"pid": 1, "start_ticks": 1})  # an old one
                process = self.listener() if listens else None
                noted = None
                if status:
                    noted = {"pid": process.pid, "start_ticks": member_files.read_stat(process.pid)[1]}
                if ends is not None:
                    timer = threading.Timer(ends, process.kill)
                    timer.start()
                    self.addCleanup(timer.cancel)
                with (patch.object(attend, "END_WAIT_SECONDS", limit), patch.object(attend, "END_LOOK_SECONDS", 0.05),
                      contextlib.redirect_stderr(io.StringIO())):
                    self.assertEqual(attend.main(["--wait-end", str(self.path)]), status)
                self.assertEqual(member_files.read_private(self.notes["codex-moss"]), noted)
                self.assertEqual([key for key, note in self.notes.items() if note.exists()],
                                 ["codex-moss"] if status else [])
