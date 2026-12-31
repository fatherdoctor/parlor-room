"""Reply triggers: scheduled rooms, cancellation, broke-off notices, the notice of an ask whose time ended,
clock skew, pruning and no wake table.

The setup, the stand-ins and the constants are those of `test_room_triggers.py`.
All members, rooms and messages are invented.
"""

import unittest
from unittest.mock import patch

from parlor_room.room import in_order, members, store, triggers
from parlor_room.room.pipeline import Refusal

try:
    from .test_room_triggers import ACTION_KEY, HOUR, MINUTE, NOW, ROSTER, TriggerCase
except ImportError:
    from test_room_triggers import ACTION_KEY, HOUR, MINUTE, NOW, ROSTER, TriggerCase

from test_room_wake import WakeCase, REPEAT, STOP


class StoppedExpiryTests(WakeCase):
    def test_a_stop_remains_known_after_the_wake_row_is_cleared(self):
        seq = self.say("@claude-a please look")
        self.tick()
        self.tick(REPEAT)
        self.tick(STOP)
        self.read()
        self.acknowledge(seq)
        self.tick()
        self.tick(15 * MINUTE)
        self.tick()
        store.configure([database.room for database in store.Database.configured.values()])
        self.tick()
        self.assertEqual(len(self.notices()), 1)


