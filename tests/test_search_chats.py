"""The search over the chats that the page lists: which chats are read and with how much of the time, what a chat
that fails or that is gone does to the answer, what the chats that the list hides do to it, and the order of the hits
of every chat in one. The chat list runs the same filter for the hidden chats as the search, so one test here runs
the real `list_sessions` too.

Every chat is a small fake: `settings` holds the sessions and the rooms of the list, the three searches of the
package are replaced by ones that answer from a table and keep every ask, and one test uses a real `Session` whose
adapter is a `TranscriptAdapter`. Every name and time is invented.
"""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room import sessions_api, settings_api
from parlor_room.room.pipeline import Refusal
from parlor_room.search import chats
from parlor_room.search.match import Hit, MAX_HITS, Preview, WEEK
from parlor_room.sessions import Session


WORD = "needle"
NOW = 100.0   # what the clock of a test reads at the start of the search


def hit(identifier, timestamp=None, sender=None):
    """One hit of a chat, as the searches of this package give it."""
    return Hit(identifier, "at", "assistant", Preview("before", WORD, "after"), timestamp, sender)


def room(identifier, form="group"):
    """A room of the list, as `open_rooms` gives it: an ID, a label and a form."""
    return SimpleNamespace(id=identifier, label=f"Room {identifier}", form=form)


def session(identifier):
    """A session of the list with no transcript: an ID and an adapter that is no `TranscriptAdapter`."""
    return SimpleNamespace(id=identifier, adapter=object())


def listed_session(identifier):
    """A session of the list as `list_sessions` reads it: an ID and a `description` with the keys of the row."""
    return SimpleNamespace(id=identifier, description=lambda: {"id": identifier, "label": f"Chat {identifier}"})


class FakeSettings:
    """The two places the search reads: the sessions of the list by ID, and the open rooms. `all_sessions` also holds
    the agents that wait for Allow; the search must never read it, so it refuses anyone who asks. `access` is None
    until a test gives it a place of its own, and the search then reads the hidden IDs from it."""

    def __init__(self, sessions=(), rooms=(), waiting=()):
        self.sessions = {one.id: one for one in sessions}
        self.rooms = list(rooms)
        self.waiting = tuple(waiting)
        self.access = None

    @property
    def all_sessions(self):
        raise AssertionError(f"The search read the agents that wait for Allow: {self.waiting}")


class Clock:
    """A clock the test moves by hand: a chat that takes time is one ask that moves it."""

    def __init__(self, now=NOW):
        self.now = now

    def monotonic(self):
        return self.now

    def spend(self, seconds):
        self.now += seconds


