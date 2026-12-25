"""What each role gets of a session: the chat list, the stream and a page of history."""

import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room import sessions, sessions_api
from parlor_room.sessions import Session


GENERATION = "a" * 32
EVENT = {"id": "e1", "kind": "message", "role": "assistant", "text": "Hello.", "timestamp": 1_700_000_000}
# A key that somebody adds later, in every shape that a session gives.
INVENTED = {"invented": "value"}

# The roles that get the form with the least: a viewer, a cookie that is gone and a word that is no role.
LEAST = ("viewer", None, "invented")
WHOLE = ("operator", "owner")

ROW = {"id", "label", "provider", "send", "approvals", "multiline", "kind", "given"}
SUMMARY = {"status", "working", "lastActivity", "lastReply"}
SNAPSHOT = {"events", "pending", "status", "send", "generation", "earlier", "last_activity", "turn_started_at",
            "phase", "context", "last_reply"}
UNAVAILABLE = {"events", "pending", "status", "send", "generation", "last_activity"}
PAGE = {"events", "earlier"}


class FakeProvider:
    multiline = False
    supports_approvals = True

    def __init__(self):
        self.status = "Connected"

    def snapshot(self):
        return {"events": [dict(EVENT)], "pending": [{"id": "one", "summary": "Run a command"}],
                "status": self.status, "send": True, "generation": GENERATION, "delivery": "confirmed",
                "earlier": "7", "phase": "busy", "turn_started_at": 1_700_000_001, "context": {"model": "demo"},
                "controls": {"active": True, "stop": "b" * 32}, "sent_as": {"e1": "c" * 32},
                "taken_back": ["d" * 32], "hold": True, **INVENTED}

    def earlier_page(self, generation, before):
        return {"events": [dict(EVENT)], "earlier": "3", **INVENTED}


def new_session():
    adapter = FakeProvider()
    with patch.dict(sessions.ADAPTERS, {"fake": lambda config: adapter}):
        session = Session({"id": "demo", "label": "Moss", "provider": "fake", "send": True, "approvals": True})
    description, summary = session.description, session.summary
    session.description = lambda: {**description(), **INVENTED}
    session.summary = lambda seen=None: {**summary(seen), **INVENTED}
    return session, adapter


