"""Reply triggers over the real store in a temporary folder, through the real pipelines.

The store, the rate counter, the fanout and the triggers are the real modules. The policy, the members, the mutes
and the wake controller are stand-ins that a test sets, so these tests hold while those modules are stubs and after
they are built. The table `wake_state` is a stand-in with the columns of the room design, section 6.3.
All members, rooms and messages are invented.
"""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from parlor_room.room import members, mentions, mutes, pipeline, policy, store, triggers, wake
from parlor_room.room.pipeline import Delivery, PostContext, Principal, Refusal, Stored
from parlor_room.site_config import RoomConfig, RoomMember

NOW = 1797724800.0
MINUTE, HOUR = 60, 3600
OPERATOR = Principal("operator", "operator")
ACTION_KEY = "k-" + "ca" * 16

ROSTER = (RoomMember("claude-a", "claude-a", "ab" * 32),
          RoomMember(None, "planner-b", "cd" * 32, "/nonexistent/runner.sock", member_id="runner-7", kind="runner"),
          RoomMember("codex-c", "codex-c", "ef" * 32))


class TriggerCase(unittest.TestCase):
    preset = "mentions"
    wake_table = True  # the wake controller has its table

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "rooms" / "desk.sqlite3"
        self.now = NOW
        self.count = 0
        self.active = {member.member_id for member in ROSTER}
        self.room_paused = False
        self.paused = set()  # member IDs
        self.policy_error = None
        self.settings = {"preset": self.preset, "paused": False, "working_life": 4 * HOUR}
        self.handoffs = 0
        self.budget_wait = None
        self.gates = pipeline.real_gates()
        nothing = lambda *args: None
        for target, name, value in (
                (store, "CLOCK", lambda: self.now),
                (members, "roster", lambda tx: tx.room.members),
                (members, "active", lambda tx, member_id: member_id in self.active),
                (mentions, "parse", lambda body, roster: [
                    member.member_id for member in roster if "@" + member.handle in body]),
                (mentions, "whole_room", lambda body: "@everyone" in body),
                (mutes, "healthy", lambda tx: True),
                (mutes, "hides", lambda tx, member_id, message: False),
                (mutes, "blocks_post", lambda tx, ctx: False),
                (policy, "healthy", lambda tx: True),
                (policy, "gate_pause", self.gate_pause),
                (policy, "gate_window", nothing),
                (policy, "gate_budget", self.gate_budget),
                (policy, "allows_handoff", lambda tx, ctx: self.handoffs),
                (policy, "summary", lambda tx: self.settings),
                (wake, "consider", nothing),
                (wake, "ensure_schema", self.wake_schema if self.wake_table else nothing)):
            stand_in = patch.object(target, name, value)
            stand_in.start()
            self.addCleanup(stand_in.stop)
        self.addCleanup(store.configure, ())
        store.configure((RoomConfig("desk", "Desk", str(path), "/nonexistent/desk.sock", ROSTER),))

    @staticmethod
    def wake_schema(tx):
        tx.execute("CREATE TABLE IF NOT EXISTS wake_state (trigger_id TEXT PRIMARY KEY, state TEXT, reason TEXT,"
                   " earliest REAL)")

    def gate_pause(self, tx, ctx):
        if self.policy_error is not None:
            raise self.policy_error
        if self.room_paused:
            raise Refusal(409, "room_paused")
        if ctx.sender.member_id in self.paused:
            raise Refusal(409, "member_paused")

    def gate_budget(self, tx, ctx):
        if self.budget_wait is not None:
            raise Refusal(429, "reply_rate_limited", self.budget_wait)

    def next_id(self):
        self.count += 1
        return f"{self.count:032x}"

    def say(self, body):
        """One operator message through the operator pipeline; return its `seq`."""
        client_msg_id = self.next_id()
        # A device owner of its own for each message: the five posts a minute are not what these tests are about.
        ctx = PostContext("desk", OPERATOR, client_msg_id, body, device_owner=f"device-{self.count}")
        return pipeline.operator_post(self.gates, ctx).seq

    def ask(self, body="@claude-a please review the plan", member_id="claude-a"):
        """An operator message; return the ID of the trigger that it opened for the member, or None."""
        seq = self.say(body)
        found = self.rows("SELECT trigger_id FROM reply_triggers WHERE member_id = ? AND trigger_seq = ?",
                          (member_id, seq))
        return found[0]["trigger_id"] if found else None

    def ctx(self, trigger_id, member_id="claude-a", body="Reviewed.", client_msg_id=None, **fields):
        return PostContext("desk", Principal(member_id, "agent"), client_msg_id or self.next_id(), body,
                           trigger_id=trigger_id, **fields)

    def reply(self, trigger_id, member_id="claude-a", **fields):
        """The socket verb `post`, through the member pipeline; return its `Stored`."""
        return pipeline.member_post(self.gates, self.ctx(trigger_id, member_id, **fields))

    def acknowledge(self, trigger_id, member_id="claude-a", **fields):
        """The socket verb `working`."""
        fields.setdefault("body", "On it.")
        return pipeline.member_working(self.gates, self.ctx(trigger_id, member_id, **fields))

    def decline(self, trigger_id, member_id="claude-a", reason="declined", **fields):
        """The socket verb `decline`; return its state word."""
        ctx = PostContext("desk", Principal(member_id, "agent"), "", "", trigger_id=trigger_id, reason=reason,
                          **fields)
        return pipeline.member_decline(self.gates, ctx)

    def call(self, function, *args):
        """One call of the module in a transaction of its own."""
        with store.transaction("desk") as tx:
            return function(tx, *args)

    def rows(self, sql, params=()):
        with store.transaction("desk") as tx:
            return [dict(row) for row in tx.execute(sql, params)]

    def trigger(self, trigger_id):
        return self.rows("SELECT * FROM reply_triggers WHERE trigger_id = ?", (trigger_id,))[0]

    def state(self, trigger_id):
        return self.trigger(trigger_id)["state"]

    def trigger_ids(self):
        return [row["trigger_id"] for row in self.rows("SELECT trigger_id FROM reply_triggers ORDER BY rowid")]

    def pending_ids(self):
        return [item["trigger_id"] for item in self.call(triggers.pending)]

    def msg_id(self, seq):
        return self.call(store.get, seq)["msg_id"]

    def link(self, seq):
        """The ID of the ask that this message names on the page, or None."""
        event, = [event for event in self.call(store.summary)["messages"] if event["seq"] == seq]
        return event.get("in_reply_to")

    def messages(self):
        return self.rows("SELECT COUNT(*) AS number FROM messages")[0]["number"]

    def set_wake(self, trigger_id, state):
        self.rows("INSERT OR REPLACE INTO wake_state (trigger_id, state) VALUES (?, ?)", (trigger_id, state))

    def wake_states(self):
        return {row["trigger_id"]: row["state"] for row in self.rows("SELECT trigger_id, state FROM wake_state")}

    def refused(self, code, error, call, *args, **fields):
        with self.assertRaises(Refusal) as caught:
            call(*args, **fields)
        self.assertEqual((caught.exception.code, caught.exception.error), (code, error))
        return caught.exception


