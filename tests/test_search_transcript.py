"""The search over one Claude or Gemini session: the hits, the page of history that holds each, and where the
walk stops.

Every transcript is a real file in a temporary folder, every text is invented, and every session is a real `Session`.
"""

import json
import os
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from uuid import UUID

from parlor_room.search import transcript as search
from parlor_room.search.match import Hit, MAX_HITS, Query, WEEK
from parlor_room.sessions import Session
from parlor_room.transcript import MAX_EVENTS, MAX_TAIL, ReadBefore, process_start
from parlor_room.transcript_file import HISTORY_SECONDS, event_id, open_transcript


COUNT = 300
WORD = "needle"
# One line that names a file, in the form a Claude or Gemini send writes it: this is the walk of a session with a
# transcript file, and the line of its send carries the "@" (`files.reference`). The search takes the question of such
# a message beside the name of the file; its path and its ID are no text to find.
FILE_ID = "b" * 32
ID_PART = FILE_ID[:16]
NAME = "Kite notes.md"
QUESTION = "Read this and say what it holds"
PATH = f"/invented/pictures/files/{FILE_ID}/{NAME}"
LINE = f'Attached file: "@{PATH}" (sent from the chat)'


def stamp(seconds_ago):
    """The time of a record, `seconds_ago` before now, in the form a provider writes it."""
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds_ago)).isoformat()


def claude_message(body, seconds_ago, number, role="assistant"):
    """One Claude record of a message; `number` is the UUID that its step is."""
    return {"type": role, "timestamp": stamp(seconds_ago), "uuid": str(UUID(int=number)),
            "message": {"role": role, "content": [{"type": "text", "text": body}]}}


def claude_tool(seconds_ago, body):
    """One Claude record of a tool call whose input holds `body`."""
    return {"type": "assistant", "timestamp": stamp(seconds_ago),
            "message": {"role": "assistant",
                        "content": [{"type": "tool_use", "id": "call-1", "name": "Read",
                                     "input": {"file_path": body}}]}}


def write(path, records):
    """One record per line, as the providers write them."""
    path.write_bytes(b"".join(json.dumps(record).encode() + b"\n" for record in records))


def mixed(count=COUNT, worded=(), seconds=10):
    """`count` records, a message on an even place and a tool call on an odd one, each with its own time.

    The records of `worded` hold the query; the first of the list is the oldest and the last the newest.
    """
    records = []
    for number in range(count):
        ago = (count - 1 - number) * seconds  # the newest record is the newest in time
        if number % 2:
            records.append(claude_tool(ago, f"file-{number}.txt"))
        else:
            body = f"the {WORD} is here" if number in worded else f"an ordinary message {number}"
            records.append(claude_message(body, ago, number))
    return records


def messages(count):
    """`count` records of one message each that holds the query, the first of them the oldest."""
    return [claude_message(f"the {WORD} is here, number {number}", (count - 1 - number) * 5, number)
            for number in range(count)]


class SearchTranscriptCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve()
        self.path = self.folder / "conversation.jsonl"

    def session(self, provider="claude", **config):
        return Session({"id": "a", "label": "A", "provider": provider, "transcript": str(self.path), **config})

    def search(self, session, text=WORD, deadline=None):
        return search.search_transcript(session, Query(text),
                                        time.monotonic() + 60 if deadline is None else deadline)

    def view(self, session):
        """The view of the newest read, which a page of history must be asked for."""
        return json.loads(session.snapshot())["generation"]

    def holds(self, session, view, hit):
        """True when the newest page, the page at `hit.at`, or the one before it shows this event."""
        if hit.id in [event["id"] for event in json.loads(session.snapshot())["events"]]:
            return True
        page = session.adapter.earlier_page(view, hit.at)
        for _ in range(2):
            if hit.id in [event["id"] for event in page["events"]]:
                return True
            if page["earlier"] is None:
                break
            page = session.adapter.earlier_page(view, page["earlier"])
        return False