class ScheduledTests(TriggerCase):
    preset = "scheduled"

    def test_a_later_mention_attaches_to_the_open_trigger_and_refreshes_its_life(self):
        first = self.ask()
        asked = self.trigger(first)["trigger_seq"]
        self.now = NOW + 40 * MINUTE
        seq = self.say("@claude-a and one thing more")
        row = self.trigger(first)
        self.assertEqual(self.trigger_ids(), [first])
        self.assertEqual((row["trigger_seq"], row["root_seq"], row["expires_at"]),
                         (asked, asked, NOW + 100 * MINUTE))
        self.assertEqual(self.call(triggers.open, "claude-a", seq, "operator"), first)
        # Another member has its own trigger.
        other = self.ask("@codex-c please look", "codex-c")
        self.assertEqual(self.trigger_ids(), [first, other])
        # One combined reply, also after the first 60 minutes.
        self.now = NOW + 90 * MINUTE
        reply = self.reply(first)
        self.assertEqual(self.state(first), "consumed")
        # The reply names the message that opened the ask, not the one that joined it.
        self.assertEqual(self.link(reply.seq), self.msg_id(asked))

    def test_a_new_mention_resets_a_stopped_or_unclear_wake(self):
        trigger_id = self.ask()
        for state in ("stopped", "uncertain", "sent", "repeated", "outside"):
            with self.subTest(state=state):
                self.set_wake(trigger_id, state)
                self.say("@claude-a are you there?")
                # No row: the controller looks at the trigger again.
                self.assertEqual(self.wake_states(), {})
                self.assertEqual(self.pending_ids(), [trigger_id])
        # A wake that waits is due already, and a request on its way keeps its row.
        for state in ("deferred", "sending"):
            with self.subTest(state=state):
                self.set_wake(trigger_id, state)
                self.say("@claude-a are you there?")
                self.assertEqual(self.wake_states(), {trigger_id: state})
        self.assertEqual(self.trigger_ids(), [trigger_id])

    def test_a_mention_three_hours_after_an_acknowledgement_keeps_the_later_end_and_is_due_for_a_wake(self):
        trigger_id = self.ask()
        self.set_wake(trigger_id, "sent")
        self.acknowledge(trigger_id)
        self.assertEqual(self.call(triggers.pending), [])
        self.now = NOW + 3 * HOUR
        self.say("@claude-a how far are you?")
        row = self.trigger(trigger_id)
        self.assertEqual((row["state"], row["working_at"], row["expires_at"]), ("open", NOW, NOW + 4 * HOUR))
        self.assertEqual((self.pending_ids(), self.wake_states()), ([trigger_id], {}))
        self.assertEqual(self.trigger_ids(), [trigger_id])
        # The acknowledgement stays the one of this trigger.
        self.refused(409, "trigger_consumed", self.acknowledge, trigger_id, body="Still on it.")

    def test_a_mention_never_shortens_the_life_of_an_acknowledged_trigger(self):
        trigger_id = self.ask()
        self.acknowledge(trigger_id)
        self.now = NOW + 1 * HOUR
        self.say("@claude-a how far are you?")
        self.assertEqual(self.trigger(trigger_id)["expires_at"], NOW + 4 * HOUR)
        # Near its end a new mention gives 60 minutes from the mention.
        self.now = NOW + 3 * HOUR + 30 * MINUTE
        self.say("@claude-a and now?")
        self.assertEqual(self.trigger(trigger_id)["expires_at"], NOW + 4 * HOUR + 30 * MINUTE)
        self.now = NOW + 4 * HOUR + 30 * MINUTE
        self.call(triggers.expire)
        self.assertEqual(self.state(trigger_id), "expired")

    def test_a_trigger_past_its_life_is_not_attached_to(self):
        first = self.ask()
        self.now = NOW + 60 * MINUTE
        second = self.ask()
        self.assertIsNotNone(second)
        self.assertNotEqual(first, second)
        self.assertEqual((self.state(first), self.state(second)), ("expired", "open"))

    def test_everyone_attaches_as_a_mention_of_each_member_does(self):
        first = self.ask()
        seq = self.say("@everyone please answer")
        self.assertEqual(self.rows("SELECT member_id, trigger_seq, asked_seq FROM reply_triggers ORDER BY rowid"),
                         [{"member_id": "claude-a", "trigger_seq": seq - 1, "asked_seq": seq},
                          {"member_id": "runner-7", "trigger_seq": seq, "asked_seq": None},
                          {"member_id": "codex-c", "trigger_seq": seq, "asked_seq": None}])
        self.assertEqual(self.trigger_ids()[0], first)

    def test_a_handoff_attaches_and_changes_no_wake_state(self):
        self.handoffs = 1
        held = self.ask("@codex-c please look", "codex-c")
        self.set_wake(held, "uncertain")
        self.acknowledge(held, "codex-c")
        self.now = NOW + 3 * HOUR + 30 * MINUTE
        asked = self.ask()
        reply = self.reply(asked, body="@codex-c see my notes")
        self.assertEqual(self.call(triggers.open, "codex-c", reply.seq, "claude-a", "handoff"), held)
        self.assertEqual(self.trigger(held)["expires_at"], NOW + 4 * HOUR + 30 * MINUTE)
        # Only the operator's own word makes a trigger due again.
        self.assertEqual(self.wake_states()[held], "uncertain")
        self.assertNotIn(held, self.pending_ids())
        self.assertEqual(self.rows("SELECT trigger_id FROM reply_triggers WHERE source = 'handoff'"), [])

    def test_an_operator_mention_that_joins_a_handoff_is_due_as_the_operators_ask(self):
        self.handoffs = 1
        asked = self.ask()
        root = self.trigger(asked)["root_seq"]
        reply = self.reply(asked, body="@codex-c please check this")
        held = self.call(triggers.open, "codex-c", reply.seq, "claude-a", "handoff")
        due = {"trigger_id": held, "member_id": "codex-c", "trigger_seq": reply.seq, "source": "handoff",
               "root_seq": root}
        self.assertEqual(self.call(triggers.pending), [due])
        self.set_wake(held, "outside")
        self.say("@codex-c what do you think?")
        # The controller takes the cause from `source`: as a handoff this wake would be automatic, or not sent.
        self.assertEqual(self.call(triggers.pending), [{**due, "source": "mention"}])
        self.assertEqual(self.wake_states(), {})
        # The trigger still counts as the one handoff of its root.
        self.assertEqual(self.trigger(held)["source"], "handoff")
        reply = self.reply(held, "codex-c", body="@claude-a and you?")
        self.assertIsNone(self.call(triggers.open, "claude-a", reply.seq, "codex-c", "handoff"))