class ChatsCase(unittest.TestCase):
    def setUp(self):
        self.asked = []  # `(kind, ID, deadline)` of every chat the search read, in order
        self.clock = Clock()

    def settings(self, sessions=(), rooms=(), waiting=()):
        """A fake `settings`, with `open_rooms` of `chats` answering its rooms."""
        fake = FakeSettings(sessions, rooms, waiting)
        self.enterContext(patch.object(chats, "open_rooms", lambda settings: settings.rooms))
        return fake

    def search(self, settings, table, chat=None, takes=None, changes=None):
        """`search_chats` with the clock and the three searches of the package replaced. Each search keeps its ask as
        `(kind, ID, deadline)`, runs `changes` for that chat, moves the clock by `takes`, and then answers from
        `table` by the ID of the chat: `(hits, whether all was read)`, or the error to raise.

        Every call starts the clock at `NOW` again: the time one chat takes belongs to one answer only."""
        self.clock = Clock()
        takes, changes = takes or {}, changes or {}

        def answer(kind, identifier, deadline):
            self.asked.append((kind, identifier, deadline))
            if (change := changes.get(identifier)) is not None:
                change(settings)
            self.clock.spend(takes.get(identifier, 0))
            found = table.get(identifier, ([], True))
            if isinstance(found, Exception):
                raise found
            return found

        self.enterContext(patch.object(chats, "time", SimpleNamespace(monotonic=self.clock.monotonic)))
        self.enterContext(patch.object(chats, "search_room",
                                      lambda room_id, query, deadline: answer("room", room_id, deadline)))
        self.enterContext(patch.object(chats, "search_pages",
                                      lambda one, query, deadline: answer("pages", one.id, deadline)))
        self.enterContext(patch.object(chats, "search_transcript",
                                      lambda one, query, deadline: answer("transcript", one.id, deadline)))
        return chats.search_chats(settings, WORD, chat)

    def reads(self, settings, table, chat=None):
        """The IDs the search read, in the order of the list of the module."""
        self.search(settings, table, chat)
        return [ask[1] for ask in self.asked]

    def hidden_access(self, names=()):
        """A fake access whose hidden file holds `names`, with the path of that file, so a test can write to it while
        a search runs."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        access = SimpleNamespace(path=Path(folder.name) / "access")
        path = settings_api.beside(access, "hidden")
        path.write_text(json.dumps({"hidden": list(names)}), encoding="utf-8")
        return access, path


class ListTests(ChatsCase):
    def test_only_the_chats_that_the_list_holds_are_searched(self):
        """`waiter` waits for the person at the page to allow it, so it is in `all_sessions` alone."""
        settings = self.settings(sessions=[session("alpha"), session("beta")], rooms=[room("r-00000001")],
                                 waiting=("waiter",))
        self.assertEqual(self.reads(settings, {}), ["r-00000001", "alpha", "beta"])

    def test_one_chat_by_its_name_is_searched_alone_and_an_unknown_one_is_refused(self):
        """(the `chat`, the IDs that were read). Nothing is read at all for a chat that the list does not hold."""
        cases = (("a session", "alpha", ["alpha"], False),
                 ("a room", "r-00000001", ["r-00000001"], False),
                 ("an agent that waits for Allow", "waiter", [], True))
        for name, wanted, asked, refused in cases:
            with self.subTest(chat=name):
                self.asked.clear()
                settings = self.settings(sessions=[session("alpha"), session("beta")],
                                         rooms=[room("r-00000001")], waiting=("waiter",))
                if refused:
                    with self.assertRaises(KeyError):
                        self.search(settings, {}, chat=wanted)
                else:
                    self.reads(settings, {}, chat=wanted)
                self.assertEqual([ask[1] for ask in self.asked], asked)

    def test_the_unread_ids_come_in_the_order_of_the_list(self):
        """Two rooms and two sessions, none of them read to its end: `unread` keeps the order of the list, the rooms
        first and the sessions of the list after them."""
        settings = self.settings(sessions=[session("alpha"), session("beta")],
                                 rooms=[room("r-00000001"), room("r-00000002")])
        table = {"alpha": ([hit("a1")], False), "beta": ([hit("b1")], False),
                 "r-00000001": ([hit("r1")], False), "r-00000002": ValueError("the room is gone")}
        self.assertEqual(self.search(settings, table)["unread"], ["r-00000001", "r-00000002", "alpha", "beta"])

    def test_an_empty_list_gives_an_empty_answer(self):
        """A site with no session the person allowed and no room holds no chat to search."""
        self.assertEqual(self.search(self.settings(), {}), {"results": [], "more": False, "unread": [], "week": []})


class KindTests(ChatsCase):
    def test_each_kind_of_chat_gets_its_own_search(self):
        """(the chat, the search that read it). A session whose adapter is a `TranscriptAdapter` is searched by its
        transcript, every other session by its pages, and a room by the room."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        transcript = Session({"id": "claude", "label": "Claude", "provider": "claude",
                              "transcript": str(Path(folder.name) / "conversation.jsonl")})
        settings = self.settings(sessions=[transcript, session("codex")], rooms=[room("r-00000002")])
        self.search(settings, {})
        self.assertEqual([(ask[0], ask[1]) for ask in self.asked],
                         [("room", "r-00000002"), ("transcript", "claude"), ("pages", "codex")])


class TimeTests(ChatsCase):
    def test_each_chat_gets_what_is_left_of_the_time_divided_by_the_chats_after_it(self):
        """(what the first chat takes, the deadline of each chat that is read, the IDs that are unread). `SECONDS` is
        the time of the whole answer, a chat that takes less leaves its share to the ones after it, and no chat is
        started once the time is used."""
        share = chats.SECONDS
        cases = (("no time at all", {}, [NOW + share / 3, NOW + share / 2, NOW + share], []),
                 ("four of the five seconds", {"alpha": 4}, [NOW + share / 3, NOW + 4.5, NOW + 5.0], []),
                 ("the whole answer", {"alpha": share}, [NOW + share / 3], ["beta", "gamma"]),
                 ("more than the whole answer", {"alpha": 9}, [NOW + share / 3], ["beta", "gamma"]))
        for name, takes, deadlines, unread in cases:
            with self.subTest(time=name):
                self.asked.clear()
                settings = self.settings(sessions=[session("alpha"), session("beta"), session("gamma")])
                answer = self.search(settings, {}, takes=takes)
                self.assertEqual([ask[2] for ask in self.asked], deadlines)
                self.assertEqual(answer["unread"], unread)


