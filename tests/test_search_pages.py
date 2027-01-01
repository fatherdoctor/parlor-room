"""The search over the pages of one agent session: the hits newest first, the page of history each hit names, and
where the walk stops.

Every session is a small fake of the three things the search reads, `lock`, `snapshot()` and `adapter`, with
invented texts. The last test walks a real `CodexAdapter` over a synthetic saved conversation;
tests/test_codex_adapter.py reaches the same adapter through a scripted socket instead.
"""

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from parlor_room.search import pages as search
from parlor_room.search.match import Hit, MAX_HITS, Query
from parlor_room.sessions import Session
from test_transcript_codex import THREAD, encode, meta, told


WORD = "needle"
SOCKET = Path("fixture.sock").resolve()
GENERATION = "a" * 32
NOW = 1797724800
# One line that names a file, in the form a Codex send writes it: this is the walk of a session with no transcript
# file, and the line of its send carries no "@" (`files.reference`). The search takes the question of such a message
# beside the name of the file; its path and its ID are no text to find.
FILE_ID = "b" * 32
ID_PART = FILE_ID[:16]
NAME = "Kite notes.md"
QUESTION = "Read this and say what it holds"
PATH = f"/invented/pictures/files/{FILE_ID}/{NAME}"
LINE = f'Attached file: "{PATH}" (sent from the chat)'


def message(name, text, **fields):
    """One event of a message as a page holds it: `name` is the ID of the event."""
    event = {"id": name, "kind": "message", "role": "assistant", "text": text}
    event.update(fields)
    return event


def page(events, earlier=None):
    """One page of a walk: its events oldest first, and the `before` of the page below it."""
    return {"events": events, "earlier": earlier}


class FakeLock:
    """The lock of a fake session, which says whether it is held, for the test that one page is read under it."""

    def __init__(self):
        self._lock = threading.Lock()

    def __enter__(self):
        self._lock.acquire()

    def __exit__(self, *_):
        self._lock.release()

    def locked(self):
        return self._lock.locked()

    def free(self):
        """True when the lock was free, as another thread would find it. It is left as it was."""
        taken = self._lock.acquire(blocking=False)
        if taken:
            self._lock.release()
        return taken


class FakeAdapter:
    """The older pages of a fake session, by the `before` each answers. It records every ask."""

    def __init__(self, session, pages, fail=None):
        self.session = session
        self.pages = dict(pages)
        self.fail = fail      # (which page of the walk, which error) ends the walk
        self.read = 0
        self.asked = []       # (generation, before, whether the lock of the session was held)

    def earlier_page(self, generation, before):
        self.read += 1
        self.asked.append((generation, before, self.session.lock.locked()))
        if self.fail is not None and self.read == self.fail[0]:
            raise self.fail[1]
        row = self.pages[before]
        return {"events": list(row["events"]), "earlier": row.get("earlier")}


class FakeSession:
    """The part of a session the search reads: the newest page from `snapshot()` and the older pages from its
    adapter, each read under `lock`."""

    def __init__(self, newest, older=None, generation=GENERATION, fail=None, snapshot_error=None):
        self.lock = FakeLock()
        self.adapter = FakeAdapter(self, older or (), fail)
        self.newest = {**newest, "generation": generation}
        self.snapshot_error = snapshot_error

    def snapshot(self):
        if self.snapshot_error is not None:
            raise self.snapshot_error
        return json.dumps(self.newest).encode()


class FakeCase(unittest.TestCase):
    def search(self, session, text=WORD, deadline=None):
        return search.search_pages(session, Query(text),
                                   time.monotonic() + 60 if deadline is None else deadline)

    def cursors(self, session):
        """The `before` of each older page the walk read, in order."""
        return [asked[1] for asked in session.adapter.asked]


class HitOrderTests(FakeCase):
    def test_the_hits_come_back_newest_first_over_three_pages(self):
        newest = page([message("n1", f"the {WORD} at the end"), message("n0", "an ordinary line")], "c1")
        middle = page([message("o1", f"another {WORD}"), message("o2", f"the {WORD} in the middle")], "c2")
        oldest = page([message("p1", f"the {WORD} at the start")])
        session = FakeSession(newest, {"c1": middle, "c2": oldest})
        hits, whole = self.search(session)
        self.assertEqual([hit.id for hit in hits], ["n1", "o2", "o1", "p1"])
        self.assertTrue(whole)
        # The walk read the two pages below the newest one, oldest page last.
        self.assertEqual(self.cursors(session), ["c1", "c2"])


