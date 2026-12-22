"""Handoffs (room design, section 6.7) over the real store in a temporary folder, through the real pipelines.

The room, the members and the stand-ins are those of tests/test_room_triggers.py; the mention parser is the real
one, because a handoff follows the order of the names. All members, rooms and messages are invented.
"""

import unittest
from unittest.mock import patch

from parlor_room.room import mentions, mutes, triggers
from parlor_room.room.pipeline import Delivery

from test_room_triggers import HOUR, MINUTE, NOW, TriggerCase

REAL_PARSE = mentions.parse
HANDLES = {"claude-a": "claude-a", "runner-7": "planner-b", "codex-c": "codex-c"}
LIMIT = "Handoff limit reached for this message."


class HandoffCase(TriggerCase):
    def setUp(self):
        super().setUp()
        parser = patch.object(mentions, "parse", REAL_PARSE)
        parser.start()
        self.addCleanup(parser.stop)
        self.handoffs = 5

    def hand(self, trigger_id, member_id, *targets, **fields):
        """The member replies to its trigger and names the targets; return the triggers that this opened."""
        names = " and ".join("@" + HANDLES[target] for target in targets)
        reply = self.reply(trigger_id, member_id, body=f"{names} please check this", **fields)
        return self.rows("SELECT * FROM reply_triggers WHERE trigger_seq = ? ORDER BY rowid", (reply.seq,))

    def hand_one(self, trigger_id, member_id, target):
        """As `hand` for one target that gets the handoff; return the ID of its trigger."""
        opened = self.hand(trigger_id, member_id, target)
        self.assertEqual([row["member_id"] for row in opened], [target])
        return opened[0]["trigger_id"]

    def notices(self):
        return self.rows("SELECT * FROM messages WHERE kind = 'notice' ORDER BY seq")

    def handed(self):
        return self.rows("SELECT COUNT(*) AS number FROM reply_triggers WHERE source = 'handoff'")[0]["number"]

    def run_chain(self, *ring):
        """The operator asks the first of the ring, and each member names the next one until nothing opens. Return
        the opened handoffs and the number of replies."""
        trigger_id, opened, replies = self.ask(), [], 0
        while True:
            member_id, target = ring[replies % len(ring)], ring[(replies + 1) % len(ring)]
            self.now += 90
            found = self.hand(trigger_id, member_id, target)
            replies += 1
            if not found:
                return opened, replies
            self.assertLess(replies, 20, "the chain does not end")
            opened += found
            trigger_id = found[0]["trigger_id"]


