"""Immediate delivery and read-only snapshots."""

import http.client
import json
import socket
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from parlor_room import server, sessions
from parlor_room.access import Access
from parlor_room.server import Server
from parlor_room.sessions import Session, Settings
from parlor_room.transcript import TranscriptAdapter


class FakeTerminal:
    multiline = False
    supports_approvals = False

    def __init__(self, generation="a" * 32):
        self.phase = "idle"
        self.generation = generation
        self.sent = []
        self.refuse = False

    def snapshot(self):
        return {"events": [], "pending": [], "status": "Connected", "send": True,
                "generation": self.generation, "delivery": None, "phase": self.phase}

    def send(self, message, generation):
        if self.refuse or generation != self.generation:
            raise ValueError("The operator input gate did not accept the message")
        self.sent.append(message)
        self.phase = "busy"

    def control(self, action, token, generation, message=None):
        raise ValueError("Use the terminal controls")


def session_for(adapter, session_id="demo"):
    with patch.dict(sessions.ADAPTERS, {"fake": lambda config: adapter}):
        return Session({"id": session_id, "label": session_id, "provider": "fake", "send": True})


def view(session):
    session.refreshed = 0
    return json.loads(session.snapshot())


class ImmediateSendTests(unittest.TestCase):
    def test_snapshots_never_replay_input(self):
        adapter = FakeTerminal()
        session = session_for(adapter)
        for text in ("idle", "busy"):
            session.send(text, adapter.generation)
            self.assertEqual(adapter.sent[-1], text)
        with self.assertRaises(ValueError):
            session.send("stale", "b" * 32)
        adapter.refuse = True
        with self.assertRaises(ValueError):
            session.send("refused", adapter.generation)
        adapter.phase = "idle"
        adapter.refuse = False
        for _ in range(2):
            self.assertNotIn("hold", view(session))
        self.assertEqual(adapter.sent, ["idle", "busy"])

    def test_native_queue_text_never_reaches_the_page(self):
        adapter = FakeTerminal()
        session = session_for(adapter)
        snapshot = adapter.snapshot()
        snapshot["controls"] = {"active": True, "stop": "token", "queued": ["old"], "entries": [{"text": "old"}]}
        with patch.object(adapter, "snapshot", return_value=snapshot):
            self.assertEqual(view(session)["controls"], {"active": True, "stop": "token"})
        self.assertNotIn("queuedInput", session.description())
        self.assertEqual(adapter.sent, [])

    def test_only_stop_reaches_the_adapter(self):
        adapter = FakeTerminal()
        session = session_for(adapter)
        with patch.object(adapter, "control") as control:
            for action in ("edit", "run", "delete", "steer"):
                with self.assertRaises(ValueError):
                    session.control(action, "token", adapter.generation)
            session.control("stop", "token", adapter.generation)
            control.assert_called_once_with("stop", "token", adapter.generation)


class ReloadTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.adapter = FakeTerminal()
        self.adapter.phase = "busy"
        self.access = Access(root / "access.json")
        with patch.dict(sessions.ADAPTERS, {"fake": lambda config: self.adapter}):
            settings = Settings({"bind": "127.0.0.1", "port": 0, "hosts": ["parlor-room.test"],
                                 "clients": ["127.0.0.1/32"], "access_file": str(root / "access.json"),
                                 "sessions": [{"id": "demo", "provider": "fake", "label": "Demo", "send": True}]})
        self.server = Server(settings)
        self.addCleanup(self.server.server_close)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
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

    def test_page_reload_does_not_repeat_a_busy_send(self):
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
            self.assertNotIn("hold", snapshot)
            self.assertNotIn("controls", snapshot)
        self.assertEqual(self.adapter.sent, ["Held"])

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
