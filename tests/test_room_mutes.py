"""The mute of one agent over the real store in a temporary folder, through the real pipelines.

The store, the rate counter, the fanout, the triggers, the mutes, the wake ledger, the pipeline and the wake
controller are the real modules. The policy, the members, the mention parser and the endpoint are stand-ins that a
test sets. A test makes each pass of the controller itself (`tick`), on a simulated clock. No test opens a socket.
All members, rooms and messages are invented.
"""

import inspect
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from parlor_room.room import (endpoint, fanout, images, members, mentions, mutes, pipeline, policy, store,
                              triggers, wake, wake_ledger)
from parlor_room.room.endpoint import Answer
from parlor_room.room.pipeline import Decision, PostContext, Principal, Refusal
from parlor_room.site_config import RoomConfig, RoomMember

NOW = 1797724800.0
OPERATOR = Principal("operator", "operator")
OWNER_UID = 4242
# Longer than the floor of a member and than the time a wake stays open: the next ask gets a request of its own.
APART = 120

SOCKETS = {"claude-a": "/nonexistent/claude-a.sock", "runner-7": "/nonexistent/runner.sock",
           "codex-c": "/nonexistent/codex-c.sock"}
ROSTER = (RoomMember("claude-a", "claude-a", "ab" * 32, SOCKETS["claude-a"]),
          RoomMember(None, "planner-b", "cd" * 32, SOCKETS["runner-7"], member_id="runner-7", kind="runner"),
          RoomMember("codex-c", "codex-c", "ef" * 32, SOCKETS["codex-c"]))
MEMBER_IDS = [member.member_id for member in ROSTER]


class MuteCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="room-mutes-test-")
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        state = root / "state"
        state.mkdir(mode=0o700)
        self.now = NOW
        self.count = 0
        self.asked = []  # the wake socket of each request that reached the endpoint
        self.gates = pipeline.real_gates()
        wake.Controller.stop()
        nothing = lambda *args: None
        for target, name, value in (
                (store, "CLOCK", lambda: self.now),
                (pipeline, "CLOCK", lambda: self.now),
                (wake, "MONOTONIC", lambda: self.now),
                (members, "roster", lambda tx: tx.room.members),
                (members, "active", lambda tx, member_id: member_id in MEMBER_IDS),
                (members, "owner_uid", lambda tx, member_id: OWNER_UID),
                (mentions, "parse", lambda body, roster: [
                    member.member_id for member in roster if "@" + member.handle in body]),
                (mentions, "whole_room", lambda body: "@everyone" in body),
                (images, "describe", lambda tx, seqs: {}),
                (policy, "healthy", lambda tx: True),
                (policy, "gate_pause", nothing),
                (policy, "gate_window", nothing),
                (policy, "gate_budget", nothing),
                (policy, "allows_handoff", lambda tx, ctx: 0),
                (policy, "summary", lambda tx: {"preset": "mentions", "paused": False, "working_life": 4 * 3600}),
                (policy, "allows_wake", lambda tx, ctx: Decision(True)),
                (policy, "reply_allowed", lambda tx, member_id, source: Decision(True)),
                (endpoint, "ask", self.endpoint),
                (wake_ledger, "LEDGER", wake_ledger.Ledger()),
                # A post only signals the controller; no thread runs here.
                (wake.Controller, "signal", staticmethod(nothing))):
            stand_in = patch.object(target, name, value)
            stand_in.start()
            self.addCleanup(stand_in.stop)
        wake_ledger.configure(str(state / "wake-ledger.jsonl"))
        self.addCleanup(store.configure, ())
        store.configure((RoomConfig("desk", "Desk", str(root / "rooms" / "desk.sqlite3"), "/nonexistent/desk.sock",
                                    ROSTER),))
        # Last, so that it runs first: nothing of the controller outlives the stand-ins or the folder.
        self.addCleanup(wake.Controller.stop)

    def endpoint(self, socket_path, owner_uid, word, request_id, cause=None, wake_id=None):
        self.asked.append(socket_path)
        return Answer("accepted", written=True)

    # What a test does and reads.

    def call(self, function, *args):
        """One call of a module in a transaction of its own."""
        with store.transaction("desk") as tx:
            return function(tx, *args)

    def rows(self, sql, params=()):
        with store.transaction("desk") as tx:
            return [dict(row) for row in tx.execute(sql, params)]

    def mute(self, member_id="claude-a", muted=True):
        return self.call(mutes.set_muted, member_id, muted)

    def muted(self):
        return [row["member_id"] for row in self.rows("SELECT member_id FROM mutes ORDER BY since, rowid")]

    def say(self, body):
        """One operator message through the operator pipeline; return its `seq`."""
        self.count += 1
        # A device owner of its own for each message: the five posts a minute are not what these tests are about.
        ctx = PostContext("desk", OPERATOR, f"{self.count:032x}", body, device_owner=f"device-{self.count}")
        return pipeline.operator_post(self.gates, ctx).seq

    def trigger_at(self, member_id, seq):
        found = self.rows("SELECT trigger_id FROM reply_triggers WHERE member_id = ? AND trigger_seq = ?",
                          (member_id, seq))
        return found[0]["trigger_id"] if found else None

    def ask(self, body="@claude-a please review the plan", member_id="claude-a"):
        """An operator message; return the ID of the trigger that it opened for the member, or None."""
        return self.trigger_at(member_id, self.say(body))

    def reply(self, trigger_id, member_id="claude-a", body="Reviewed."):
        """The socket verb `post`, through the member pipeline."""
        self.count += 1
        ctx = PostContext("desk", Principal(member_id, "agent"), f"{self.count:032x}", body, trigger_id=trigger_id)
        return pipeline.member_post(self.gates, ctx)

    def tick(self, seconds=0):
        """Let `seconds` pass, then one pass of the wake controller."""
        self.now += seconds
        wake.Controller.run("desk")

    def trigger(self, trigger_id):
        return self.rows("SELECT * FROM reply_triggers WHERE trigger_id = ?", (trigger_id,))[0]

    def open_triggers(self):
        return [row["member_id"] for row in self.rows(
            "SELECT member_id FROM reply_triggers WHERE state = 'open' ORDER BY rowid")]

    def deliveries(self, seq):
        return {row["member_id"]: row["state"] for row in self.rows(
            "SELECT member_id, state FROM deliveries WHERE seq = ?", (seq,))}

    def wake_states(self):
        return {row["trigger_id"]: row["state"] for row in self.rows("SELECT trigger_id, state FROM wake_state")}

    def messages(self):
        return self.rows("SELECT COUNT(*) AS number FROM messages")[0]["number"]

    def seen(self, member_id="claude-a"):
        """The numbers of the messages that a `read` of the member returns now."""
        feed = self.call(fanout.feed, member_id, None, 20)
        return sorted(item["seq"] for item in feed["items"] + feed["triggers"])

    def word(self, seq, member_id="claude-a"):
        """The chip word of one message and one member."""
        with store.transaction("desk") as tx:
            return fanout.receipts(tx, 0)[store.get(tx, seq)["msg_id"]][member_id]["word"]

    def refused(self, code, error, call, *args):
        with self.assertRaises(Refusal) as caught:
            call(*args)
        self.assertEqual((caught.exception.code, caught.exception.error), (code, error))


