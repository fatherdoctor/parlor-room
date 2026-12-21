import json
import time
import os
import socket
import socketserver
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from parlor_room.codex_read_bridge import HealthCodexAdapter, CodexBridgeAdapter, SnapshotRequest, snapshot_bytes, wire_json
from parlor_room.sessions import Session
from test_codex_adapter import ScriptedWebSocket, THREAD


class SnapshotSizeTests(unittest.TestCase):
    def setUp(self):
        now = int(time.time())
        self.events = [{"turn_id": turn, "timestamp": now - age, "text": "é" * 100} for turn, age in
                       [("old", 8000), ("one", 120), ("one", 120), ("two", 60)]]
        self.data = {"events": self.events, "generation": "example", "send": False, "status": "Connected"}

    def test_under_cap_unchanged(self):
        raw = wire_json(self.data) + b"\n"
        self.assertEqual(snapshot_bytes(self.data, len(raw)), raw)

    def test_over_cap_within_window_fits(self):
        data = dict(self.data, events=self.events[1:])
        raw = wire_json(data) + b"\n"
        self.assertEqual(snapshot_bytes(self.data, len(raw)), raw)

    def test_over_cap_retains_newest_whole_turn_and_one_notice(self):
        raw = snapshot_bytes(self.data, 670)
        self.assertLessEqual(len(raw), 670)
        marker, newest = json.loads(raw)["events"]
        self.assertEqual(marker["text"], "Older turns trimmed (size limit)")
        self.assertEqual(newest, self.events[-1])