class AtPageTests(FakeCase):
    def test_a_hit_names_the_page_that_was_read_above_it(self):
        """The `before` of the read of the page above a hit, as text: none on the newest page and on the first
        older page, since the newest page was read with no `before` at all."""
        newest = page([message("n", f"the {WORD} on the newest page")], "c1")
        older = {"c1": page([message("o", f"the {WORD} on the first older page")], "c2"),
                 "c2": page([message("t", f"the {WORD} on the second older page")], "c3"),
                 "c3": page([message("u", f"the {WORD} on the third older page")])}
        session = FakeSession(newest, older)
        hits, whole = self.search(session)
        self.assertTrue(whole)
        self.assertEqual([(hit.id, hit.at) for hit in hits],
                         [("n", None), ("o", None), ("t", "c1"), ("u", "c2")])
        # The page a hit of the third older page names, "c2", is the page that holds what came after the message.
        self.assertEqual([event["id"] for event in session.adapter.pages["c2"]["events"]], ["t"])
        self.assertEqual(self.cursors(session), ["c1", "c2", "c3"])


class FailureTests(FakeCase):
    def session(self, **options):
        """Four pages, one hit each, each older page named by the `before` of the page above it."""
        older = {"c1": page([message("o", f"the {WORD} on the first older page")], "c2"),
                 "c2": page([message("t", f"the {WORD} on the second older page")], "c3"),
                 "c3": page([message("u", f"the {WORD} on the third older page")])}
        return FakeSession(page([message("n", f"the {WORD} on the newest page")], "c1"), older, **options)

    def test_an_error_of_the_third_older_page_ends_the_walk(self):
        """(the error of the page). The hits of the pages above it stay and the answer is not whole."""
        for error in (OSError("the link is gone"), RuntimeError("the provider is slow"),
                      ValueError("the position is gone")):
            with self.subTest(error=type(error).__name__):
                hits, whole = self.search(self.session(fail=(3, error)))
                self.assertEqual([hit.id for hit in hits], ["n", "o", "t"])
                self.assertFalse(whole)

    def test_an_error_of_the_newest_page_goes_to_the_caller(self):
        for error in (OSError("the link is gone"), RuntimeError("the provider is slow"),
                      ValueError("the session is away")):
            with self.subTest(error=type(error).__name__):
                with self.assertRaises(type(error)):
                    self.search(self.session(snapshot_error=error))

    def test_a_session_that_cannot_be_read_now_is_refused(self):
        with self.assertRaises(ValueError):
            self.search(FakeSession(page([message("n", f"the {WORD} is here")]), generation=None))


class LockTests(FakeCase):
    def test_one_page_is_read_under_the_lock_and_the_matching_runs_without_it(self):
        newest = page([message("a", f"the {WORD} on the newest page"), message("x", "an ordinary line")], "c1")
        below = page([message("b", f"the {WORD} below it")], "c2")
        last = page([message("c", f"the {WORD} at the end")])
        session = FakeSession(newest, {"c1": below, "c2": last})
        free = []
        query = Query(WORD)

        class WatchQuery:
            def find(self, text):
                free.append(session.lock.free())  # the lock of a send, of a stop or of a page of history
                return query.find(text)

        hits, whole = search.search_pages(session, WatchQuery(), time.monotonic() + 60)
        self.assertEqual([hit.id for hit in hits], ["a", "b", "c"])
        self.assertTrue(whole)
        self.assertEqual(len(free), 4, "The four messages of the three pages were not all matched")
        self.assertEqual(free, [True] * len(free), "The lock was held while the texts were matched")
        self.assertEqual([asked[2] for asked in session.adapter.asked], [True, True],
                         "A page was read with the lock of the session free")


class MaxHitsTests(FakeCase):
    def test_the_walk_stops_at_max_hits_and_says_what_is_left(self):
        """(how many messages hold the query, whether all was read)."""
        for matches, whole in ((MAX_HITS, True), (MAX_HITS + 1, False)):
            with self.subTest(matches=matches):
                events = [message(f"m{n}", f"the {WORD} number {n}") for n in range(matches)]
                hits, read = self.search(FakeSession(page(events)))
                self.assertEqual(len(hits), MAX_HITS)
                self.assertEqual(read, whole)


class PageLimitTests(FakeCase):
    def test_the_walk_stops_after_max_pages_older_pages(self):
        older = {f"c{n}": page([message(f"m{n}", f"the {WORD} on page {n}")], f"c{n + 1}") for n in range(1, 6)}
        session = FakeSession(page([message("m0", f"the {WORD} on the newest page")], "c1"), older)
        with patch.object(search, "MAX_PAGES", 2):
            hits, whole = self.search(session)
        self.assertEqual([hit.id for hit in hits], ["m0", "m1", "m2"])
        self.assertFalse(whole)
        self.assertEqual(len(session.adapter.asked), 2, "The walk read more than MAX_PAGES older pages")


