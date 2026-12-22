"""Reconnect the registered thread without replaying input."""
import unittest
from unittest.mock import patch

from parlor_room.codex_adapter import CodexAdapter
from test_codex_adapter import ScriptedWebSocket, THREAD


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
        with self.assertRaises(RuntimeError):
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
        with self.assertRaises(RuntimeError):
            self.adapter.send("stale draft", before["generation"])
        self.adapter.send("after restart", after["generation"])
        self.assertTrue(any(row.get("method") == "turn/steer"
                            and row["params"]["threadId"] == THREAD
                            for row in self.second.writes))
        self.assertFalse(any(row.get("method") == "thread/resume" for row in self.second.writes))
