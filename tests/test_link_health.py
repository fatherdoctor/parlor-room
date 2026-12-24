"""The look of the server at the helpers of the linked sessions (design relink-after-a-restart.md, sections 6 and 7),
with stand-in sockets and an invented clock. Every name and value is invented."""

import json
import os
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from parlor_room import link_health
from parlor_room.link_health import RECONNECTING, SENTENCES, Health, look
from parlor_room.sessions import AwaySession, Session
from parlor_room.terminal_owner import LOOK_SECONDS, LOST_SECONDS
from parlor_room.transcript import process_start


UID = os.geteuid()
# In the place of an answer: nothing listens, the connection is taken and held, the connection is closed at once.
ABSENT, SILENT, CLOSES = "absent", "silent", "closes"
AWAY = {"available": False, "ready": False, "reason": "unavailable"}
# What a helper of each kind says while nothing is wrong.
WELL = {"gate": {"available": True, "ready": True, "reason": "ready"},
        "wake": {"up": True, "available": True, "reason": None},
        "bridge": {"up": True, "codex_available": True}}
# The field of a link that names the socket of each kind.
FIELDS = {"gate": "input_socket", "wake": "wake_socket", "bridge": "read_socket"}
# The kind of the helper, what answers at its socket, and the word of the look.
CASES = [
    *[(kind, ABSENT, "no_helper") for kind in WELL],
    *[("gate", {**AWAY, "away": word}, word)
      for word in ("none", "no_name", "two", "other_conversation", "tmux_restarted", "no_receipt")],
    ("wake", {"up": True, "available": False, "reason": "two"}, "two"),
    ("bridge", {"up": True, "codex_available": False, "reason": "not_open"}, "not_open"),
    ("bridge", {"up": True, "codex_available": True, "reason": "old_server"}, "old_server"),
    # Codex itself is gone.
    ("bridge", {"up": True, "codex_available": False}, "none"),
    # No failed look: the row stays as it is.
    *[(kind, answer, None) for kind, answer in WELL.items()],
    ("gate", AWAY, None),
    ("gate", {"available": True, "ready": False, "reason": "unknown"}, "unknown"),
    ("wake", {"up": True, "available": False, "reason": "off"}, None),
    ("wake", {"up": True, "available": False, "reason": "unavailable"}, None),
    # An endpoint from before the question.
    ("wake", {"id": None, "accepted": False}, None),
    ("gate", SILENT, None),
    ("wake", CLOSES, None),
    ("bridge", SILENT, None),
]


class Asked(socketserver.StreamRequestHandler):
    def handle(self):
        line = self.rfile.readline()
        self.server.got.append((self.server.kind, line))
        answer = self.server.answer
        if answer == SILENT:
            self.server.over.wait(5)
        if not isinstance(answer, dict):
            return
        try:
            asked = json.loads(line)
        except ValueError:
            asked = None
        named = {"id": asked["id"]} if isinstance(asked, dict) else {}
        self.wfile.write(json.dumps({**named, **answer}).encode() + b"\n")


class StandIn(socketserver.ThreadingUnixStreamServer):
    """A helper socket that gives one answer and keeps each request that it got."""

    daemon_threads = True

    def __init__(self, path, kind, answer, got):
        super().__init__(str(path), Asked)
        self.kind, self.answer, self.got, self.over = kind, answer, got, threading.Event()
        threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()

    def end(self):
        self.over.set()
        self.shutdown()
        self.server_close()


class LookTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(link_health.LIMITS, dict.fromkeys(link_health.LIMITS, 0.3)))
        self.enterContext(patch.object(link_health, "audit", lambda *words, **fields: self.records.append(words[1])))
        self.records = []
        self.servers = {}
        self.got = []
        self.now = 5000.0
        self.count = 0

    def stand_in(self, kind, answer, path=None):
        self.count += 1
        path = path or self.folder / f"{self.count}.sock"
        if answer != ABSENT:
            self.servers[path] = StandIn(path, kind, answer, self.got)
            self.addCleanup(self.servers[path].end)
        return path

    def health(self, rows):
        """The looks of a page that starts now, with these checked rows of its linked sessions."""
        settings = SimpleNamespace(sessions=dict.fromkeys(rows), registry=SimpleNamespace(rows=rows))
        health = Health(settings, clock=lambda: self.now)
        health.look_seconds, health.lost_seconds = LOOK_SECONDS, LOST_SECONDS
        return health

    def row(self, kind, path):
        return {"owner_uid": UID, FIELDS[kind]: str(path), "asks": {"program": "claude", "folder": "~", "wake": True}}

    def test_each_answer_has_its_word_and_the_row_follows_it(self):
        for kind, answer, word in CASES:
            with self.subTest(kind=kind, answer=answer):
                self.records.clear()
                path = self.stand_in(kind, answer)
                self.assertEqual(look(kind, str(path), UID), word)
                health = self.health({"rivet": self.row(kind, path)})
                health.round()
                if word not in SENTENCES:
                    self.now += LOST_SECONDS
                    health.round()
                    self.assertEqual((health.status("rivet", "Rivet"), health.line("rivet"), self.records),
                                     (None, None, []))
                    continue
                self.assertEqual(health.status("rivet", "Rivet"), RECONNECTING)
                self.now += LOST_SECONDS - 1
                health.round()
                self.assertEqual(health.status("rivet", "Rivet"), RECONNECTING)
                self.now += 1
                lost = health.status("rivet", "Rivet")
                self.assertTrue("Rivet" in lost and SENTENCES[word] in lost and lost != RECONNECTING, lost)
                self.assertEqual(health.line("rivet"), SENTENCES[word])
                # The helper is well again: the row is as before.
                if answer == ABSENT:
                    self.stand_in(kind, WELL[kind], path)
                else:
                    self.servers[path].answer = WELL[kind]
                self.now += LOOK_SECONDS
                health.round()
                self.assertEqual((health.status("rivet", "Rivet"), health.line("rivet")), (None, None))
                # One record for each change of the word.
                self.assertEqual(self.records, [word, link_health.BACK])
        # A look never types: the stand-ins got the three questions and no other request.
        forms = set()
        for kind, line in self.got:
            asked = None if line == b"health\n" else json.loads(line)
            self.assertTrue(asked is None or (set(asked) == {"type", "id"} and asked["type"] == "status"), line)
            forms.add((kind, "health" if asked is None else asked["type"]))
        self.assertEqual(forms, {("gate", "status"), ("wake", "status"), ("bridge", "health")})

    @unittest.skipUnless(sys.platform == "linux", "another system refuses a connection to a full queue")
    def test_a_helper_with_a_full_queue_is_no_missing_helper(self):
        path = str(self.folder / "full.sock")
        listener = socket.socket(socket.AF_UNIX)
        self.addCleanup(listener.close)
        listener.bind(path)
        listener.listen(0)
        with self.assertRaises(BlockingIOError):
            for _ in range(10):
                waiting = socket.socket(socket.AF_UNIX)
                self.addCleanup(waiting.close)
                waiting.setblocking(False)
                waiting.connect(path)
        self.assertIsNone(look("gate", path, UID))

    def test_the_time_of_a_look_is_read_from_the_clock(self):
        path = self.stand_in("gate", {**AWAY, "away": "none"})
        health = self.health({"rivet": self.row("gate", path)})
        # The seconds that pass before each round, and how many looks the helper got by then.
        steps = [(0, 1), (LOOK_SECONDS - 1, 1), (1, 2), (link_health.SLOW_AFTER_SECONDS, 3), (LOOK_SECONDS, 3),
                 (link_health.SLOW_LOOK_SECONDS - LOOK_SECONDS, 4)]
        for passed, looks in steps:
            self.now += passed
            # A round that takes long changes nothing: three rounds at one time are one look.
            for _ in range(3):
                health.round()
            self.assertEqual(len(self.got), looks, (passed, looks))

    def test_only_a_wake_socket_of_a_link_that_asks_for_the_wake_counts_for_the_row(self):
        path = self.stand_in("wake", ABSENT)
        asks = {"program": "claude", "folder": "~", "wake": False}
        health = self.health({"asks": self.row("wake", path), "read": {**self.row("wake", path), "asks": asks},
                              "linked": {"owner_uid": UID, "wake_socket": str(path)}})
        health.round()
        # The status of the row, and the line of the member in a room.
        self.assertEqual({name: (health.status(name, name), health.line(name)) for name in ("asks", "read", "linked")},
                         {"asks": (RECONNECTING, SENTENCES["no_helper"]), "read": (None, None),
                          "linked": (None, SENTENCES["no_helper"])})

    def test_an_away_row_did_not_come_back_also_when_the_page_started_meanwhile(self):
        health = self.health({"rivet": {"owner_uid": UID, "away": True}})
        row = AwaySession({"id": "rivet", "label": "Rivet", "provider": "claude"}, health)
        self.assertEqual((row.read()["status"], row.read()["send"], row.owner()), (RECONNECTING, False, (None, None)))
        self.now += LOST_SECONDS - 1
        health.round()
        self.assertEqual(row.read()["status"], RECONNECTING)
        self.now += 1
        self.assertIn(SENTENCES["none"], json.loads(row.snapshot())["status"])

    def test_failed_helper_looks_affect_only_the_room_line_for_links_without_asks(self):
        for kind in FIELDS:
            with self.subTest(kind=kind):
                row = self.row(kind, self.stand_in(kind, ABSENT))
                del row["asks"]
                health = self.health({"rivet": row})
                config = {"id": "rivet", "label": "Rivet", "provider": "claude", "send": True}
                adapter = Mock(supports_approvals=False, multiline=False)
                with patch.dict("parlor_room.sessions.ADAPTERS", {"claude": lambda config: adapter}):
                    session = Session(config, health=health)
                adapter.snapshot.return_value = {"status": "Idle", "send": True, "events": []}
                before = session.read()
                health.round()
                self.assertEqual(session.read(), before)
                self.assertEqual(health.line(session.id), SENTENCES["no_helper"])
                session.send("Hello", "view")
                adapter.send.assert_called_once()

    def test_failed_look_refuses_text_and_picture_sends(self):
        for kind in ("text", "picture", "picture opened after the first check"):
            with self.subTest(kind=kind):
                path = self.stand_in("gate", ABSENT)
                health = self.health({"rivet": self.row("gate", path)})
                config = {"id": "rivet", "label": "Rivet", "provider": "claude", "send": True}
                adapter = Mock(supports_approvals=False, multiline=False, pictures=True)
                with patch.dict("parlor_room.sessions.ADAPTERS", {"claude": lambda config: adapter}):
                    session = Session(config, health=health)
                store = Mock()
                store.begin.return_value = SimpleNamespace(started=True, pictures=["picture"])
                args = (store, "device", "Hello", "view", "submission", ["picture"])
                if kind == "picture opened after the first check":
                    store.open.side_effect = lambda *_: health.round()
                    self.assertEqual(session.send_pictures(*args)["state"], "unsent")
                    store.end.assert_called_once_with("submission", "unsent")
                else:
                    health.round()
                    with self.assertRaises(ValueError):
                        if kind == "text":
                            session.send("Hello", "view")
                        else:
                            session.send_pictures(*args)
                    store.begin.assert_not_called()
                adapter.send.assert_not_called()
                adapter.send_pictures.assert_not_called()

    def test_the_conversation_stays_while_a_look_failed_and_send_is_off(self):
        transcript = self.folder / "one.jsonl"
        transcript.write_text(json.dumps({"type": "user", "message": {"role": "user", "content": "Hello, Kite"}}) + "\n")
        process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        ticks = None
        while ticks is None:
            ticks = process_start(process.pid)
        found = []
        session = Session({"id": "rivet", "label": "Rivet", "provider": "claude", "transcript": str(transcript),
                           "owner_process": {"pid": process.pid, "start_ticks": ticks}},
                          health=SimpleNamespace(status=lambda session_id, name: found[-1] if found else None))

        def shown():
            session.refreshed = 0
            now = json.loads(session.snapshot())
            return [event["text"] for event in now["events"]], now["generation"], now["status"], now["send"]

        events, view, status, _ = shown()
        self.assertEqual(events, ["Hello, Kite"])
        # A failed look while the session runs, and then the process is gone.
        found.append(RECONNECTING)
        self.assertEqual(shown(), (events, view, RECONNECTING, False))
        process.kill()
        process.wait()
        self.assertEqual(shown(), (events, view, RECONNECTING, False))
        # With no finding of the look, a session that moved says what it said before.
        found.clear()
        self.assertEqual(shown()[:2], ([], None))
        # The page reads each second and the looks are slower, so such a read can come before the first failed look.
        found.append(RECONNECTING)
        self.assertEqual(shown(), (events, view, RECONNECTING, False))


if __name__ == "__main__":
    unittest.main()
