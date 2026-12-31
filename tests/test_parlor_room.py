import contextlib
import io
import json
import os
import socket
import socketserver
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from parlor_room.claude_terminal import ClaudeHandler
from parlor_room.codex_adapter import CodexAdapter
from parlor_room.codex_read_bridge import CodexBridgeAdapter, SnapshotRequest
from parlor_room.gemini_terminal import GeminiHandler
from parlor_room.terminal_gate import Handler
from parlor_room.transcript import TranscriptAdapter


def event(role, content):
    return json.dumps({"type": role, "message": {"role": role, "content": content}}) + "\n"


@unittest.skipUnless(hasattr(socket, "SO_PEERCRED") and os.geteuid() != 0,
                     "requires Linux peer credentials and an unprivileged console user")
class ConsoleUserReachTests(unittest.TestCase):
    """Exercise owner endpoints with real peer credentials, without live resources."""

    def exchange(self, handler, server, payload):
        console, owner = socket.socketpair()
        with console, owner:
            console.settimeout(1)
            console.sendall(payload)
            console.shutdown(socket.SHUT_WR)
            with contextlib.redirect_stderr(io.StringIO()):
                handler(owner, "fixture", server)
            owner.close()
            try:
                with console.makefile("rb") as stream:
                    return stream.readline(4096)
            except ConnectionResetError:
                return b""

    def test_terminal_endpoints_allow_only_the_configured_console_user(self):
        uid = os.geteuid()
        for handler in (Handler, ClaudeHandler, GeminiHandler):
            for caller_uid in (uid, uid + 1):
                for action in ("status", "send"):
                    with self.subTest(handler=handler.__name__, caller_uid=caller_uid, action=action):
                        gate = Mock(caller_uid=caller_uid, uid=caller_uid, turnstile=threading.RLock())
                        gate.status.return_value = {"ready": True, "generation": "fixture"}
                        gate.send.return_value = True
                        request = {"type": action, "id": "a" * 32, "text": "Fixture"}
                        reply = self.exchange(handler, SimpleNamespace(gate=gate),
                                              (json.dumps(request) + "\n").encode())
                        if caller_uid != uid:
                            self.assertEqual(reply, b"")
                            self.assertEqual(gate.mock_calls, [])
                        elif action == "status":
                            self.assertEqual(json.loads(reply), {"id": request["id"], **gate.status.return_value})
                            gate.status.assert_called_once_with()
                            gate.send.assert_not_called()
                        else:
                            self.assertEqual(json.loads(reply), {"id": request["id"], "accepted": True})
                            gate.send.assert_called_once_with(request, uid)
                            gate.status.assert_not_called()

    def test_codex_snapshot_allows_only_the_configured_console_user(self):
        uid = os.geteuid()
        state = {"events": [{"text": "Fixture"}], "status": "Connected",
                 "generation": "a" * 32, "send": False}
        for caller_uid in (uid, uid + 1):
            with self.subTest(caller_uid=caller_uid):
                adapter = Mock()
                adapter.snapshot.return_value = state
                server = SimpleNamespace(caller_uid=caller_uid, adapter=adapter, enable_file=None)
                reply = self.exchange(SnapshotRequest, server, b"snapshot\n")
                if caller_uid == uid:
                    self.assertEqual(json.loads(reply), state)
                    adapter.snapshot.assert_called_once_with()
                    adapter.send.assert_not_called()
                else:
                    self.assertEqual(reply, b"")
                    self.assertEqual(adapter.mock_calls, [])


class CodexEarlierTests(unittest.TestCase):
    def test_read_only_bridge_pages_registered_history_and_rejects_stale_generation(self):
        from datetime import datetime, timezone
        from test_transcript_codex import THREAD, encode, meta, told

        now = int(datetime.now(timezone.utc).timestamp())

        def answer(i):
            stamp = datetime.fromtimestamp(now - i * 3600, timezone.utc)
            return encode(dict(told(str(i), id=str(i)), timestamp=stamp.isoformat()))

        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, CODEX_HOME=folder), \
                patch("time.time", return_value=now), \
                patch("parlor_room.codex_read_bridge.peer_uid", return_value=1234):
            # The saved file of the thread: 200 answers, an hour apart, the oldest first. No call lists them.
            root = Path(folder) / "sessions"
            root.mkdir()
            rollout = root / "rollout.jsonl"
            rollout.write_bytes(encode(meta()) + b"".join(
                answer(i) for i in reversed(range(200))))
            adapter = CodexAdapter("/example/socket", THREAD)
            adapter._generation = "a" * 32
            asked = []

            def call(method, params, *, deadline=None):
                asked.append(method)
                return {"thread": {"id": THREAD, "path": str(rollout), "status": {"type": "idle"}}}

            path = str(Path(folder) / "bridge.sock")
            with patch.object(adapter, "_call", call), socketserver.UnixStreamServer(path, SnapshotRequest) as server:
                server.caller_uid = 1234
                server.enable_file = None
                server.adapter = adapter
                thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
                thread.start()
                try:
                    client = CodexBridgeAdapter(path, 1234)
                    snapshot = client.snapshot()
                    self.assertFalse(snapshot["send"])
                    first = client.earlier_page(snapshot["generation"], snapshot["earlier"])
                    last = client.earlier_page(snapshot["generation"], first["earlier"])
                    self.assertIsNone(last["earlier"])
                    all_rows = last["events"] + first["events"] + snapshot["events"]
                    # The pages end at the answers of a week ago.
                    self.assertEqual([int(row["id"]) for row in all_rows], list(reversed(range(169))))
                    with self.assertRaises((RuntimeError, ValueError)):
                        client.earlier_page("b" * 32, snapshot["earlier"])
                    self.assertEqual(set(asked), {"thread/read"})
                finally:
                    server.shutdown()
                    thread.join()


