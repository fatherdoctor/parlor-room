import json
import time
import os
import socket
import socketserver
import tempfile
import threading
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from parlor_room import codex_read_bridge as bridge
from parlor_room import sessions_api, windows_codex
from parlor_room.codex_adapter import UnixWebSocket
from parlor_room.codex_read_bridge import (WAKE_LINE, CodexBridgeAdapter, CodexWake, HealthCodexAdapter,
                                           SnapshotRequest, snapshot_bytes, wire_json)
from parlor_room.messages import validate_message
from parlor_room.room import endpoint, wake_paste
from parlor_room.sessions import Session
from test_codex_adapter import ScriptedWebSocket, THREAD


NOW = 1797724800.0
WAKE_ID = "a1" * 16
READS = {"initialize", "initialized", "thread/read", "thread/items/list", "thread/turns/list", "thread/queue/list"}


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

    def test_context_passes_through_the_bridge_and_only_in_its_known_form(self):
        both = {"model": "model-a", "effort": "high"}
        for given, expected in ((both, both), ({"model": "model-a", "other": "x"}, {"model": "model-a"}),
                                (None, None), (["model-a"], None), ({"model": "m" * 500}, None)):
            with self.subTest(given=given):
                self.server.adapter.snapshot.return_value["context"] = given
                result = self.client.snapshot()
                self.assertEqual(result.get("context"), expected)
                self.assertEqual(result["status"], "Connected")
        del self.server.adapter.snapshot.return_value["context"]
        self.assertNotIn("context", self.client.snapshot())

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

    def test_the_answer_of_a_send_says_when_the_message_waits(self):
        self.server.enable_file.write_text("enabled\n")
        self.server.enable_file.chmod(0o600)
        provider = ScriptedWebSocket("/unused")
        provider.turns = [{"id": "turn-1", "status": "inProgress"}]
        self.enterContext(patch("parlor_room.codex_adapter.UnixWebSocket", return_value=provider))
        self.server.adapter = HealthCodexAdapter("/unused", THREAD, allow_send=True)
        self.addCleanup(self.server.adapter.close)
        session = Session({"id": "demo", "provider": "codex", "label": "Demo", "send": True,
                           "read_socket": self.path, "owner_uid": os.geteuid()})
        settings = SimpleNamespace(sessions={"demo": session}, access=SimpleNamespace(locked=nullcontext))
        for outcomes, answer in (({}, {"ok": True, "delivery": "confirmed"}),
                                 ({"turn/steer": "refused"}, {"ok": True, "delivery": "confirmed", "queued": True}),
                                 ({"turn/steer": "lost"}, None)):
            with self.subTest(outcomes=outcomes):
                provider.outcomes = outcomes
                request = SimpleNamespace(settings=settings, device=SimpleNamespace(allowed=lambda: True), body={
                    "session": "demo", "text": "Sample", "generation": session.adapter.snapshot()["generation"]})
                if answer is None:
                    # Not a ValueError: that would tell the page that nothing was sent.
                    with self.assertRaises(RuntimeError):
                        sessions_api.send(request)
                else:
                    self.assertEqual(sessions_api.send(request).data, answer)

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

    def test_a_bridge_without_wake_settings_answers_off_and_never_passes_a_wake_to_submit(self):
        self.server.enable_file.write_text("enabled\n")
        self.server.enable_file.chmod(0o600)
        with patch.object(bridge, "audit"):
            reply = self.client.exchange(wake_line(), 1024)
        self.assertEqual(reply, {"id": WAKE_ID, "accepted": False, "reason": "off"})
        self.assertEqual([name for name, _, _ in self.server.adapter.mock_calls], [])


def wake_line(cause="auto", wake_id=WAKE_ID, **more):
    return json.dumps({"type": "wake", "id": wake_id, "cause": cause, **more}).encode() + b"\n"


