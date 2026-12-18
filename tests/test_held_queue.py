"""The Parlor-side queue: hold while busy, edit, remove, reload, two sessions, failed delivery."""

import http.client
import json
import socket
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from parlor_room import server
from parlor_room.access import Access
from parlor_room.held_queue import MAX_HELD
from parlor_room.messages import MessageError
from parlor_room.server import Server, Session, Settings
from parlor_room.transcript import TranscriptAdapter


class FakeTerminal:
    """A synthetic terminal session: no native queue, input only while idle."""

    multiline = False
    queued_input = False
    supports_approvals = False

    def __init__(self, generation="a" * 32):
        self.phase = "idle"
        self.generation = generation
        self.sent = []
        self.refuse = False

    def snapshot(self):
        return {"events": [], "pending": [], "status": "Connected", "send": self.phase == "idle",
                "generation": self.generation, "delivery": None, "phase": self.phase}

    def send(self, message, generation):
        if self.refuse or self.phase != "idle" or generation != self.generation:
            raise ValueError("The operator input gate did not accept the message")
        self.sent.append(message)
        self.phase = "busy"

    def control(self, action, token, generation, message=None):
        raise ValueError("Use the terminal controls")


class FakeCodex(FakeTerminal):
    queued_input = True


def session_for(adapter, session_id="demo"):
    with patch.dict(server.ADAPTERS, {"fake": lambda config: adapter}):
        return Session({"id": session_id, "label": session_id, "provider": "fake", "send": True})


def view(session):
    session.refreshed = 0
    return json.loads(session.snapshot())