class LimitTests(HandoffCase):
    def test_with_the_setting_at_0_nothing_opens(self):
        self.handoffs = 0
        trigger_id = self.ask()
        reply = self.reply(trigger_id, body="@codex-c please check this")
        self.assertEqual(self.trigger_ids(), [trigger_id])
        # A direct call with the same reply opens nothing either: the module asks the policy itself.
        self.assertEqual(self.call(triggers.handoff, trigger_id, reply,
                                   [Delivery("codex-c", "staged", mentioned=True)]), [])
        # An answer that is no number counts as 0.
        for answer in (True, "2", None, -1):
            with self.subTest(answer=answer):
                self.handoffs = answer
                self.assertEqual(self.hand(self.ask(), "claude-a", "codex-c"), [])
        self.assertEqual((self.handed(), self.notices()), (0, []))

    def test_a_loop_of_two_opens_five_and_the_sixth_is_text_with_one_notice(self):
        opened, replies = self.run_chain("claude-a", "codex-c")
        self.assertEqual([row["member_id"] for row in opened],
                         ["codex-c", "claude-a", "codex-c", "claude-a", "codex-c"])
        self.assertEqual([row["round"] for row in opened], [1, 2, 3, 4, 5])
        self.assertEqual({(row["source"], row["root_seq"]) for row in opened}, {("handoff", 1)})
        self.assertEqual((replies, self.call(triggers.pending)), (6, []))
        notice, = self.notices()
        self.assertEqual((notice["body"], notice["sender_id"], notice["mentions"]), (LIMIT, "room", "[]"))
        # The notice comes after the reply that it is about, and it is in the feed of every member.
        self.assertEqual(notice["seq"], self.rows("SELECT MAX(seq) AS seq FROM messages")[0]["seq"])
        self.assertEqual(len(self.rows("SELECT 1 FROM deliveries WHERE seq = ?", (notice["seq"],))), 3)

    def test_a_ring_of_three_stops_at_five(self):
        opened, replies = self.run_chain("claude-a", "runner-7", "codex-c")
        self.assertEqual([row["member_id"] for row in opened],
                         ["runner-7", "codex-c", "claude-a", "runner-7", "codex-c"])
        self.assertEqual((replies, len(self.notices())), (6, 1))

    def test_five_is_the_ceiling_whatever_the_policy_answers(self):
        self.handoffs = 9
        opened, _ = self.run_chain("claude-a", "codex-c")
        self.assertEqual(len(opened), 5)

    def test_a_reply_that_names_two_members_uses_two(self):
        self.handoffs = 3
        first, second = self.hand(self.ask(), "claude-a", "codex-c", "runner-7")
        # In the order of the names, which is not the order of the roster.
        self.assertEqual([first["member_id"], second["member_id"]], ["codex-c", "runner-7"])
        self.assertEqual((first["round"], second["round"]), (1, 1))
        third = self.hand_one(first["trigger_id"], "codex-c", "claude-a")
        # Three are used: neither of the others opens one more.
        self.assertEqual(self.hand(second["trigger_id"], "runner-7", "codex-c"), [])
        self.assertEqual(self.hand(third, "claude-a", "codex-c", "runner-7"), [])
        self.assertEqual((self.handed(), len(self.notices())), (3, 1))

    def test_the_limit_can_stop_the_second_name_of_one_reply(self):
        self.handoffs = 1
        opened = self.hand(self.ask(), "claude-a", "runner-7", "codex-c")
        self.assertEqual([row["member_id"] for row in opened], ["runner-7"])
        self.assertEqual(len(self.notices()), 1)

    def test_the_same_handoff_is_found_again_at_the_limit_and_another_one_is_refused(self):
        self.handoffs = 1
        handed = self.hand_one(self.ask(), "claude-a", "codex-c")
        seq = self.trigger(handed)["trigger_seq"]
        self.assertEqual(self.call(triggers.open, "codex-c", seq, "claude-a", "handoff"), handed)
        self.assertIsNone(self.call(triggers.open, "runner-7", seq, "claude-a", "handoff"))
        # One that ended stays ended.
        self.call(triggers.cancel, {"trigger": handed}, "paused")
        self.assertIsNone(self.call(triggers.open, "codex-c", seq, "claude-a", "handoff"))
        self.assertEqual(self.handed(), 1)

    def test_two_operator_messages_count_apart(self):
        self.handoffs = 1
        one, two = self.ask(), self.ask()
        first = self.hand_one(one, "claude-a", "codex-c")
        second = self.hand_one(two, "claude-a", "codex-c")
        self.assertNotEqual(self.trigger(first)["root_seq"], self.trigger(second)["root_seq"])
        self.assertEqual(self.notices(), [])
        # Each chain has reached its own limit, and each has its own notice.
        for number, trigger_id in enumerate((first, second), 1):
            self.assertEqual(self.hand(trigger_id, "codex-c", "claude-a"), [])
            self.assertEqual(len(self.notices()), number)

    def test_a_handoff_that_expired_or_was_cancelled_still_counts(self):
        self.handoffs = 1
        self.say("@claude-a and @codex-c please look")
        one, two = self.trigger_ids()
        handed = self.hand_one(one, "claude-a", "runner-7")
        self.call(triggers.cancel, {"trigger": handed}, "paused")
        self.assertEqual(self.hand(two, "codex-c", "claude-a"), [])
        self.assertEqual((self.handed(), len(self.notices())), (1, 1))