class WakeAppServer(ScriptedWebSocket):
    """The fake app-server of the adapter tests. It also notes what the stamp file held at each
    `thread/queue/add`, and it can lose or refuse that one call."""

    def __init__(self, stamp):
        super().__init__("/unused")
        self.stamp = stamp
        self.fail = None
        self.stamp_at_add = []

    def send(self, message):
        if message.get("method") == "thread/queue/add":
            self.stamp_at_add.append(self.stamp.read_text() if self.stamp.exists() else None)
            if self.fail == "lost":
                self.writes.append(message)
                raise OSError("connection lost")
            if self.fail == "rejected":
                self.writes.append(message)
                self.responses.append({"id": message["id"], "error": {"code": -32000, "message": "refused"}})
                return
        super().send(message)


@unittest.skipUnless(os.geteuid(), "requires an unprivileged socket peer")
class CodexWakeTests(unittest.TestCase):
    """The wake request of the bridge. The thread, the member and every path are invented; each file and the
    socket lie in the test's own temporary folder, and the app-server is the fake of the adapter tests."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="parlor-room-codex-wake-test-")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.path = str(self.root / "snapshot.sock")
        self.send_switch = self.root / "send-enable"
        self.wake_switch = self.root / "wake-enable"
        self.stamp = self.root / "wake.stamp"
        self.member = self.root / "member.json"
        self.now = NOW
        self.enterContext(patch.object(bridge, "CLOCK", lambda: self.now))
        self.audit = self.enterContext(patch.object(bridge, "audit"))
        self.provider = WakeAppServer(self.stamp)
        self.enterContext(patch("parlor_room.codex_adapter.UnixWebSocket", return_value=self.provider))
        self.server = socketserver.UnixStreamServer(self.path, SnapshotRequest)
        self.addCleanup(self.server.server_close)
        self.server.caller_uid = os.geteuid()
        self.start_bridge()
        thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(self.server.shutdown)
        self.client = CodexBridgeAdapter(self.path, os.geteuid())

    def start_bridge(self, wake=True, **more):
        """What `main` builds from the bridge's file: the settings and the adapter. A second call is a restart."""
        config = {"app_socket": "/unused", "thread": THREAD, **more}
        if wake:
            config.update(wake_enable_file=str(self.wake_switch), stamp_file=str(self.stamp))
        send = config.get("send_enable_file")
        settings = CodexWake.from_config(config, send)
        adapter = bridge.bridge_adapter(config, send, settings)
        self.addCleanup(adapter.close)
        self.server.enable_file, self.server.wake, self.server.adapter = send, settings, adapter
        return adapter

    @staticmethod
    def switch_on(path, mode=0o600):
        path.write_text("enabled\n")
        path.chmod(mode)

    def pin(self, kind, mode=0o600):
        self.member.write_text(json.dumps({"id": "planner-b", "kind": kind}))
        self.member.chmod(mode)

    def wake(self, cause="auto", **more):
        return self.client.exchange(wake_line(cause, **more), 1024)

    def refused(self, reason, **more):
        return {"id": WAKE_ID, "accepted": False, "reason": reason, **more}

    def methods(self):
        return [message.get("method") for message in self.provider.writes]

    def adds(self):
        return [message for message in self.provider.writes if message.get("method") == "thread/queue/add"]

    def stamp_lines(self):
        return self.stamp.read_text().splitlines() if self.stamp.exists() else []

    ACCEPTED = {"id": WAKE_ID, "accepted": True}

    # The request and the answer

    def test_the_fixed_line_is_the_room_constant_and_one_plain_line(self):
        self.assertEqual(WAKE_LINE, wake_paste.WAKE_LINE)
        self.assertLessEqual(len(WAKE_LINE), 60)
        validate_message(WAKE_LINE, multiline=False)

    def test_exact_request_is_accepted_with_its_id_and_any_other_shape_is_refused(self):
        self.switch_on(self.wake_switch)
        self.assertEqual(self.wake(), self.ACCEPTED)
        self.assertEqual(self.audit.call_args_list, [call("gate_wake", "accepted")])
        self.now += 10
        other = "b2" * 16
        # The room's own client reads the same answer.
        self.assertEqual(endpoint.ask(self.path, os.geteuid(), "wake", other, cause="auto"),
                         endpoint.Answer("accepted", written=True))
        self.assertEqual(len(self.adds()), 2)
        self.now += 400
        self.audit.reset_mock()
        bad = [{"type": "wake", "id": WAKE_ID}, {"type": "wake", "cause": "auto"},
               {"type": "wake", "id": WAKE_ID, "cause": "auto", "text": "Invented text"},
               {"type": "wake", "id": WAKE_ID, "cause": "auto", "thread": "other-thread"},
               {"type": "wake", "id": WAKE_ID, "cause": "auto", "generation": "a" * 32},
               {"type": "wake", "id": WAKE_ID.upper(), "cause": "auto"},
               {"type": "wake", "id": WAKE_ID + "0", "cause": "auto"}, {"type": "wake", "id": 5, "cause": "auto"},
               {"type": "wake", "id": WAKE_ID, "cause": "other"}, {"type": "wake", "id": WAKE_ID, "cause": None},
               {"type": "wake", "id": WAKE_ID, "cause": ["auto"]}]
        for request in bad:
            with self.subTest(request=request):
                reply = self.client.exchange(json.dumps(request).encode() + b"\n", 1024)
                self.assertEqual(reply, {"id": None, "accepted": False})
        self.assertEqual(self.audit.call_args_list, [call("gate_request", "invalid")] * len(bad))
        self.assertEqual(len(self.adds()), 2)
        self.assertEqual(len(self.stamp_lines()), 2)

    def test_the_wake_calls_queue_add_once_with_the_fixed_line_and_makes_no_other_write(self):
        self.switch_on(self.wake_switch)
        self.assertEqual(self.wake(), self.ACCEPTED)
        self.assertEqual(self.methods(), ["initialize", "initialized", "thread/read", "thread/queue/add"])
        params = self.adds()[0]["params"]
        self.assertEqual(set(params), {"threadId", "clientUserMessageId", "input"})
        self.assertEqual(params["threadId"], THREAD)
        self.assertEqual(params["input"], [{"type": "text", "text": WAKE_LINE, "text_elements": []}])
        self.assertEqual(self.provider.writes[2]["params"], {"threadId": THREAD, "includeTurns": False})

    def test_root_peer_cannot_wake(self):
        self.switch_on(self.wake_switch)
        with patch("parlor_room.codex_read_bridge.peer_uid", return_value=0), \
                socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
            peer.settimeout(1)
            peer.connect(self.path)
            peer.sendall(wake_line())
            with peer.makefile("rb") as stream:
                self.assertEqual(stream.readline(513), b"")
        self.assertEqual(self.provider.writes, [])
        self.assertEqual(self.stamp_lines(), [])

    # The two switches

    def test_the_send_switch_does_not_turn_wakes_on(self):
        self.switch_on(self.send_switch)
        adapter = self.start_bridge(wake=False, send_enable_file=str(self.send_switch))
        self.assertTrue(adapter.allow_send)
        self.assertFalse(adapter.allow_wake)
        self.assertEqual(self.wake(), self.refused("off"))
        take = Mock()
        self.assertEqual(adapter.wake(WAKE_LINE, take, Mock()), ("off", None))
        take.assert_not_called()
        # Wake settings, a send switch that is on, and a wake switch that is missing, too open or a link.
        self.start_bridge(send_enable_file=str(self.send_switch))
        self.assertEqual(self.wake(), self.refused("off"))
        self.switch_on(self.wake_switch, 0o644)
        self.assertEqual(self.wake(), self.refused("off"))
        self.wake_switch.unlink()
        self.wake_switch.symlink_to(self.send_switch)
        self.assertEqual(self.wake(), self.refused("off"))
        self.assertEqual(self.audit.call_args_list, [call("gate_wake", "off")] * 4)
        self.assertEqual(self.provider.writes, [])
        self.assertFalse(self.stamp.exists())

    def test_the_wake_switch_does_not_turn_sends_or_queue_controls_on(self):
        self.switch_on(self.wake_switch)
        adapter = self.server.adapter
        self.assertTrue(adapter.allow_wake)
        self.assertFalse(adapter.allow_send)
        self.assertFalse(adapter.allow_controls)
        self.provider.queue = [{"id": "queued-1", "input": [{"type": "text", "text": "Invented queued text"}]}]
        state = self.client.snapshot()
        self.assertFalse(state["send"])
        self.assertNotIn("controls", state)
        generation = state["generation"]
        with self.assertRaises(ValueError):
            self.client.send("Invented text", generation)
        with self.assertRaises(ValueError):
            self.client.control("delete", "b" * 32, generation)
        with self.assertRaises(RuntimeError):
            adapter.send("Invented text", generation)
        with self.assertRaises(ValueError):
            adapter.control("run", "b" * 32, generation)
        # The wake method takes the one line and no other text.
        take = Mock()
        with self.assertRaises(ValueError):
            adapter.wake("Invented text", take, Mock())
        take.assert_not_called()
        self.assertLessEqual(set(self.methods()), READS)
        self.assertFalse(self.stamp.exists())

    # The thread state comes before the stamp

    def test_not_loaded_before_queue_add_is_unavailable_and_does_not_consume_the_floor(self):
        self.switch_on(self.wake_switch)
        self.provider.status = "notLoaded"
        self.assertEqual(self.wake(), self.refused("unavailable"))
        self.provider.status, self.provider.return_thread = "active", "other-thread"
        self.assertEqual(self.wake(), self.refused("unavailable"))
        self.assertEqual(self.adds(), [])
        self.assertEqual(self.stamp_lines(), [])
        # The floor was not used: the next wake goes out at the same second.
        self.provider.return_thread = THREAD
        self.assertEqual(self.wake(), self.ACCEPTED)
        self.assertEqual(len(self.adds()), 1)

    def test_a_connection_that_fails_before_queue_add_is_unavailable_and_does_not_consume_the_floor(self):
        self.switch_on(self.wake_switch)
        with patch("parlor_room.codex_adapter.UnixWebSocket", side_effect=OSError("offline")):
            self.assertEqual(self.wake(), self.refused("unavailable"))
        self.assertEqual(self.provider.writes, [])
        self.assertEqual(self.stamp_lines(), [])
        self.assertEqual(self.wake(), self.ACCEPTED)

    def test_an_idle_thread_gets_the_line_once_and_nothing_else(self):
        self.switch_on(self.wake_switch)
        self.provider.status = "idle"
        self.assertEqual(self.wake(), self.ACCEPTED)
        self.assertEqual(self.methods().count("thread/queue/add"), 1)
        # Adding the line starts the turn. A start could come too late, and a resume could load a closed thread.
        self.assertFalse({"thread/queue/start", "thread/resume", "turn/start"} & set(self.methods()))

    # The outcome of the queue call

    def test_a_runtime_error_during_queue_add_is_unconfirmed_and_keeps_the_floor(self):
        self.switch_on(self.wake_switch)
        self.provider.fail = "lost"
        self.assertEqual(self.wake(), self.refused("unconfirmed"))
        self.assertEqual(self.stamp_lines(), [f"{NOW!r} a"])
        self.assertEqual(len(self.adds()), 1)
        self.provider.fail = None
        self.now += 5
        self.assertEqual(self.wake(), self.refused("floor", retry_after=5.0))
        self.assertEqual(len(self.adds()), 1)
        self.assertEqual(self.audit.call_args_list, [call("gate_wake", "unconfirmed"), call("gate_wake", "floor")])

    def test_a_line_that_the_app_server_refused_is_unavailable_and_gives_the_stamp_back(self):
        self.switch_on(self.wake_switch)
        self.provider.fail = "rejected"
        self.assertEqual(self.wake(), self.refused("unavailable"))
        self.assertEqual(self.provider.stamp_at_add, [f"{NOW!r} a\n"])
        self.assertEqual(self.stamp_lines(), [])
        self.provider.fail = None
        self.assertEqual(self.wake(), self.ACCEPTED)

    # The stamp

    def test_the_stamp_is_written_before_queue_add_and_holds_after_a_restart(self):
        self.switch_on(self.wake_switch)
        self.assertEqual(self.wake(), self.ACCEPTED)
        self.assertEqual(self.provider.stamp_at_add, [f"{NOW!r} a\n"])
        self.assertEqual(os.stat(self.stamp).st_mode & 0o777, 0o600)
        self.server.adapter.close()
        self.start_bridge()
        self.now += 5
        self.assertEqual(self.wake(), self.refused("floor", retry_after=5.0))
        self.assertEqual(len(self.adds()), 1)

    def test_a_third_auto_wake_in_300_seconds_answers_floor_also_after_a_restart(self):
        self.switch_on(self.wake_switch)
        self.assertEqual(self.wake(), self.ACCEPTED)
        self.now += 10
        self.assertEqual(self.wake(), self.ACCEPTED)
        self.now += 10
        self.assertEqual(self.wake(), self.refused("floor", retry_after=280.0))
        self.server.adapter.close()
        self.start_bridge()
        self.assertEqual(self.wake(), self.refused("floor", retry_after=280.0))
        self.assertEqual(len(self.adds()), 2)
        self.assertEqual(self.stamp_lines(), [f"{NOW!r} a", f"{NOW + 10!r} a"])
        self.now = NOW + 300
        self.assertEqual(self.wake(), self.ACCEPTED)

    def test_an_operator_wake_10_seconds_after_another_is_taken(self):
        self.switch_on(self.wake_switch)
        self.pin("local")
        self.start_bridge(member_file=str(self.member))
        self.assertEqual(self.wake("operator"), self.ACCEPTED)
        self.now += 5
        self.assertEqual(self.wake("operator"), self.refused("floor", retry_after=5.0))
        self.now += 5
        self.assertEqual(self.wake("operator"), self.ACCEPTED)
        self.now += 10
        self.assertEqual(self.wake("operator"), self.ACCEPTED)
        self.assertEqual([line[-1] for line in self.stamp_lines()], ["o", "o", "o"])
        self.assertEqual(len(self.adds()), 3)

    def test_operator_counts_as_auto_unless_the_owners_member_file_pins_a_local_room(self):
        self.switch_on(self.wake_switch)
        for name, prepare, member in (("no member file", lambda: None, None),
                                      ("shared room", lambda: self.pin("shared"), str(self.member)),
                                      ("open member file", lambda: self.pin("local", 0o644), str(self.member)),
                                      ("missing member file", self.member.unlink, str(self.member))):
            with self.subTest(name):
                prepare()
                self.stamp.unlink(missing_ok=True)
                self.server.adapter.close()
                self.start_bridge(**({} if member is None else {"member_file": member}))
                self.now += 400
                self.assertEqual(self.wake("operator"), self.ACCEPTED)
                self.now += 10
                self.assertEqual(self.wake("operator"), self.ACCEPTED)
                self.now += 10
                self.assertEqual(self.wake("operator"), self.refused("floor", retry_after=280.0))
                self.assertEqual([line[-1] for line in self.stamp_lines()], ["a", "a"])

    def test_a_stamp_that_cannot_be_trusted_or_is_not_there_to_use_refuses_without_a_write(self):
        self.switch_on(self.wake_switch)
        self.stamp.write_text("invented line\n")
        self.stamp.chmod(0o600)
        self.assertEqual(self.wake(), self.refused("unavailable"))
        self.stamp.unlink()
        with patch.object(bridge, "wake_stamp", None):
            self.assertEqual(self.wake(), self.refused("unavailable"))
        self.assertEqual(self.adds(), [])
        self.assertFalse(self.stamp.exists())

    def test_wake_settings_refuse_shared_files_relative_paths_bad_numbers_and_an_open_folder(self):
        wake, stamp, send = str(self.wake_switch), str(self.stamp), str(self.send_switch)
        self.assertIsNone(CodexWake.from_config({"send_enable_file": send}, send))
        open_folder = self.root / "open"
        open_folder.mkdir()
        open_folder.chmod(0o755)
        for name, build in (
                ("relative switch", lambda: CodexWake("wake-enable", stamp)),
                ("relative stamp", lambda: CodexWake(wake, "wake.stamp")),
                ("one file twice", lambda: CodexWake(wake, wake)),
                ("the send switch", lambda: CodexWake(wake, stamp, send_enable_file=wake)),
                ("the send switch through the settings",
                 lambda: CodexWake.from_config({"wake_enable_file": send, "stamp_file": stamp}, send)),
                ("member file is the switch", lambda: CodexWake(wake, stamp, wake)),
                ("zero", lambda: CodexWake(wake, stamp, operator_wakes_per_hour=0)),
                ("too many", lambda: CodexWake(wake, stamp, operator_wakes_per_hour=337)),
                ("true", lambda: CodexWake(wake, stamp, operator_wakes_per_hour=True)),
                ("no number", lambda: CodexWake(wake, stamp, operator_wakes_per_hour=None)),
                ("open folder", lambda: CodexWake(wake, str(open_folder / "wake.stamp"))),
                ("no stamp", lambda: CodexWake.from_config({"wake_enable_file": wake})),
                ("no switch", lambda: CodexWake.from_config({"stamp_file": stamp}))):
            with self.subTest(name), self.assertRaises(ValueError):
                build()

    # A turn that runs

    def working(self, honored=True):
        """The thread is in a turn. With `honored`, the owner's member file pins a local room."""
        self.switch_on(self.wake_switch)
        self.provider.turns = [{"id": "turn-1", "status": "inProgress"}]
        if honored:
            self.pin("local")
            self.start_bridge(member_file=str(self.member))

    def steers(self):
        return [message for message in self.provider.writes if message.get("method") == "turn/steer"]

    def test_an_operator_wake_in_a_turn_is_offered_and_the_second_request_steers_that_turn(self):
        self.working()
        self.assertEqual(self.wake("operator"), self.refused("busy", turn=True))
        # The offer wrote nothing and used no place.
        self.assertEqual((self.adds(), self.steers(), self.stamp_lines()), ([], [], []))
        self.assertLessEqual(set(self.methods()), READS)
        self.assertEqual(self.wake("operator", turn=True), self.ACCEPTED)
        self.assertEqual(len(self.steers()), 1)
        params = self.steers()[0]["params"]
        self.assertEqual((params["threadId"], params["expectedTurnId"], params["input"]),
                         (THREAD, "turn-1", [{"type": "text", "text": WAKE_LINE, "text_elements": []}]))
        self.assertEqual((self.adds(), [line[-1] for line in self.stamp_lines()]), ([], ["o"]))

    def test_a_steer_that_codex_refuses_adds_the_line_to_the_queue_once(self):
        self.working()
        self.provider.outcomes = {"turn/steer": "refused"}
        self.assertEqual(self.wake("operator", turn=True), self.ACCEPTED)
        self.assertEqual((len(self.steers()), len(self.adds()), len(self.stamp_lines())), (1, 1, 1))

    def test_a_steer_with_no_answer_is_unconfirmed_and_no_second_line_follows(self):
        self.working()
        self.provider.outcomes = {"turn/steer": "lost"}
        self.assertEqual(self.wake("operator", turn=True), self.refused("unconfirmed"))
        self.assertEqual((len(self.steers()), self.adds(), len(self.stamp_lines())), (1, [], 1))

    def test_only_an_operator_wake_that_the_owner_honors_reaches_a_turn(self):
        self.working(honored=False)
        turn = {"turn": True}
        honored_now = False
        for honored, cause, more in ((False, "operator", {}), (False, "operator", turn), (False, "auto", turn),
                                     (True, "auto", {}), (True, "auto", turn)):
            with self.subTest(honored=honored, cause=cause, more=more):
                if honored and not honored_now:
                    self.pin("local")
                    self.start_bridge(member_file=str(self.member))
                    honored_now = True
                self.now += 400
                before = len(self.adds())
                # As before: the line waits in the queue for the next turn.
                self.assertEqual(self.wake(cause, **more), self.ACCEPTED)
                self.assertEqual((len(self.adds()) - before, self.steers()), (1, []))
        self.assertEqual({line[-1] for line in self.stamp_lines()}, {"a"})

    def test_a_room_from_before_gets_busy_once_and_then_the_queue_as_before(self):
        self.working()
        self.assertEqual(self.wake("operator"), self.refused("busy", turn=True))
        self.now += 5
        self.assertEqual(self.wake("operator"), self.ACCEPTED)
        self.assertEqual((len(self.adds()), self.steers()), (1, []))
        # The next message is offered again. An offer that is too old counts no more.
        self.now += 10
        self.assertEqual(self.wake("operator"), self.refused("busy", turn=True))
        self.now += bridge.OFFER_SECONDS
        self.assertEqual(self.wake("operator"), self.refused("busy", turn=True))
        self.assertEqual((len(self.adds()), self.steers()), (1, []))

    def test_the_rooms_own_client_reads_the_offer_and_only_the_value_true_is_the_key(self):
        self.working()
        other = "b2" * 16
        self.assertEqual(endpoint.ask(self.path, os.geteuid(), "wake", other, cause="operator"),
                         endpoint.Offered("refused", "busy", None, True))
        self.assertEqual(endpoint.ask(self.path, os.geteuid(), "wake", other, cause="operator", turn=True),
                         endpoint.Answer("accepted", written=True))
        for value in (False, 1, "true", None):
            with self.subTest(value=value):
                self.assertEqual(self.client.exchange(wake_line("operator", turn=value), 1024),
                                 {"id": None, "accepted": False})
        self.assertEqual((len(self.steers()), self.adds()), (1, []))

    # Windows

    def test_the_windows_link_still_refuses_every_write(self):
        adapter = Mock()
        for request in (wake_line(), wake_line("operator")):
            self.assertIsNone(windows_codex.answer(adapter, request))
        self.assertEqual(adapter.mock_calls, [])
        self.assertNotIn("thread/queue/add", windows_codex.READ_METHODS)
        self.assertFalse(hasattr(windows_codex.WindowsCodexAdapter, "wake"))
        self.assertFalse(hasattr(windows_codex.PipeCodexAdapter, "wake"))
        with self.assertRaises(TypeError):
            windows_codex.WindowsCodexAdapter("/unused", THREAD, allow_wake=True)
        with self.assertRaises(ValueError):
            windows_codex.check_config({"app_socket": "/unused", "thread": THREAD, "read_pipe": r"\\.\pipe\sample",
                                        "wake_enable_file": str(self.wake_switch)})
        channel = object.__new__(windows_codex.ReadOnlyWebSocket)
        with patch.object(UnixWebSocket, "send") as sent, self.assertRaises(PermissionError):
            channel.send({"id": 1, "method": "thread/queue/add", "params": {
                "threadId": THREAD, "input": [{"type": "text", "text": WAKE_LINE, "text_elements": []}]}})
        sent.assert_not_called()
