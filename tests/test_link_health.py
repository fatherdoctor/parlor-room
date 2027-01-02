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
        self.mode = "passkey"

    def stand_in(self, kind, answer, path=None):
        self.count += 1
        path = path or self.folder / f"{self.count}.sock"
        if answer != ABSENT:
            self.servers[path] = StandIn(path, kind, answer, self.got)
            self.addCleanup(self.servers[path].end)
        return path

    def health(self, rows):
        """The looks of a page that starts now, with these checked rows of its linked sessions."""
        settings = SimpleNamespace(sessions=dict.fromkeys(rows), registry=SimpleNamespace(rows=rows),
                                   access=SimpleNamespace(mode=lambda: self.mode))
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
                line = health.line("rivet")
                self.assertIn(line, lost)
                self.assertTrue(line.startswith(SENTENCES[word]))
                self.assertEqual("Settings" in line, word != "old_server")
                health.settings.registry.rows["rivet"]["owner_uid"] = UID + 1
                self.assertEqual(health.line("rivet"), SENTENCES[word])
                health.settings.registry.rows["rivet"]["owner_uid"] = UID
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

    def test_a_row_that_came_back_is_looked_at_in_the_next_round(self):
        """One case for each kind of helper. `away` says that the last look saw the row away. Then the next round looks
        at it before its time, and the failed word is gone when the helper answers well. A row that was never away
        keeps its time: it is not asked before its `due`, and it is asked at that time."""
        for kind in FIELDS:
            for away in (True, False):
                with self.subTest(kind=kind, away=away):
                    path = self.stand_in(kind, WELL[kind])
                    row = self.row(kind, path)
                    row["away"] = away
                    health = self.health({"rivet": row})
                    self.records.clear()
                    health.round()
                    self.assertEqual(health.status("rivet", "Rivet"), RECONNECTING if away else None)
                    self.assertEqual(self.records, ["none"] if away else [])
                    # The row is not away any more, and the time of the next look has not come. Its word stays until
                    # that look, so the status is the same before the round.
                    row["away"] = False
                    self.got.clear()
                    self.records.clear()
                    self.now += 1
                    self.assertEqual(health.status("rivet", "Rivet"), RECONNECTING if away else None)
                    health.round()
                    self.assertEqual(len(self.got), 1 if away else 0, (kind, away))
                    self.assertEqual(self.records, [link_health.BACK] if away else [])
                    # The wait goes on to the `due` time of the row, and no round asks it before that time.
                    for _ in range(LOOK_SECONDS - 2):
                        self.now += 1
                        health.round()
                        self.assertEqual(len(self.got), 1 if away else 0, (kind, away))
                    self.assertEqual((health.status("rivet", "Rivet"), health.line("rivet")), (None, None))
                    # At its `due` time the look comes, and a second round at that time asks it no more.
                    self.now = health.seen["rivet"].due
                    health.round()
                    health.round()
                    self.assertEqual(len(self.got), 2 if away else 1, (kind, away))

    def test_a_row_that_came_back_refuses_sends_until_the_look(self):
        """The row came back and its helper is gone still. Before the round that looks at it, the failed word stands
        and a send is refused; after that look, which finds the helper well, the send goes out."""
        path = self.stand_in("gate", ABSENT)
        row = {**self.row("gate", path), "away": True}
        health = self.health({"rivet": row})
        config = {"id": "rivet", "label": "Rivet", "provider": "claude", "send": True}
        adapter = Mock(supports_approvals=False, multiline=False)
        with patch.dict("parlor_room.sessions.ADAPTERS", {"claude": lambda config: adapter}):
            session = Session(config, health=health)
            health.round()
            row["away"] = False
            self.now += 1
            with self.assertRaises(ValueError):
                session.send("Hello", "view")
            adapter.send.assert_not_called()
            # The next round looks at the row at once, its helper answers well, and the send goes out. Nothing listened
            # at the path before, so a helper stands there now.
            self.stand_in("gate", WELL["gate"], path)
            health.round()
            self.assertEqual((health.status("rivet", "Rivet"), health.line("rivet")), (None, None))
            session.send("Hello", "view")
            adapter.send.assert_called_once()

    def test_a_row_that_came_back_and_is_still_away_keeps_the_time_of_its_first_failed_look(self):
        """The look of that round finds a helper that names a failure still. The row keeps the time of its first
        failed look, so it says that the session did not come back `LOST_SECONDS` after that look, and not after the
        return."""
        path = self.stand_in("gate", {**AWAY, "away": "two"})
        row = {**self.row("gate", path), "away": True}
        health = self.health({"rivet": row})
        health.round()
        self.assertEqual(health.status("rivet", "Rivet"), RECONNECTING)
        row["away"] = False
        self.got.clear()
        self.now += 1
        health.round()
        self.assertEqual(len(self.got), 1)
        self.assertEqual(health.status("rivet", "Rivet"), RECONNECTING)
        self.now += LOST_SECONDS - 2
        self.assertEqual(health.status("rivet", "Rivet"), RECONNECTING)
        self.now += 1
        lost = health.status("rivet", "Rivet")
        self.assertTrue("Rivet" in lost and SENTENCES["two"] in lost and lost != RECONNECTING, lost)

    def test_a_session_of_the_configuration_with_no_row_is_skipped(self):
        """`settings.sessions` holds the sessions of the configuration too, and `registry.rows` holds the checked rows
        of the registrations only. `round` asks the one that has a row, skips the other, and raises nothing."""
        path = self.stand_in("gate", WELL["gate"])
        rows = {"rivet": self.row("gate", path)}
        settings = SimpleNamespace(sessions=dict.fromkeys(("rivet", "moss")), registry=SimpleNamespace(rows=rows))
        health = Health(settings, clock=lambda: self.now)
        health.look_seconds, health.lost_seconds = LOOK_SECONDS, LOST_SECONDS
        health.round()
        self.assertEqual(len(self.got), 1)
        self.assertEqual((health.status("rivet", "Rivet"), health.status("moss", "Moss")), (None, None))

    def test_start_twice_starts_one_thread_of_looks_and_stop_ends_it(self):
        health = self.health({})
        settings = SimpleNamespace(health=health)
        made, fields, thread_class = [], [], threading.Thread

        # The real class stands beside the patch, so that `make` makes a thread and not another call.
        def make(*words, **fields_of_one):
            fields.append(fields_of_one)
            made.append(thread_class(*words, **fields_of_one))
            return made[-1]

        with patch("threading.Thread", side_effect=make):
            link_health.start(settings)
            link_health.start(settings)
        # One thread, and it is the thread of the looks: it runs `Health.run` on the event that `stop` sets.
        self.assertEqual(len(made), 1)
        self.assertEqual(fields[0]["target"], health.run)
        self.assertIs(fields[0]["args"][0], health.ended)
        self.assertTrue(made[0].is_alive())
        link_health.stop(settings)
        self.assertTrue(health.ended.is_set())
        made[0].join(5)
        self.assertFalse(made[0].is_alive())
        # A start after that `stop` makes a new thread of looks on a new event, so the site can be started again.
        with patch("threading.Thread", side_effect=make):
            link_health.start(settings)
        self.assertEqual(len(made), 2)
        self.assertEqual(fields[1]["target"], health.run)
        self.assertIsNot(fields[1]["args"][0], fields[0]["args"][0])
        self.assertIs(fields[1]["args"][0], health.ended)
        self.assertTrue(made[1].is_alive())
        self.assertFalse(made[0].is_alive())
        link_health.stop(settings)
        made[1].join(5)
        self.assertFalse(made[1].is_alive())

    def test_only_a_wake_socket_of_a_link_that_asks_for_the_wake_counts_for_the_row(self):
        path = self.stand_in("wake", ABSENT)
        asks = {"program": "claude", "folder": "~", "wake": False}
        health = self.health({"asks": self.row("wake", path), "read": {**self.row("wake", path), "asks": asks},
                              "linked": {"owner_uid": UID, "wake_socket": str(path)}})
        health.round()
        # The status of the row, and the line of the member in a room.
        local = health.line("asks")
        self.assertTrue(local.startswith(SENTENCES["no_helper"]) and "Settings" in local)
        self.assertEqual({name: (health.status(name, name), health.line(name)) for name in ("asks", "read", "linked")},
                         {"asks": (RECONNECTING, local), "read": (None, None),
                          "linked": (None, SENTENCES["no_helper"])})

    def test_the_sentence_names_settings_only_where_settings_can_repair(self):
        path = self.stand_in("wake", ABSENT)
        row = self.row("wake", path)
        for program, uid, mode, offered in (("claude", UID, "passkey", True), ("agy", UID, "passkey", True),
                                            ("codex", UID, "passkey", False), ("claude", UID, "link", False),
                                            ("claude", UID, None, False), ("claude", UID + 1, "passkey", False)):
            with self.subTest(program=program, mode=mode, own=uid == UID):
                self.mode = mode
                health = self.health({"rivet": {**row, "owner_uid": uid, "asks": {**row["asks"], "program": program}}})
                self.assertEqual(health.repairs("rivet"), offered)
                expected = SENTENCES["no_helper"] + (" Connect it again in Settings." if offered else "")
                self.assertEqual(health.sentence("rivet", "no_helper"), expected)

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