class WalkTests(FakeCase):
    def test_a_page_with_no_earlier_ends_the_walk_as_whole(self):
        """An `earlier` that is absent or that is None says that no page is below this one."""
        cases = (("absent", {"events": [message("n", f"the {WORD} is here")]}),
                 ("None", {"events": [message("n", f"the {WORD} is here")], "earlier": None}))
        for name, newest in cases:
            with self.subTest(earlier=name):
                session = FakeSession(newest)
                hits, whole = self.search(session)
                self.assertEqual([hit.id for hit in hits], ["n"])
                self.assertTrue(whole)
                self.assertEqual(session.adapter.asked, [], "The walk read a page below the newest one")

    def test_an_earlier_that_is_a_number_is_read_as_text(self):
        """A page may name the page below it with a number. The walk reads such a page as the text it is, and a hit
        below the first older page names that text."""
        newest = page([message("n", f"the {WORD} on the newest page")], 7)
        first = page([message("o", f"the {WORD} on the first older page")], 8)
        second = page([message("t", f"the {WORD} on the second older page")])
        session = FakeSession(newest, {"7": first, "8": second})
        hits, whole = self.search(session)
        self.assertEqual([(hit.id, hit.at) for hit in hits], [("n", None), ("o", None), ("t", "7")])
        self.assertEqual(self.cursors(session), ["7", "8"], "The walk read a page below a number as its text")
        self.assertTrue(whole)

    def test_a_deadline_that_passed_leaves_the_older_pages(self):
        below = page([message("o", f"the {WORD} below it")])
        session = FakeSession(page([message("n", f"the {WORD} on the newest page")], "c1"), {"c1": below})
        hits, whole = search.search_pages(session, Query(WORD), time.monotonic() - 1)
        self.assertEqual([hit.id for hit in hits], ["n"])
        self.assertFalse(whole)
        self.assertEqual(session.adapter.asked, [], "The walk read an older page after the deadline")

    def test_an_earlier_that_does_not_move_ends_the_walk(self):
        below = page([message("o", f"the {WORD} below it")], "c1")
        session = FakeSession(page([message("n", f"the {WORD} on the newest page")], "c1"), {"c1": below})
        hits, whole = self.search(session)
        self.assertEqual([hit.id for hit in hits], ["n", "o"])
        self.assertFalse(whole)
        self.assertEqual(len(session.adapter.asked), 1, "The walk read the page below an `earlier` that did not move")


class KindTests(FakeCase):
    def test_a_tool_and_a_message_with_no_text_are_never_found(self):
        """(what the page shows, whether it is found)."""
        cases = (("a tool", {"id": "t", "kind": "tool", "role": "assistant", "text": f"the {WORD} in a tool"}),
                 ("an empty text", {"id": "e", "kind": "message", "role": "user", "text": ""}),
                 ("no text at all", {"id": "x", "kind": "message", "role": "user"}))
        for name, event in cases:
            with self.subTest(event=name):
                hits, whole = self.search(FakeSession(page([event])))
                self.assertEqual(hits, [])
                self.assertTrue(whole)

    def test_an_event_that_two_pages_hold_gives_one_hit(self):
        """One event on two pages is one message on the page, so the answer holds it once: the newer one."""
        below = page([message("dup", f"the {WORD} below it"), message("last", f"the {WORD} at the end")])
        session = FakeSession(page([message("dup", "a NEEDLE on the newest page")], "c1"), {"c1": below})
        hits, whole = self.search(session)
        self.assertEqual([(hit.id, hit.preview.match) for hit in hits], [("dup", "NEEDLE"), ("last", "needle")])
        self.assertTrue(whole)