class SwitchTests(MuteCase):
    def test_the_module_is_built_and_reads_its_table(self):
        self.assertIs(mutes.BUILT, True)
        self.assertIs(self.call(mutes.healthy), True)
        self.assertEqual(self.rows("SELECT version FROM schema_versions WHERE module = 'mutes'"), [{"version": 1}])
        self.assertEqual([row["name"] for row in self.rows("PRAGMA table_info(mutes)")], ["member_id", "since"])
        self.assertEqual(self.call(mutes.summary), {"members": []})

    def test_the_switch_takes_the_transaction_the_member_and_on_or_off(self):
        self.assertEqual(list(inspect.signature(mutes.set_muted).parameters), ["tx", "member_id", "muted"])

    def test_nobody_is_muted_until_the_switch_is_set(self):
        for member_id in MEMBER_IDS:
            with self.subTest(member=member_id):
                self.assertIs(self.call(mutes.hides, member_id, {"seq": 1}), False)
                ctx = PostContext("desk", Principal(member_id, "agent"), "c1" * 16, "Hello.")
                self.assertIs(self.call(mutes.blocks_post, ctx), False)

    def test_a_mute_is_one_row_with_its_time_and_names_one_member(self):
        self.now = NOW + 30
        self.assertIs(self.mute(), True)
        self.assertEqual(self.rows("SELECT * FROM mutes"), [{"member_id": "claude-a", "since": NOW + 30}])
        self.assertIs(self.call(mutes.hides, "claude-a", {"seq": 1}), True)
        self.assertIs(self.call(mutes.blocks_post, PostContext(
            "desk", Principal("claude-a", "agent"), "c1" * 16, "Hello.")), True)
        # No mute holds for the room: every other member is as before.
        for member_id in ("runner-7", "codex-c"):
            with self.subTest(member=member_id):
                self.assertIs(self.call(mutes.hides, member_id, {"seq": 1}), False)
                self.assertIs(self.call(mutes.blocks_post, PostContext(
                    "desk", Principal(member_id, "agent"), "c1" * 16, "Hello.")), False)

    def test_the_same_call_twice_changes_nothing(self):
        self.assertIs(self.mute(), True)
        self.now = NOW + 50
        self.assertIs(self.mute(), False)
        self.assertEqual(self.rows("SELECT * FROM mutes"), [{"member_id": "claude-a", "since": NOW}])
        self.assertIs(self.mute(muted=False), True)
        self.assertIs(self.mute(muted=False), False)
        self.assertEqual(self.rows("SELECT * FROM mutes"), [])
        # A member that was never muted is unmuted already.
        self.assertIs(self.mute("codex-c", False), False)

    def test_a_mute_has_no_end_time(self):
        self.mute()
        self.now = NOW + 400 * 24 * 3600
        self.assertEqual(self.muted(), ["claude-a"])
        self.assertIs(self.call(mutes.hides, "claude-a", {"seq": 1}), True)

    def test_the_summary_lists_the_muted_members(self):
        self.mute("codex-c")
        self.now = NOW + 5
        self.mute("claude-a")
        self.assertEqual(self.call(mutes.summary), {"members": ["codex-c", "claude-a"]})
        self.mute("codex-c", False)
        self.assertEqual(self.call(mutes.summary), {"members": ["claude-a"]})

    def test_a_member_that_is_not_in_the_room_is_refused(self):
        for member_id in ("nobody-z", "operator", "", None, 7):
            for muted in (True, False):
                with self.subTest(member=member_id, muted=muted):
                    self.refused(404, "unknown_member", self.mute, member_id, muted)
        self.assertEqual(self.muted(), [])

    def test_only_true_and_false_set_the_switch(self):
        for muted in (1, 0, "yes", None, "false"):
            with self.subTest(muted=muted), self.assertRaises(ValueError):
                self.mute("claude-a", muted)
        self.assertEqual(self.muted(), [])

    def test_a_mute_rolls_back_with_its_transaction(self):
        trigger_id = self.ask()
        with self.assertRaises(Refusal):
            with store.transaction("desk") as tx:
                self.assertIs(mutes.set_muted(tx, "claude-a", True), True)
                raise Refusal(503, "policy_unavailable")
        self.assertEqual((self.muted(), self.trigger(trigger_id)["state"]), ([], "open"))