class OpenTests(TriggerCase):
    def test_the_module_reads_its_table(self):
        self.assertIs(self.call(triggers.healthy), True)
        self.assertEqual(self.rows("SELECT version FROM schema_versions WHERE module = 'triggers'"),
                         [{"version": 1}])
        self.assertIsNone(self.call(triggers.summary))

    def test_a_module_that_cannot_read_its_table_is_not_healthy(self):
        self.call(lambda tx: tx.execute("DROP TABLE reply_triggers"))
        self.assertIs(self.call(triggers.healthy), False)

    def test_an_operator_mention_opens_one_trigger(self):
        seq = self.say("@claude-a please review the plan")
        found = self.rows("SELECT * FROM reply_triggers")
        self.assertEqual(len(found), 1)
        row = found[0]
        self.assertRegex(row["trigger_id"], r"\A[0-9a-f]{32}\Z")
        expected = {"member_id": "claude-a", "trigger_seq": seq, "source_sender_id": "operator",
                    "source": "mention", "root_seq": seq, "round": 0, "state": "open", "reason": None,
                    "opened_at": NOW, "expires_at": NOW + 60 * MINUTE, "working_at": None, "outcome": None}
        self.assertEqual({name: row[name] for name in expected}, expected)
        # What the wake controller gets: these five keys and no other.
        self.assertEqual(self.call(triggers.pending), [
            {"trigger_id": row["trigger_id"], "member_id": "claude-a", "trigger_seq": seq, "source": "mention",
             "root_seq": seq}])

    def test_a_mention_of_two_members_opens_one_trigger_for_each(self):
        seq = self.say("@claude-a and @codex-c please look")
        self.assertEqual(self.rows("SELECT member_id, trigger_seq FROM reply_triggers ORDER BY rowid"),
                         [{"member_id": "claude-a", "trigger_seq": seq},
                          {"member_id": "codex-c", "trigger_seq": seq}])
        self.assertEqual(len(set(self.trigger_ids())), 2)

    def test_everyone_opens_one_trigger_for_each_member_and_a_repeat_opens_nothing(self):
        ctx = PostContext("desk", OPERATOR, "c1" * 16, "@everyone and @claude-a, please answer.",
                          device_owner="device-1")
        stored = pipeline.operator_post(self.gates, ctx)
        opened = self.rows("SELECT * FROM reply_triggers ORDER BY rowid")
        self.assertEqual([(row["member_id"], row["trigger_seq"], row["root_seq"], row["source"], row["state"])
                          for row in opened],
                         [(member_id, stored.seq, stored.seq, "mention", "open")
                          for member_id in ("claude-a", "runner-7", "codex-c")])
        self.assertEqual(self.pending_ids(), [row["trigger_id"] for row in opened])
        self.assertEqual(pipeline.operator_post(self.gates, ctx), stored)
        self.assertEqual(self.rows("SELECT * FROM reply_triggers ORDER BY rowid"), opened)
        self.assertEqual(self.messages(), 1)

    def test_a_refused_post_to_everyone_opens_nothing(self):
        self.refused(422, "invalid_message", self.say, "@everyone \x07")
        with patch.object(self.gates.rate, "charge", return_value=False):
            self.refused(429, "rate_limited", self.say, "@everyone please answer")
        self.assertEqual((self.trigger_ids(), self.messages()), ([], 0))

    def test_everyone_does_not_ask_a_paused_or_an_offline_member(self):
        self.paused = {"claude-a"}
        self.active.discard("runner-7")
        self.say("@everyone please answer")
        self.assertEqual(self.rows("SELECT member_id FROM reply_triggers"), [{"member_id": "codex-c"}])

    def test_everyone_from_an_agent_opens_nothing(self):
        trigger_id = self.ask()
        self.handoffs = 5
        self.reply(trigger_id, body="@everyone please answer")
        self.assertEqual(self.trigger_ids(), [trigger_id])

    def test_one_mention_opens_one_trigger_however_often_it_is_asked(self):
        first = self.ask()
        seq = self.trigger(first)["trigger_seq"]
        self.assertEqual(self.call(triggers.open, "claude-a", seq, "operator"), first)
        self.assertEqual(self.trigger_ids(), [first])
        # A trigger that ended stays ended: the same mention cannot open it again.
        self.call(triggers.cancel, {"trigger": first}, "stopped")
        self.assertIsNone(self.call(triggers.open, "claude-a", seq, "operator"))
        self.assertEqual((self.trigger_ids(), self.state(first)), ([first], "cancelled"))

    def test_in_mentions_only_each_mention_opens_its_own_trigger(self):
        first, second = self.ask(), self.ask()
        self.assertNotEqual(first, second)
        self.assertEqual(self.pending_ids(), [first, second])
        # Each has its own wake state: an unclear wake of the first is not touched by the second mention.
        self.set_wake(first, "uncertain")
        third = self.ask()
        self.assertEqual(self.wake_states(), {first: "uncertain"})
        self.assertEqual(self.pending_ids(), [first, second, third])

    def test_an_agents_mention_opens_nothing(self):
        """In a room with handoffs off, which is the default."""
        trigger_id = self.ask()
        stored = self.reply(trigger_id, body="@codex-c please check my notes")
        self.assertEqual(self.rows("SELECT member_id, state FROM reply_triggers"),
                         [{"member_id": "claude-a", "state": "consumed"}])
        for source in ("mention", "handoff"):
            with self.subTest(source=source):
                self.assertIsNone(self.call(triggers.open, "codex-c", stored.seq, "claude-a", source))
        # The word of the caller does not make it an operator message: the stored sender decides.
        self.assertIsNone(self.call(triggers.open, "codex-c", stored.seq, "operator"))
        self.assertEqual((self.trigger_ids(), self.call(triggers.pending)), ([trigger_id], []))

    def test_a_message_that_is_not_there_or_is_no_ask_opens_nothing(self):
        seq = self.say("Hello all.")
        self.assertIsNone(self.call(triggers.open, "claude-a", seq + 1, "operator"))
        # Nobody asks itself.
        self.assertIsNone(self.call(triggers.open, "operator", seq, "operator"))
        # An acknowledgement names nobody, with handoffs on too.
        self.handoffs = 2
        note = self.acknowledge(self.ask(), body="On it, with @codex-c.")
        self.assertIsNone(self.call(triggers.open, "codex-c", note.seq, "claude-a", "handoff"))
        # An operator message is no handoff.
        self.assertIsNone(self.call(triggers.open, "codex-c", seq, "operator", "handoff"))
        self.assertEqual(len(self.trigger_ids()), 1)

    def test_a_paused_room_a_paused_member_and_an_offline_member_get_no_trigger(self):
        self.room_paused = True
        self.assertIsNone(self.ask())
        self.room_paused = False
        self.paused = {"claude-a"}
        self.assertIsNone(self.ask())
        # The pause of one member does not touch the others.
        self.assertIsNotNone(self.ask("@codex-c please look", "codex-c"))
        self.paused = set()
        seq = self.say("Hello all.")
        self.active.discard("claude-a")
        self.assertIsNone(self.call(triggers.open, "claude-a", seq, "operator"))
        self.active.add("claude-a")
        self.assertIsNotNone(self.call(triggers.open, "claude-a", seq, "operator"))
        self.assertEqual(self.rows("SELECT member_id FROM reply_triggers ORDER BY rowid"),
                         [{"member_id": "codex-c"}, {"member_id": "claude-a"}])

    def test_a_policy_that_cannot_answer_opens_nothing(self):
        for error in (Refusal(503, "policy_unavailable"), RuntimeError("invented")):
            with self.subTest(error=error):
                self.policy_error = error
                self.assertIsNone(self.ask())
        self.assertEqual(self.trigger_ids(), [])
        self.policy_error = None
        self.assertIsNotNone(self.ask())

    def test_an_unknown_source_raises(self):
        seq = self.say("Hello all.")
        for source in ("invented", "turn"):
            with self.subTest(source=source), self.assertRaises(ValueError):
                self.call(triggers.open, "claude-a", seq, "operator", source)
        self.assertEqual(self.trigger_ids(), [])

    def test_a_handoff_takes_its_root_and_its_round_from_the_used_trigger(self):
        self.handoffs = 2
        first = self.ask()
        root = self.trigger(first)["trigger_seq"]
        reply = self.reply(first, body="@codex-c please check this")
        second = self.call(triggers.open, "codex-c", reply.seq, "claude-a", "handoff")
        row = self.trigger(second)
        self.assertEqual((row["source"], row["source_sender_id"], row["trigger_seq"], row["root_seq"], row["round"]),
                         ("handoff", "claude-a", reply.seq, root, 1))
        reply = self.reply(second, "codex-c", body="@planner-b your view?")
        third = self.call(triggers.open, "runner-7", reply.seq, "codex-c", "handoff")
        row = self.trigger(third)
        self.assertEqual((row["root_seq"], row["round"]), (root, 2))
        # The number of the room holds for the whole chain of one operator message.
        reply = self.reply(third, "runner-7", body="@claude-a and you?")
        self.assertIsNone(self.call(triggers.open, "claude-a", reply.seq, "runner-7", "handoff"))
        self.assertEqual(self.trigger_ids(), [first, second, third])