class TargetTests(HandoffCase):
    def test_a_muted_member_gets_none(self):
        trigger_id = self.ask()
        with patch.object(mutes, "hides", lambda tx, member_id, message: member_id == "codex-c"):
            opened = self.hand(trigger_id, "claude-a", "codex-c", "runner-7")
        self.assertEqual([row["member_id"] for row in opened], ["runner-7"])

    def test_a_paused_member_gets_none(self):
        trigger_id = self.ask()
        self.paused = {"codex-c"}
        opened = self.hand(trigger_id, "claude-a", "codex-c", "runner-7")
        self.assertEqual([row["member_id"] for row in opened], ["runner-7"])

    def test_an_offline_member_gets_none(self):
        trigger_id = self.ask()
        self.active.discard("codex-c")
        opened = self.hand(trigger_id, "claude-a", "codex-c", "runner-7")
        self.assertEqual([row["member_id"] for row in opened], ["runner-7"])

    def test_the_sending_member_gets_none(self):
        opened = self.hand(self.ask(), "claude-a", "claude-a", "codex-c")
        self.assertEqual([row["member_id"] for row in opened], ["codex-c"])

    def test_a_member_that_may_get_none_causes_no_notice_at_the_limit(self):
        self.handoffs = 1
        handed = self.hand_one(self.ask(), "claude-a", "codex-c")
        self.paused = {"runner-7"}
        self.assertEqual(self.hand(handed, "codex-c", "runner-7"), [])
        self.assertEqual(self.notices(), [])

    def test_a_second_ask_in_one_chain_adds_none(self):
        self.say("@claude-a and @codex-c please look")
        one, two = self.trigger_ids()
        self.hand_one(one, "claude-a", "runner-7")
        self.assertEqual(self.hand(two, "codex-c", "runner-7"), [])
        self.assertEqual((self.handed(), self.notices()), (1, []))

    def test_after_everyone_only_a_member_that_has_answered_gets_one(self):
        root = self.say("@everyone please answer")
        asked = {row["member_id"]: row["trigger_id"]
                 for row in self.rows("SELECT member_id, trigger_id FROM reply_triggers")}
        # codex-c has its own ask of this message still open.
        self.assertEqual(self.hand(asked["claude-a"], "claude-a", "codex-c"), [])
        handed = self.hand_one(asked["codex-c"], "codex-c", "claude-a")
        row = self.trigger(handed)
        self.assertEqual((row["root_seq"], row["round"], row["source"]), (root, 1, "handoff"))

    def test_a_member_that_the_operator_stopped_gets_none_until_the_next_operator_message(self):
        self.say("@claude-a and @codex-c please look")
        one, two = self.trigger_ids()
        self.call(triggers.cancel, {"trigger": two}, "stopped")
        handed = self.hand(one, "claude-a", "codex-c", "runner-7")
        self.assertEqual([row["member_id"] for row in handed], ["runner-7"])
        # Whoever names it later in the chain.
        self.assertEqual(self.hand(handed[0]["trigger_id"], "runner-7", "codex-c"), [])
        self.assertEqual(self.notices(), [])
        self.hand_one(self.ask(), "claude-a", "codex-c")

    def test_a_stopped_handoff_is_not_handed_again(self):
        self.say("@claude-a and @codex-c please look")
        one, two = self.trigger_ids()
        self.call(triggers.cancel, {"trigger": self.hand_one(one, "claude-a", "runner-7")}, "stopped")
        self.assertEqual(self.hand(two, "codex-c", "runner-7"), [])

    def test_only_a_stop_by_the_operator_closes_the_chain_to_a_member(self):
        self.say("@claude-a and @codex-c please look")
        one, two = self.trigger_ids()
        self.decline(two, "codex-c", reason="stopped")
        self.hand_one(one, "claude-a", "codex-c")