class TranscriptFileTests(unittest.TestCase):
    def test_the_shared_opening_makes_its_checks_and_the_id_of_a_row_is_the_one_of_the_page(self):
        self.assertEqual(HISTORY_SECONDS, 7 * 86400)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "conversation.jsonl"
            path.write_text("{}\n")
            source, info = open_transcript(path, None)
            with source:
                self.assertEqual(info.st_size, 3)
                self.assertEqual(event_id(info, "step", 2), f"{info.st_ino}:step:2")
                self.assertEqual(event_id(info, "step"), f"{info.st_ino}:step:0")
            # A pipe opens and is then refused as no regular file, and one that is gone is refused by the open.
            pipe = path.with_name("pipe.jsonl")
            os.mkfifo(pipe)
            with self.assertRaises(ValueError):
                open_transcript(pipe, None)
            with self.assertRaises(OSError):
                open_transcript(path.with_name("gone.jsonl"), None)
            # A folder never reaches the checks: the open itself refuses it, as the page's own opening did.
            with self.assertRaises(OSError):
                open_transcript(Path(folder), None)
            # Another account's transcript is refused, and the one of this account is not.
            with self.assertRaises(ValueError):
                open_transcript(path, os.getuid() + 1)
            source, own = open_transcript(path, os.getuid())
            with source:
                self.assertEqual(own.st_uid, os.getuid())


class HitPageTests(SearchTranscriptCase):
    def test_the_hits_are_newest_first_and_a_page_of_history_holds_each_of_them(self):
        worded = (0, 150, 298)  # the oldest record, a middle one and the newest message
        write(self.path, mixed(worded=worded))
        session = self.session()
        hits, complete = self.search(session)
        self.assertTrue(complete)
        self.assertEqual([hit.id for hit in hits],
                         [f"{self.path.stat().st_ino}:{UUID(int=number)}:0" for number in reversed(worded)])
        self.assertEqual([hit.role for hit in hits], ["assistant"] * 3)
        self.assertIsInstance(hits[0], Hit)
        # Fewer than AFTER_LINES records come after the newest hit, so its `at` is the end of the file.
        self.assertEqual(hits[0].at, str(self.path.stat().st_size))
        # One read of the session serves every page below: the adapter keeps its view while the generation is the
        # same, and a stale one would be refused instead of failing these assertions.
        view = self.view(session)
        for hit in hits:
            with self.subTest(hit=hit.id):
                self.assertTrue(self.holds(session, view, hit), "No page of history holds this hit")
        # The page of the middle hit ends AFTER_LINES records after the hit, so it holds the messages that came
        # after it and not the newest ones of the file.
        middle = hits[1]
        events = session.adapter.earlier_page(view, middle.at)["events"]
        self.assertIn(middle.id, [event["id"] for event in events])
        self.assertTrue([event for event in events if event.get("timestamp", 0) > middle.timestamp],
                        "No message came after the hit on its page")
        newest = f"{self.path.stat().st_ino}:{UUID(int=298)}:0"
        self.assertNotIn(newest, [event["id"] for event in events])

    def test_the_place_of_the_row_in_its_record_is_in_its_id(self):
        """A message that is the second row of its record, after a tool result."""
        write(self.path, [{"type": "user", "timestamp": stamp(5), "uuid": str(UUID(int=7)),
                           "message": {"role": "user", "content": [
                               {"type": "tool_result", "tool_use_id": "call-1", "content": "an ordinary result"},
                               {"type": "text", "text": f"the {WORD} is here"}]}}])
        hits, complete = self.search(self.session())
        self.assertEqual([hit.id for hit in hits], [f"{self.path.stat().st_ino}:{UUID(int=7)}:1"])
        self.assertEqual([hit.preview.match for hit in hits], [WORD])
        self.assertTrue(complete)

    def test_a_record_written_twice_gives_one_hit(self):
        """Claude can write a message twice: the two records share one event ID, and the answer holds it once."""
        record = claude_message(f"the {WORD} is here", 10, 0)
        write(self.path, [record, record])
        hits, complete = self.search(self.session())
        self.assertEqual([hit.id for hit in hits], [f"{self.path.stat().st_ino}:{UUID(int=0)}:0"])
        self.assertTrue(complete)

    def test_the_hits_of_one_record_come_newest_first(self):
        """Two text blocks of one record both hold the query: the place of the last one comes first."""
        write(self.path, [{"type": "assistant", "timestamp": stamp(10), "uuid": str(UUID(int=3)),
                           "message": {"role": "assistant", "content": [
                               {"type": "text", "text": f"a {WORD} in the first block"},
                               {"type": "text", "text": f"the {WORD} is in the last block"}]}}])
        hits, complete = self.search(self.session())
        self.assertEqual([hit.id for hit in hits],
                         [f"{self.path.stat().st_ino}:{UUID(int=3)}:1", f"{self.path.stat().st_ino}:{UUID(int=3)}:0"])
        self.assertTrue(complete)

    def test_a_hit_near_a_transcript_that_is_still_being_written(self):
        """The last line has no newline yet, so the newest record of the walk ends below the end of the file."""
        self.path.write_bytes(json.dumps(claude_message(f"the {WORD} is here", 10, 0)).encode() + b"\n"
                              + json.dumps(claude_message("a reply without the word", 5, 1)).encode() + b"\n"
                              + b'{"type": "assistant", "time')
        session = self.session()
        hits, complete = self.search(session)
        self.assertEqual([hit.id for hit in hits], [f"{self.path.stat().st_ino}:{UUID(int=0)}:0"])
        self.assertTrue(complete)
        # Fewer than AFTER_LINES records come after the hit, so its `at` is the place of the newest record walked,
        # which is a byte after a newline and a position a page of history takes.
        events = session.adapter.earlier_page(self.view(session), hits[0].at)["events"]
        self.assertIn(hits[0].id, [event["id"] for event in events])