class UseTests(TriggerCase):
    def test_a_trigger_is_used_once(self):
        trigger_id = self.ask()
        self.now = NOW + 90
        self.reply(trigger_id, client_msg_id="c2" * 16)
        row = self.trigger(trigger_id)
        self.assertEqual((row["state"], row["client_msg_id"], row["closed_at"]), ("consumed", "c2" * 16, NOW + 90))
        self.refused(409, "trigger_consumed", self.reply, trigger_id, body="Once more.")
        self.assertEqual(self.messages(), 2)
        self.assertEqual(self.call(triggers.pending), [])

    def test_a_repeat_with_the_same_id_and_body_returns_the_stored_reply(self):
        trigger_id = self.ask()
        first = self.reply(trigger_id, client_msg_id="c2" * 16)
        self.assertEqual(self.reply(trigger_id, client_msg_id="c2" * 16), first)
        self.assertEqual(self.messages(), 2)
        # The same ID with another text is no repeat.
        self.refused(409, "trigger_consumed", self.reply, trigger_id, body="Another text.",
                     client_msg_id="c2" * 16)
        self.assertEqual((self.messages(), self.state(trigger_id)), (2, "consumed"))

    def test_a_reply_names_the_message_that_asked(self):
        self.handoffs = 1
        first = self.ask()
        asked = self.trigger(first)["trigger_seq"]
        reply = self.reply(first, body="@codex-c please check this")
        handed, = self.rows("SELECT trigger_id FROM reply_triggers WHERE trigger_seq = ?", (reply.seq,))
        answer = self.reply(handed["trigger_id"], "codex-c", body="Checked.")
        # The operator's post answers nothing, and the reply by a handoff names the agent's message.
        self.assertEqual([self.link(seq) for seq in (asked, reply.seq, answer.seq)],
                         [None, self.msg_id(asked), reply.msg_id])

    def test_a_budget_refusal_leaves_the_trigger_open(self):
        trigger_id = self.ask()
        self.budget_wait = 30
        refusal = self.refused(429, "reply_rate_limited", self.reply, trigger_id, client_msg_id="c2" * 16)
        self.assertEqual(refusal.retry_after, 30)
        row = self.trigger(trigger_id)
        self.assertEqual((row["state"], row["client_msg_id"], self.messages()), ("open", None, 1))
        self.assertEqual(self.pending_ids(), [trigger_id])
        # The same reply passes when the budget has room.
        self.budget_wait = None
        self.reply(trigger_id, client_msg_id="c2" * 16)
        self.assertEqual((self.state(trigger_id), self.messages()), ("consumed", 2))

    def test_only_its_member_uses_a_trigger(self):
        trigger_id = self.ask()
        self.refused(409, "trigger_consumed", self.reply, trigger_id, "codex-c")
        self.refused(409, "trigger_consumed", self.reply, "f" * 32)
        self.refused(409, "trigger_consumed", self.reply, None)
        self.assertEqual((self.state(trigger_id), self.messages()), ("open", 1))