class CancelTests(TriggerCase):
    def test_each_reason_of_the_room_cancels_and_is_kept(self):
        self.assertEqual(triggers.CANCEL_REASONS,
                         ("paused", "member_paused", "muted", "removed", "stopped"))
        for reason in triggers.CANCEL_REASONS:
            with self.subTest(reason=reason):
                trigger_id = self.ask()
                self.set_wake(trigger_id, "deferred")
                self.assertEqual(self.call(triggers.cancel, {"trigger": trigger_id}, reason),
                                 [(trigger_id, "claude-a")])
                row = self.trigger(trigger_id)
                self.assertEqual((row["state"], row["reason"], row["closed_at"]), ("cancelled", reason, NOW))
                self.assertEqual(self.wake_states()[trigger_id], "cancelled")
                self.refused(409, "trigger_cancelled", self.reply, trigger_id)
                # What is cancelled is not cancelled again.
                self.assertEqual(self.call(triggers.cancel, {"trigger": trigger_id}, "paused"), [])
                self.assertEqual(self.trigger(trigger_id)["reason"], reason)
        self.assertEqual((self.call(triggers.pending), self.messages()), ([], len(triggers.CANCEL_REASONS)))

    def test_each_reason_of_a_member_declines_and_is_kept(self):
        self.assertEqual(triggers.DECLINE_REASONS, ("declined", "failed", "timeout", "stopped"))
        for reason in triggers.DECLINE_REASONS:
            with self.subTest(reason=reason):
                trigger_id = self.ask()
                self.set_wake(trigger_id, "sent")
                self.assertEqual(self.decline(trigger_id, reason=reason), "cancelled")
                row = self.trigger(trigger_id)
                self.assertEqual((row["state"], row["reason"], row["outcome"]), ("cancelled", reason, None))
                self.assertEqual(self.wake_states()[trigger_id], "cancelled")
                self.refused(409, "trigger_cancelled", self.reply, trigger_id)
        self.assertEqual(self.call(triggers.pending), [])

    def test_a_decline_keeps_its_outcome_and_a_repeat_changes_nothing(self):
        trigger_id = self.ask()
        self.assertEqual(self.decline(trigger_id, reason="failed", outcome="uncertain", outcome_key=ACTION_KEY),
                         "cancelled")
        self.now = NOW + 60
        self.assertEqual(self.decline(trigger_id, reason="declined"), "cancelled")
        row = self.trigger(trigger_id)
        self.assertEqual((row["reason"], row["outcome"], row["outcome_key"], row["closed_at"]),
                         ("failed", "uncertain", ACTION_KEY, NOW))

    def test_a_decline_needs_an_open_trigger_of_the_caller_and_a_known_word(self):
        trigger_id = self.ask()
        self.refused(409, "trigger_consumed", self.decline, trigger_id, "codex-c")
        self.refused(409, "trigger_consumed", self.decline, "f" * 32)
        for fields in ({"reason": "paused"}, {"reason": None}, {"outcome": "certain"}, {"outcome_key": "k-short"}):
            with self.subTest(fields=fields):
                self.refused(422, "invalid_message", self.decline, trigger_id, **fields)
        self.assertEqual(self.state(trigger_id), "open")
        # A stop by the operator is not the member's own decline: it is no repeat.
        self.call(triggers.cancel, {"trigger": trigger_id}, "stopped")
        self.refused(409, "trigger_consumed", self.decline, trigger_id, reason="stopped")
        self.assertEqual(self.trigger(trigger_id)["closed_by"], "room")
        used = self.ask()
        self.reply(used)
        self.refused(409, "trigger_consumed", self.decline, used)
        self.assertEqual(self.state(used), "consumed")

    def test_a_cancel_for_one_member_leaves_the_others(self):
        mine = [self.ask(), self.ask()]
        other = self.ask("@codex-c please look", "codex-c")
        for trigger_id in (*mine, other):
            self.set_wake(trigger_id, "deferred")
        self.assertEqual(self.call(triggers.cancel, {"member": "claude-a"}, "member_paused"),
                         [(mine[0], "claude-a"), (mine[1], "claude-a")])
        self.assertEqual([self.trigger(trigger_id)["reason"] for trigger_id in mine], ["member_paused"] * 2)
        self.assertEqual(self.state(other), "open")
        self.assertEqual(self.wake_states(), {mine[0]: "cancelled", mine[1]: "cancelled", other: "deferred"})
        self.assertEqual(self.pending_ids(), [other])

    def test_a_cancel_by_root_takes_the_handoffs_and_every_open_ask_of_everyone(self):
        self.handoffs = 2
        root = self.say("@everyone please answer")
        # Two members have not answered, and the third one has.
        silent, asking, answered = self.trigger_ids()
        reply = self.reply(answered, "codex-c", body="@claude-a what do you think?")
        handed = self.call(triggers.open, "claude-a", reply.seq, "codex-c", "handoff")
        # An ask of its own, with another root.
        other = self.ask("@planner-b a separate question", "runner-7")
        for trigger_id in (silent, asking, handed, other):
            self.set_wake(trigger_id, "sent")
        self.assertEqual(self.trigger(handed)["root_seq"], root)
        self.assertEqual(self.call(triggers.cancel, {"root": root}, "stopped"),
                         [(silent, "claude-a"), (asking, "runner-7"), (handed, "claude-a")])
        found = {row["trigger_id"]: (row["state"], row["reason"])
                 for row in self.rows("SELECT trigger_id, state, reason FROM reply_triggers")}
        self.assertEqual(found, {silent: ("cancelled", "stopped"), asking: ("cancelled", "stopped"),
                                 handed: ("cancelled", "stopped"), answered: ("consumed", None),
                                 other: ("open", None)})
        self.assertEqual(self.wake_states(), {silent: "cancelled", asking: "cancelled", handed: "cancelled",
                                              other: "sent"})
        self.assertEqual(self.pending_ids(), [other])

    def test_a_cancel_of_all_takes_every_open_trigger(self):
        first = self.ask()
        second = self.ask("@codex-c please look", "codex-c")
        used = self.ask()
        self.reply(used)
        self.assertEqual(self.call(triggers.cancel, {"all": True}, "paused"),
                         [(first, "claude-a"), (second, "codex-c")])
        self.assertEqual([self.state(trigger_id) for trigger_id in (first, second, used)],
                         ["cancelled", "cancelled", "consumed"])

    def test_a_where_with_two_keys_raises(self):
        trigger_id = self.ask()
        with self.assertRaises(ValueError):
            self.call(triggers.cancel, {"member": "claude-a", "all": True}, "paused")
        for where in ({}, {"member_id": "claude-a"}, "claude-a", None, {"all": False}, {"root": "412"},
                      {"root": True}, {"trigger": None}, {"member": 7}):
            with self.subTest(where=where), self.assertRaises(ValueError):
                self.call(triggers.cancel, where, "paused")
        # A member's word and an invented word are no reason of the room.
        for reason in ("failed", "invented", None):
            with self.subTest(reason=reason), self.assertRaises(ValueError):
                self.call(triggers.cancel, {"all": True}, reason)
        self.assertEqual(self.state(trigger_id), "open")

    def test_a_cancel_rolls_back_with_its_transaction(self):
        trigger_id = self.ask()
        self.set_wake(trigger_id, "deferred")
        with self.assertRaises(Refusal):
            with store.transaction("desk") as tx:
                self.assertEqual(triggers.cancel(tx, {"all": True}, "paused"), [(trigger_id, "claude-a")])
                raise Refusal(503, "policy_unavailable")
        self.assertEqual((self.state(trigger_id), self.wake_states()), ("open", {trigger_id: "deferred"}))