@unittest.skipUnless(os.geteuid(), "requires an unprivileged socket peer")
class CodexBridgeTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = str(Path(folder.name) / "snapshot.sock")
        self.server = socketserver.UnixStreamServer(self.path, SnapshotRequest)
        self.addCleanup(self.server.server_close)
        self.server.caller_uid = os.geteuid()
        self.server.enable_file = Path(folder.name) / "send-enable"
        self.server.adapter = Mock()
        self.server.adapter.health_available.return_value = True
        self.server.adapter.snapshot.return_value = {
            "events": [{"id": "one", "kind": "message", "role": "assistant", "text": "Fixture"}],
            "status": "Connected", "generation": "a" * 32, "pending": [{"id": "hidden"}], "send": True,
        }
        thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(self.server.shutdown)
        self.client = CodexBridgeAdapter(self.path, os.geteuid())

    def test_room_gets_snapshot_without_approval_or_send_access(self):
        session = Session({"id": "demo", "provider": "codex", "label": "Demo",
                           "read_socket": self.path, "owner_uid": os.geteuid()})
        result = session.adapter.snapshot()
        self.assertEqual(result["events"][0]["text"], "Fixture")
        self.assertEqual(result["pending"], [])
        self.assertFalse(result["send"])
        with self.assertRaises(ValueError):
            session.adapter.send("Fixture", "a" * 32)
        with self.assertRaises(ValueError):
            session.adapter.decide("hidden", "accept")
        self.server.adapter.snapshot.assert_called_once_with()

    def test_health_reports_fresh_metadata_without_reading_conversation_content(self):
        self.server.adapter.snapshot.return_value["events"][0]["timestamp"] = 1700000000
        self.client.snapshot()
        adapter = HealthCodexAdapter("/unused", THREAD)
        self.addCleanup(adapter.close)
        self.server.adapter = adapter
        provider = ScriptedWebSocket("/unused")
        with patch("parlor_room.codex_adapter.UnixWebSocket", return_value=provider):
            for status, available, errors in (("idle", True, 0), ("notLoaded", False, 1),
                                              ("notLoaded", False, 2), ("active", True, 2)):
                provider.status = status
                result = self.client.exchange(b"health\n", 512)
                self.assertEqual(result, {"up": True, "codex_available": available,
                                         "last_event_time": 1700000000, "error_count": errors})
        reads = [request for request in provider.writes if request.get("method") == "thread/read"]
        self.assertEqual(len(reads), 4)
        self.assertTrue(all(request["params"] == {"threadId": THREAD, "includeTurns": False} for request in reads))
        self.assertEqual({request.get("method") for request in provider.writes},
                         {"initialize", "initialized", "thread/read"})

    def test_health_samples_without_any_console_snapshot_and_recovers_after_connection_failure(self):
        adapter = HealthCodexAdapter("/unused", THREAD)
        self.addCleanup(adapter.close)
        self.server.adapter = adapter
        provider = ScriptedWebSocket("/unused")
        with patch("parlor_room.codex_adapter.UnixWebSocket", side_effect=[OSError("offline"), provider]):
            self.assertEqual(self.client.exchange(b"health\n", 512),
                             {"up": True, "codex_available": False, "last_event_time": None, "error_count": 1})
            self.assertEqual(self.client.exchange(b"health\n", 512),
                             {"up": True, "codex_available": True, "last_event_time": None, "error_count": 1})

    def test_root_peer_can_read_health_but_has_no_snapshot_or_input_access(self):
        with patch("parlor_room.codex_read_bridge.peer_uid", return_value=0):
            # Use a raw test socket so the client-side owner UID check stays independent.
            for request, status in ((b"health\n", True), (b"snapshot\n", False), (b'{"type":"send"}\n', False)):
                with self.subTest(request=request), socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
                    peer.settimeout(1)
                    peer.connect(self.path)
                    peer.sendall(request)
                    with peer.makefile("rb") as stream:
                        reply = stream.readline(513)
                    self.assertEqual(bool(reply), status)
        self.server.adapter.snapshot.assert_not_called()
        self.server.adapter.send.assert_not_called()

    def test_read_only_snapshot_passes_through_the_native_turn_start(self):
        self.server.adapter.snapshot.return_value.update(status="Working", turn_started_at=1700000000)
        result = self.client.snapshot()
        self.assertFalse(result["send"])
        self.assertEqual(result["turn_started_at"], 1700000000)

    def test_wrong_client_or_extra_command_cannot_read(self):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
            peer.settimeout(1)
            peer.connect(self.path)
            peer.sendall(b"snapshot other-thread\n")
            self.assertEqual(peer.recv(1), b"")
        self.server.caller_uid = os.geteuid() + 1
        with self.assertRaises((RuntimeError, ConnectionError)):
            self.client.snapshot()
        self.server.adapter.snapshot.assert_not_called()

    def test_owner_switch_controls_message_only_connection(self):
        path = self.server.enable_file
        path.write_text("enabled\n")
        path.chmod(0o644)
        self.assertFalse(self.client.snapshot()["send"])
        path.chmod(0o600)
        self.assertTrue(self.client.snapshot()["send"])
        self.client.send("Fixture\nsecond line", "a" * 32)
        self.server.adapter.send.assert_called_once_with("Fixture\nsecond line", "a" * 32)
        path.unlink()
        with self.assertRaises(ValueError):
            self.client.send("Fixture", "a" * 32)
        self.server.adapter.send.assert_called_once()

    def test_send_request_cannot_select_thread_or_change_provider_options(self):
        path = self.server.enable_file
        path.write_text("enabled\n")
        path.chmod(0o600)
        reply = self.client.exchange(
            b'{"type":"send","text":"Fixture","generation":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","thread":"other"}\n',
            1024)
        self.assertEqual(reply, {"accepted": False})
        self.server.adapter.send.assert_not_called()

    def test_turn_control_uses_same_switch_and_opaque_token(self):
        token, generation = "b" * 32, "a" * 32
        self.server.adapter.snapshot.return_value["controls"] = {
            "active": True, "queued": ["Fixture"], "more": False, "stop": token, "run": None,
        }
        self.assertNotIn("controls", self.client.snapshot())
        with self.assertRaises(ValueError):
            self.client.control("stop", token, generation)
        self.server.adapter.control.assert_not_called()
        path = self.server.enable_file
        path.write_text("enabled\n")
        path.chmod(0o600)
        self.assertEqual(self.client.snapshot()["controls"]["stop"], token)
        self.client.control("stop", token, generation)
        self.server.adapter.control.assert_called_once_with("stop", token, generation)
        with self.assertRaises(ValueError):
            self.client.control("stop", "raw-turn-id", generation)
        self.server.adapter.control.assert_called_once()

    def test_queue_edit_rejects_unknown_fields_and_passes_text_only_to_owner(self):
        self.server.enable_file.write_text("enabled\n")
        self.server.enable_file.chmod(0o600)
        reply = self.client.exchange(
            b'{"type":"edit","text":"Fixture","generation":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",'
            b'"token":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb","queuedSubmissionId":"other"}\n', 1024)
        self.assertEqual(reply, {"accepted": False})
        self.server.adapter.control.assert_not_called()
        self.client.control("edit", "b" * 32, "a" * 32, "Fixture\nsecond line")
        self.server.adapter.control.assert_called_once_with("edit", "b" * 32, "a" * 32, "Fixture\nsecond line")

    def test_steer_bridge_checks_owner_switch_and_only_accepts_a_plain_text_draft(self):
        token, generation = "b" * 32, "a" * 32
        with self.assertRaises(ValueError):
            self.client.control("steer", token, generation, "Draft")
        self.server.adapter.control.assert_not_called()
        path = self.server.enable_file
        path.write_text("enabled\n")
        path.chmod(0o600)
        with self.assertRaises(ValueError):
            self.client.submit({"type": "steer", "token": token, "generation": generation, "text": "/command"})
        with self.assertRaises(ValueError):
            self.client.submit({"type": "steer", "token": token, "generation": generation,
                                "text": "Draft", "turnId": "override"})
        self.client.control("steer", token, generation, "Draft")
        self.server.adapter.control.assert_called_once_with("steer", token, generation, "Draft")

    def test_wrong_bridge_owner_is_rejected(self):
        with self.assertRaisesRegex(RuntimeError, "different user"):
            CodexBridgeAdapter(self.path, os.geteuid() + 1).snapshot()
        self.server.adapter.snapshot.assert_not_called()