class WorkingTests(TriggerCase):
    def test_an_acknowledgement_uses_nothing_and_ends_the_wake_work(self):
        trigger_id = self.ask()
        seq = self.trigger(trigger_id)["trigger_seq"]
        self.now = NOW + 10 * MINUTE
        stored = self.acknowledge(trigger_id)
        self.assertEqual(self.rows("SELECT kind, for_seq, trigger_id FROM messages WHERE seq = ?", (stored.seq,)),
                         [{"kind": "working", "for_seq": seq, "trigger_id": None}])
        row = self.trigger(trigger_id)
        self.assertEqual((row["state"], row["working_at"], row["expires_at"]),
                         ("open", NOW + 10 * MINUTE, NOW + 10 * MINUTE + 4 * HOUR))
        self.assertEqual(self.call(triggers.pending), [])
        # The final reply still has its one use.
        self.reply(trigger_id)
        self.assertEqual(self.state(trigger_id), "consumed")

    def test_one_acknowledgement_for_each_trigger(self):
        trigger_id = self.ask()
        first = self.acknowledge(trigger_id, client_msg_id="c3" * 16)
        # A repeat returns the first copy.
        self.assertEqual(self.acknowledge(trigger_id, client_msg_id="c3" * 16), first)
        self.now = NOW + 5 * MINUTE
        self.refused(409, "trigger_consumed", self.acknowledge, trigger_id, body="Still on it.")
        self.assertEqual(self.rows("SELECT seq FROM messages WHERE kind = 'working'"), [{"seq": first.seq}])
        self.assertEqual(self.trigger(trigger_id)["working_at"], NOW)
        # Another trigger of the same member has its own.
        other = self.ask()
        self.acknowledge(other)
        self.assertEqual(self.trigger(other)["working_at"], NOW + 5 * MINUTE)

    def test_an_acknowledgement_needs_an_open_trigger_of_the_caller(self):
        trigger_id = self.ask()
        self.refused(409, "trigger_consumed", self.acknowledge, trigger_id, "codex-c")
        self.refused(409, "trigger_consumed", self.acknowledge, "f" * 32)
        self.assertIsNone(self.trigger(trigger_id)["working_at"])
        self.reply(trigger_id)
        self.refused(409, "trigger_consumed", self.acknowledge, trigger_id)
        stopped = self.ask()
        self.call(triggers.cancel, {"trigger": stopped}, "stopped")
        self.refused(409, "trigger_cancelled", self.acknowledge, stopped)
        late = self.ask()
        self.now = NOW + 60 * MINUTE
        self.refused(409, "trigger_expired", self.acknowledge, late)
        self.assertEqual(self.rows("SELECT seq FROM messages WHERE kind = 'working'"), [])

    def test_an_acknowledged_trigger_is_open_after_61_minutes_and_expired_after_its_life(self):
        trigger_id = self.ask()
        self.now = NOW + 5 * MINUTE
        self.acknowledge(trigger_id)
        for later in (61 * MINUTE, 5 * MINUTE + 4 * HOUR - 1):
            with self.subTest(later=later):
                self.now = NOW + later
                self.call(triggers.expire)
                self.assertEqual(self.state(trigger_id), "open")
        self.now = NOW + 5 * MINUTE + 4 * HOUR
        self.call(triggers.expire)
        self.assertEqual(self.state(trigger_id), "expired")
        self.refused(409, "trigger_expired", self.reply, trigger_id)
        # The ask, the acknowledgement and the notice that the time is over.
        self.assertEqual(self.messages(), 3)

    def test_the_life_of_an_acknowledged_trigger_is_the_rooms_setting_from_1_to_12_hours(self):
        cases = ((1 * HOUR, 1 * HOUR), (12 * HOUR, 12 * HOUR), (60, 1 * HOUR), (99 * HOUR, 12 * HOUR),
                 ("4h", 4 * HOUR), (True, 4 * HOUR), (None, 4 * HOUR))
        for setting, life in cases:
            with self.subTest(setting=setting):
                self.settings = {"preset": "mentions", "working_life": setting}
                trigger_id = self.ask()
                self.acknowledge(trigger_id)
                self.assertEqual(self.trigger(trigger_id)["expires_at"], NOW + life)
        # A policy that gives no settings, as its stub does.
        self.settings = None
        trigger_id = self.ask()
        self.acknowledge(trigger_id)
        self.assertEqual(self.trigger(trigger_id)["expires_at"], NOW + 4 * HOUR)

    def test_a_trigger_without_an_acknowledgement_lives_60_minutes(self):
        trigger_id = self.ask()
        self.set_wake(trigger_id, "deferred")
        self.now = NOW + 60 * MINUTE - 1
        self.call(triggers.expire)
        self.assertEqual((self.state(trigger_id), self.wake_states()), ("open", {trigger_id: "deferred"}))
        self.now = NOW + 60 * MINUTE
        self.assertIsNone(self.call(triggers.expire))
        row = self.trigger(trigger_id)
        self.assertEqual((row["state"], row["reason"], row["closed_at"]), ("expired", None, NOW + 60 * MINUTE))
        # The wake that was waiting is never sent.
        self.assertEqual(self.wake_states(), {trigger_id: "cancelled"})
        self.assertEqual(self.call(triggers.pending), [])
        self.refused(409, "trigger_expired", self.reply, trigger_id)

    def test_a_reply_after_the_life_is_refused_before_any_pass_of_the_timer(self):
        trigger_id = self.ask()
        self.now = NOW + 60 * MINUTE
        self.refused(409, "trigger_expired", self.reply, trigger_id)
        self.refused(409, "trigger_consumed", self.decline, trigger_id)
        self.assertEqual(self.call(triggers.pending), [])
        self.assertEqual(self.call(triggers.cancel, {"all": True}, "paused"), [])
        # The ask and the notice that its time is over; the refused reply is not stored.
        self.assertEqual((self.state(trigger_id), self.messages()), ("expired", 2))


if __name__ == "__main__":
    unittest.main()