class HeldQueueTests(unittest.TestCase):
    def setUp(self):
        self.adapter = FakeTerminal()
        self.session = session_for(self.adapter)
        self.generation = self.adapter.generation

    def hold(self, text):
        self.session.refreshed = 0
        self.session.send(text, self.generation)

    def test_busy_then_idle_delivers_the_oldest_once(self):
        self.adapter.phase = "busy"
        self.hold("First")
        self.hold("Second")
        busy = view(self.session)
        self.assertEqual(self.adapter.sent, [])
        self.assertTrue(busy["hold"])
        self.assertEqual(busy["status"], "Working")
        self.assertTrue(busy["controls"]["active"])
        self.assertEqual(busy["controls"]["queued"], ["First", "Second"])
        self.adapter.phase = "idle"
        after = view(self.session)
        self.assertEqual(self.adapter.sent, ["First"])
        self.assertEqual(after["controls"]["queued"], ["Second"])
        for _ in range(3):
            view(self.session)
        self.assertEqual(self.adapter.sent, ["First"], "never twice, never mid-turn")
        self.adapter.phase = "idle"
        done = view(self.session)
        self.assertEqual(self.adapter.sent, ["First", "Second"])
        self.assertEqual(done["controls"]["queued"], [])

    def test_idle_session_with_an_empty_queue_sends_at_once(self):
        self.hold("Now")
        self.assertEqual(self.adapter.sent, ["Now"])

    def test_send_checks_busy_state_after_a_recent_snapshot(self):
        self.session.snapshot()
        self.adapter.phase = "busy"
        self.session.send("Wait", self.generation)
        self.assertEqual(self.adapter.sent, [])
        self.assertEqual(len(self.session.held.items), 1)

    def test_delivery_poller_survives_session_and_registry_errors(self):
        healthy = Mock(held=SimpleNamespace(items=["held"]))
        broken = Mock(held=SimpleNamespace(items=["held"]))
        broken.snapshot.side_effect = RuntimeError("private fixture data")

        class StopPoll(BaseException):
            pass

        class IntermittentSettings:
            reads = 0

            @property
            def sessions(self):
                self.reads += 1
                if self.reads == 1:
                    raise RuntimeError("private registry data")
                return {"broken": broken, "healthy": healthy}

        records = []
        with patch.object(server.time, "sleep", side_effect=[None, None, StopPoll]), \
                patch.object(server, "audit", side_effect=lambda *args: records.append(args)):
            with self.assertRaises(StopPoll):
                server.deliver_held(IntermittentSettings())
        self.assertEqual(healthy.snapshot.call_count, 2)
        self.assertEqual(records, [("deliver_held", "failed")] * 3)

    def test_a_ready_but_busy_gate_never_takes_a_held_message(self):
        self.adapter.phase = "busy"
        self.hold("Wait")
        snapshot = self.adapter.snapshot

        def native_queue_open():
            return {**snapshot(), "send": True}

        self.adapter.snapshot = native_queue_open
        view(self.session)
        self.assertEqual(self.adapter.sent, [])

    def test_edit_changes_the_text_that_is_delivered(self):
        self.adapter.phase = "busy"
        self.hold("Draft one")
        token = view(self.session)["controls"]["entries"][0]["token"]
        self.session.control("edit", token, self.generation, "Draft two")
        self.assertEqual(view(self.session)["controls"]["entries"][0]["text"], "Draft two")
        with self.assertRaises(MessageError):
            self.session.control("edit", token, self.generation, "Line\nbreak")
        self.adapter.phase = "idle"
        view(self.session)
        self.assertEqual(self.adapter.sent, ["Draft two"])

    def test_remove_takes_the_message_out_before_delivery(self):
        self.adapter.phase = "busy"
        self.hold("Never")
        self.hold("Kept")
        token = view(self.session)["controls"]["entries"][0]["token"]
        self.session.control("delete", token, self.generation)
        with self.assertRaises(ValueError):
            self.session.control("delete", token, self.generation)
        self.adapter.phase = "idle"
        view(self.session)
        self.assertEqual(self.adapter.sent, ["Kept"])

    def test_a_send_that_fails_at_delivery_stays_and_is_not_retried(self):
        self.adapter.phase = "busy"
        self.hold("Refused")
        self.hold("Behind it")
        self.adapter.phase = "idle"
        self.adapter.refuse = True
        attempts = []
        original = self.adapter.send

        def counted(message, generation):
            attempts.append(message)
            return original(message, generation)

        self.adapter.send = counted
        failed = view(self.session)
        for _ in range(3):
            failed = view(self.session)
        self.assertEqual(attempts, ["Refused"], "one attempt, no automatic retry")
        self.assertEqual(failed["controls"]["queued"][0], "Not delivered (the session refused it): Refused")
        self.assertEqual(failed["controls"]["entries"][0]["text"], "Refused")
        self.assertIn("not delivered", failed["status"])
        self.adapter.refuse = False
        self.hold("Third")
        self.assertEqual(self.adapter.sent, [], "later messages wait behind the failed one")
        token = failed["controls"]["entries"][0]["token"]
        self.session.control("edit", token, self.generation, "Refused, again")
        view(self.session)
        self.assertEqual(self.adapter.sent, ["Refused, again"])

    def test_a_changed_conversation_is_never_sent_the_old_message(self):
        self.adapter.phase = "busy"
        self.hold("For the old one")
        self.adapter.generation = "b" * 32
        self.adapter.phase = "idle"
        result = view(self.session)
        self.assertEqual(self.adapter.sent, [])
        self.assertTrue(result["controls"]["queued"][0].startswith("Not delivered (the conversation changed)"))
        with self.assertRaises(ValueError):
            self.session.send("Stale draft", self.generation)

    def test_two_sessions_keep_separate_queues(self):
        other_adapter = FakeTerminal()
        other = session_for(other_adapter, "other")
        self.adapter.phase = other_adapter.phase = "busy"
        self.hold("To demo")
        other.send("To other", other_adapter.generation)
        self.adapter.phase = "idle"
        view(self.session)
        view(other)
        self.assertEqual(self.adapter.sent, ["To demo"])
        self.assertEqual(other_adapter.sent, [])
        self.assertEqual(view(other)["controls"]["queued"], ["To other"])
        token = view(other)["controls"]["entries"][0]["token"]
        with self.assertRaises(ValueError):
            self.session.control("delete", token, self.generation)

    def test_the_queue_is_bounded(self):
        self.adapter.phase = "busy"
        for index in range(MAX_HELD):
            self.hold(f"Message {index}")
        with self.assertRaises(MessageError):
            self.hold("One too many")

    def test_a_native_queue_bypasses_parlor(self):
        adapter = FakeCodex()
        session = session_for(adapter, "codex")
        self.assertIsNone(session.held)
        adapter.phase = "busy"
        with self.assertRaises(ValueError):
            session.send("Goes to the provider", adapter.generation)
        self.assertNotIn("hold", view(session))

    def test_read_only_sessions_hold_nothing(self):
        self.session.send_enabled = False
        self.adapter.phase = "busy"
        self.assertNotIn("hold", view(self.session))
        with self.assertRaises(ValueError):
            self.session.send("No", self.generation)