class NotFoundTests(SearchTranscriptCase):
    def test_a_tool_a_hidden_record_a_peer_message_and_a_notice_are_never_found(self):
        held = f"the {WORD} is here"
        cases = (
            ("the text of a tool", claude_tool(30, held)),
            ("a hidden record", {"type": "user", "timestamp": stamp(20), "isMeta": True,
                                 "message": {"role": "user", "content": [{"type": "text", "text": held}]}}),
            ("a peer message", {"type": "user", "timestamp": stamp(10), "origin": {"kind": "peer"},
                                "message": {"role": "user", "content": [{"type": "text", "text": held}]}}),
            ("a notice", {"type": "user", "timestamp": stamp(5),
                          "message": {"role": "user",
                                      "content": [{"type": "text", "text": f"<bash-stdout>{held}</bash-stdout>"}]}}),
        )
        for name, record in cases:
            with self.subTest(not_shown=name):
                write(self.path, [record])
                hits, complete = self.search(self.session())
                self.assertEqual(hits, [])
                self.assertTrue(complete)

    def test_the_case_of_the_text_does_not_matter(self):
        write(self.path, [claude_message("a needle in the room", 10, 0),
                          claude_message("A NEEDLE in the hall", 5, 1)])
        hits, complete = self.search(self.session(), "NeEdLe")
        self.assertEqual([hit.preview.match for hit in hits], ["NEEDLE", "needle"])
        self.assertTrue(complete)

    def test_a_gemini_session_is_searched_by_its_steps(self):
        write(self.path, [
            {"step_index": 0, "created_at": stamp(20), "source": "USER_EXPLICIT", "type": "USER_INPUT",
             "content": f"the {WORD} is here"},
            {"step_index": 1, "created_at": stamp(10), "source": "MODEL", "type": "PLANNER_RESPONSE",
             "content": "a reply without the word"},
            {"step_index": 2, "created_at": stamp(5), "source": "MODEL", "type": "GENERIC", "status": "DONE",
             "content": f"Created At: an hour ago\nCompleted At: now\nthe {WORD} is here"},
        ])
        hits, complete = self.search(self.session("gemini"))
        self.assertEqual([hit.id for hit in hits], [f"{self.path.stat().st_ino}:0:0"])
        self.assertEqual([hit.role for hit in hits], ["user"])
        self.assertEqual(hits[0].at, str(self.path.stat().st_size))
        self.assertTrue(complete)


class FileNameTests(SearchTranscriptCase):
    def test_a_file_is_found_by_its_name_and_never_by_its_path(self):
        """(what the message holds, the query, the places of the rows of its record that give a hit). A message that
        names a file is searched as its question beside the name of the file: the path and the ID are no text to find,
        and no preview holds a path."""
        cases = (
            ("a word of the question", f"{QUESTION}\n\n{LINE}", "holds", [0]),
            ("the name of the file", f"{QUESTION}\n\n{LINE}", "notes.md", [0]),
            ("a part of the path", f"{QUESTION}\n\n{LINE}", "pictures", []),
            ("a part of the ID", f"{QUESTION}\n\n{LINE}", ID_PART, []),
            ("a name with no question", LINE, "notes.md", [0]),
        )
        for what, body, query, found in cases:
            with self.subTest(message=what):
                write(self.path, [claude_message(body, 10, 0, role="user")])
                hits, complete = self.search(self.session(), query)
                self.assertEqual([hit.id for hit in hits],
                                 [f"{self.path.stat().st_ino}:{UUID(int=0)}:{place}" for place in found])
                self.assertTrue(complete)
                for hit in hits:
                    self.assertNotIn("/", "".join(hit.preview), "A path stands in the preview of a hit")