class FileNameTests(FakeCase):
    def test_a_file_is_found_by_its_name_and_never_by_its_path(self):
        """(what the message holds, where it stands, the query, the IDs of the hits). A message that names a file is
        searched as its question beside the name of the file, on an older page and on the newest one: the path and the
        ID are no text to find, and no preview holds a path."""
        # An older page holds the line as the adapter wrote it. On the newest page `Session.decorate_files` has taken
        # that line out of the text and kept the name in the file of the event.
        line = message("e", f"{QUESTION}\n\n{LINE}", role="user")
        box = message("n", QUESTION, role="user", file={"name": NAME, "kind": "md", "unknown": True})
        cases = (
            ("a word of the question", line, "older", "holds", ["e"]),
            ("the name of the file", line, "older", "notes.md", ["e"]),
            ("a part of the path", line, "older", "pictures", []),
            ("a part of the ID", line, "older", ID_PART, []),
            ("a name with no question", message("e", LINE, role="user"), "older", "notes.md", ["e"]),
            ("a word of the question", box, "newest", "holds", ["n"]),
            ("the name of the file", box, "newest", "notes.md", ["n"]),
            ("a name with no question", {**box, "text": ""}, "newest", "notes.md", ["n"]),
        )
        for what, event, place, query, found in cases:
            with self.subTest(message=what, page=place):
                if place == "newest":
                    session = FakeSession(page([event]))
                else:
                    session = FakeSession(page([message("n", "an ordinary line")], "c1"), {"c1": page([event])})
                hits, whole = self.search(session, query)
                self.assertEqual([hit.id for hit in hits], found)
                self.assertTrue(whole)
                for hit in hits:
                    self.assertNotIn("/", "".join(hit.preview), "A path stands in the preview of a hit")


class TimestampTests(FakeCase):
    def test_a_hit_has_a_timestamp_only_when_the_event_has_a_whole_number_for_one(self):
        """(the `timestamp` of the event, the `timestamp` of the hit)."""
        cases = (("none", {}, None), ("a text", {"timestamp": str(NOW)}, None),
                 ("a fraction", {"timestamp": NOW + 0.5}, None), ("seconds", {"timestamp": NOW}, NOW))
        for name, fields, expected in cases:
            with self.subTest(stamp=name):
                hits, whole = self.search(FakeSession(page([message("m", f"the {WORD} is here", **fields)])))
                self.assertTrue(whole)
                self.assertEqual(len(hits), 1)
                self.assertIsInstance(hits[0], Hit)
                self.assertEqual(hits[0].timestamp, expected)
                self.assertIsNone(hits[0].sender, "A session of the page has no member of a room to name")


class CodexAdapterTests(unittest.TestCase):
    def test_a_hit_on_an_old_message_is_reached_from_the_page_it_names(self):
        """100 agent messages, ten minutes apart, and the query holds an old one of them. The adapter keeps 80 events
        on a page and stops at the two hours of its own cutoff, so the newest page holds the 80 newest messages and
        names the page below it. The hit stands on that first older page, which names no page above it, so its `at` is
        None and the `earlier` of the snapshot is the place that reaches the message within two pages."""
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict("os.environ", CODEX_HOME=str(home)))
        root = home / "sessions"
        root.mkdir()
        path = root / "rollout.jsonl"
        rows = [told(f"the {WORD} in an old answer" if n == 5 else f"an answer {n}",
                     id=f"message-{n}", hours=(100 - n) / 6) for n in range(100)]
        path.write_bytes(encode(meta()) + b"".join(map(encode, rows)))

        def call(method, params, *, deadline=None):
            self.assertEqual((method, params), ("thread/read", {"threadId": THREAD, "includeTurns": False}))
            return {"thread": {"id": THREAD, "path": str(path), "status": {"type": "idle"}}}

        session = Session({"id": "a", "label": "A", "provider": "codex", "socket": str(SOCKET), "thread": THREAD})
        self.addCleanup(session.adapter.close)
        self.enterContext(patch.object(session.adapter, "_call", call))
        # `_connect`, which sets the generation of the connection, runs inside the real `_call`, which this test
        # replaces; without it every read would say that the session cannot be read now.
        session.adapter._generation = GENERATION
        view = json.loads(session.snapshot())
        self.assertEqual([event["id"] for event in view["events"]], [f"message-{n}" for n in range(20, 100)],
                         "The newest page does not hold the 80 newest messages of the thread, oldest first")
        self.assertEqual(view["earlier"], "message-20", "The newest page names another page below it")
        hits, whole = search.search_pages(session, Query(WORD), time.monotonic() + 60)
        self.assertEqual([hit.id for hit in hits], ["message-5"])
        self.assertTrue(whole)
        self.assertIsNone(hits[0].at, "The hit stands on the first older page, which names no page above it")
        self.assertIsInstance(hits[0].timestamp, int)
        # The place a page of history opens at, or the `earlier` of the newest page when the hit names none.
        place = hits[0].at if hits[0].at is not None else view["earlier"]
        found = False
        for _ in range(2):
            older = session.adapter.earlier_page(view["generation"], place)
            found = "message-5" in [event["id"] for event in older["events"]]
            if found or older["earlier"] is None:
                break
            place = older["earlier"]
        self.assertTrue(found, "No page of history from the place of the hit holds the message")


if __name__ == "__main__":
    unittest.main()