class BrokeOffTests(TriggerCase):
    """The notice of an ask whose call broke off."""

    def notices(self):
        return self.rows("SELECT * FROM messages WHERE kind = 'notice' ORDER BY seq")

    @staticmethod
    def restart():
        store.configure([database.room for database in store.Database.configured.values()])

    def ask_planner(self):
        return self.ask("@planner-b please plan this", "runner-7")

    def test_each_reason_and_whether_a_notice_comes(self):
        for reason, count in (("failed", 1), ("timeout", 1), ("stopped", 1), ("declined", 0)):
            with self.subTest(reason=reason):
                before = len(self.notices())
                trigger_id = self.ask_planner()
                opened = self.trigger_ids()
                self.decline(trigger_id, "runner-7", reason=reason)
                found = self.notices()[before:]
                self.assertEqual(len(found), count)
                for notice in found:
                    self.assertEqual((notice["sender_id"], notice["for_seq"], notice["mentions"]),
                                     ("room", self.trigger(trigger_id)["trigger_seq"], "[]"))
                    # The handle, which is not the ID of this member.
                    self.assertTrue(notice["body"].startswith("@planner-b "))
                    self.assertEqual(len(self.rows("SELECT 1 FROM deliveries WHERE seq = ?", (notice["seq"],))),
                                     len(ROSTER))
                # A repeat, and a repeat after a restart.
                self.decline(trigger_id, "runner-7", reason=reason)
                self.restart()
                self.decline(trigger_id, "runner-7", reason=reason)
                self.assertEqual(self.notices()[before:], found)
                self.assertEqual((self.trigger_ids(), self.pending_ids()), (opened, []))
        # Each reason has words of its own.
        self.assertEqual(len({notice["body"] for notice in self.notices()}), 3)

    def test_an_ask_that_ended_another_way_gets_none(self):
        used, stopped, late = self.ask_planner(), self.ask_planner(), self.ask_planner()
        self.reply(used, "runner-7")
        self.call(triggers.cancel, {"trigger": stopped}, "stopped")
        self.now = NOW + 60 * MINUTE
        for trigger_id in (used, stopped, late):
            self.refused(409, "trigger_consumed", self.decline, trigger_id, "runner-7", reason="failed")
        self.call(triggers.expire)
        # The ask that ended another way gets none; the one whose time ended gets the one notice.
        notice, = self.notices()
        self.assertEqual((self.state(late), notice["body"], notice["sender_id"], notice["for_seq"]),
                         ("expired", "@planner-b did not answer in time.", "room", self.trigger(late)["trigger_seq"]))

    def test_a_member_that_is_gone_is_named_by_its_id(self):
        trigger_id = self.ask_planner()
        with patch.object(members, "roster", lambda tx: ()):
            self.call(triggers.decline, trigger_id, "runner-7", "failed")
        notice, = self.notices()
        self.assertIn("runner-7", notice["body"])

    def test_the_notice_and_the_decline_are_one_transaction(self):
        trigger_id = self.ask_planner()
        with patch.object(self.gates.fanout, "stage", side_effect=Refusal(503, "policy_unavailable")):
            self.refused(503, "policy_unavailable", self.decline, trigger_id, "runner-7", reason="failed")
        self.assertEqual((self.state(trigger_id), self.notices()), ("open", []))