class WeekTests(SearchTranscriptCase):
    def test_a_shown_message_is_found_at_any_age_and_the_walk_says_when_it_ended_at_the_seven_days(self):
        """(the walk, its records, the numbers of the records that a hit comes from, whether all was read)."""
        day = 86400

        def worded(seconds_ago, number):
            return claude_message(f"the {WORD} is here", seconds_ago, number)

        def ordinary(count, seconds_ago, first):
            return [claude_message(f"an ordinary message {number}", seconds_ago + count - number, first + number)
                    for number in range(count)]

        split = {"type": "assistant", "timestamp": stamp(9 * day), "uuid": str(UUID(int=0)),
                 "message": {"role": "assistant", "content": [
                     {"type": "text", "text": f"the {WORD} is here"},
                     {"type": "text", "text": "an ordinary message"}]}}
        untimed = {"type": "assistant", "uuid": str(UUID(int=0)),
                   "message": {"role": "assistant", "content": [{"type": "text", "text": f"the {WORD} is here"}]}}
        snapshot_note = {"type": "file-history-snapshot", "messageId": "m0"}

        cases = (
            ("all shown messages are old", [worded(9 * day, 0), *ordinary(1, 8 * day, 1)], [0], True),
            ("an old and a young message are shown", [worded(8 * day, 0), worded(60, 1)], [1, 0], True),
            ("an old record below a full view", [worded(9 * day, 0), *ordinary(MAX_EVENTS, 60, 1)], [], WEEK),
            ("an ordinary old record below young history",
             [*ordinary(1, 9 * day, 0), worded(5 * 3600, 1), *ordinary(MAX_EVENTS, 5 * 3600, 2)], [1], WEEK),
            ("a cutoff before a metadata line with a newer timestamp",
             [{**snapshot_note, "timestamp": stamp(60)}, *ordinary(1, 9 * day, 0),
              worded(5 * 3600, 1), *ordinary(MAX_EVENTS, 5 * 3600, 2)], [1], WEEK),
            ("a full view of old messages", [worded(10 * day, 0), worded(9 * day, 1),
                                             *ordinary(MAX_EVENTS - 1, 8 * day, 2)], [1], WEEK),
            ("an unshown old block in a split record", [split, *ordinary(MAX_EVENTS - 1, 8 * day, 1)], [], WEEK),
            ("a metadata line before old shown messages", [snapshot_note, worded(9 * day, 1), *ordinary(1, 8 * day, 2)],
             [1], True),
            ("a shown message with no timestamp", [untimed, *ordinary(1, 60, 1)], [0], True),
            ("a short young chat", [worded(60, 0), *ordinary(1, 30, 1)], [0], True),
        )
        for name, records, found, whole in cases:
            with self.subTest(walk=name):
                write(self.path, records)
                session = self.session()
                hits, complete = self.search(session)
                self.assertEqual([hit.id.split(":")[1] for hit in hits], [str(UUID(int=number)) for number in found])
                self.assertEqual(complete, whole)
                view = self.view(session)
                for hit in hits:
                    self.assertTrue(self.holds(session, view, hit), "No page of history holds this hit")

    def test_a_long_old_file_is_not_read_to_its_start(self):
        """Every record of the file is older than the seven days and holds no query, so only the time of the first
        line of each MAX_TAIL bytes ends the walk, at the oldest record that the view shows."""
        records = []
        for number in range(400):
            row = claude_message(f"an ordinary message {number}", 8 * 86400 + number, number)
            row["padding"] = ""
            row["padding"] = "x" * (4096 - len(json.dumps(row)))
            records.append(row)
        write(self.path, records)
        self.assertGreater(self.path.stat().st_size, 2 * MAX_TAIL, "The file is short enough to read in one block")
        session = self.session()
        # The first read of the session parses the newest page; the walk below is what this counts.
        self.assertIsNotNone(self.view(session))
        blocks, counted = [], []
        read, timed = ReadBefore.read, search.recorded_time

        def block(adapter, source, start, end):
            blocks.append(end - start)
            return read(adapter, source, start, end)

        def record_time(value):
            counted.append(value)
            return timed(value)

        with patch.object(ReadBefore, "read", block), patch.object(search, "recorded_time", record_time):
            hits, complete = search.search_transcript(session, Query(WORD), time.monotonic() + 60)
        self.assertEqual(hits, [])
        self.assertEqual(complete, WEEK)
        self.assertLessEqual(len(blocks), 2, "The walk read the long old file to its start")
        self.assertTrue(counted, "The walk read no line of the file for its time")
        self.assertLessEqual(len(counted), 2, "The walk read a record for every line of the file")


