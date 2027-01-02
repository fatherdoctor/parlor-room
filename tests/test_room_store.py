"""The room's database files, messages, pages and pruning, in a temporary folder.

All rooms, members and messages are invented. The records of the rooms are small ones of this file: the store reads
only `id`, `database` and `kind`.
"""

import ast
import dataclasses
import os
import stat
import tempfile
import threading
import unittest
from collections import namedtuple
from contextlib import ExitStack
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room import room
from parlor_room.messages import MAX_MESSAGE
from parlor_room.room import members, store
from parlor_room.room.pipeline import Message, PostContext, Refusal, Stored
from parlor_room.site_config import RoomMember

ROOT = Path(__file__).resolve().parents[1]
NOW = 1797724800.0
DAY = 24 * 3600

Room = namedtuple("Room", "id database kind")


def operator(number=1, body="Hello.", **fields):
    return Message("operator", "operator", f"{number:032x}", body, **fields)


def agent(number=1, body="Reviewed.", **fields):
    return Message("claude-a", "agent", f"{number:032x}", body, **fields)


class StoreCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name) / "rooms"
        self.path = self.folder / "desk.sqlite3"
        self.now = NOW
        clock = patch.object(store, "CLOCK", lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        # The small records of this file have no members. The test of the mentions gives its own roster.
        roster = patch.object(members, "roster", return_value=())
        roster.start()
        self.addCleanup(roster.stop)
        self.addCleanup(store.configure, ())
        self.start()

    def start(self, *rooms):
        """Configure the rooms, as a start of the server does."""
        store.configure(rooms or (Room("desk", str(self.path), "local"),
                                  Room("lab", str(self.folder / "lab.sqlite3"), "local")))

    def append(self, message, room_id="desk"):
        with store.transaction(room_id) as tx:
            return store.append(tx, message)

    def get(self, seq, room_id="desk"):
        with store.transaction(room_id) as tx:
            return store.get(tx, seq)

    def seqs(self, room_id="desk"):
        with store.transaction(room_id) as tx:
            return [row["seq"] for row in store.latest(tx, 10_000)]

    def generation(self):
        with store.transaction("desk") as tx:
            return store.summary(tx)["room_generation"]

    def assert_refused(self, code, error, room_id="desk", cause=None):
        """The transaction does not open."""
        with self.assertRaises(Refusal) as caught:
            with store.transaction(room_id):
                self.fail("the transaction opened")
        self.assertEqual((caught.exception.code, caught.exception.error), (code, error))
        if cause:
            self.assertIn(cause, str(caught.exception.__cause__))


class FileTests(StoreCase):
    def test_only_the_store_imports_sqlite3(self):
        found = []
        for path in (ROOT / "parlor_room").rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                names = ([alias.name for alias in node.names] if isinstance(node, ast.Import)
                         else [node.module or ""] if isinstance(node, ast.ImportFrom) else [])
                if any(name.split(".")[0] == "sqlite3" for name in names):
                    found.append(path.name)
        self.assertEqual(found, ["store.py"])

    def test_an_unknown_room_is_refused(self):
        for room_id in ("attic", "", None, ["desk"]):
            with self.subTest(room_id=room_id):
                self.assert_refused(404, "unknown_room", room_id)
        self.assertFalse(self.folder.exists())

    def test_a_new_file_and_its_folder_are_private(self):
        self.append(operator())
        self.assertEqual(stat.S_IMODE(self.folder.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)

    def test_a_link_is_refused(self):
        self.append(operator())
        target = self.path.rename(self.folder / "elsewhere.sqlite3")
        self.path.symlink_to(target)
        self.assert_refused(503, "policy_unavailable", cause="link")
        # A link to nothing does not create its target.
        self.path.unlink()
        self.path.symlink_to(self.folder / "missing.sqlite3")
        self.assert_refused(503, "policy_unavailable", cause="link")
        self.assertFalse((self.folder / "missing.sqlite3").exists())

    def test_a_file_that_other_accounts_can_read_is_refused(self):
        self.append(operator())
        for mode in (0o640, 0o604, 0o620):
            with self.subTest(mode=oct(mode)):
                self.path.chmod(mode)
                self.assert_refused(503, "policy_unavailable", cause="database file is open")
        self.path.chmod(0o600)
        self.assertEqual(self.seqs(), [1])

    def test_a_file_of_another_owner_is_refused(self):
        self.append(operator())
        info = SimpleNamespace(st_mode=stat.S_IFREG | 0o600, st_uid=os.geteuid() + 1)
        with patch.object(store.os, "lstat", return_value=info):
            self.assert_refused(503, "policy_unavailable", cause="database file belongs to another account")

    def test_an_open_folder_is_refused(self):
        self.folder.mkdir()
        self.folder.chmod(0o755)
        self.assert_refused(503, "policy_unavailable", cause="folder is open")
        self.assertFalse(self.path.exists())

    def test_a_file_that_is_no_database_is_refused(self):
        self.folder.mkdir(mode=0o700)
        self.path.write_text("Not a database. " * 100)
        self.path.chmod(0o600)
        self.assert_refused(503, "policy_unavailable")
        self.assertTrue(self.path.read_text().startswith("Not a database."))

    def test_a_file_with_another_room_id_is_refused(self):
        self.append(operator())
        self.start(Room("attic", str(self.path), "local"))
        self.assert_refused(503, "policy_unavailable", "attic", cause="another room")
        self.start()
        self.assertEqual(self.seqs(), [1])

    def test_a_database_that_is_no_room_is_refused(self):
        with store.transaction("desk") as tx:
            tx.execute("DROP TABLE room_meta")
        self.assert_refused(503, "policy_unavailable", cause="another room")

    def test_two_rooms_never_see_each_others_rows(self):
        self.append(operator(body="For the desk."))
        self.append(operator(body="For the lab."), "lab")
        self.append(operator(2), "lab")
        self.assertEqual((self.get(1)["body"], self.get(1, "lab")["body"]), ("For the desk.", "For the lab."))
        self.assertEqual((self.seqs(), self.seqs("lab")), ([1], [1, 2]))


class TransactionTests(StoreCase):
    def test_the_transaction_holds_its_room_and_one_time(self):
        with store.transaction("desk") as tx:
            self.now += 5
            self.assertEqual((tx.room.id, tx.now), ("desk", NOW))

    def test_an_error_rolls_everything_back(self):
        self.append(operator())
        with self.assertRaises(RuntimeError):
            with store.transaction("desk") as tx:
                store.append(tx, operator(2))
                raise RuntimeError("invented")
        self.assertEqual(self.seqs(), [1])

    def test_a_first_transaction_that_fails_leaves_a_file_that_still_works(self):
        with self.assertRaises(RuntimeError):
            with store.transaction("desk"):
                raise RuntimeError("invented")
        self.assertEqual(self.append(operator()).seq, 1)

    def test_a_transaction_that_already_ended_is_not_reported_as_stored(self):
        self.append(operator())
        with self.assertRaises(Refusal) as caught:
            with store.transaction("desk") as tx:
                store.append(tx, operator(2))
                tx.execute("ROLLBACK")
        self.assertEqual(caught.exception.code, 503)
        self.assertEqual(self.seqs(), [1])

    def test_a_writer_that_waits_too_long_is_refused(self):
        self.append(operator())
        with patch.object(store, "BUSY_SECONDS", 0):
            with store.transaction("desk"):
                self.assert_refused(503, "policy_unavailable")

    def test_two_writers_get_distinct_ordered_numbers(self):
        results, errors = {1: [], 2: []}, []
        barrier = threading.Barrier(2)

        def write(writer):
            try:
                barrier.wait(10)
                for number in range(10):
                    results[writer].append(self.append(operator(writer * 100 + number)).seq)
            except Exception as error:
                errors.append(error)

        # The file does not exist yet, so the two also race to create it.
        with patch.object(store, "BUSY_SECONDS", 60):
            threads = [threading.Thread(target=write, args=(writer,)) for writer in results]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(120)
        self.assertEqual(errors, [])
        self.assertEqual(sorted(results[1] + results[2]), list(range(1, 21)))
        for seqs in results.values():
            self.assertEqual(seqs, sorted(seqs))
        self.assertEqual(self.seqs(), list(range(1, 21)))


class SchemaTests(StoreCase):
    def test_the_tables_and_the_room_are_written_once(self):
        first = self.generation()
        self.assertRegex(first, r"\A[0-9a-f]{32}\Z")
        with store.transaction("desk") as tx:
            meta = {row["key"]: row["value"] for row in tx.execute("SELECT key, value FROM room_meta")}
            versions = {row["module"]: row["version"] for row in tx.execute("SELECT * FROM schema_versions")}
            columns = {table: [row["name"] for row in tx.execute(f"PRAGMA table_info({table})")]
                       for table in ("messages", "rate_buckets")}
        self.assertEqual(meta, {"room_id": "desk", "room_generation": first})
        self.assertEqual((versions["store"], versions["rate"]), (1, 1))
        self.assertEqual(set(columns["messages"]), {
            "seq", "msg_id", "sender_id", "sender_role", "client_msg_id", "kind", "body", "mentions", "trigger_id",
            "created_at", "standing", "outcome", "outcome_key", "for_seq", "ref_kind", "ref_id"})
        self.assertEqual(columns["rate_buckets"], ["bucket", "action_id", "at"])
        # A restart keeps the generation; a new file has a new one.
        self.start()
        self.assertEqual(self.generation(), first)
        self.path.unlink()
        self.assertNotEqual(self.generation(), first)

    def test_every_module_creates_its_tables_in_order_at_the_first_transaction(self):
        called, expected = [], []
        with ExitStack() as stack:
            for name in room.MODULES:
                module = import_module(f"parlor_room.room.{name}")
                if name != "store" and hasattr(module, "ensure_schema"):
                    expected.append(name)
                    stack.enter_context(patch.object(module, "ensure_schema",
                                                     lambda tx, name=name: called.append(name)))
            self.append(operator())
            self.append(operator(2))
            self.assertEqual(called, expected)
            # A new version of a module gets its turn after a restart, in a file that exists.
            self.start()
            self.seqs()
            self.assertEqual(called, expected * 2)
        self.assertIn("rate", expected)


class OlderFileTests(StoreCase):
    """A room file that an older release wrote keeps its own `messages` table, and `CREATE TABLE IF NOT EXISTS` does
    not change it. The store gives it the columns that this release reads, so the room runs on that file; a file that
    has lost a column that every row must hold cannot be changed in place, and the room refuses, with the name of that
    column in the cause."""

    # The columns of `messages` that an older file may not hold, and the ones that every row must hold.
    ADDED = ("trigger_id", "standing", "outcome", "outcome_key", "for_seq", "ref_kind", "ref_id")
    REQUIRED = ("seq", "msg_id", "sender_id", "sender_role", "client_msg_id", "kind", "body", "mentions", "created_at")
    # What a message written after the upgrade holds in each of the columns that can arrive.
    FILLED = {"trigger_id": "d" * 32, "standing": "local", "outcome": "uncertain",
              "outcome_key": "k-" + "ca" * 16, "for_seq": 1, "ref_kind": "mail", "ref_id": "t-1"}

    def older(self, *lacking):
        """The file of an older release: one row that it wrote, then the columns of its `messages` table that it does
        not hold, and a second server on the same file, which checks the tables again."""
        self.path.unlink(missing_ok=True)
        with store.transaction("desk") as tx:
            stored = store.append(tx, operator(body="From the older release."))
            for name in self.REQUIRED + self.ADDED:
                if name in lacking:
                    tx.execute(f"ALTER TABLE messages DROP COLUMN {name}")
        self.start()
        return stored

    def test_an_older_room_file_gets_the_columns_this_release_reads(self):
        for lacking in (("outcome",), ("outcome_key",), ("outcome", "outcome_key", "for_seq"), self.ADDED):
            with self.subTest(lacking=lacking):
                stored = self.older(*lacking)
                # The row of the older release is still there, and the columns that arrived hold nothing in it.
                row = self.get(stored.seq)
                self.assertEqual((row["body"], {name: row[name] for name in lacking}),
                                 ("From the older release.", dict.fromkeys(lacking)))
                # A message written now fills the columns that arrived, and reads back as it was written.
                filled = {name: self.FILLED[name] for name in lacking}
                written = self.append(agent(2, **filled))
                self.assertEqual({name: self.get(written.seq)[name] for name in lacking}, filled)
        # A file that has lost a column that every row must hold cannot be changed in place.
        self.older("mentions")
        self.assert_refused(503, "policy_unavailable", cause="mentions")


class MessageTests(StoreCase):
    def refused(self, message):
        with self.assertRaises(Refusal) as caught:
            self.append(message)
        self.assertEqual((caught.exception.code, caught.exception.error), (422, "invalid_message"))

    def test_a_message_is_stored_with_its_columns(self):
        self.now += 0.9
        stored = self.append(agent(7, "On it.", kind="working", trigger_id="d" * 32, for_seq=412, ref_kind="mail",
                                   ref_id="t-4821a", outcome="uncertain", outcome_key="k-" + "ca" * 16))
        self.assertRegex(stored.msg_id, r"\A[0-9a-f]{32}\Z")
        self.assertEqual(self.get(stored.seq), {
            "seq": 1, "msg_id": stored.msg_id, "sender_id": "claude-a", "sender_role": "agent",
            "client_msg_id": f"{7:032x}", "kind": "working", "body": "On it.", "mentions": [],
            "trigger_id": "d" * 32, "created_at": int(NOW), "standing": None, "outcome": "uncertain",
            "outcome_key": "k-" + "ca" * 16, "for_seq": 412, "ref_kind": "mail", "ref_id": "t-4821a"})
        self.assertIsNone(self.get(2))

    def test_a_body_that_the_room_accepts(self):
        for number, body in enumerate(("@claude-a please review", "/plan", "# Title\n\tline", "x" * MAX_MESSAGE)):
            with self.subTest(body=body[:20]):
                self.assertEqual(self.get(self.append(operator(number, body)).seq)["body"], body)

    def test_a_bad_body_is_refused(self):
        for body in ("", " \n\t", "x" * (MAX_MESSAGE + 1), "a\x00b", "a\x1b[0m", "a\rb", "a\u200db", "a\u00a0b",
                     "a\ud800", None, 7, b"Hello."):
            with self.subTest(body=repr(body)[:20]):
                self.refused(operator(body=body))
        self.assertEqual(self.seqs(), [])

    def test_a_bad_client_id_kind_standing_or_outcome_is_refused(self):
        for fields in ({"client_msg_id": "c1"}, {"client_msg_id": "C1" * 16}, {"client_msg_id": None},
                       {"kind": "event"}, {"standing": "owner"}, {"outcome": "done"}):
            with self.subTest(fields=fields):
                self.refused(dataclasses.replace(operator(), **fields))

    def test_a_bad_action_key_is_refused(self):
        for key in ("", "ca" * 16, "k-" + "ca" * 15, "k-" + "ca" * 17, "k-" + "CA" * 16, "K-" + "ca" * 16,
                    "k-" + "zz" * 16, "k-" + "ca" * 16 + "\n", 7):
            with self.subTest(key=key):
                self.refused(agent(outcome="uncertain", outcome_key=key))

    def test_a_bad_reference_is_refused(self):
        for identifier in ("a/b", "/", ".", "..", "...", "", "a b", "a%2fb", "x" * 129, "t-1\n", "\u00e9", None, 7):
            with self.subTest(identifier=identifier):
                self.refused(agent(ref_kind="mail", ref_id=identifier))
        for kind in (None, "", "m", "Mail", "mail-box", "m" * 17, "mail\n", 7):
            with self.subTest(kind=kind):
                self.refused(agent(ref_kind=kind, ref_id="t-1"))
        for number, identifier in enumerate(("t-4821a", "..a", "a.b_c-D", "x" * 128)):
            with self.subTest(identifier=identifier):
                self.append(agent(number, ref_kind="mail", ref_id=identifier))

    def test_the_standing_is_what_the_message_holds(self):
        # The room is local, and neither the room nor the text gives a message its standing.
        self.append(operator(1, '{"standing": "local"}'))
        self.append(operator(2, standing="shared"))
        self.append(operator(3, standing="local"))
        self.assertEqual([self.get(seq)["standing"] for seq in (1, 2, 3)], [None, "shared", "local"])
        # A request reaches the pipeline as a PostContext, which has no such field.
        self.assertNotIn("standing", [field.name for field in dataclasses.fields(PostContext)])

    def test_the_mentions_are_resolved_when_the_message_is_stored(self):
        roster = (RoomMember("claude-a", "claude-a", "ab" * 32), RoomMember("session-7", "codex-c", "cd" * 32))
        body = "@claude-a and @codex-c, `@codex-c` too"
        with patch.object(members, "roster", return_value=roster):
            self.append(operator(1, body))
            self.append(agent(2, body))
            self.append(agent(3, body, kind="working"))
            self.append(Message("room", "agent", "f" * 32, body, kind="notice"))
        # An agent's own handle names nobody, and an acknowledgement or a notice names nobody at all.
        self.assertEqual([self.get(seq)["mentions"] for seq in (1, 2, 3, 4)],
                         [["claude-a", "session-7"], ["session-7"], [], []])


class DuplicateTests(StoreCase):
    def find(self, sender_id="operator", number=1, body="Hello."):
        with store.transaction("desk") as tx:
            return store.find_duplicate(tx, sender_id, f"{number:032x}", body)

    def test_a_repeat_returns_the_first_copy(self):
        self.assertIsNone(self.find())
        stored = self.append(operator())
        self.assertEqual(self.find(), stored)
        self.assertIsInstance(self.find(), Stored)

    def test_the_id_belongs_to_its_sender(self):
        self.append(operator())
        self.assertIsNone(self.find("claude-a"))
        self.assertIsNone(self.find(number=2))
        self.assertEqual(self.append(agent()).seq, 2)

    def test_a_changed_body_is_refused(self):
        self.append(operator())
        with self.assertRaises(Refusal) as caught:
            self.find(body="Hello. ")
        self.assertEqual((caught.exception.code, caught.exception.error), (409, "trigger_consumed"))


class PageTests(StoreCase):
    def setUp(self):
        super().setUp()
        with store.transaction("desk") as tx:
            for number in range(1, 101):
                store.append(tx, operator(number, f"Message {number}."))

    def test_a_page_is_the_newest_below_its_cursor_in_order(self):
        with store.transaction("desk") as tx:
            self.assertEqual([row["seq"] for row in store.page(tx, 50, 3)], [47, 48, 49])
            self.assertEqual([row["seq"] for row in store.page(tx, 3, 10)], [1, 2])
            self.assertEqual(store.page(tx, 1, 10), [])
            self.assertEqual([row["seq"] for row in store.latest(tx, 2)], [99, 100])
            self.assertEqual((store.page(tx, 50, 0), store.latest(tx, -1)), ([], []))
            self.assertEqual(store.latest(tx, 1), [store.get(tx, 100)])

    def test_the_summary_holds_the_newest_80_and_the_cursor(self):
        with store.transaction("desk") as tx:
            summary = store.summary(tx)
            older = store.page(tx, summary["earlier"], 100)
        self.assertEqual(sorted(summary), ["earlier", "messages", "room_generation"])
        self.assertEqual([event["seq"] for event in summary["messages"]], list(range(21, 101)))
        self.assertEqual([row["seq"] for row in older], list(range(1, 21)))

    def test_the_summary_of_a_short_room_has_no_cursor(self):
        with store.transaction("lab") as tx:
            self.assertEqual((store.summary(tx)["messages"], store.summary(tx)["earlier"]), ([], None))
            stored = [
                store.append(tx, operator(1, standing="local")),
                store.append(tx, agent(2, "On it.", kind="working", for_seq=1)),
                store.append(tx, agent(3, ref_kind="mail", ref_id="t-1", outcome="uncertain",
                                       outcome_key="k-" + "ca" * 16)),
                store.append(tx, Message("room", "agent", "f" * 32, "Turn finished.", kind="notice"))]
            summary = store.summary(tx)
        self.assertIsNone(summary["earlier"])
        time = int(NOW)
        self.assertEqual(summary["messages"], [
            {"id": stored[0].msg_id, "seq": 1, "kind": "message", "role": "user", "text": "Hello.",
             "timestamp": time, "sender_id": "operator", "mentions": [], "client_msg_id": f"{1:032x}",
             "standing": "local"},
            {"id": stored[1].msg_id, "seq": 2, "kind": "working", "role": "assistant", "text": "On it.",
             "timestamp": time, "sender_id": "claude-a", "mentions": [], "for_seq": 1},
            {"id": stored[2].msg_id, "seq": 3, "kind": "message", "role": "assistant", "text": "Reviewed.",
             "timestamp": time, "sender_id": "claude-a", "mentions": [], "ref": {"kind": "mail", "id": "t-1"},
             "outcome": {"state": "uncertain", "key": "k-" + "ca" * 16}},
            {"id": stored[3].msg_id, "seq": 4, "kind": "notice", "role": "system", "text": "Turn finished.",
             "timestamp": time, "sender_id": "room", "mentions": []}])


class ReplyLinkTests(StoreCase):
    def test_a_final_message_names_its_ask_while_the_ask_is_stored(self):
        ask = self.append(operator())
        reply = self.append(agent(2, for_seq=ask.seq)).seq
        working = self.append(agent(3, "On it.", kind="working", for_seq=ask.seq)).seq
        old = self.append(agent(4)).seq  # A row from before the link.

        def links():
            """What the page gets: the ID of the ask and the number, for each message."""
            with store.transaction("desk") as tx:
                shown = [store.Row.events(tx, rows) for rows in (store.latest(tx, 10), store.page(tx, old + 1, 10))]
            self.assertEqual(shown[0], shown[1])
            return {event["seq"]: {key: event[key] for key in ("in_reply_to", "for_seq") if key in event}
                    for event in shown[0]}

        self.assertEqual(links(), {ask.seq: {}, reply: {"in_reply_to": ask.msg_id}, working: {"for_seq": ask.seq},
                                   old: {}})
        with store.transaction("desk") as tx:
            tx.execute("DELETE FROM messages WHERE seq = ?", (ask.seq,))
        self.assertEqual(links(), {reply: {}, working: {"for_seq": ask.seq}, old: {}})


class PruneTests(StoreCase):
    def fill(self, first, last):
        with store.transaction("desk") as tx:
            for number in range(first, last + 1):
                store.append(tx, operator(number))

    def prune(self):
        """Prune; return the calls of the other modules and check that the messages were still there."""
        calls = []

        def record(name):
            def prune(tx, below_seq):
                calls.append((name, below_seq))
                self.assertIsNotNone(store.get(tx, self.oldest))
            return prune

        self.oldest = (self.seqs() or [None])[0]
        with ExitStack() as stack:
            for name in ("images", "fanout", "triggers", "wake"):
                stack.enter_context(patch.object(import_module(f"parlor_room.room.{name}"), "prune", record(name)))
            with store.transaction("desk") as tx:
                self.assertIsNone(store.prune(tx))
        return calls

    def assert_order(self, calls, below_seq):
        self.assertEqual(calls, [(name, below_seq) for name in ("images", "fanout", "triggers", "wake")])

    def test_the_newest_2000_stay_however_old(self):
        self.fill(1, 2005)
        self.now += 31 * DAY
        self.assert_order(self.prune(), 6)
        self.assertEqual(self.seqs(), list(range(6, 2006)))

    def test_the_last_30_days_stay_however_many(self):
        self.fill(1, 3)
        self.now += DAY
        self.fill(4, 2005)
        self.now = NOW + 30 * DAY
        self.assert_order(self.prune(), 1)
        self.assertEqual(len(self.seqs()), 2005)
        self.now += 1
        self.assert_order(self.prune(), 4)
        self.assertEqual(self.seqs(), list(range(4, 2006)))

    def test_an_empty_room_prunes_nothing(self):
        self.assertEqual(self.prune(), [])

    def test_a_number_is_not_used_again(self):
        self.fill(1, 3)
        with store.transaction("desk") as tx:
            tx.execute("DELETE FROM messages")
        self.assertEqual(self.append(operator(9)).seq, 4)

    def test_a_message_from_a_clock_that_ran_ahead_grows_old(self):
        self.now = NOW + 1000 * DAY
        self.fill(1, 1)
        self.now = NOW
        with patch.object(store, "KEEP_MESSAGES", 1):
            self.fill(2, 2)
            self.prune()
            self.assertEqual(self.seqs(), [1, 2])
            self.now += 31 * DAY
            self.prune()
        self.assertEqual(self.seqs(), [2])


if __name__ == "__main__":
    unittest.main()