class ExpiredAskTests(TriggerCase):
    """The one notice of an ask whose time ended without an answer."""

    def notices(self):
        return self.rows("SELECT * FROM messages WHERE kind = 'notice' ORDER BY seq")

    @staticmethod
    def restart():
        store.configure([database.room for database in store.Database.configured.values()])

    def ask_planner(self):
        return self.ask("@planner-b please plan this", "runner-7")

    # The ends of an ask, each over its own room below.

    def busy_at_each_look(self):
        trigger_id = self.ask_planner()
        self.set_wake(trigger_id, "deferred")  # the endpoint said "busy" at each look
        self.now = NOW + 60 * MINUTE

    def gone(self):
        self.ask_planner()
        self.active.discard("runner-7")
        self.now = NOW + 60 * MINUTE

    def after_i_work_on_it(self):
        trigger_id = self.ask_planner()
        self.acknowledge(trigger_id, "runner-7")
        self.now = NOW + 5 * MINUTE + 4 * HOUR

    def answered(self):
        trigger_id = self.ask_planner()
        self.reply(trigger_id, "runner-7")
        self.now = NOW + 60 * MINUTE

    def declined(self):
        trigger_id = self.ask_planner()
        self.decline(trigger_id, "runner-7", reason="declined")
        self.now = NOW + 60 * MINUTE

    def stopped_by_the_operator(self):
        trigger_id = self.ask_planner()
        self.call(triggers.cancel, {"trigger": trigger_id}, "stopped")
        self.now = NOW + 60 * MINUTE

    def after_wakes_stopped(self):
        trigger_id = self.ask_planner()
        self.set_wake(trigger_id, "stopped")  # the room had written "Wakes stopped" for this ask
        self.now = NOW + 60 * MINUTE

    def a_handoff(self):
        self.handoffs = 5
        asked = self.ask()
        reply = self.reply(asked, body="@planner-b what do you think?")
        self.call(triggers.open, "runner-7", reply.seq, "claude-a", "handoff")
        self.now = NOW + 60 * MINUTE

    def an_ask_in_an_order(self):
        """The order passes the silent member over with its notice, and later the time of the same ask ends."""
        self.settings.update(in_order=True, reply_wait=3 * MINUTE)
        self.reply(self.ask("@claude-a and @planner-b please look"))
        self.call(in_order.advance)
        self.now = NOW + 3 * MINUTE
        self.call(in_order.advance)
        self.assertEqual((len(self.notices()), len(self.trigger_ids())), (1, 2))
        self.now = NOW + 60 * MINUTE

    def test_the_number_of_notices_after_two_passes_and_a_restart(self):
        cases = (("busy at each look", self.busy_at_each_look, 1),
                 ("gone", self.gone, 1),
                 ("after 'I work on it'", self.after_i_work_on_it, 1),
                 ("answered", self.answered, 0),
                 ("declined", self.declined, 0),
                 ("stopped by the operator", self.stopped_by_the_operator, 0),
                 ("after 'Wakes stopped'", self.after_wakes_stopped, 0),
                 ("a handoff", self.a_handoff, 0),
                 ("an ask in an order", self.an_ask_in_an_order, 1))
        for name, end, number in cases:
            with self.subTest(name=name):
                # A new room for each case: the notice of one case is no repeat of another.
                self.doCleanups()
                self.setUp()
                end()
                self.call(triggers.expire)
                self.call(triggers.expire)
                self.restart()
                self.call(triggers.expire)
                self.assertEqual(self.call(triggers.pending), [])
                self.assertEqual(len(self.notices()), number)

    def test_whichever_call_ends_the_ask_writes_the_notice(self):
        calls = (("expire", lambda other: self.call(triggers.expire)),
                 ("pending", lambda other: self.call(triggers.pending)),
                 ("cancel", lambda other: self.call(triggers.cancel, {"all": True}, "paused")),
                 ("a new ask", lambda other: self.ask("@codex-c please look", "codex-c")),
                 ("a reply to another ask", lambda other: self.reply(other)),
                 ("a decline of another ask", lambda other: self.decline(other)))
        for name, end in calls:
            with self.subTest(name=name):
                self.doCleanups()
                self.setUp()
                late, other = self.ask_planner(), self.ask()
                self.acknowledge(other)  # it stays open for 4 hours
                self.now = NOW + 60 * MINUTE
                end(other)
                self.assertEqual((self.state(late), [notice["for_seq"] for notice in self.notices()]),
                                 ("expired", [self.trigger(late)["trigger_seq"]]))


