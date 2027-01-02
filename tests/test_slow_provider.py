"""A provider that does not answer delays only its own session, and only for a short time."""

import json
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room import sessions, sessions_api
from parlor_room.routes import on_session
from parlor_room.sessions import Session


GENERATION = "a" * 32
ANOTHER_GENERATION = "b" * 32
# One message of a conversation, and one of another: the IDs are what a read shows.
MESSAGE = {"id": "e1", "kind": "message", "role": "assistant", "text": "Hello, Rivet.", "timestamp": 1_700_000_000}
NEW_MESSAGE = {"id": "e2", "kind": "message", "role": "assistant", "text": "A new conversation.",
               "timestamp": 1_700_000_001}
ASK = {"id": "one", "summary": "Run a command"}


class FakeProvider:
    multiline = False
    supports_approvals = True

    def __init__(self):
        self.status = "Connected"
        self.reads = 0
        self.calls = []
        self.overlap = False
        self.running = threading.Lock()
        self.entered = threading.Event()
        self.open = threading.Event()
        self.open.set()
        # What the next reads do instead of the usual answer: raise `broken`, or answer with these fields of another.
        self.broken = None
        self.fields = {}

    def block(self):
        self.entered.clear()
        self.open.clear()

    def alone(self, work):
        """Run `work` and record whether another call of this adapter ran at the same time."""
        if not self.running.acquire(blocking=False):
            self.overlap = True
            return None
        try:
            return work()
        finally:
            self.running.release()

    def snapshot(self):
        return self.alone(self.answer)

    def answer(self):
        self.reads += 1
        self.entered.set()
        # The limit only ends the thread of a test that failed.
        self.open.wait(10)
        if self.broken is not None:
            raise self.broken
        return {"events": [], "pending": [], "status": self.status, "send": True, "generation": GENERATION,
                "delivery": None, "phase": "busy", "controls": {"active": True, "stop": "b" * 32}, **self.fields}

    def send(self, message, generation):
        self.alone(lambda: self.calls.append("send"))

    def control(self, action, token, generation):
        self.alone(lambda: self.calls.append("control"))

    def decide(self, request_id, decision):
        self.alone(lambda: self.calls.append("decide"))

    def earlier_page(self, generation, before):
        self.alone(lambda: self.calls.append("history"))
        return {"events": [], "earlier": None}


def session_for(adapter, session_id="demo"):
    with patch.dict(sessions.ADAPTERS, {"fake": lambda config: adapter}):
        return Session({"id": session_id, "label": session_id, "provider": "fake", "send": True, "approvals": True})


class SlowProviderTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(sessions, "SNAPSHOT_WAIT_SECONDS", 0.2, create=True))
        self.adapter = FakeProvider()
        self.addCleanup(self.adapter.open.set)
        self.session = session_for(self.adapter)

    def quick(self, action):
        started = time.monotonic()
        result = action()
        self.assertLess(time.monotonic() - started, 1)
        return result

    def view(self):
        return json.loads(self.quick(self.session.snapshot))

    def stall(self):
        """Read the session once, then block the provider in the next read."""
        first = self.view()
        self.adapter.block()
        self.session.refreshed = 0
        slow = self.view()
        self.assertTrue(self.adapter.entered.is_set())
        return first, slow

    def end_refresh(self):
        """Let the blocked read end and wait for it."""
        refresh = self.session.refresh
        self.adapter.open.set()
        self.assertTrue(refresh.done.wait(5))

    def test_a_blocked_provider_gives_the_last_snapshot_marked_as_slow(self):
        first, slow = self.stall()
        self.assertEqual((first["status"], first["send"]), ("Connected", True))
        del first["controls"]
        self.assertEqual(slow, {**first, "status": "Provider is slow.", "send": False})
        self.assertEqual(slow["generation"], GENERATION)

    def test_a_blocked_provider_with_no_last_snapshot_is_unavailable(self):
        self.adapter.block()
        self.assertEqual(self.view(), {"events": [], "pending": [], "status": "Provider unavailable", "send": False,
                                       "generation": None, "delivery": None, "last_activity": None})

    def test_the_conversation_stays_when_a_read_shows_none(self):
        """A read that failed keeps the last conversation that a read showed, also when no look at a helper failed: the
        events stay, send is off, no question, no Stop and no file offer come, and the generation stays, so the draft
        of the page is not called old when the same conversation comes back. A read that answered is not held, also one
        that shows no conversation: a session that moved or ended then says what it said, so no other conversation
        stands under this name, its events never mix with the old ones, and its generation is not the old one, so the
        draft of the page is called old as today."""
        good = {"events": [MESSAGE], "pending": [ASK]}
        another = {"events": [NEW_MESSAGE], "generation": ANOTHER_GENERATION}
        slow = TimeoutError("App-server response timed out")
        cut = ConnectionError("App-server connection closed")
        # The two answers of an adapter whose session is another one now: `transcript.py` for a session that moved, and
        # `codex_adapter.py` for a thread that is not loaded. Both give no events and no generation.
        moved = {"events": [], "generation": None, "send": False,
                 "status": "Session moved. Ask the administrator to reconnect it."}
        gone = {"events": [], "generation": None, "send": False, "status": "Codex unavailable"}
        # Each wanted line: the IDs of the events, the open questions, the generation, the status, send, and the
        # offers of a stop, of pictures, of a file and of a setting. The generation is what the page compares with the
        # one a draft was typed under (parlor_room/web/composer/ui-composer.js), so a line that keeps GENERATION keeps
        # the draft of that conversation valid.
        rows = [
            ("a failed read after a good one", [good, {"broken": slow}], [
                (["e1"], ["one"], GENERATION, "Connected", True, ("controls",)),
                (["e1"], [], GENERATION, "Provider unavailable", False, ()),
            ]),
            ("the good read after the failed one", [good, {"broken": slow}, good], [
                (["e1"], ["one"], GENERATION, "Connected", True, ("controls",)),
                (["e1"], [], GENERATION, "Provider unavailable", False, ()),
                (["e1"], ["one"], GENERATION, "Connected", True, ("controls",)),
            ]),
            ("a failed read with nothing shown before", [{"broken": cut}], [
                ([], [], None, "Provider unavailable", False, ()),
            ]),
            ("another conversation after a failed one", [good, {"broken": cut}, another], [
                (["e1"], ["one"], GENERATION, "Connected", True, ("controls",)),
                (["e1"], [], GENERATION, "Provider unavailable", False, ()),
                (["e2"], [], ANOTHER_GENERATION, "Connected", True, ("controls",)),
            ]),
            ("a session that moved", [good, moved], [
                (["e1"], ["one"], GENERATION, "Connected", True, ("controls",)),
                ([], [], None, moved["status"], False, ()),
            ]),
            ("a thread that is not loaded", [good, gone], [
                (["e1"], ["one"], GENERATION, "Connected", True, ("controls",)),
                ([], [], None, "Codex unavailable", False, ()),
            ]),
        ]
        for name, steps, wanted in rows:
            with self.subTest(name):
                adapter = FakeProvider()
                session = session_for(adapter)
                for step, one in zip(steps, wanted):
                    adapter.broken = step.get("broken")
                    adapter.fields = {key: value for key, value in step.items() if key != "broken"}
                    session.refreshed = 0
                    view = json.loads(self.quick(session.snapshot))
                    seen = ([event["id"] for event in view["events"]],
                            [card["id"] for card in view["pending"]], view["generation"], view["status"], view["send"],
                            tuple(key for key in ("controls", "pictures", "files", "setting_offers") if key in view))
                    self.assertEqual(seen, one, name)

    def test_another_session_answers_as_usual(self):
        self.stall()
        other = session_for(FakeProvider(), "other")
        self.assertEqual(self.quick(other.summary)["status"], "Connected")
        settings = SimpleNamespace(rooms=(), sessions={"demo": self.session, "other": other},
                                   access=SimpleNamespace(path="/nonexistent/access.json"),
                                   site=SimpleNamespace(description=dict))
        request = SimpleNamespace(settings=settings, query={"summary": ["1"]})
        rows = self.quick(lambda: sessions_api.list_sessions(request)).data["sessions"]
        self.assertEqual([row["summary"]["status"] for row in rows], ["Provider is slow.", "Connected"])

    def test_many_snapshots_start_one_read(self):
        self.stall()
        reads, threads = self.adapter.reads, threading.active_count()
        started = time.monotonic()
        for _ in range(20):
            self.assertEqual(self.view()["status"], "Provider is slow.")
        # The read is late already, so none of these waits again.
        self.assertLess(time.monotonic() - started, 1)
        self.assertEqual(self.adapter.reads, reads)
        self.assertLessEqual(threading.active_count(), threads)

    def test_snapshots_at_the_same_time_share_one_read(self):
        self.adapter.block()
        results = []
        workers = [threading.Thread(target=lambda: results.append(self.session.snapshot()), daemon=True)
                   for _ in range(20)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(5)
        self.assertEqual(len(results), 20)
        self.assertEqual(self.adapter.reads, 1)

    def test_no_write_runs_beside_a_blocked_read(self):
        self.stall()
        for name, action in (("send", lambda: self.session.send("Hello", GENERATION)),
                             ("control", lambda: self.session.control("stop", "b" * 32, GENERATION)),
                             ("decide", lambda: self.session.decide("one", "accept"))):
            with self.subTest(name), self.assertRaises(RuntimeError):
                self.quick(action)
        # The routes take the lock of the session themselves.
        settings = SimpleNamespace(sessions={"demo": self.session},
                                   access=SimpleNamespace(locked=lambda: self.fail("the session was not busy")))
        write = SimpleNamespace(settings=settings, body={"session": "demo"})
        with self.assertRaises(RuntimeError):
            on_session(write, lambda session: self.fail("the action ran"))
        page = SimpleNamespace(settings=settings, query={"session": ["demo"]})
        self.assertEqual(self.quick(lambda: sessions_api.history(page)).code, 409)
        self.assertEqual(self.adapter.calls, [])
        self.assertFalse(self.adapter.overlap)
        self.end_refresh()
        self.session.send("Hello", GENERATION)
        self.assertEqual(self.adapter.calls, ["send"])

    def test_the_next_snapshot_after_the_block_is_the_fresh_one(self):
        self.stall()
        self.adapter.status = "Ready"
        self.end_refresh()
        fresh = self.view()
        self.assertEqual((fresh["status"], fresh["send"]), ("Ready", True))
        self.assertIn("controls", fresh)
        self.assertEqual(self.adapter.reads, 2)

    def test_a_read_that_fails_in_an_unknown_way_does_not_end_the_reads(self):
        with patch.object(self.adapter, "snapshot", side_effect=KeyError("invented")):
            with self.assertRaises(KeyError):
                self.quick(self.session.snapshot)
        self.assertEqual(self.view()["status"], "Connected")

    def test_a_fast_provider_is_read_once_a_second_and_after_a_send(self):
        # A clock that stands still and a long wait, so a slow test computer changes nothing.
        self.enterContext(patch.object(sessions, "SNAPSHOT_WAIT_SECONDS", 5))
        clock = self.enterContext(patch("parlor_room.sessions.time.monotonic", return_value=1000.0))
        first = self.session.snapshot()
        self.adapter.status = "Ready"
        clock.return_value += 0.9
        self.assertEqual(self.session.snapshot(), first)
        self.assertEqual(self.adapter.reads, 1)
        self.session.send("Hello", GENERATION)
        self.assertEqual(json.loads(self.session.snapshot())["status"], "Ready")
        self.assertEqual(self.adapter.reads, 2)
        clock.return_value += 1
        self.session.snapshot()
        self.assertEqual(self.adapter.reads, 3)


if __name__ == "__main__":
    unittest.main()