class SessionsModuleTests(unittest.TestCase):
    """Session, Settings and their helpers live in sessions.py; server.py only uses them."""

    def test_a_session_reads_its_provider_from_the_sessions_table(self):
        from parlor_room import sessions
        adapter = Mock(supports_approvals=False, multiline=False)
        with patch.dict(sessions.ADAPTERS, {"sample": lambda config: adapter}):
            session = sessions.Session({"id": "one", "label": "One", "provider": "sample"})
        self.assertEqual(session.description()["provider"], "sample")
        with self.assertRaises(ValueError):
            sessions.Session({"id": "two", "label": "Two", "provider": "missing"})

    def test_the_last_working_word_is_kept_for_ten_seconds_and_read_without_the_provider(self):
        from parlor_room import sessions
        state = {"events": [], "pending": [], "status": "Ready", "send": True, "generation": None, "delivery": None}
        adapter = Mock(supports_approvals=False, multiline=False)
        with patch.dict(sessions.ADAPTERS, {"sample": lambda config: adapter}):
            session = sessions.Session({"id": "one", "label": "One", "provider": "sample", "send": True})
        clock = self.enterContext(patch("parlor_room.sessions.time.monotonic", return_value=1000.0))
        # Nothing was read yet, and asking reads nothing.
        self.assertIs(session.working_now(), False)
        adapter.snapshot.assert_not_called()
        for fields, working in (({"phase": "busy"}, True), ({"phase": "idle"}, False),
                                ({"controls": {"active": True}}, True), ({}, False)):
            with self.subTest(fields=fields):
                adapter.snapshot.return_value = {**state, **fields}
                clock.return_value += 60
                self.assertIs(session.summary()["working"], working)
                self.assertIs(session.working_now(), working)
        adapter.snapshot.return_value = {**state, "phase": "busy"}
        clock.return_value += 60
        session.snapshot()
        reads = adapter.snapshot.call_count
        clock.return_value += 10
        self.assertIs(session.working_now(), True)
        clock.return_value += 0.5
        self.assertIs(session.working_now(), False)
        self.assertEqual(adapter.snapshot.call_count, reads)
        # A provider that cannot be read is not busy.
        session.snapshot()
        self.assertIs(session.working_now(), True)
        adapter.snapshot.side_effect = OSError("invented")
        clock.return_value += 2
        session.snapshot()
        self.assertIs(session.working_now(), False)


class TranscriptTimestampTests(unittest.TestCase):
    def test_provider_timestamps_are_normalized_without_inventing_missing_times(self):
        fixtures = {
            "claude": {"type": "user", "timestamp": "2023-11-14T16:13:20-06:00",
                       "message": {"role": "user", "content": "Draft"}},
            "gemini": {"type": "USER_INPUT", "source": "USER_EXPLICIT", "step_index": 1,
                       "created_at": "2023-11-14T22:13:20.200Z", "content": "Draft"},
        }
        for provider, row in fixtures.items():
            with self.subTest(provider=provider), tempfile.TemporaryDirectory() as temp:
                path = Path(temp) / "fixture.jsonl"
                key = "timestamp" if provider == "claude" else "created_at"
                older = {**row, key: "not a timestamp"}
                older["step_index"] = 0
                path.write_text(json.dumps(older) + "\n" + json.dumps(row) + "\n")
                first, latest = TranscriptAdapter(path, provider=provider).snapshot()["events"]
                self.assertNotIn("timestamp", first)
                self.assertEqual(latest["timestamp"], 1700000000)
                self.assertNotIn("time_source", latest)
