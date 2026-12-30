import contextlib
import io
import json
import time
import os
import secrets
import socket
import socketserver
import tempfile
import threading
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

from parlor_room import codex_read_bridge as bridge
from parlor_room import sessions_api
from parlor_room.codex_adapter import (CodexAdapter, MAX_FRAME, TOO_LARGE_TEXT, TOO_LONG_BYTES, TOO_LONG_SECONDS,
                                       TOO_LONG_STATUS)
from parlor_room.codex_read_bridge import (CodexBridgeAdapter, CodexWake, HealthCodexAdapter,
                                           SnapshotRequest, snapshot_bytes, wire_json)
from parlor_room.masking import MASKED
from parlor_room.onboard import member_files
from parlor_room.sessions import Session
from test_codex_adapter import ScriptedWebSocket, THREAD
from test_codex_too_long import PAGES, SlowHistory, make_sparse, rollout_clock


NOW = 1797724800.0
WAKE_ID = "a1" * 16
READS = {"initialize", "initialized", "thread/read", "thread/items/list", "thread/turns/list"}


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

    def test_the_bridge_module_still_gives_each_name_that_moved_to_its_parts(self):
        from parlor_room import codex_read_bridge_parts as parts
        for name in ("CUT_MARK", "SIZE_NOTICE", "check_endpoint", "checked_events", "cut_text", "input_enabled",
                     "recent_rows", "server_at", "snapshot_bytes", "stamped_before", "stamped_since", "wire_json"):
            with self.subTest(name):
                self.assertIs(getattr(bridge, name), getattr(parts, name))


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
        self.server.adapter.health_reason = None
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
                                         "last_event_time": 1700000000, "error_count": errors,
                                         "reason": None if available else "not_open"})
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
                             {"up": True, "codex_available": False, "last_event_time": None, "error_count": 1,
                              "reason": None})
            self.assertEqual(self.client.exchange(b"health\n", 512),
                             {"up": True, "codex_available": True, "last_event_time": None, "error_count": 1,
                              "reason": None})

    @unittest.skipUnless(hasattr(socket, "SO_PEERCRED") and os.path.exists("/proc/self/stat"),
                         "requires /proc and SO_PEERCRED")
    def test_health_says_why_the_thread_is_away(self):
        def process(pid):
            return {"pid": pid, "start_ticks": member_files.read_stat(pid)[1]}

        folder = Path(self.path).parent
        self.server.wake = CodexWake(*(str(folder / name) for name in ("wake-enable", "wake.stamp", "member.json")))
        app = self.enterContext(socket.socket(socket.AF_UNIX, socket.SOCK_STREAM))
        app.bind(str(folder / "app.sock"))
        app.listen(16)
        note, own = folder / "app_server.json", process(os.getpid())
        # The process of the note, the state of the thread (None: no answer), then the reason and `codex_available`.
        cases = [
            ("the old server, an open thread", own, "idle", "old_server", True),
            ("the old server, a thread that is not loaded", own, "notLoaded", "old_server", False),
            ("a process that ended", {**own, "start_ticks": 1}, "idle", None, True),
            ("a living process that is not at the path", process(os.getppid()), "idle", None, True),
            ("a thread that is not loaded", None, "notLoaded", "not_open", False),
            ("no answer", None, None, None, False),
            ("no note, an open thread", None, "idle", None, True),
        ]
        for name, noted, status, reason, available in cases:
            with self.subTest(name):
                note.unlink(missing_ok=True)
                if noted is not None:
                    member_files.put(note, noted)
                adapter = self.server.adapter = HealthCodexAdapter(str(folder / "app.sock"), THREAD)
                self.addCleanup(adapter.close)
                provider = ScriptedWebSocket("/unused")
                provider.status = status
                with patch("parlor_room.codex_adapter.UnixWebSocket",
                           side_effect=[OSError("offline") if status is None else provider]):
                    result = self.client.exchange(b"health\n", 512)
                self.assertEqual((result["reason"], result["codex_available"]), (reason, available))
                self.assertEqual([row["method"] for row in provider.writes],
                                 [] if status is None else ["initialize", "initialized", "thread/read"])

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

    def test_tool_rows_of_a_bridge_from_before_are_masked_and_other_rows_stay(self):
        value = "gh" + "p_" + secrets.token_hex(16)
        tool = {"id": "tool", "kind": "tool", "role": "system", "summary": "Command", "text": f"echo {value}\ndone"}
        reply = {"id": "reply", "kind": "message", "role": "assistant", "text": f"It is {value}"}
        expected = [dict(tool, text=f"echo {MASKED}\ndone"), reply]
        self.server.adapter.snapshot.return_value["events"] = [tool, reply]
        self.assertEqual(self.client.snapshot()["events"], expected)
        self.server.adapter.earlier_page.return_value = {"events": [tool, reply], "earlier": None}
        self.assertEqual(self.client.earlier_page("a" * 32, "newer")["events"], expected)

    def test_only_events_with_a_text_id_kind_role_and_text_are_kept(self):
        good = {"id": "one", "kind": "message", "role": "assistant", "text": "Fixture", "timestamp": 1700000000}
        entries = [None, "text", 5, ["id"], {}]
        for key in ("id", "kind", "role", "text"):
            entries.append({name: value for name, value in good.items() if name != key})
            entries.extend(dict(good, **{key: value}) for value in (None, 5, ["Fixture"], {"text": "Fixture"}))
        session = Session({"id": "demo", "provider": "codex", "label": "Demo",
                           "read_socket": self.path, "owner_uid": os.geteuid()})
        # The bridge of the test cannot serve an event that is no object, so each reply is given directly.
        for name, read in (("snapshot", session.adapter.snapshot), ("the view of the session", session.read),
                           ("earlier page", lambda: session.adapter.earlier_page("a" * 32, "newer"))):
            for entry in entries:
                reply = {"events": [entry, dict(good)], "status": "Connected", "generation": "a" * 32}
                with self.subTest(name, entry=entry), patch.object(session.adapter, "exchange", return_value=reply):
                    self.assertEqual(read()["events"], [good])

    def test_a_history_with_large_pictures_stays_live_through_the_bridge(self):
        self.server.enable_file.write_text("enabled\n")
        self.server.enable_file.chmod(0o600)
        provider = ScriptedWebSocket("/unused")
        provider.opaque = True
        provider.turns = [{"id": "turn-1", "startedAt": int(time.time())}]
        # The picture is made at run time: over the frame limit on its own.
        huge = "x" * (MAX_FRAME + 1_000_000)
        provider.history = [
            {"turnId": "turn-1", "item": {"id": "before", "type": "agentMessage", "text": "Newer line"}},
            {"turnId": "turn-1", "item": {"id": "huge", "type": "imageGeneration", "result": huge}},
            {"turnId": "turn-1", "item": {"id": "after", "type": "agentMessage", "text": "Older line"}},
        ]
        adapter = CodexAdapter("/unused", THREAD, allow_send=True)
        self.addCleanup(adapter.close)
        self.server.adapter = adapter
        with patch("parlor_room.codex_adapter.UnixWebSocket", return_value=provider):
            result = self.client.snapshot()
            self.assertEqual(result["status"], "Working")
            self.assertTrue(result["send"])
            self.assertEqual([(row["id"], row["text"]) for row in result["events"]],
                             [("after", "Older line"), ("huge", TOO_LARGE_TEXT), ("before", "Newer line")])
            page = self.client.earlier_page(result["generation"], "huge")
            self.assertEqual(page["events"], result["events"][:1])
            # A failed history never turns the live thread into "Codex unavailable" through the bridge.
            provider.outcomes["thread/items/list"] = "lost"
            before, result = result, self.client.snapshot()
            self.assertEqual(result["status"], "Working")
            self.assertTrue(result["send"])
            self.assertEqual((result["generation"], result["events"]), (before["generation"], before["events"]))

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

    def test_a_send_that_never_left_is_a_clear_no_through_the_bridge(self):
        self.server.enable_file.write_text("enabled\n")
        self.server.enable_file.chmod(0o600)
        provider = ScriptedWebSocket("/unused")
        provider.turns = [{"id": "turn-1", "status": "inProgress"}]
        self.enterContext(patch("parlor_room.codex_adapter.UnixWebSocket", return_value=provider))
        self.server.adapter = HealthCodexAdapter("/unused", THREAD, allow_send=True)
        self.addCleanup(self.server.adapter.close)
        generation = self.client.snapshot()["generation"]
        for name, used, outcomes in (("an old view", "0" * 32, {}),
                                     ("a lost connection", generation, {"thread/read": "lost"})):
            with self.subTest(name):
                provider.outcomes = outcomes
                with self.assertRaises(ValueError):
                    self.client.send("Sample", used)
        self.assertFalse({"turn/steer", "thread/queue/add"} & {row.get("method") for row in provider.writes})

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
            "active": True, "stop": token,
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

    def test_both_sides_refuse_every_control_but_a_plain_stop(self):
        self.server.enable_file.write_text("enabled\n")
        self.server.enable_file.chmod(0o600)
        value, generation = "b" * 32, "a" * 32
        for action, more in (("edit", {"text": "Sample"}), ("delete", {}), ("run", {}), ("steer", {"text": "Sample"}),
                             ("stop", {"text": "Sample"}), ("stop", {"turnId": "other"})):
            with self.subTest(action=action, more=more):
                # The request goes to the owner's side directly, as another client could send it.
                request = {"type": action, "token": value, "generation": generation, **more}
                self.assertEqual(self.client.exchange(wire_json(request) + b"\n", 1024), {"accepted": False})
                if "turnId" not in more:
                    with patch.object(self.client, "exchange") as exchange, self.assertRaises(ValueError):
                        self.client.control(action, value, generation, more.get("text"))
                    exchange.assert_not_called()
        self.server.adapter.control.assert_not_called()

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


