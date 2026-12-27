"""The search over one shared room: the newest hits, the page of history each hit holds, and where the walk stops.

The room is a real one in a temporary folder, as in tests/test_room_store.py. All rooms, members and texts are
invented. The rows are written with `store.append`.
"""

import tempfile
import time
import unittest
from collections import namedtuple
from pathlib import Path
from unittest.mock import patch

from parlor_room.room import members, store
from parlor_room.room.pipeline import Message
from parlor_room.search import room as search
from parlor_room.search.match import MAX_HITS, Query

NOW = 1797724800.0

# The store reads `id`, `database` and `kind`; `notes` is what `Notes.on` reads to decide whether notes are shown.
Room = namedtuple("Room", "id database kind notes")


class SearchRoomCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name) / "rooms"
        self.now = NOW
        self.count = 0
        self.files = 0
        self.current = None
        clock = patch.object(store, "CLOCK", lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        # The small record of this file has no members, so the store resolves no mentions.
        roster = patch.object(members, "roster", return_value=())
        roster.start()
        self.addCleanup(roster.stop)
        self.addCleanup(store.configure, ())
        self.new_room()

    def new_room(self, notes=True):
        """A fresh, empty room of its own file, as a start of the server configures one."""
        self.files += 1
        name = "desk.sqlite3" if self.files == 1 else f"desk{self.files}.sqlite3"
        self.current = self.folder / name
        self.configure(notes)

    def configure(self, notes):
        store.configure((Room("desk", str(self.current), "local", notes),))

    def message(self, body, kind="message", role="agent", sender="claude-a", to=None, **fields):
        self.count += 1
        self.now += 1  # a distinct time, so the order of the times follows the order of the seqs
        return Message(sender, role, f"{self.count:032x}", body, kind=kind, to=to, **fields)

    def append(self, message):
        with store.transaction("desk") as tx:
            return store.append(tx, message)

    def search(self, text, deadline=None):
        return search.search_room("desk", Query(text),
                                  time.monotonic() + 60 if deadline is None else deadline)

    def ids(self, hits):
        return [hit.id for hit in hits]

    def page(self, before, limit=80):
        with store.transaction("desk") as tx:
            return store.page(tx, before, limit)


class HitOrderTests(SearchRoomCase):
    def test_the_hits_come_back_newest_first(self):
        self.append(self.message("a line without the word"))
        kept = [self.append(self.message(f"needle number {i}")) for i in range(4)]
        self.append(self.message("another ordinary line"))
        hits, complete = self.search("needle")
        self.assertTrue(complete)
        self.assertEqual(self.ids(hits), [stored.msg_id for stored in reversed(kept)])

    def test_a_notice_and_a_working_line_are_never_found(self):
        message = self.append(self.message("needle in a message"))
        self.append(self.message("needle in a notice", kind="notice"))
        self.append(self.message("needle in a working line", kind="working", for_seq=message.seq))
        hits, complete = self.search("needle")
        self.assertTrue(complete)
        self.assertEqual(self.ids(hits), [message.msg_id])


class NoteTests(SearchRoomCase):
    def test_a_note_is_found_and_not_while_notes_are_off(self):
        note = self.append(self.message("needle in a note", kind="note", to="planner-b"))
        hits, complete = self.search("needle")
        self.assertTrue(complete)
        self.assertEqual(self.ids(hits), [note.msg_id])

        self.configure(False)  # the same room with notes off: the note stays in the file but is not shown
        hits, complete = self.search("needle")
        self.assertTrue(complete)
        self.assertEqual(hits, [])


class SenderRoleTests(SearchRoomCase):
    def test_the_sender_and_the_role_follow_the_sender_role(self):
        operator = self.append(self.message("needle by the operator", role="operator", sender="operator"))
        agent = self.append(self.message("needle by an agent", role="agent", sender="claude-a"))
        hits, complete = self.search("needle")
        self.assertTrue(complete)
        by_id = {hit.id: hit for hit in hits}
        self.assertEqual(by_id[operator.msg_id].role, "user")
        self.assertEqual(by_id[operator.msg_id].sender, "operator")
        self.assertEqual(by_id[agent.msg_id].role, "assistant")
        self.assertEqual(by_id[agent.msg_id].sender, "claude-a")


class AtPageTests(SearchRoomCase):
    def test_at_gives_a_page_that_holds_the_line(self):
        # A room of 120 messages and 90 notes. The word is in an old note, the first message, a middle message and
        # the last message, so the hits reach the start, the middle, the end and an old note.
        worded = {1: "an old note", 3: "the first message", 108: "a middle message", 209: "the last message"}
        stored = {}
        for i in range(210):
            kind = "note" if i % 7 < 3 else "message"
            body = "the needle is here" if i in worded else "an ordinary line"
            stored[i] = self.append(self.message(body, kind=kind, to="planner-b" if kind == "note" else None))
        hits, complete = self.search("needle")
        self.assertTrue(complete)
        self.assertEqual(self.ids(hits), [stored[209].msg_id, stored[108].msg_id, stored[3].msg_id,
                                          stored[1].msg_id])
        for i, hit in zip((209, 108, 3, 1), hits):
            with self.subTest(line=worded[i]):
                page = self.page(int(hit.at))
                self.assertIn(stored[i].msg_id, [row["msg_id"] for row in page])
        # The old note's page is pinned to its own seq + 1. The message rule would give a wider page that happens
        # to hold the note too, so this assertion is what tells the note rule from the message rule.
        self.assertEqual(hits[-1].at, str(stored[1].seq + 1))
        # A message hit in the middle has AFTER_ROWS lines after it on that page.
        middle = hits[1]
        seqs = [row["seq"] for row in self.page(int(middle.at))]
        self.assertEqual(sum(1 for seq in seqs if seq > stored[108].seq), search.AFTER_ROWS)


class WalkTests(SearchRoomCase):
    def test_the_walk_steps_to_the_oldest_seq_and_carries_the_recent_window(self):
        # 23 rows read three at a time. The one hit is the first row of the last step, so the AFTER_ROWS rows
        # newer than it span the steps before it. The cursor steps to the oldest seq of each step, so no row is
        # read twice, and the recent window carries across the steps, so the hit counts all of its newer rows.
        for i in range(23):
            self.append(self.message("the needle is here" if i == 1 else "an ordinary line"))
        with patch.object(search, "ROWS", 3):
            hits, complete = self.search("needle")
        self.assertTrue(complete)
        self.assertEqual(len(hits), 1)
        # The 20 rows newer than the hit come from the earlier steps; the 20th is seq 22, so at is 22 + 1.
        self.assertEqual(hits[0].at, str(22 + 1))


class MaxHitsTests(SearchRoomCase):
    def test_the_walk_stops_at_max_hits_and_reports_what_is_left(self):
        for matches, complete in ((MAX_HITS, True), (MAX_HITS + 1, False)):
            with self.subTest(matches=matches):
                self.new_room()
                for i in range(matches):
                    self.append(self.message(f"needle number {i}"))
                hits, whole = self.search("needle")
                self.assertEqual(len(hits), MAX_HITS)
                self.assertEqual(whole, complete)

    def test_max_hits_on_the_last_row_of_a_full_step_leaves_older_rows(self):
        # MAX_HITS is reached on the last row of a step that is full, so the walk stops with older rows below it
        # and must report that not every line was read.
        for i in range(8):
            self.append(self.message(f"needle number {i}"))
        with patch.object(search, "ROWS", 3), patch.object(search, "MAX_HITS", 6):
            hits, complete = self.search("needle")
        self.assertEqual(len(hits), 6)
        self.assertFalse(complete)


class DeadlineTests(SearchRoomCase):
    def test_a_deadline_that_passed_reads_the_first_step_only(self):
        for i in range(10):
            self.append(self.message(f"needle number {i}"))
        with patch.object(search, "ROWS", 3):
            hits, complete = search.search_room("desk", Query("needle"), time.monotonic() - 1)
        self.assertEqual(len(hits), 3)  # only the first step of three rows was read
        self.assertFalse(complete)


class TransactionTests(SearchRoomCase):
    def test_no_transaction_is_open_while_the_matching_runs(self):
        for i in range(5):
            self.append(self.message(f"needle number {i}"))

        seen = []

        class WatchQuery:
            def __init__(self, inner):
                self.inner = inner

            def find(self, text):
                # The matching runs after the step's transaction ended, so no transaction of the room is open.
                seen.append(store.Database.configured["desk"].users)
                return self.inner.find(text)

        hits, complete = search.search_room("desk", WatchQuery(Query("needle")), time.monotonic() + 60)
        self.assertTrue(complete)
        self.assertEqual(len(hits), 5)
        self.assertEqual(seen, [0] * 5)  # the matching of each of the five rows ran with no transaction open


class RowBeforeTests(SearchRoomCase):
    def test_before_reads_the_newest_rows_below_a_seq(self):
        one = self.append(self.message("one"))
        two = self.append(self.message("two"))
        three = self.append(self.message("three"))
        note = self.append(self.message("a note", kind="note", to="planner-b"))
        self.append(self.message("a notice", kind="notice"))
        self.append(self.message("a working line", kind="working", for_seq=one.seq))

        with store.transaction("desk") as tx:
            # None reads every message and note, newest first; notices and working lines are never there.
            self.assertEqual([row["seq"] for row in store.Row.before(tx, None, 100)],
                             [note.seq, three.seq, two.seq, one.seq])
            # A seq reads the rows below it, newest first.
            self.assertEqual([row["seq"] for row in store.Row.before(tx, three.seq, 100)],
                             [two.seq, one.seq])
            # The limit keeps the newest rows.
            self.assertEqual([row["seq"] for row in store.Row.before(tx, None, 2)], [note.seq, three.seq])
            # The columns are the ones the search reads.
            self.assertEqual(["seq", "msg_id", "sender_id", "sender_role", "kind", "body", "created_at"],
                             list(store.Row.before(tx, None, 1)[0].keys()))

        # With notes off the note is left out.
        self.configure(False)
        with store.transaction("desk") as tx:
            self.assertEqual([row["seq"] for row in store.Row.before(tx, None, 100)],
                             [three.seq, two.seq, one.seq])


if __name__ == "__main__":
    unittest.main()
