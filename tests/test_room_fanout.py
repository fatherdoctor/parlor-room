"""The delivery rows, the member feed and `ack`, over the real store in a temporary folder.

The other modules are stand-ins with the tables that section 6 of the room design describes, so these tests hold
while those modules are stubs and after they are built. All members, rooms and messages are invented.
"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from parlor_room.messages import MAX_MESSAGE
from parlor_room.room import cli, fanout, images, members, mentions, mutes, store, triggers, wake
from parlor_room.room.pipeline import Delivery, Message, Principal
from parlor_room.site_config import Profile, RoomConfig, RoomMember

FIXTURES = Path(__file__).resolve().parent / "fixtures"
NOW = 1797724800.0
OPERATOR = Principal("operator", "operator")
IMAGE = {"image_id": "5f" * 16, "type": "image/png", "bytes": 48213, "width": 1280, "height": 720,
         "sha256": "0123456789abcdef" * 4}

ROSTER = (RoomMember("claude-a", "claude-a", "ab" * 32, profile=Profile("Reviewer", "teal")),
          RoomMember(None, "planner-b", "cd" * 32, "/nonexistent/runner.sock", member_id="runner-7", kind="runner"),
          RoomMember("codex-c", "codex-c", "ef" * 32))


def fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class FanoutCase(unittest.TestCase):
    roster = ROSTER
    form = "group"
    tables = True  # the other modules have their tables

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "rooms" / "desk.sqlite3"
        self.active = {member.member_id for member in self.roster}
        self.hidden = set()
        self.described = {}
        self.opened = []  # (member ID, seq), as `triggers.open` got them
        self.count = 0
        nothing = lambda tx: None
        for target, name, value in (
                (store, "CLOCK", lambda: NOW),
                (members, "roster", lambda tx: tx.room.members),
                (members, "active", lambda tx, member_id: member_id in self.active),
                (mutes, "hides", lambda tx, member_id, message: member_id in self.hidden),
                (mentions, "parse", lambda body, roster: [
                    member.member_id for member in roster if "@" + member.handle in body]),
                (images, "describe", lambda tx, seqs: {
                    seq: self.described[seq] for seq in seqs if seq in self.described}),
                (triggers, "open", self.open_trigger),
                (triggers, "ensure_schema", self.trigger_table if self.tables else nothing),
                (wake, "ensure_schema", self.wake_table if self.tables else nothing)):
            stand_in = patch.object(target, name, value)
            stand_in.start()
            self.addCleanup(stand_in.stop)
        self.addCleanup(store.configure, ())
        store.configure((RoomConfig("desk", "Desk", str(path), "/nonexistent/desk.sock", self.roster,
                                    form=self.form),))

    @staticmethod
    def trigger_table(tx):
        tx.execute("CREATE TABLE IF NOT EXISTS reply_triggers (trigger_id TEXT PRIMARY KEY, member_id TEXT,"
                   " trigger_seq INTEGER, source TEXT, state TEXT, reason TEXT, working_at REAL, outcome TEXT,"
                   ' "round" INTEGER DEFAULT 0)')

    @staticmethod
    def wake_table(tx):
        tx.execute("CREATE TABLE IF NOT EXISTS wake_state (trigger_id TEXT PRIMARY KEY, state TEXT, reason TEXT,"
                   " earliest REAL)")

    def open_trigger(self, tx, member_id, trigger_seq, source_sender_id, source="mention"):
        self.opened.append((member_id, trigger_seq))
        if not self.tables:
            return None
        trigger_id = f"{len(self.opened):032x}"
        tx.execute("INSERT INTO reply_triggers (trigger_id, member_id, trigger_seq, source, state)"
                   " VALUES (?, ?, ?, ?, 'open')", (trigger_id, member_id, trigger_seq, source))
        return trigger_id

    def post(self, body="Hello.", sender="operator", **fields):
        """Store and stage one message; return its `Stored` and the deliveries."""
        self.count += 1
        principal = OPERATOR if sender == "operator" else Principal(sender, "agent")
        if sender == "operator":
            fields.setdefault("standing", "local")
        with store.transaction("desk") as tx:
            stored = store.append(tx, Message(sender, principal.role, f"{self.count:032x}", body, **fields))
            return stored, fanout.stage(tx, stored, principal)

    def seq(self, *args, **fields):
        return self.post(*args, **fields)[0].seq

    def read(self, member_id="claude-a", after=None, limit=20):
        with store.transaction("desk") as tx:
            return fanout.feed(tx, member_id, after, limit)

    def ack(self, through, member_id="claude-a"):
        with store.transaction("desk") as tx:
            return fanout.ack(tx, member_id, through)

    def execute(self, sql, params=()):
        with store.transaction("desk") as tx:
            return [tuple(row) for row in tx.execute(sql, params)]

    def states(self, member_id="claude-a"):
        return dict(self.execute("SELECT seq, state FROM deliveries WHERE member_id = ? ORDER BY seq", (member_id,)))

    def set_trigger(self, **fields):
        for name, value in fields.items():
            self.execute(f"UPDATE reply_triggers SET {name} = ?", (value,))

    def set_wake(self, state, reason=None, earliest=None):
        self.execute("INSERT OR REPLACE INTO wake_state VALUES (?, ?, ?, ?)", (f"{1:032x}", state, reason, earliest))

    @staticmethod
    def seqs(items):
        return [item["seq"] for item in items]


class StageTests(FanoutCase):
    def test_the_module_is_built(self):
        self.assertIs(fanout.BUILT, True)

    def test_every_other_member_gets_one_row_an_offline_one_too(self):
        self.active.discard("codex-c")
        stored, deliveries = self.post("@claude-a and @codex-c please look")
        self.assertEqual(deliveries, [Delivery("claude-a", "staged", mentioned=True), Delivery("runner-7", "staged"),
                                      Delivery("codex-c", "staged", offline=True, mentioned=True)])
        self.assertEqual(self.execute("SELECT seq, member_id, state, offline FROM deliveries ORDER BY rowid"),
                         [(1, "claude-a", "staged", 0), (1, "runner-7", "staged", 0), (1, "codex-c", "staged", 1)])
        # The offline member is named and asked nothing.
        self.assertEqual(self.opened, [("claude-a", stored.seq)])

    def test_an_agent_gets_no_row_of_its_own_message_and_opens_nothing(self):
        _, deliveries = self.post("@planner-b your turn", sender="claude-a")
        self.assertEqual(deliveries, [Delivery("runner-7", "staged", mentioned=True), Delivery("codex-c", "staged")])
        self.assertEqual(self.opened, [])

    def test_a_muted_member_gets_a_suppressed_row_and_no_trigger(self):
        self.hidden.add("claude-a")
        _, deliveries = self.post("@claude-a please look")
        self.assertEqual(deliveries[0], Delivery("claude-a", "suppressed", mentioned=True))
        self.assertEqual(self.opened, [])

    def test_an_unclear_mute_hides_the_message(self):
        with patch.object(mutes, "hides", return_value=None):
            _, deliveries = self.post("@claude-a please look")
        self.assertEqual({delivery.state for delivery in deliveries}, {"suppressed"})
        self.assertEqual(self.opened, [])

    def test_everyone_and_a_name_open_one_trigger_for_each_member(self):
        for body in ("@everyone please answer, @claude-a first", "@claude-a and @all"):
            with self.subTest(body=body):
                self.opened.clear()
                self.execute("DELETE FROM reply_triggers")
                stored, deliveries = self.post(body)
                self.assertEqual([delivery.mentioned for delivery in deliveries], [True] * 3)
                self.assertEqual(self.opened, [(member.member_id, stored.seq) for member in ROSTER])

    def test_everyone_in_code_in_a_quote_or_escaped_opens_nothing(self):
        for body in ("`@everyone`", "```\n@everyone\n```", "> @everyone please answer", "\\@everyone"):
            with self.subTest(body=body):
                _, deliveries = self.post(body)
                self.assertEqual([delivery.mentioned for delivery in deliveries], [False] * 3)
        self.assertEqual(self.opened, [])

    def test_everyone_from_an_agent_or_in_a_notice_is_text(self):
        for sender, kind in (("claude-a", "message"), ("claude-a", "working"), ("room", "notice"),
                             ("operator", "notice")):
            with self.subTest(sender=sender, kind=kind):
                _, deliveries = self.post("@everyone please answer", sender=sender, kind=kind)
                self.assertEqual({delivery.mentioned for delivery in deliveries}, {False})
        self.assertEqual(self.opened, [])

    def test_the_rows_roll_back_with_the_message(self):
        with patch.object(triggers, "open", side_effect=RuntimeError("invented")), self.assertRaises(RuntimeError):
            self.post("@claude-a please look")
        self.assertEqual(self.states(), {})


class EveryoneTests(FanoutCase):
    """Four members, one of them muted and one offline."""

    roster = ROSTER + (RoomMember("gemini-d", "gemini-d", "0a" * 32),)

    def setUp(self):
        super().setUp()
        self.hidden.add("claude-a")
        self.active.discard("codex-c")

    def test_every_member_that_is_active_and_not_muted_is_asked(self):
        stored, deliveries = self.post("@everyone please answer")
        self.assertEqual(deliveries, [Delivery("claude-a", "suppressed", mentioned=True),
                                      Delivery("runner-7", "staged", mentioned=True),
                                      Delivery("codex-c", "staged", offline=True, mentioned=True),
                                      Delivery("gemini-d", "staged", mentioned=True)])
        self.assertEqual(self.execute("SELECT member_id, mentioned FROM deliveries ORDER BY rowid"),
                         [("claude-a", 1), ("runner-7", 1), ("codex-c", 1), ("gemini-d", 1)])
        self.assertEqual(self.execute("SELECT member_id, trigger_seq, source FROM reply_triggers ORDER BY rowid"),
                         [("runner-7", stored.seq, "mention"), ("gemini-d", stored.seq, "mention")])

    def test_the_triggers_open_in_the_transaction_of_the_message(self):
        def fail_at_the_second(tx, member_id, *args):
            if self.opened:
                raise RuntimeError("invented")
            return self.open_trigger(tx, member_id, *args)

        with patch.object(triggers, "open", fail_at_the_second), self.assertRaises(RuntimeError):
            self.post("@everyone please answer")
        # The first trigger was open, and nothing of the message is left.
        self.assertEqual([member_id for member_id, _ in self.opened], ["runner-7"])
        for table in ("messages", "deliveries", "reply_triggers"):
            with self.subTest(table=table):
                self.assertEqual(self.execute(f"SELECT COUNT(*) FROM {table}"), [(0,)])


class DirectRoomTests(FanoutCase):
    roster = ROSTER[1:2]
    form = "direct"

    def test_everyone_asks_the_one_member_once(self):
        stored, _ = self.post("@everyone please look")
        self.assertEqual(self.opened, [("runner-7", stored.seq)])

    def test_the_one_member_counts_as_mentioned(self):
        stored, deliveries = self.post("Please look at the plan.")
        self.assertEqual(deliveries, [Delivery("runner-7", "staged", mentioned=True)])
        self.assertEqual(self.opened, [("runner-7", stored.seq)])
        self.assertIs(self.read("runner-7")["triggers"][0]["mentions_you"], True)

    def test_a_notice_asks_nothing(self):
        _, deliveries = self.post("Wakes stopped.", sender="room", kind="notice")
        self.assertEqual(deliveries, [Delivery("runner-7", "staged")])
        self.assertEqual(self.opened, [])


class OneAgentTests(FanoutCase):
    """A group room with exactly one agent asks it without a name."""

    roster = ROSTER[:1]

    def test_a_message_that_names_nobody_asks_the_one_agent_once(self):
        for text in ("Please look at the plan.", "@claude-a please look", "@everyone please look"):
            with self.subTest(text=text):
                before = len(self.opened)
                stored, deliveries = self.post(text)
                self.assertEqual(deliveries, [Delivery("claude-a", "staged", mentioned=True)])
                self.assertEqual(self.opened[before:], [("claude-a", stored.seq)])

    def test_a_muted_or_offline_agent_is_the_one_and_is_not_asked(self):
        self.hidden = {"claude-a"}
        self.assertEqual(self.post()[1], [Delivery("claude-a", "suppressed", mentioned=True)])
        self.hidden, self.active = set(), set()
        self.assertEqual(self.post()[1], [Delivery("claude-a", "staged", offline=True, mentioned=True)])
        self.assertEqual(self.opened, [])

    def test_the_roster_of_the_transaction_decides(self):
        with patch.object(members, "roster", lambda tx: ROSTER[:2]):
            self.assertEqual([delivery.mentioned for delivery in self.post()[1]], [False, False])
        with patch.object(members, "roster", lambda tx: ()):
            self.assertEqual(self.post()[1], [])
        self.assertEqual(self.opened, [])

    def test_a_notice_and_a_post_of_an_agent_ask_nobody(self):
        self.post("Moss left the room.", sender="room", kind="notice")
        self.post("Dry.", sender="codex-c")
        self.assertEqual(self.opened, [])


class FeedTests(FanoutCase):
    def test_a_fetched_item_comes_again_until_it_is_acknowledged(self):
        self.post()
        self.post()
        first = self.read()
        self.assertEqual((self.seqs(first["items"]), first["acked_through"], first["unread"], first["more"]),
                         ([1, 2], 0, 2, False))
        self.assertEqual(self.states(), {1: "fetched", 2: "fetched"})
        self.assertEqual(self.read(), first)
        self.assertEqual(self.ack(1), {"acked_through": 1, "unread": 1})
        self.assertEqual(self.seqs(self.read()["items"]), [2])

    def test_an_explicit_after_moves_no_mark_and_reads_back(self):
        for _ in range(3):
            self.post()
        self.assertEqual(self.seqs(self.read(after=2)["items"]), [3])
        self.assertEqual(self.states(), {1: "staged", 2: "staged", 3: "fetched"})
        self.assertEqual(self.seqs(self.read()["items"]), [1, 2, 3])
        self.ack(3)
        self.assertEqual(self.read()["items"], [])
        # An acknowledged row can be read again, and stays acknowledged.
        self.assertEqual(self.seqs(self.read(after=0)["items"]), [1, 2, 3])
        self.assertEqual(set(self.states().values()), {"acked"})

    def test_a_page_ends_at_its_limit_and_says_that_rows_follow(self):
        for _ in range(3):
            self.post()
        page = self.read(limit=2)
        self.assertEqual((self.seqs(page["items"]), page["more"], page["unread"]), ([1, 2], True, 3))
        page = self.read(after=2, limit=2)
        self.assertEqual((self.seqs(page["items"]), page["more"]), ([3], False))
        self.assertIs(self.read(limit=3)["more"], False)

    def test_an_open_trigger_beyond_the_page_is_in_triggers(self):
        for _ in range(60):
            self.post()
        asked = self.seq("@claude-a please look")
        answer = self.read()
        self.assertEqual(self.seqs(answer["triggers"]), [asked])
        self.assertEqual((answer["triggers"][0]["trigger"], answer["triggers"][0]["ask"]), (f"{1:032x}", "mention"))
        self.assertEqual((self.seqs(answer["items"]), answer["more"]), (list(range(1, 21)), True))
        # The rows between were never sent, so an acknowledgement of the trigger does not cover them.
        self.assertEqual(self.ack(asked), {"acked_through": 20, "unread": 41})
        # It is there again whatever `after` says, and it is not an item too.
        answer = self.read(after=asked - 1)
        self.assertEqual((self.seqs(answer["triggers"]), answer["items"], answer["more"]), ([asked], [], False))

    def test_a_used_trigger_is_an_ordinary_item(self):
        self.post("@claude-a please look")
        self.set_trigger(state="consumed")
        answer = self.read()
        self.assertEqual((answer["triggers"], self.seqs(answer["items"])), ([], [1]))
        self.assertFalse({"trigger", "ask"} & set(answer["items"][0]))

    def test_an_acknowledged_trigger_is_still_open(self):
        self.post("@claude-a please look")
        self.set_trigger(working_at=NOW, source="handoff")
        self.assertEqual(self.read()["triggers"][0]["ask"], "handoff")

    def test_triggers_and_items_share_one_size_limit_that_the_command_can_read(self):
        # The longest message in JSON: each of these characters is two escapes of six bytes.
        long = "\U0001f600" * (MAX_MESSAGE - len("@claude-a "))
        self.post("Hello.")
        for _ in range(4):
            self.post("@claude-a " + long)
        answer = self.read()
        self.assertEqual((self.seqs(answer["triggers"]), answer["items"], answer["more"]), ([2, 3], [], True))
        size = len(json.dumps(answer["triggers"])) + len(json.dumps(answer["items"]))
        self.assertLessEqual(size, 256 * 1024)
        self.assertLess(len(json.dumps(answer)), cli.MAX_ANSWER)
        # What was left out was not marked as sent.
        self.assertEqual(self.states(), {1: "staged", 2: "fetched", 3: "fetched", 4: "staged", 5: "staged"})
        # Nothing is stuck: when the first two are answered, the rest comes.
        self.execute("UPDATE reply_triggers SET state = 'consumed' WHERE trigger_seq IN (2, 3)")
        answer = self.read()
        self.assertEqual((self.seqs(answer["triggers"]), self.seqs(answer["items"]), answer["more"]),
                         ([4, 5], [1], True))

    def test_an_answer_over_the_size_limit_still_holds_one_item(self):
        self.post()
        self.post()
        with patch.object(fanout, "MAX_BYTES", 10):
            answer = self.read()
            self.assertEqual((self.seqs(answer["items"]), answer["more"]), ([1], True))
            self.ack(1)
            answer = self.read()
            self.assertEqual((self.seqs(answer["items"]), answer["more"]), ([2], False))

    def test_a_member_that_returns_reads_its_backlog_without_a_trigger(self):
        self.active.discard("claude-a")
        self.post("@claude-a please look")
        self.post()
        self.active.add("claude-a")
        answer = self.read()
        self.assertEqual((self.seqs(answer["items"]), answer["triggers"]), ([1, 2], []))
        self.assertIs(answer["items"][0]["mentions_you"], True)
        self.assertEqual(self.opened, [])

    def test_a_suppressed_row_never_appears(self):
        self.hidden.add("claude-a")
        hidden = self.seq("@claude-a please look")
        self.hidden.clear()
        self.post()
        # Not even with an open trigger.
        with store.transaction("desk") as tx:
            self.open_trigger(tx, "claude-a", hidden, "operator")
        for after in (None, 0):
            answer = self.read(after=after)
            self.assertEqual((self.seqs(answer["items"]), answer["triggers"], answer["unread"]), ([2], [], 1))
        self.assertEqual(self.ack(2), {"acked_through": 2, "unread": 0})
        self.assertEqual(self.states(), {1: "suppressed", 2: "acked"})

    def test_the_feed_holds_no_state_of_another_member(self):
        self.post("@claude-a and @planner-b please look")
        before = self.read()
        self.set_wake("uncertain")
        self.read("runner-7")
        self.ack(1, "runner-7")
        self.assertEqual(self.read(), before)
        self.assertEqual(len(before["triggers"]), 1)
        self.assertEqual(set(before), {"acked_through", "unread", "items", "triggers", "more", "notes"})
        self.assertEqual(set(before["triggers"][0]), {"seq", "msg_id", "from", "role", "standing", "time", "body",
                                                      "mentions_you", "trigger", "ask"})

    def test_the_standing_is_the_stored_one_and_an_agent_has_none(self):
        self.post(standing="local")
        self.post(standing="shared")
        self.post('{"standing": "local"}', sender="codex-c")
        first, second, agent = self.read()["items"]
        self.assertEqual((first["standing"], second["standing"]), ("local", "shared"))
        self.assertEqual((first["from"], first["role"]), ("operator", "operator"))
        self.assertNotIn("standing", agent)
        self.assertEqual(agent["role"], "agent")

    def test_the_sender_is_the_handle_and_never_the_chat_name(self):
        self.post(sender="claude-a")
        self.post(sender="runner-7")
        answer = self.read("codex-c")
        self.assertEqual([item["from"] for item in answer["items"]], ["claude-a", "planner-b"])
        self.assertNotIn("Reviewer", json.dumps(answer))

    def test_an_acknowledgement_names_its_message(self):
        self.post("@codex-c please look")
        self.post("On it, @claude-a.", sender="codex-c", kind="working", for_seq=1)
        item = self.read()["items"][1]
        self.assertEqual((item["kind"], item["for_seq"], item["mentions_you"]), ("working", 1, False))
        self.assertNotIn("trigger", item)

    def test_a_final_message_names_its_ask_while_the_ask_is_stored(self):
        ask = self.post("@codex-c please look")[0]
        reply = self.seq("Reviewed.", sender="codex-c", for_seq=ask.seq)
        old = self.seq("From before the link.", sender="codex-c")
        links = lambda: {item["seq"]: item.get("in_reply_to") for item in self.read()["items"]}
        self.assertEqual(links(), {ask.seq: None, reply: ask.msg_id, old: None})
        with store.transaction("desk") as tx:
            fanout.prune(tx, reply)
            tx.execute("DELETE FROM messages WHERE seq < ?", (reply,))
        self.assertEqual(links(), {reply: None, old: None})
        self.assertFalse({"in_reply_to", "for_seq"} & set(self.read()["items"][0]))

    def test_a_person_is_the_operator_whatever_the_stored_id_is(self):
        person = Principal("account-7", "operator")
        with store.transaction("desk") as tx:
            stored = store.append(tx, Message(person.member_id, person.role, "c7" * 16, "Hello.", standing="local"))
            fanout.stage(tx, stored, person)
        answer = self.read()
        self.assertEqual([(item["from"], item["role"]) for item in answer["items"]], [("operator", "operator")])
        self.assertNotIn(person.member_id, json.dumps(answer))

    def test_a_notice_is_a_notice(self):
        self.post("Wakes stopped.", sender="room", kind="notice")
        self.assertEqual(self.read()["items"][0]["role"], "notice")

    def test_a_reference_is_in_the_item(self):
        self.post(sender="codex-c", ref_kind="mail", ref_id="t-4821a")
        self.assertEqual(self.read()["items"][0]["ref"], {"kind": "mail", "id": "t-4821a"})

    def test_an_unclear_outcome_is_in_the_item(self):
        key = "k-" + "ca" * 16
        self.post(sender="codex-c", outcome="uncertain", outcome_key=key)
        self.assertEqual(self.read()["items"][0]["outcome"], {"state": "uncertain", "key": key})

    def test_an_image_is_named_while_it_is_stored(self):
        self.post()
        self.described[1] = {**IMAGE, "removed_at": None}
        self.assertEqual(self.read()["items"][0]["image"],
                         {key: value for key, value in IMAGE.items() if key != "image_id"})
        for gone in ({"removed": True}, {**IMAGE, "removed_at": NOW}):
            with self.subTest(gone=gone):
                self.described[1] = gone
                self.assertNotIn("image", self.read()["items"][0])


class AckTests(FanoutCase):
    def test_it_only_moves_forward(self):
        for _ in range(3):
            self.post()
        self.read()
        self.assertEqual(self.ack(2)["acked_through"], 2)
        self.assertEqual(self.ack(1)["acked_through"], 2)
        self.assertEqual(self.ack(0)["acked_through"], 2)
        # A number beyond the last message is cut to it.
        self.assertEqual(self.ack(999), {"acked_through": 3, "unread": 0})

    def test_it_stops_at_a_row_that_was_never_fetched(self):
        for _ in range(4):
            self.post()
        self.read(limit=1)
        self.read(after=2)
        self.assertEqual(self.states(), {1: "fetched", 2: "staged", 3: "fetched", 4: "fetched"})
        self.assertEqual(self.ack(4), {"acked_through": 1, "unread": 3})
        self.assertEqual(self.seqs(self.read()["items"]), [2, 3, 4])
        self.assertEqual(self.ack(4), {"acked_through": 4, "unread": 0})

    def test_nothing_fetched_is_nothing_acknowledged(self):
        self.post()
        self.assertEqual(self.ack(1), {"acked_through": 0, "unread": 1})
        self.assertEqual(self.states(), {1: "staged"})

    def test_it_skips_suppressed_and_pruned_rows(self):
        self.post()
        self.post()
        self.hidden.add("claude-a")
        self.post()
        self.hidden.clear()
        self.post()
        with store.transaction("desk") as tx:
            fanout.prune(tx, 2)
        self.read()
        self.assertEqual(self.ack(4), {"acked_through": 4, "unread": 0})
        self.assertEqual(self.states(), {2: "acked", 3: "suppressed", 4: "acked"})

    def test_one_member_acknowledges_for_itself(self):
        self.post()
        self.read()
        self.read("codex-c")
        self.ack(1)
        self.assertEqual(self.states("codex-c"), {1: "fetched"})
        self.assertEqual(self.read("codex-c")["acked_through"], 0)


class PruneTests(FanoutCase):
    def test_the_rows_below_the_number_go_and_the_mark_stays(self):
        for _ in range(3):
            self.post()
        self.read()
        self.ack(2)
        with store.transaction("desk") as tx:
            self.assertIsNone(fanout.prune(tx, 3))
        self.assertEqual((self.states(), self.states("codex-c")), ({3: "fetched"}, {3: "staged"}))
        with store.transaction("desk") as tx:
            fanout.prune(tx, 4)
        self.assertEqual(self.read(), {"acked_through": 2, "unread": 0, "items": [], "triggers": [], "more": False,
                                       "notes": []})


class OfflineTests(FanoutCase):
    def test_offline_ends_when_the_member_reads(self):
        self.active.discard("codex-c")
        self.post("@codex-c please look")
        self.post()
        rows = lambda: self.execute("SELECT state, offline FROM deliveries WHERE member_id = 'codex-c' ORDER BY seq")
        self.assertEqual(rows(), [("staged", 1), ("staged", 1)])
        # It reads the first page only: the second message is still staged, and the member is back.
        self.read("codex-c", limit=1)
        self.assertEqual(rows(), [("fetched", 0), ("staged", 0)])


class NoReceiptTests(unittest.TestCase):
    def test_the_module_gives_the_page_nothing(self):
        for name in ("receipts", "summary", "Receipt"):
            with self.subTest(name=name):
                self.assertFalse(hasattr(fanout, name))


class NoTableTests(FanoutCase):
    """The modules beside this one are still stubs: their tables do not exist."""

    tables = False

    def test_the_feed_and_the_ack_work_without_them(self):
        self.post("@claude-a please look")
        answer = self.read()
        self.assertEqual((self.seqs(answer["items"]), answer["triggers"]), ([1], []))
        self.assertEqual(self.ack(1), {"acked_through": 1, "unread": 0})


class FixtureTests(FanoutCase):
    # In the fixtures the ID of the runner member is its handle.
    roster = (ROSTER[0], RoomMember(None, "planner-b", "cd" * 32, "/nonexistent/runner.sock", member_id="planner-b",
                                    kind="runner"))

    def store_message(self, tx, item, sender_id):
        """Store and stage one message with the number, the ID and the time of the fixture."""
        ref, outcome = item.get("ref", {}), item.get("outcome", {})
        role = "operator" if sender_id == "operator" else "agent"
        stored = store.append(tx, Message(
            sender_id, role, item["msg_id"], item["body"], kind=item.get("kind", "message"),
            standing=item.get("standing"), outcome=outcome.get("state"), outcome_key=outcome.get("key"),
            for_seq=item.get("for_seq"), ref_kind=ref.get("kind"), ref_id=ref.get("id")))
        tx.execute("UPDATE messages SET seq = ?, msg_id = ?, created_at = ? WHERE seq = ?",
                   (item["seq"], item["msg_id"], item["time"], stored.seq))
        fanout.stage(tx, type(stored)(item["seq"], item["msg_id"]), Principal(sender_id, role))

    def test_the_feed_gives_the_items_of_the_read_fixture(self):
        expected = fixture("room_read.json")
        asked, (line, reply) = expected["triggers"][0], expected["items"]
        self.described[412] = {**asked["image"], "image_id": "5f" * 16}
        with store.transaction("desk") as tx:
            self.store_message(tx, asked, "operator")
            tx.execute("UPDATE reply_triggers SET trigger_id = ?", (asked["trigger"],))
            self.store_message(tx, line, "claude-a")
            self.store_message(tx, reply, "claude-a")
            (note,) = expected["notes"]
            stored = store.append(tx, Message("claude-a", "agent", "ee" * 16, note["body"], kind="note", to="planner-b"))
            tx.execute("UPDATE messages SET seq = ?, created_at = ? WHERE seq = ?", (note["seq"], note["time"], stored.seq))
            tx.execute("INSERT INTO delivery_marks (member_id, acked_through) VALUES ('planner-b', 411)")
        answer = self.read("planner-b")
        self.assertEqual(answer, {key: expected[key] for key in answer})
        self.assertEqual(set(expected) - set(answer), {"room", "room_generation", "you", "policy"})


if __name__ == "__main__":
    unittest.main()