class ErrorTests(ChatsCase):
    def test_a_chat_that_raises_gives_no_hit_and_keeps_the_others(self):
        """(the error, the IDs that are unread). Every one of the four leaves no hit and counts as unread, and the
        chats after it are searched all the same."""
        cases = (("a refusal of a room", Refusal(404, "unknown_room")),
                 ("a lost connection", OSError("the link is gone")),
                 ("a slow provider", RuntimeError("the provider is slow")),
                 ("a chat that cannot be read now", ValueError("the session is away")))
        for name, error in cases:
            with self.subTest(error=name):
                self.asked.clear()
                settings = self.settings(sessions=[session("alpha"), session("beta")])
                answer = self.search(settings, {"alpha": error, "beta": ([hit("b1", 100)], True)})
                self.assertEqual([ask[1] for ask in self.asked], ["alpha", "beta"])
                self.assertEqual(answer["unread"], ["alpha"])
                self.assertEqual([row["id"] for row in answer["results"]], ["b1"])
                self.assertFalse(answer["more"])


class GoneTests(ChatsCase):
    def test_a_chat_that_goes_while_another_is_searched_gives_nothing(self):
        """(what went away, the IDs of the answer, the IDs that are unread). An agent is taken back, a session is
        replaced under its ID and a room is deleted while the search runs, so both places are read again after the
        last chat. A session that took the place of another was not searched, so its ID is unread."""
        def replace(identifier):
            return lambda settings: settings.sessions.update({identifier: session(identifier)})

        table = {"r-00000001": ([hit("r1", 99)], True), "alpha": ([hit("a1", 100), hit("a2", 90)], True),
                 "beta": ([hit("b1", 95)], False)}
        cases = (("an agent that was taken back", lambda settings: settings.sessions.pop("beta"),
                  ["a1", "r1", "a2"], []),
                 ("a session replaced after its search", replace("alpha"), ["r1", "b1"], ["alpha", "beta"]),
                 ("a session replaced during its search", replace("beta"), ["a1", "r1", "a2"], ["beta"]),
                 ("a room that was deleted", lambda settings: settings.rooms.clear(),
                  ["a1", "b1", "a2"], ["beta"]))
        for name, change, wanted, unread in cases:
            with self.subTest(gone=name):
                self.asked.clear()
                settings = self.settings(sessions=[session("alpha"), session("beta")],
                                         rooms=[room("r-00000001")])
                answer = self.search(settings, table, changes={"beta": change})
                self.assertEqual([row["id"] for row in answer["results"]], wanted)
                # `beta` was not read to its end: its ID goes out of the answer when it is gone, and stays when it is
                # only the room that went.
                self.assertEqual(answer["unread"], unread)


class HiddenTests(ChatsCase):
    def test_the_chats_that_the_list_hides_stay_out_of_the_search_and_the_answer(self):
        """(the case: what the hidden file holds, the chat asked, what changes while the search runs, the IDs that
        were read, the IDs of the answer, the unread). The search runs the same filter over its chats that the chat
        list runs over its rows: a hidden session or a hidden direct room is not searched and gives no hit and no
        `unread` ID, a group room stays whatever the hidden file says, one hidden chat asked by its name is refused
        as a chat the list does not hold, and a chat that the person hides while the search runs goes out of the
        answer. Every chat gives one hit here, and in the last two cases `alpha` hides another chat while it is
        searched: first the session `beta`, then the room `r-00000002`. The hidden chat was not read to its end in
        either case, so the cases show that the hidden ID leaves `unread` too."""
        hits = {"r-00000001": ([hit("r1", 100)], True), "alpha": ([hit("a1", 100)], True)}
        rooms = [room("r-00000001"), room("r-00000002", form="direct")]
        all_four = ["r-00000001", "r-00000002", "alpha", "beta"]
        cases = (
            {"name": "no hidden file", "hidden": (), "asked": all_four, "results": ["r1", "r2", "a1", "b1"]},
            {"name": "a hidden session", "hidden": ("beta",),
             "asked": ["r-00000001", "r-00000002", "alpha"], "results": ["r1", "r2", "a1"]},
            {"name": "a hidden direct room", "hidden": ("r-00000002",),
             "asked": ["r-00000001", "alpha", "beta"], "results": ["r1", "a1", "b1"]},
            {"name": "a group room that the file hides", "hidden": ("r-00000001",),
             "asked": all_four, "results": ["r1", "r2", "a1", "b1"]},
            {"name": "one hidden chat by its name", "hidden": ("beta",), "chat": "beta", "refused": True},
            {"name": "a chat hidden while the search runs", "hidden": (), "hides": "beta", "whole": False,
             "asked": all_four, "results": ["r1", "r2", "a1"]},
            {"name": "a room hidden while the search runs", "hidden": (), "hides": "r-00000002",
             "room_whole": False, "asked": all_four, "results": ["r1", "a1", "b1"]},
        )
        for case in cases:
            with self.subTest(case=case["name"]):
                self.asked.clear()
                settings = self.settings(sessions=[session("alpha"), session("beta")], rooms=rooms)
                settings.access, path = self.hidden_access(case["hidden"])
                table = {**hits, "r-00000002": ([hit("r2", 100)], case.get("room_whole", True)),
                         "beta": ([hit("b1", 100)], case.get("whole", True))}
                changes = ({"alpha": lambda _: path.write_text(json.dumps({"hidden": [case["hides"]]}))}
                           if "hides" in case else None)
                if case.get("refused"):
                    with self.assertRaises(KeyError):
                        self.search(settings, table, chat=case["chat"])
                    self.assertEqual(self.asked, [])
                    continue
                answer = self.search(settings, table, chat=case.get("chat"), changes=changes)
                self.assertEqual([ask[1] for ask in self.asked], case["asked"])
                self.assertEqual([row["id"] for row in answer["results"]], case["results"])
                self.assertEqual(answer["unread"], [])