class HeldQueueReloadTests(unittest.TestCase):
    """A reload reads the queue again from the room, so the held message is still there."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.adapter = FakeTerminal()
        self.adapter.phase = "busy"
        self.access = Access(root / "access.json")
        with patch.dict(server.ADAPTERS, {"fake": lambda config: self.adapter}):
            settings = Settings({"bind": "127.0.0.1", "port": 0, "hosts": ["parlor-room.test"],
                                 "clients": ["127.0.0.1/32"], "access_file": str(root / "access.json"),
                                 "sessions": [{"id": "demo", "provider": "fake", "label": "Demo", "send": True}]})
        self.server = Server(settings)
        self.addCleanup(self.server.server_close)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.shutdown)

    def call(self, method, path, data=None, cookie=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=3)
        headers = {"Host": "parlor-room.test", "Origin": "http://parlor-room.test", "Content-Type": "application/json"}
        if cookie:
            headers["Cookie"] = cookie
        connection.request(method, path, json.dumps(data) if data is not None else None, headers)
        response = connection.getresponse()
        self.addCleanup(connection.close)
        return response

    def first_snapshot(self, cookie):
        response = self.call("GET", "/api/events?session=demo", cookie=cookie)
        while not response.readline().startswith(b"event: snapshot"):
            pass
        return json.loads(response.readline().removeprefix(b"data: "))

    def test_held_message_survives_a_page_reload(self):
        with patch("sys.stderr"):
            enrolled = self.call("POST", "/api/enroll", {"key": self.access.rotate()})
            enrolled.read()
            cookie = enrolled.getheader("Set-Cookie").split(";", 1)[0]
            sent = self.call("POST", "/api/send", {"session": "demo", "text": "Held", "generation": "a" * 32},
                             cookie)
            sent.read()
        self.assertEqual(sent.status, 200)
        for _ in range(2):
            snapshot = self.first_snapshot(cookie)
            self.assertTrue(snapshot["hold"])
            self.assertEqual(snapshot["controls"]["queued"], ["Held"])
        self.assertEqual(self.adapter.sent, [])

    def test_missing_static_asset_returns_404(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(server, "WEB", Path(directory)):
            response = self.call("GET", "/icon-192.png")
            response.read()
        self.assertEqual(response.status, 404)


class TranscriptPhaseTests(unittest.TestCase):
    def test_the_gate_phase_reaches_the_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "conversation"
            path.write_text(json.dumps({"type": "user", "message": {"role": "user", "content": "Hi"}}) + "\n")
            endpoint = str(root / "gate")
            replies = [{"ready": False, "reason": "busy", "phase": "busy"},
                       {"ready": True, "reason": "ready", "phase": "idle"},
                       {"ready": False, "reason": "dialog", "phase": "elsewhere"}]
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
                listener.bind(endpoint)
                listener.listen(1)

                def gate():
                    for reply in replies:
                        with listener.accept()[0] as client, client.makefile("rb") as stream:
                            request = json.loads(stream.readline())
                            client.sendall(json.dumps({"id": request["id"], **reply}).encode() + b"\n")

                worker = threading.Thread(target=gate, daemon=True)
                worker.start()
                # The fixture gate runs as this test's own user, whatever that is.
                with patch("parlor_room.transcript.peer_uid", return_value=1000):
                    adapter = TranscriptAdapter(path, endpoint, input_uid=1000)
                    phases = [adapter.snapshot()["phase"] for _ in replies]
                self.assertEqual(phases, ["busy", "idle", None])
                worker.join(2)


if __name__ == "__main__":
    unittest.main()