@unittest.skipUnless(hasattr(os, "geteuid") and os.geteuid(), "requires an unprivileged socket peer")
class TooLongBridgeTests(unittest.TestCase):
    """The too-long sentence crosses the bridge: the helper runs under the agent account and does the size check,
    and the client passes the status on. The rollout file is sparse: its size holds zero disk blocks."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.path = str(self.folder / "snapshot.sock")
        self.server = socketserver.UnixStreamServer(self.path, SnapshotRequest)
        self.addCleanup(self.server.server_close)
        self.server.caller_uid = os.geteuid()
        self.server.enable_file = self.folder / "send-enable"
        self.server.enable_file.write_text("enabled\n")
        self.server.enable_file.chmod(0o600)
        thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(self.server.shutdown)
        self.client = CodexBridgeAdapter(self.path, os.geteuid())

    def serve(self, **options):
        fake = SlowHistory("/unused")
        vars(fake).update(options)
        adapter = HealthCodexAdapter("/unused", THREAD, allow_send=True, allow_controls=True)
        self.addCleanup(adapter.close)
        self.server.adapter = adapter
        self.enterContext(patch("parlor_room.codex_adapter.UnixWebSocket", return_value=fake))
        return adapter, fake

    @staticmethod
    def asks(fake, method):
        return sum(1 for row in fake.writes if row.get("method") == method)

    def test_the_sentence_and_its_expiry_cross_the_bridge(self):
        rollout = make_sparse(self.folder, "rollout.jsonl", TOO_LONG_BYTES)
        adapter, fake = self.serve(hang=True, settings={"path": rollout})
        with patch("parlor_room.codex_adapter_parts.HISTORY_SECONDS", 0.1):
            first = self.client.snapshot()
            self.assertEqual(first["status"], TOO_LONG_STATUS)
            self.assertIs(first["send"], False)
            self.assertIsInstance(first["generation"], str)
            items = self.asks(fake, "thread/items/list")
            self.assertGreaterEqual(items, 1)
            again = self.client.snapshot()
            self.assertEqual(again["status"], TOO_LONG_STATUS)
            self.assertEqual(self.asks(fake, "thread/items/list"), items,
                             "no history call while the verdict stands on the same unchanged file")
            # A fake clock past the bounded interval: the history retries, and a healthy read restores the view.
            fake_time, clock, offset = rollout_clock()
            self.enterContext(patch("parlor_room.codex_adapter.time", fake_time))
            self.enterContext(patch("parlor_room.codex_adapter_parts.time", fake_time))
            self.enterContext(patch.object(SlowHistory, "clock", staticmethod(clock)))
            offset[0] = TOO_LONG_SECONDS + 1
            fake.hang = False
            fake.history = [{"turnId": "turn-1", "item": {"id": "one", "type": "agentMessage", "text": "Hello"}}]
            view = self.client.snapshot()
            self.assertEqual(view["status"], "Working")
            self.assertIs(view["send"], True, "a healthy read restores the send rules through the bridge")
            self.assertEqual([row["id"] for row in view["events"]], ["one"])
            self.assertGreater(self.asks(fake, "thread/items/list"), items)

    def test_several_slow_pages_past_the_deadline_cross_the_bridge(self):
        # One deadline for the whole walk, not one per ask: eighty-five messages are three pages of forty, forty and
        # five, each a tenth of a second slow, and the deadline ends the walk on the third. So the conversation is
        # too long through the bridge as well. Were every ask allowed its own wait, all three pages would land and
        # the helper would report a healthy conversation instead.
        rollout = make_sparse(self.folder, "rollout.jsonl", TOO_LONG_BYTES)
        adapter, fake = self.serve(delay=0.1, history=PAGES, settings={"path": rollout})
        with patch("parlor_room.codex_adapter_parts.HISTORY_SECONDS", 0.25):
            view = self.client.snapshot()
        self.assertEqual(view["status"], TOO_LONG_STATUS)
        self.assertIs(view["send"], False)
        self.assertGreaterEqual(self.asks(fake, "thread/items/list"), 2,
                                "the walk read page after page before its one deadline ended it")


class BridgeFileTests(unittest.TestCase):
    def test_the_bridge_starts_only_from_an_owner_only_file_that_is_no_link(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="parlor-room-bridge-file-")))
        config = {"read_socket": str(root / "absent.sock")}
        for name, mode in (("private", 0o600), ("open", 0o644), ("group", 0o640)):
            (root / name).write_text(json.dumps(config))
            (root / name).chmod(mode)
        (root / "broken").write_text("{")
        (root / "broken").chmod(0o600)
        (root / "link").symlink_to(root / "private")
        (root / "folder").mkdir(mode=0o700)
        cases = [("private", os.geteuid(), True), ("private", os.geteuid() + 1, False), ("open", os.geteuid(), False),
                 ("group", os.geteuid(), False), ("broken", os.geteuid(), False), ("link", os.geteuid(), False),
                 ("folder", os.geteuid(), False), ("missing", os.geteuid(), False)]
        for name, account, starts in cases:
            with self.subTest(name, account=account), patch("sys.argv", ["bridge", str(root / name)]), \
                    patch.object(os, "geteuid", return_value=account), \
                    contextlib.redirect_stderr(io.StringIO()), \
                    patch.object(bridge, "open_bridge", return_value=MagicMock()) as opened:
                if starts:
                    bridge.main()
                    opened.assert_called_once_with(config)
                    opened.return_value.serve_forever.assert_called_once_with()
                else:
                    with self.assertRaises(SystemExit):
                        bridge.main()
                    opened.assert_not_called()


def wake_line(cause="auto", wake_id=WAKE_ID, **more):
    return json.dumps({"type": "wake", "id": wake_id, "cause": cause, **more}).encode() + b"\n"