class ReplyTests(HandoffCase):
    def test_only_a_final_reply_hands_off(self):
        trigger_id = self.ask()
        note = self.acknowledge(trigger_id, body="On it, with @codex-c.")
        self.assertEqual(self.trigger_ids(), [trigger_id])
        named = [Delivery("codex-c", "staged", mentioned=True)]
        self.assertEqual(self.call(triggers.handoff, trigger_id, note, named), [])
        self.assertIsNone(self.trigger(trigger_id)["reply_seq"])
        # The final reply still can.
        self.hand_one(trigger_id, "claude-a", "codex-c")

    def test_a_reply_counts_only_for_the_trigger_that_it_used(self):
        used, other = self.ask(), self.ask()
        self.handoffs = 0
        reply = self.reply(used, body="@codex-c please check this")
        self.handoffs = 5
        named = [Delivery("codex-c", "staged", mentioned=True)]
        for trigger_id in (other, "f" * 32, None):
            with self.subTest(trigger_id=trigger_id):
                self.assertEqual(self.call(triggers.handoff, trigger_id, reply, named), [])
        self.assertEqual(self.handed(), 0)
        self.assertEqual(len(self.call(triggers.handoff, used, reply, named)), 1)

    def test_a_name_without_a_visible_delivery_gets_none(self):
        used = self.ask()
        self.handoffs = 0
        reply = self.reply(used, body="@codex-c please check this")
        self.handoffs = 5
        for deliveries in ([], [Delivery("codex-c", "suppressed", mentioned=True)], [Delivery("codex-c", "staged")],
                           [Delivery("runner-7", "staged", mentioned=True)]):
            with self.subTest(deliveries=deliveries):
                self.assertEqual(self.call(triggers.handoff, used, reply, deliveries), [])

    def test_the_reply_is_recorded_on_the_used_trigger(self):
        trigger_id = self.ask()
        reply = self.reply(trigger_id)
        self.assertEqual(self.trigger(trigger_id)["reply_seq"], reply.seq)

    def test_a_repeated_post_opens_nothing_more(self):
        trigger_id = self.ask()
        for _ in range(2):
            self.assertEqual(len(self.hand(trigger_id, "claude-a", "codex-c", client_msg_id="c2" * 16)), 1)
        self.assertEqual(self.handed(), 1)

    def test_a_handoff_trigger_allows_one_acknowledgement_and_one_reply(self):
        handed = self.hand_one(self.ask(), "claude-a", "codex-c")
        self.refused(409, "trigger_consumed", self.reply, handed, "runner-7")
        self.acknowledge(handed, "codex-c")
        self.refused(409, "trigger_consumed", self.acknowledge, handed, "codex-c", body="Still on it.")
        self.reply(handed, "codex-c")
        self.refused(409, "trigger_consumed", self.reply, handed, "codex-c", body="Once more.")

    def test_a_handoff_trigger_expires_after_60_minutes(self):
        self.now = NOW + 10 * MINUTE
        handed = self.hand_one(self.ask(), "claude-a", "codex-c")
        self.now += 60 * MINUTE - 1
        self.call(triggers.expire)
        self.assertEqual(self.state(handed), "open")
        self.now += 1
        self.refused(409, "trigger_expired", self.reply, handed, "codex-c")

    def test_a_trigger_that_opened_60_minutes_after_its_operator_message_hands_nothing_on(self):
        for minutes, count in ((60, 1), (61, 0)):
            with self.subTest(minutes=minutes):
                self.now = start = NOW + minutes * 24 * HOUR
                trigger_id = self.ask()
                self.acknowledge(trigger_id)
                # An acknowledged trigger lives longer, and its own opening was in time.
                self.now = start + minutes * MINUTE
                handed = self.hand_one(trigger_id, "claude-a", "codex-c")
                self.assertEqual(len(self.hand(handed, "codex-c", "runner-7")), count)
        self.assertEqual(self.notices(), [])


class ScheduledTests(HandoffCase):
    preset = "scheduled"

    def test_a_handoff_attaches_to_an_open_trigger_of_another_message(self):
        held = self.ask("@codex-c please look", "codex-c")
        asked = self.ask()
        self.assertEqual(self.hand(asked, "claude-a", "codex-c"), [])
        self.assertEqual((self.trigger_ids(), self.handed(), self.notices()), ([held, asked], 0, []))

    def test_a_stop_of_a_trigger_that_the_operator_message_joined_holds_for_its_chain(self):
        held = self.ask("@codex-c please look", "codex-c")
        asked = self.ask("@claude-a and @codex-c one thing more")
        self.call(triggers.cancel, {"trigger": held}, "stopped")
        self.assertEqual(self.hand(asked, "claude-a", "codex-c"), [])
        self.assertEqual(self.handed(), 0)


if __name__ == "__main__":
    unittest.main()