class WalkTests(SearchTranscriptCase):
    def test_the_walk_stops_at_the_deadline_and_at_max_hits_and_says_what_is_left(self):
        """(the walk, the deadline, how many hits, whether all was read)."""
        cases = (
            ("a deadline that passed", messages(10), -1, 1, False),
            ("max hits with no record left", messages(MAX_HITS), None, MAX_HITS, True),
            ("max hits with one record left", messages(MAX_HITS + 1), None, MAX_HITS, False),
        )
        for name, records, deadline, count, whole in cases:
            with self.subTest(walk=name):
                write(self.path, records)
                session = self.session()
                limit = time.monotonic() + (60 if deadline is None else deadline)
                hits, complete = search.search_transcript(session, Query(WORD), limit)
                self.assertEqual(len(hits), count)
                self.assertEqual(complete, whole)

    def test_a_walk_that_used_up_its_scan_budget_is_not_whole(self):
        write(self.path, mixed(worded=(0, 150, 298)))
        session = self.session()
        with patch.object(search, "MAX_SCAN", 512):
            hits, complete = self.search(session)
        self.assertFalse(complete)
        self.assertLess(len(hits), MAX_HITS)

    def test_a_conversation_with_no_file_yet_has_nothing_to_search(self):
        session = Session({"id": "a", "label": "A", "provider": "claude",
                           "transcript": str(self.folder / "not-written.jsonl"),
                           "owner_process": {"pid": os.getpid(), "start_ticks": process_start(os.getpid())}})
        hits, complete = search.search_transcript(session, Query(WORD), time.monotonic() + 60)
        self.assertEqual((hits, complete), ([], True))


class LockTests(SearchTranscriptCase):
    def test_the_lock_is_free_while_the_lines_are_read(self):
        """A query that takes the lock of the session from another thread while the walk reads its lines."""
        # Every message of the file holds the query, so the walk looks at ten of them: the others hold no needle and
        # cost no read of the query at all.
        write(self.path, mixed(count=20, worded=tuple(range(0, 20, 2))))
        session = self.session()
        taken = []

        class WatchQuery:
            def may_match(self, line):
                return query.may_match(line)

            def find(self, text):
                holder = threading.Thread(target=self.take, daemon=True)
                holder.start()
                holder.join(5)
                return query.find(text)

            def take(self):
                with session.lock:
                    taken.append(True)

        query = Query(WORD)
        hits, complete = search.search_transcript(session, WatchQuery(), time.monotonic() + 60)
        self.assertEqual([hit.id for hit in hits],
                         [f"{self.path.stat().st_ino}:{UUID(int=n)}:0" for n in range(18, -1, -2)])
        self.assertTrue(complete)
        self.assertEqual(len(taken), 10, "Another thread could not take the lock while the walk ran")


class RefusalTests(SearchTranscriptCase):
    def test_a_transcript_that_changed_is_refused(self):
        """(the change, how it is made, the error). The first search of each row pins the transcript."""
        def link():
            os.unlink(self.path)
            os.symlink(self.path.with_name("conversation.old"), self.path)

        def another_file():
            other = self.folder / "other.jsonl"
            write(other, mixed(worded=(0,)))
            os.replace(other, self.path)

        cases = (("another file in its place", another_file, ValueError),
                 ("a link in its place", link, OSError))
        for name, change, error in cases:
            with self.subTest(change=name):
                write(self.path, mixed(worded=(298,)))
                session = self.session()
                self.assertTrue(self.search(session)[0])
                change()
                with self.assertRaises(error):
                    self.search(session)

    def test_an_owner_process_that_ended_is_refused(self):
        write(self.path, mixed(worded=(298,)))
        session = self.session(owner_process={"pid": 2 ** 31 - 1, "start_ticks": 1})
        with self.assertRaises(ValueError):
            self.search(session)

    def test_a_file_that_is_gone_is_refused(self):
        write(self.path, mixed(worded=(298,)))
        session = self.session()
        self.assertTrue(self.search(session)[0])
        self.path.unlink()
        with self.assertRaises(OSError):
            self.search(session)


if __name__ == "__main__":
    unittest.main()
