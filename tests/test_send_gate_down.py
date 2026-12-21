"""A send that cannot reach the input gate is refused; one that may have reached it still waits for its receipt."""

import json
import socket
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from parlor_room.transcript import TranscriptAdapter


UID = 1000
IDLE = {"ready": True, "phase": "idle", "generation": "owner"}
NO_REPLY = None


def row(role, content):
    return json.dumps({"type": role, "message": {"role": role, "content": content}}) + "\n"


class SendGateDownTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "conversation.jsonl"
        self.path.write_text(row("assistant", "start"), encoding="utf-8")
        self.endpoint = str(Path(folder.name) / "gate.sock")
        # The fixture gate runs as this test's own user, whatever that is.
        peer = patch("parlor_room.transcript.peer_uid", return_value=UID)
        self.peer_uid = peer.start()
        self.addCleanup(peer.stop)

    def adapter(self, **options):
        return TranscriptAdapter(self.path, self.endpoint, input_uid=UID, **options)

    def listen(self, *replies):
        """Serve one connection for each reply, then stop listening. Returns the requests and a wait function."""
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(listener.close)
        listener.settimeout(5)
        listener.bind(self.endpoint)
        listener.listen()
        requests = []

        def serve():
            with listener:
                for reply in replies:
                    with listener.accept()[0] as client, client.makefile("rb") as stream:
                        request = json.loads(stream.readline())
                        requests.append(request)
                        if reply is not NO_REPLY:
                            client.sendall(json.dumps({"id": request["id"], **reply}).encode() + b"\n")

        worker = threading.Thread(target=serve, daemon=True)
        worker.start()

        def gone():
            worker.join(6)
            self.assertFalse(worker.is_alive())

        self.addCleanup(worker.join, 6)
        return requests, gone

    def check_refused(self):
        adapter = self.adapter()
        before = adapter.snapshot()
        self.assertEqual(before["status"], "Terminal unavailable.")
        with self.assertRaisesRegex(RuntimeError, "Terminal unavailable"):
            adapter.send("hello", before["generation"])
        self.assertIsNone(adapter.receipt)
        after = adapter.snapshot()
        self.assertIsNone(after["delivery"])
        self.assertEqual(after["status"], "Terminal unavailable.")

    def test_send_without_a_socket_is_refused(self):
        self.check_refused()

    def test_send_to_a_socket_without_a_listener_is_refused(self):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as stale:
            stale.bind(self.endpoint)
        self.assertTrue(Path(self.endpoint).exists())
        self.check_refused()

    def test_send_to_a_gate_of_another_user_is_refused_before_any_byte(self):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
            listener.settimeout(5)
            listener.bind(self.endpoint)
            listener.listen()
            self.peer_uid.return_value = UID + 1
            self.check_refused()
            for _ in range(3):  # snapshot, send, snapshot
                with listener.accept()[0] as client:
                    client.settimeout(5)
                    self.assertEqual(client.recv(1), b"")

    def test_a_refused_send_keeps_the_earlier_delivery(self):
        _, gone = self.listen(IDLE, {"accepted": True})
        adapter = self.adapter()
        generation = adapter.snapshot()["generation"]
        adapter.send("first", generation)
        gone()
        with self.assertRaisesRegex(RuntimeError, "Terminal unavailable"):
            adapter.send("second", generation)
        self.assertIsNone(adapter.receipt)
        self.assertEqual(adapter.delivery, "confirmed")

    def test_a_gate_that_reads_and_closes_leaves_the_send_pending(self):
        requests, gone = self.listen(IDLE, NO_REPLY, IDLE)
        adapter = self.adapter()
        adapter.send("hello", adapter.snapshot()["generation"])
        self.assertEqual(adapter.snapshot()["delivery"], "pending")
        gone()
        self.assertEqual([request.get("text") for request in requests], [None, "hello", None])

    def test_an_accepted_send_is_confirmed(self):
        _, gone = self.listen(IDLE, {"accepted": True}, IDLE)
        adapter = self.adapter()
        adapter.send("hello", adapter.snapshot()["generation"])
        self.assertEqual(adapter.snapshot()["delivery"], "confirmed")
        gone()

    def check_late_watch(self, adapter, receipt):
        self.assertIsNone(adapter.receipt)
        self.assertIs(adapter.late, receipt)
        self.assertIsNotNone(adapter.warn_until)
        with self.path.open("a", encoding="utf-8") as target:
            target.write(row("user", "hello"))
        self.assertEqual(adapter.snapshot()["delivery"], "confirmed")

    def test_a_pending_receipt_ends_when_the_gate_goes_away(self):
        # With no generation from the gate, update_owner(None) alone changes nothing.
        for status in (IDLE, {"ready": True, "phase": "idle"}):
            with self.subTest(status=status):
                self.path.write_text(row("assistant", "start"), encoding="utf-8")
                Path(self.endpoint).unlink(missing_ok=True)
                _, gone = self.listen(status, NO_REPLY)
                adapter = self.adapter()
                adapter.send("hello", adapter.snapshot()["generation"])
                receipt = adapter.receipt
                self.assertEqual(adapter.delivery, "pending")
                gone()
                self.assertEqual(adapter.snapshot()["delivery"], "unconfirmed")
                self.check_late_watch(adapter, receipt)

    def test_the_late_watch_survives_when_the_owner_process_goes_away_too(self):
        with patch("parlor_room.transcript.process_start", return_value=456) as start:
            _, gone = self.listen(IDLE, NO_REPLY)
            adapter = self.adapter(owner_process={"pid": 123, "start_ticks": 456})
            adapter.send("hello", adapter.snapshot()["generation"])
            receipt = adapter.receipt
            gone()
            start.return_value = None
            moved = adapter.snapshot()
            self.assertIn("Session moved", moved["status"])
            self.assertEqual(moved["delivery"], "unconfirmed")
            start.return_value = 456
            self.check_late_watch(adapter, receipt)


if __name__ == "__main__":
    unittest.main()