class ClockTests(TriggerCase):
    def test_a_time_later_than_the_clock_is_written_back(self):
        trigger_id = self.ask()
        # The clock was set back by two hours: the trigger lives one life from this read, not three hours.
        self.now = NOW - 2 * HOUR
        self.call(triggers.expire)
        row = self.trigger(trigger_id)
        self.assertEqual((row["state"], row["opened_at"], row["expires_at"]), ("open", NOW - 2 * HOUR, NOW - HOUR))
        self.now = NOW - HOUR
        self.call(triggers.expire)
        self.assertEqual(self.state(trigger_id), "expired")

    def test_the_time_of_an_acknowledgement_is_written_back_too(self):
        trigger_id = self.ask()
        self.acknowledge(trigger_id)
        self.now = NOW - 6 * HOUR
        self.call(triggers.expire)
        row = self.trigger(trigger_id)
        self.assertEqual((row["state"], row["working_at"], row["expires_at"]),
                         ("open", NOW - 6 * HOUR, NOW - 2 * HOUR))


class PruneTests(TriggerCase):
    def test_prune_drops_the_rows_below_its_number(self):
        first, second = self.ask(), self.ask()
        self.assertIsNone(self.call(triggers.prune, self.trigger(second)["trigger_seq"]))
        self.assertEqual(self.trigger_ids(), [second])
        self.assertNotIn(first, self.trigger_ids())


class NoWakeTableTests(TriggerCase):
    """While `wake.py` is a stub, the table `wake_state` does not exist."""

    preset = "scheduled"
    wake_table = False

    def test_a_trigger_attaches_is_cancelled_and_expires_without_the_table(self):
        self.assertEqual(self.rows("SELECT name FROM sqlite_master WHERE name = 'wake_state'"), [])
        trigger_id = self.ask()
        self.say("@claude-a and one thing more")
        self.assertEqual(self.trigger_ids(), [trigger_id])
        self.assertEqual(self.call(triggers.cancel, {"member": "claude-a"}, "muted"), [(trigger_id, "claude-a")])
        late = self.ask()
        self.now = NOW + 60 * MINUTE
        self.call(triggers.expire)
        self.assertEqual((self.state(trigger_id), self.state(late)), ("cancelled", "expired"))


if __name__ == "__main__":
    unittest.main()