class SharedFilterTests(ChatsCase):
    def test_the_chat_list_leaves_out_the_rows_the_shared_filter_hides(self):
        """(the device, the IDs of the list, the hidden names of the site). The list and the search run one filter,
        `sessions_api.hidden_ids`. The real `list_sessions` runs here on one hidden session and one shown: a viewer
        gets the list without the hidden row, and the owner gets the names of the hidden rows in the site."""
        settings = FakeSettings(sessions=[listed_session("alpha"), listed_session("beta")])
        settings.access, _ = self.hidden_access(("beta",))
        settings.site = SimpleNamespace(description=lambda: {})
        cases = (("viewer", None), ("owner", [{"id": "beta", "label": "Chat beta"}]))
        for role, hidden in cases:
            with self.subTest(device=role):
                request = SimpleNamespace(settings=settings, query={}, device=SimpleNamespace(role=role))
                answer = sessions_api.list_sessions(request).data
                self.assertEqual([row["id"] for row in answer["sessions"]], ["alpha"])
                self.assertEqual(answer["site"].get("hidden"), hidden)


class OrderTests(ChatsCase):
    def test_the_hits_of_every_chat_come_newest_first_and_the_ones_with_no_time_come_last(self):
        """Two chats, hits with equal times and hits with no time at all. The hits of one chat with the same time keep
        the order their search gave them, and `sender` stands only when the hit has one."""
        settings = self.settings(sessions=[session("alpha")], rooms=[room("r-00000001")])
        answer = self.search(settings, {
            "r-00000001": ([hit("r1", 100, sender="member-one"), hit("r2", 90)], True),
            "alpha": ([hit("a1", 100), hit("a2", 100), hit("a3")], True)})
        self.assertEqual([row["id"] for row in answer["results"]], ["r1", "a1", "a2", "r2", "a3"])
        self.assertEqual([row["chat"] for row in answer["results"]],
                         ["r-00000001", "alpha", "alpha", "r-00000001", "alpha"])
        self.assertEqual(answer["results"][1], {"chat": "alpha", "id": "a1", "at": "at", "role": "assistant",
                                                "before": "before", "match": WORD, "after": "after",
                                                "timestamp": 100})
        self.assertEqual([row["sender"] for row in answer["results"] if "sender" in row], ["member-one"])
        self.assertEqual((answer["more"], answer["unread"]), (False, []))


class AnswerTests(ChatsCase):
    def test_more_unread_and_week_say_what_the_answer_does_not_hold(self):
        """(what the chats gave, how many hits the answer holds, `more`, `unread`, `week`)."""
        many = [hit(f"m{number}", 1000 - number) for number in range(MAX_HITS + 1)]
        full = [hit(f"f{number}", 1000 - number) for number in range(MAX_HITS)]
        cases = (
            ("51 hits in all", {"alpha": (many[:26], True), "beta": (many[26:], True)}, MAX_HITS, True, [], []),
            ("MAX_HITS hits and not all read", {"alpha": (full, False)}, MAX_HITS, True, [], []),
            ("MAX_HITS hits and all read", {"alpha": (full, True)}, MAX_HITS, False, [], []),
            ("3 hits and not all read", {"alpha": (many[:3], False)}, 3, False, ["alpha"], []),
            ("3 hits and an end at the seven days", {"alpha": (many[:3], WEEK)}, 3, False, [], ["alpha"]),
            ("no hit and an end at the seven days", {"beta": ([], WEEK)}, 0, False, [], ["beta"]),
        )
        for name, table, count, more, unread, week in cases:
            with self.subTest(answer=name):
                self.asked.clear()
                settings = self.settings(sessions=[session("alpha"), session("beta")])
                answer = self.search(settings, table)
                self.assertEqual(len(answer["results"]), count)
                self.assertEqual(answer["more"], more)
                self.assertEqual(answer["unread"], unread)
                self.assertEqual(answer["week"], week)


if __name__ == "__main__":
    unittest.main()