class MutedTests(MuteCase):
    def test_a_mention_opens_no_trigger_for_a_muted_member_and_wakes_only_the_other(self):
        self.mute()
        seq = self.say("@claude-a and @codex-c please look")
        self.assertEqual(self.deliveries(seq), {"claude-a": "suppressed", "runner-7": "staged",
                                                "codex-c": "staged"})
        self.assertEqual(self.open_triggers(), ["codex-c"])
        self.tick()
        self.assertEqual(self.asked, [SOCKETS["codex-c"]])
        self.assertEqual((self.word(seq), self.word(seq, "codex-c")), ("muted", "woken"))
        # Later passes find nothing more.
        self.tick(APART)
        self.assertEqual(self.asked, [SOCKETS["codex-c"]])

    def test_everyone_asks_the_others_and_not_the_muted_member(self):
        self.mute()
        seq = self.say("@everyone please answer")
        self.assertEqual(self.deliveries(seq), {"claude-a": "suppressed", "runner-7": "staged",
                                                "codex-c": "staged"})
        self.assertEqual(self.open_triggers(), ["runner-7", "codex-c"])
        self.tick()
        self.assertEqual(sorted(self.asked), sorted([SOCKETS["runner-7"], SOCKETS["codex-c"]]))

    def test_a_muted_member_does_not_see_the_messages_of_that_time(self):
        self.mute()
        self.say("@claude-a please review the plan")
        self.say("Hello all.")
        self.assertEqual(self.seen(), [])

    def test_a_muted_member_cannot_post(self):
        trigger_id = self.ask()
        self.tick()
        self.mute()
        self.refused(403, "muted", self.reply, trigger_id)
        # Not with any other trigger ID either: the mute refuses before the trigger is looked at.
        self.refused(403, "muted", self.reply, "f" * 32)
        self.assertEqual(self.messages(), 1)

    def test_muting_cancels_the_open_triggers_of_that_member_and_no_other(self):
        first = self.ask()
        self.tick()
        self.now += APART
        second = self.ask()
        other = self.ask("@codex-c please look", "codex-c")
        self.asked.clear()
        self.mute()
        for trigger_id in (first, second):
            row = self.trigger(trigger_id)
            self.assertEqual((row["state"], row["reason"], row["closed_by"]), ("cancelled", "muted", "room"))
        self.assertEqual(self.trigger(other)["state"], "open")
        # The wake that was sent is closed, and the one that waited is never sent.
        self.assertEqual(self.wake_states()[first], "cancelled")
        self.tick()
        self.assertEqual(self.asked, [SOCKETS["codex-c"]])
        self.tick(wake.REPEAT_AFTER)
        self.assertNotIn(SOCKETS["claude-a"], self.asked)

    def test_the_late_reply_to_a_cancelled_trigger_is_refused_during_the_mute_and_after_it(self):
        trigger_id = self.ask()
        self.tick()
        self.mute()
        self.refused(403, "muted", self.reply, trigger_id)
        self.mute(muted=False)
        self.refused(409, "trigger_cancelled", self.reply, trigger_id)
        self.assertEqual((self.messages(), self.trigger(trigger_id)["state"]), (1, "cancelled"))