class RoleFormTests(unittest.TestCase):
    def setUp(self):
        room = SimpleNamespace(id="desk", label="Desk", form="group", kind="room")
        self.enterContext(patch.object(sessions_api, "open_rooms", return_value=(room,)))
        self.enterContext(patch.object(sessions_api, "described",
                                       return_value=(None, {"demo": {"face": "fern"}}, {})))
        self.enterContext(patch.object(sessions_api, "read_person", return_value={}))

    def ask(self, role, session, **query):
        settings = SimpleNamespace(sessions={"demo": session}, access=None, site=SimpleNamespace(description=dict))
        return SimpleNamespace(settings=settings, query={"session": ["demo"], **query},
                               device=SimpleNamespace(role=role))

    def listed(self, role, summary):
        session, _ = new_session()
        data = sessions_api.list_sessions(self.ask(role, session, **({"summary": ["1"]} if summary else {}))).data
        return data["sessions"][0], data["sessions"][1:], data["site"]

    def test_the_chat_list(self):
        for summary in (False, True):
            _, rooms, site = self.listed("owner", summary)
            self.assertEqual([room["id"] for room in rooms], ["desk"])
            for role in LEAST:
                with self.subTest(role=role, summary=summary):
                    row, its_rooms, its_site = self.listed(role, summary)
                    self.assertEqual(set(row), ROW | ({"summary"} if summary else set()))
                    self.assertEqual((row["send"], row["approvals"]), (False, False))
                    if summary:
                        self.assertEqual(set(row["summary"]), SUMMARY)
                    self.assertEqual((its_rooms, its_site), (rooms, site))
            for role in WHOLE:
                with self.subTest(role=role, summary=summary):
                    row, _, _ = self.listed(role, summary)
                    self.assertEqual((row["send"], row["approvals"], row["invented"]), (True, True, "value"))
                    if summary:
                        self.assertEqual((row["summary"]["pending"], row["summary"]["invented"]), (1, "value"))

    def test_a_bad_seen_mark_costs_only_its_own_count(self):
        good = json.dumps(["demo", "e0", 0])
        bad = ["x", "[" * 100_000, "7", json.dumps(["demo", "e0"]), json.dumps(["demo", 1, 0]),
               json.dumps(["demo", "e1", True]), json.dumps(["demo", "e1", -1]), json.dumps(["demo", "e1", 1.5])]
        for marks, count in ((bad, None), ([*bad, good, *bad], 1)):
            session, _ = new_session()
            data = sessions_api.list_sessions(self.ask("viewer", session, summary=["1"], seen=marks)).data
            self.assertEqual(data["sessions"][0]["summary"].get("newReplies"), count)

    def test_the_count_of_new_replies(self):
        def event(value, at=None, kind="message", role="assistant"):
            return {"id": value, "kind": kind, "role": role, "text": "", **({"timestamp": at} if at else {})}
        events = [event("a", 10), event("b", 20), event("s", 30, "step"), event("n", 30, "notice", "system"),
                  event("u", 30, role="user"), event("p", 40, "picture", "tool"), event("c")]
        for seen, count in ((("a", 0), 3), (("b", 0), 2), (("c", 0), 0), (("gone", 10), 2), (("gone", 40), 0)):
            with self.subTest(seen=seen):
                self.assertEqual(sessions.new_replies(events, *seen), count)
        session, adapter = new_session()
        adapter.snapshot = lambda: {**FakeProvider().snapshot(), "generation": None}
        self.assertNotIn("lastReply", session.summary(("e1", 0)))

    def test_the_stream_of_a_viewer(self):
        for role in LEAST:
            with self.subTest(role=role):
                session, adapter = new_session()
                stream = sessions_api.events(self.ask(role, session)).snapshots
                first = json.loads(next(stream))
                adapter.status = "Ready"
                session.refreshed = 0
                later = json.loads(next(stream))
                with patch.object(session, "snapshot", session.slow_snapshot):
                    slow = json.loads(next(stream))
                self.assertEqual((first["status"], later["status"]), ("Connected", "Ready"))
                self.assertNotEqual(slow["status"], "Ready")
                for name, view in (("first", first), ("later", later), ("slow", slow)):
                    with self.subTest(event=name):
                        self.assertEqual(set(view), SNAPSHOT)
                        self.assertEqual((view["send"], view["pending"], view["events"]), (False, [], [EVENT]))

                # A session that was never read has only its unavailable form.
                unread, _ = new_session()
                stream = sessions_api.events(self.ask(role, unread)).snapshots
                with patch.object(unread, "snapshot", unread.slow_snapshot):
                    unavailable = json.loads(next(stream))
                self.assertEqual(set(unavailable), UNAVAILABLE)
                self.assertEqual((unavailable["send"], unavailable["pending"]), (False, []))

    def test_the_stream_of_an_operator_is_the_bytes_of_the_session(self):
        for role in WHOLE:
            with self.subTest(role=role):
                session, _ = new_session()
                stream = sessions_api.events(self.ask(role, session)).snapshots
                first = next(stream)
                self.assertEqual(first, session.cached)
                view = json.loads(first)
                self.assertEqual((view["send"], len(view["pending"]), view["invented"]), (True, 1, "value"))
                self.assertIn("controls", view)
                with patch.object(session, "snapshot", session.slow_snapshot):
                    self.assertEqual(next(stream), session.slow_snapshot())

    def test_a_page_of_history(self):
        session, adapter = new_session()
        whole = adapter.earlier_page(GENERATION, "7")
        for role in LEAST:
            with self.subTest(role=role):
                answer = sessions_api.history(self.ask(role, session, generation=[GENERATION], before=["7"]))
                self.assertEqual(answer.code, 200)
                self.assertEqual(set(answer.data), PAGE)
                self.assertEqual(answer.data, {key: whole[key] for key in PAGE})
        for role in WHOLE:
            with self.subTest(role=role):
                answer = sessions_api.history(self.ask(role, session, generation=[GENERATION], before=["7"]))
                self.assertEqual(answer.data, whole)


if __name__ == "__main__":
    unittest.main()