class UnmutedTests(MuteCase):
    def test_the_next_mention_wakes_the_member_and_the_old_ones_do_not(self):
        self.mute()
        old = [self.say("@claude-a please review the plan"), self.say("@everyone please answer")]
        self.tick()
        self.assertNotIn(SOCKETS["claude-a"], self.asked)
        self.asked.clear()
        self.now += APART
        self.assertIs(self.mute(muted=False), True)
        # The end of the mute asks nothing again: no trigger, no wake, no row that becomes visible.
        self.tick()
        self.tick(APART)
        self.assertEqual(self.asked, [])
        self.assertEqual([self.trigger_at("claude-a", seq) for seq in old], [None, None])
        self.assertEqual([self.deliveries(seq)["claude-a"] for seq in old], ["suppressed", "suppressed"])
        self.assertEqual(self.seen(), [])
        new = self.say("@claude-a are you there?")
        self.assertIsNotNone(self.trigger_at("claude-a", new))
        self.tick()
        self.assertEqual(self.asked, [SOCKETS["claude-a"]])
        self.assertEqual(self.seen(), [new])
        self.assertEqual([self.word(seq) for seq in old], ["muted", "muted"])

    def test_an_unmuted_member_posts_again(self):
        self.mute()
        self.mute(muted=False)
        trigger_id = self.ask()
        stored = self.reply(trigger_id)
        self.assertEqual((self.trigger(trigger_id)["state"], self.messages()), ("consumed", 2))
        self.assertEqual(self.rows("SELECT sender_id FROM messages WHERE seq = ?", (stored.seq,)),
                         [{"sender_id": "claude-a"}])


class UnreadableTests(MuteCase):
    """The table of the mutes cannot be read."""

    def drop(self):
        self.call(lambda tx: tx.execute("DROP TABLE mutes"))

    def test_the_module_is_not_healthy_and_never_says_nobody_is_muted(self):
        self.drop()
        self.assertIs(self.call(mutes.healthy), False)
        self.assertIsNone(self.call(mutes.hides, "claude-a", {"seq": 1}))
        self.assertIs(self.call(mutes.blocks_post, PostContext(
            "desk", Principal("claude-a", "agent"), "c1" * 16, "Hello.")), True)
        self.assertIsNone(self.call(mutes.summary))
        for muted in (True, False):
            with self.subTest(muted=muted):
                self.refused(503, "policy_unavailable", self.mute, "claude-a", muted)

    def test_a_post_of_a_member_is_refused(self):
        trigger_id = self.ask()
        self.drop()
        self.refused(503, "policy_unavailable", self.reply, trigger_id)
        self.assertEqual((self.messages(), self.trigger(trigger_id)["state"]), (1, "open"))

    def test_a_mention_opens_no_trigger_and_wakes_nobody(self):
        self.drop()
        seq = self.say("@everyone please answer")
        self.assertEqual(self.deliveries(seq), {member_id: "suppressed" for member_id in MEMBER_IDS})
        self.assertEqual(self.open_triggers(), [])
        self.tick()
        self.assertEqual(self.asked, [])

    def test_a_trigger_from_before_gets_no_wake_and_is_not_cancelled(self):
        trigger_id = self.ask()
        self.drop()
        self.tick()
        self.assertEqual(self.asked, [])
        self.assertEqual(self.trigger(trigger_id)["state"], "open")
        row = self.rows("SELECT state, reason FROM wake_state WHERE trigger_id = ?", (trigger_id,))
        self.assertEqual(row, [{"state": "deferred", "reason": "muted"}])


if __name__ == "__main__":
    unittest.main()
