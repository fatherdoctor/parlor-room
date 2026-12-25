"""The answers in order (`room/in_order.py`), over a real server and the real room modules.

The room of tests/test_room_menu_api.py with one more member: the endpoint of a member and the thread of the wake
controller are stand-ins, and a test makes each look itself (`tick`) on a simulated clock. All rooms, members and
messages are invented.
"""

import json
import unittest
from unittest.mock import patch

from parlor_room.room import endpoint, in_order, members, pipeline, policy, store, wake
from parlor_room.room.endpoint import Answer
from parlor_room.room.pipeline import PostContext, Principal
from parlor_room.routes import Device

from test_room_menu_api import LIVE, LIVE_SOCKET, RUNNER, RUNNER_SOCKET, MenuCase

FIRST, SECOND, THIRD = "claude-a", "planner-b", "scout-c"
THIRD_SOCKET = "/nonexistent/scout.sock"
SCOUT = {"runner": {"id": THIRD, "label": "Scout", "provider": "codex", "uid": 4244}, "handle": THIRD,
         "wake_socket": THIRD_SOCKET, "token_sha256": "ef" * 32}
SOCKETS = {FIRST: LIVE_SOCKET, SECOND: RUNNER_SOCKET, THIRD: THIRD_SOCKET}
LATE = "@claude-a did not answer in time."
OFF = "Answers in order was turned off. Nobody else is asked for this message."


class OrderCase(MenuCase):
    def block(self, name, rows, **fields):
        return super().block(name, [LIVE, RUNNER, SCOUT] if name == "desk" else rows, **fields)

    # The operator's side.

    def settings_of(self):
        with store.transaction("desk") as tx:
            return policy.summary(tx)

    def set_order(self, in_order=True, order=None, **fields):
        body = {"room": "desk", "revision": self.settings_of()["revision"], "in_order": in_order, "order": order, **fields}
        return self.request("order", body)

    def apply(self, **change):
        """A setting that no route changes yet."""
        with store.transaction("desk") as tx:
            policy.SECTION.apply(tx, change, policy.summary(tx)["revision"])

    # The member's side.

    def asks(self, member_id):
        return [item["seq"] for item in self.read(member_id)["triggers"]]

    def context(self, member_id, seq, body="", **fields):
        (trigger_id,), = self.rows("SELECT trigger_id FROM reply_triggers WHERE member_id = ? AND trigger_seq = ?", member_id, seq)
        self.count += 1
        return PostContext("desk", Principal(member_id, "agent"), f"{self.count:032x}", body, trigger_id=trigger_id, **fields)

    def answer(self, member_id, seq, body="Reviewed."):
        return pipeline.member_post(pipeline.real_gates(), self.context(member_id, seq, body)).seq

    def working(self, member_id, seq):
        return pipeline.member_working(pipeline.real_gates(), self.context(member_id, seq, "On it.")).seq

    def decline(self, member_id, seq, reason="declined"):
        pipeline.member_decline(pipeline.real_gates(), self.context(member_id, seq, reason=reason))

    def acknowledge(self, member_id):
        with store.transaction("desk") as tx:
            newest = tx.execute("SELECT MAX(seq) FROM messages").fetchone()[0]
            pipeline.real_gates().fanout.ack(tx, member_id, newest)

    # What the room did.

    def steps(self, seq):
        return self.rows("SELECT member_id, \"round\", state, reason FROM reply_triggers WHERE trigger_seq = ?"
                         " ORDER BY \"round\", rowid", seq)

    def open_for(self, seq):
        return [member_id for member_id, _, state, _ in self.steps(seq) if state == "open"]

    def notices(self):
        return [body for body, in self.rows("SELECT body FROM messages WHERE kind = 'notice' ORDER BY seq")]


class TurnTests(OrderCase):
    def test_the_second_starts_from_the_correction_of_the_first_and_the_third_passes(self):
        self.assertEqual(self.set_order()[0], 200)
        ask = self.say("@everyone The bridge opened in 1950. What follows for the plan?")
        self.tick()
        feed = self.read(SECOND)
        # It sees the ask, and nothing tells it to begin.
        self.assertEqual((self.asked, [item["seq"] for item in feed["items"]]), ([LIVE_SOCKET], [ask]))
        self.assertEqual((feed["triggers"], feed.get("person_new")), ([], None))
        self.acknowledge(SECOND)
        line = self.working(FIRST, ask)
        correction = self.answer(FIRST, ask, "It opened in 1960, so the plan starts ten years later.")
        self.tick()
        self.assertEqual(self.asked, [LIVE_SOCKET, RUNNER_SOCKET])
        feed = self.read(SECOND)
        self.assertEqual([item["seq"] for item in feed["triggers"]], [ask])
        self.assertEqual([item["seq"] for item in feed["items"]], [correction])
        self.assertEqual(self.rows("SELECT DISTINCT state FROM deliveries WHERE seq = ?", line), [("suppressed",)])
        self.answer(SECOND, ask, "From 1960 on, the second part fits.")
        self.tick()
        self.assertEqual(self.asks(THIRD), [ask])
        self.decline(THIRD, ask)
        self.tick()
        self.assertEqual(self.steps(ask), [(FIRST, 1, "consumed", None), (SECOND, 2, "consumed", None),
                                           (THIRD, 3, "cancelled", "declined")])
        self.assertEqual((self.asked, self.notices()), (list(SOCKETS.values()), []))
        self.now += 60
        again = self.say("@everyone And now?")
        self.tick()
        self.assertEqual((self.open_for(again), self.asked[3:]), ([FIRST], [LIVE_SOCKET]))

    def test_what_is_no_turn_asks_all_at_once_as_before(self):
        everyone = "@everyone please look"
        cases = (("the setting is off", {}, everyone, [FIRST, SECOND, THIRD]),
                 ("the preset is scheduled", {"in_order": True, "preset": "scheduled"}, everyone, [FIRST, SECOND, THIRD]),
                 ("one name", {"in_order": True}, "@planner-b please look", [SECOND]),
                 ("no name", {"in_order": True}, "Please look", []))
        for name, room, text, asked in cases:
            with self.subTest(name):
                self.apply(room={"in_order": None, "preset": None, **room})
                self.asked.clear()
                ask = self.say(text)
                self.assertEqual(self.steps(ask), [(member_id, 0, "open", None) for member_id in asked])
                self.assertEqual(self.rows("SELECT member_id, state FROM deliveries WHERE seq = ? ORDER BY rowid", ask),
                                 [(FIRST, "staged"), (SECOND, "staged"), (THIRD, "staged")])
                self.assertEqual(self.rows("SELECT asked_seq FROM reply_triggers WHERE asked_seq IS NOT NULL"), [])
                self.tick()
                self.assertEqual(self.asked, [SOCKETS[member_id] for member_id in asked])
                if "in_order" not in room and asked:
                    self.assertEqual(self.rows("SELECT DISTINCT state FROM deliveries WHERE seq = ?",
                                               self.working(FIRST, ask)), [("staged",)])
                for member_id in asked:
                    self.assertEqual(self.asks(member_id), [ask])
                    self.answer(member_id, ask)
                self.tick(200)
                self.assertEqual((len(self.steps(ask)), self.notices()), (len(asked), []))
        self.apply(room={"preset": None, "in_order": True})
        self.call("remove", member=SECOND)
        self.call("remove", member=THIRD)
        self.assertEqual(self.steps(self.say("One agent is left")), [(FIRST, 0, "open", None)])

    def test_who_is_first(self):
        cases = ((None, "@everyone look", [FIRST, SECOND, THIRD]),
                 ([THIRD, FIRST, SECOND], "@everyone look", [THIRD, FIRST, SECOND]),
                 # An ID that is not here is skipped, and an agent that is not in the list comes after it.
                 (["gone-z", SECOND], "@everyone look", [SECOND, FIRST, THIRD]),
                 # Names have their own order.
                 ([FIRST, SECOND, THIRD], "@scout-c and @claude-a look", [THIRD, FIRST]))
        for order, text, wanted in cases:
            with self.subTest(order=order, text=text):
                self.assertEqual(self.set_order(order=order)[0], 200)
                ask = self.say(text)
                for number, member_id in enumerate(wanted, 1):
                    self.assertEqual((self.open_for(ask), len(self.steps(ask))), ([member_id], number))
                    self.answer(member_id, ask)
                    self.tick(20)
                self.assertEqual(self.open_for(ask), [])

    def test_a_message_without_a_name_asks_everybody_where_the_owner_chose_it(self):
        every = [FIRST, SECOND, THIRD]
        cases = ((None, "Please look", []), ("wait", "Please look", []),
                 ("wake_everybody", "Please look", every),
                 ("wake_everybody", "@nobody-here please look", every),
                 ("wake_everybody", "\\@planner-b please look", every),
                 ("wake_everybody", "@everyone please look", every),
                 ("wake_everybody", "@planner-b please look", [SECOND]))
        for setting, text, asked in cases:
            with self.subTest(without_name=setting, text=text):
                self.apply(room={"without_name": setting})
                ask = self.say(text)
                self.assertEqual(self.open_for(ask), asked)
        self.call("mute", member=THIRD)
        self.assertEqual(self.open_for(self.say("Please look")), [FIRST, SECOND], "the muted one is not asked")
        self.assertEqual(self.open_for(self.say("@scout-c please look")), [], "named and muted is still named")
        self.apply(room={"in_order": True})
        ask = self.say("Please look")
        self.assertEqual(self.steps(ask), [(FIRST, 1, "open", None)], "the turn starts with the first one")
        before = self.rows("SELECT COUNT(*) FROM reply_triggers")[0][0]
        self.apply(room={"without_name": None})
        self.assertEqual(self.rows("SELECT COUNT(*) FROM reply_triggers")[0][0], before,
                         "what is there asks nobody new")


class StepTests(OrderCase):
    def test_each_end_of_a_step(self):
        unfinished = "@claude-a did not finish: "
        # The end, the seconds that it takes, the state of the step after it, and the one notice.
        cases = (("reply", lambda ask: self.answer(FIRST, ask), 0, ("consumed", None), []),
                 ("pass", lambda ask: self.decline(FIRST, ask), 0, ("cancelled", "declined"), []),
                 *((reason, lambda ask, reason=reason: self.decline(FIRST, ask, reason), 0, ("cancelled", reason),
                    [unfinished + words]) for reason, words in (("failed", "the call failed."),
                                                                ("timeout", "it ran out of time."),
                                                                ("stopped", "it was stopped."))),
                 ("silence", lambda ask: None, 180, ("open", None), [LATE]),
                 ("silence after working", lambda ask: self.working(FIRST, ask), 3600, ("open", None), [LATE]),
                 ("silence over a long stop", lambda ask: None, 3 * 3600, ("expired", None), [LATE]),
                 ("muted", lambda ask: self.call("mute"), 0, ("cancelled", "muted"), []),
                 ("taken out", lambda ask: self.call("remove"), 0, ("cancelled", "removed"),
                  ["Claude desk left the room."]))
        for name, end, seconds, state, notices in cases:
            with self.subTest(name):
                # A new room for each case: the limits of the wakes count over all of them.
                self.doCleanups()
                self.setUp()
                self.set_order()
                ask = self.say("@everyone please look")
                self.tick()
                end(ask)
                if state[0] == "open":
                    self.tick(seconds - 1)
                    self.assertEqual((self.open_for(ask), self.asked), ([FIRST], [LIVE_SOCKET]))
                    seconds = 1
                self.tick(seconds)
                self.assertEqual(self.steps(ask), [(FIRST, 1, *state), (SECOND, 2, "open", None)])
                self.assertEqual((self.asked, self.notices()), ([LIVE_SOCKET, RUNNER_SOCKET], notices))
                self.tick()
                self.assertEqual((len(self.steps(ask)), self.notices()), (2, notices))

    def test_a_member_that_cannot_be_asked_at_its_turn_is_passed_over_for_good(self):
        away, said = set(), []
        real = members.active
        self.enterContext(patch.object(members, "active", lambda tx, member_id: member_id not in away and real(tx, member_id)))
        cases = (("offline", lambda on: away.add(SECOND) if on else away.clear(), "away"),
                 ("paused", lambda on: self.apply(members={SECOND: {"paused": on}}), "member_paused"),
                 ("muted", lambda on: self.call("mute", member=SECOND, muted=on), "muted"))
        self.set_order()
        for name, change, reason in cases:
            for early in (True, False):
                with self.subTest(name, before_the_message=early):
                    if early:
                        change(True)
                    ask = self.say("@claude-a @planner-b @scout-c please look")
                    if not early:
                        change(True)
                    self.tick(20)
                    self.answer(FIRST, ask)
                    self.tick()
                    self.assertEqual(self.steps(ask)[1:], [(SECOND, 2, "cancelled", reason), (THIRD, 3, "open", None)])
                    change(False)
                    self.answer(THIRD, ask)
                    self.tick(20)
                    self.assertEqual(self.open_for(ask), [], "it is not asked when it is back")
                    said.append(f"@planner-b was skipped: it was {name}.")
                    self.assertEqual(self.notices(), said, "one notice for each skipped step")
        self.assertNotIn(RUNNER_SOCKET, self.asked)

    def test_a_member_that_left_is_not_asked_for_what_was_said_before(self):
        self.set_order()
        for name, back in (("still out at its turn", False), ("back before its turn", True)):
            for reads in (True, False):
                with self.subTest(name, reads=reads):
                    ask = self.say("@claude-a @planner-b @scout-c please look")
                    if reads:
                        self.read(SECOND)
                        self.acknowledge(SECOND)
                    self.call("remove", member=SECOND)
                    if back:
                        self.call("add", member=SECOND)
                    self.tick()
                    self.assertEqual(self.open_for(ask), [FIRST], "the open step is still the last one of the turn")
                    self.answer(FIRST, ask)
                    self.tick()
                    self.assertEqual(self.steps(ask), [(SECOND, 0, "cancelled", "removed"), (FIRST, 1, "consumed", None),
                                                       (THIRD, 2, "open", None)])
                    if not back:
                        self.call("add", member=SECOND)
                    self.answer(THIRD, ask)
                    self.tick(20)
                    self.assertEqual((self.open_for(ask), self.asks(SECOND)), ([], []))
        self.assertFalse([body for body in self.notices() if "skipped" in body], "the room said that it left")
        self.assertNotIn(RUNNER_SOCKET, self.asked)
        self.assertEqual(self.open_for(self.say("@planner-b and @claude-a and now?")), [SECOND], "a new message asks it")

    def test_the_first_one_is_passed_over_too_and_a_turn_can_ask_nobody(self):
        self.set_order()
        self.call("mute")
        self.assertEqual(self.open_for(self.say("@everyone please look")), [SECOND])
        for member_id in (SECOND, THIRD):
            self.call("mute", member=member_id)
        ask = self.say("@everyone is anybody here?")
        self.tick()
        self.assertEqual((self.open_for(ask), len(self.steps(ask)), self.asked), ([], 3, []))

    def test_a_member_that_acknowledged_the_ask_before_its_turn_is_still_woken(self):
        self.set_order()
        for name, end in (("a pass", self.decline), ("a reply", self.answer)):
            with self.subTest(name):
                self.asked.clear()
                ask = self.say("@claude-a and @planner-b please look")
                self.tick(20)
                end(FIRST, ask)
                # It reads everything, the reply too, before the room looks again.
                self.read(SECOND)
                self.acknowledge(SECOND)
                self.tick()
                self.assertEqual((self.asked, self.asks(SECOND)), ([LIVE_SOCKET, RUNNER_SOCKET], [ask]))
                self.answer(SECOND, ask)

    def test_the_last_silent_one_has_one_notice_also_with_a_new_handle(self):
        self.set_order()
        ask = self.say("@planner-b and @claude-a please look")
        self.answer(SECOND, ask)
        self.tick()
        self.tick(180)
        self.request("profile", {"room": "desk", "member": FIRST, "name": None, "look": None, "face": None, "handle": "critic"})
        for seconds in (5, 5, 3600, 5):
            self.tick(seconds)
        self.assertEqual((self.notices(), self.steps(ask)[1]), ([LATE], (FIRST, 2, "expired", None)))


class ChangeTests(OrderCase):
    def test_a_restart_between_two_steps(self):
        self.set_order()
        ask = self.say("@everyone please look")
        for number, member_id in enumerate(SOCKETS, 1):
            self.restart()
            self.tick()
            self.restart()
            self.tick()
            self.assertEqual((self.open_for(ask), self.asked), ([member_id], list(SOCKETS.values())[:number]))
            self.answer(member_id, ask)
        self.restart()
        self.tick()
        self.assertEqual((self.open_for(ask), len(self.steps(ask))), ([], 3))

    def test_two_turns_at_once_go_on_by_themselves(self):
        self.set_order()
        one, two = self.say("@everyone first question"), self.say("@scout-c and @claude-a second question")
        self.tick()
        self.assertEqual((self.open_for(one), self.open_for(two)), ([FIRST], [THIRD]))
        self.answer(THIRD, two)
        self.tick()
        self.assertEqual((self.open_for(one), self.open_for(two), self.asks(FIRST)), ([FIRST], [FIRST], [one, two]))
        self.answer(FIRST, one)
        self.answer(FIRST, two)
        self.tick()
        self.assertEqual((self.open_for(one), self.open_for(two)), ([SECOND], []))

    def test_a_late_answer_is_stored_and_moves_nothing(self):
        self.set_order()
        ask = self.say("@everyone please look")
        self.tick()
        self.tick(180)
        self.assertEqual(self.open_for(ask), [FIRST, SECOND])
        late = self.answer(FIRST, ask, "Late, but here.")
        self.tick()
        self.assertEqual((self.open_for(ask), self.notices()), ([SECOND], [LATE]))
        self.assertIn(late, [item["seq"] for item in self.read(SECOND)["items"]])

    def test_off_ends_the_turn_with_one_notice_and_on_starts_no_old_message(self):
        before = self.say("@everyone from before the switch")
        self.set_order()
        ask = self.say("@everyone please look")
        self.tick()
        # On again before any look of the room.
        for on in (False, True):
            self.assertEqual(self.set_order(on)[0], 200)
        self.assertEqual(self.steps(ask), [(FIRST, 1, "open", None), (SECOND, 2, "cancelled", "off"),
                                           (THIRD, 3, "cancelled", "off")])
        self.answer(FIRST, ask, "My step stays open.")
        self.answer(FIRST, before, "From before.")
        self.tick(20)
        self.tick(200)
        self.assertEqual((self.open_for(ask), self.open_for(before), self.notices()), ([], [SECOND, THIRD], [OFF]))

    def test_a_new_order_counts_from_the_next_message_on(self):
        self.set_order(order=[FIRST, SECOND, THIRD])
        ask = self.say("@everyone please look")
        self.set_order(order=[THIRD, SECOND, FIRST])
        for member_id in SOCKETS:
            self.assertEqual(self.open_for(ask), [member_id])
            self.answer(member_id, ask)
            self.tick(20)
        self.assertEqual(self.open_for(self.say("@everyone and now?")), [THIRD])

    def test_a_pause_of_the_room_ends_the_turn_for_good(self):
        self.set_order()
        for name, end, state in (("in a step", lambda ask: None, "cancelled"),
                                 ("between two", lambda ask: self.answer(FIRST, ask), "consumed")):
            with self.subTest(name):
                ask = self.say("@everyone please look")
                end(ask)
                self.apply(room={"preset": "paused"})
                self.tick()
                self.apply(room={"preset": None})
                self.tick()
                self.assertEqual([(row[0], row[2]) for row in self.steps(ask)],
                                 [(FIRST, state), (SECOND, "cancelled"), (THIRD, "cancelled")])
        self.assertEqual(self.notices(), [])


class SeamTests(OrderCase):
    """Where a turn meets the pause, the acknowledgement, the handoff and the wakes."""

    def setUp(self):
        super().setUp()
        self.set_order()

    def test_a_pause_that_no_look_saw_ends_the_turn(self):
        def second_answered(ask):
            self.tick(180)
            self.answer(SECOND, ask)

        for name, before in (("in a step", lambda ask: None), ("after a reply", lambda ask: self.answer(FIRST, ask)),
                             ("after a pass", lambda ask: self.decline(FIRST, ask)),
                             ("after the second, with the first still open", second_answered)):
            with self.subTest(name):
                ask = self.say("@everyone please look")
                before(ask)
                self.apply(room={"preset": "paused"})
                self.apply(room={"preset": None})
                self.tick()
                self.assertEqual((self.open_for(ask), len(self.steps(ask))), ([], 3))

    def test_only_an_acknowledgement_after_the_step_opened_ends_its_wake_work(self):
        for name, acknowledged in (("the ask was read", False), ("the ask was acknowledged", True)):
            with self.subTest(name):
                self.asked.clear()
                ask = self.say("@claude-a and @planner-b please look")
                self.tick(20)
                self.read(SECOND)
                if acknowledged:
                    self.acknowledge(SECOND)
                self.answer(FIRST, ask)
                self.read(SECOND)
                with store.transaction("desk") as tx:
                    pipeline.real_gates().triggers.expire(tx)
                    in_order.advance(tx)
                # It acknowledges what it read before its step opened.
                self.acknowledge(SECOND)
                self.tick()
                self.assertEqual(self.asked, [LIVE_SOCKET, RUNNER_SOCKET])
                self.assertEqual(self.asks(SECOND), [ask])
                self.acknowledge(SECOND)
                self.assertEqual(self.read(SECOND)["unread"], 0)
                self.assertEqual(self.call("nudge", member=SECOND), (200, {"state": "nothing"}))
                self.decline(SECOND, ask)

    def test_a_step_that_ended_leaves_no_unread_ask(self):
        for name, end in (("reply", lambda ask: self.answer(SECOND, ask)), ("pass", lambda ask: self.decline(SECOND, ask)),
                          ("pause", lambda ask: self.apply(members={SECOND: {"paused": True}}))):
            for reads in (False, True):
                with self.subTest(name, reads=reads):
                    ask = self.say("@claude-a and @planner-b please look")
                    self.read(SECOND)
                    self.acknowledge(SECOND)
                    self.decline(FIRST, ask)
                    self.tick(20)
                    if reads:
                        self.read(SECOND)
                    end(ask)
                    self.assertEqual(self.rows("SELECT COUNT(*) FROM deliveries WHERE member_id = ?"
                                               " AND state IN ('staged', 'fetched')", SECOND), [(0,)])
                    self.apply(members={SECOND: {"paused": False}})

    def test_an_acknowledged_step_is_not_woken_again(self):
        ask = self.say("@planner-b and @claude-a please look")
        self.read()
        self.acknowledge(FIRST)
        self.decline(SECOND, ask)
        self.tick()
        self.read()
        self.acknowledge(FIRST)
        self.assertEqual(self.waiting(), [])

    def waiting(self):
        with store.transaction("desk") as tx:
            return sorted(wake.Pass(pipeline.real_gates(), tx).waiting())

    def test_two_steps_of_one_member_within_a_minute_are_one_wake(self):
        one, two = self.say("@claude-a and @planner-b first"), self.say("@scout-c and @planner-b second")
        self.tick()
        self.read(SECOND)
        self.answer(FIRST, one)
        self.tick(15)
        self.answer(THIRD, two)
        self.tick(15)
        self.assertEqual((self.asked.count(RUNNER_SOCKET), self.asks(SECOND)), (1, [one, two]))

    def test_a_handoff_neither_jumps_the_turn_nor_asks_twice(self):
        self.apply(room={"handoffs": 5})
        ask = self.say("@everyone please look")
        self.answer(FIRST, ask, "@scout-c what do you think?")
        self.tick()
        self.assertEqual((self.open_for(ask), self.asks(THIRD)), ([SECOND], []))
        self.answer(SECOND, ask, "@claude-a please check this.")
        self.tick()
        # The first one had its step, so it can take a handoff as before.
        self.assertEqual((self.asks(THIRD), len(self.asks(FIRST))), ([ask], 1))
        # A message that is no turn blocks nobody.
        self.set_order(False)
        self.call("mute", member=THIRD)
        ask = self.say("@everyone and this?")
        self.call("mute", member=THIRD, muted=False)
        self.now += 60
        reply = self.answer(FIRST, ask, "@scout-c you were muted.")
        self.assertEqual(self.asks(THIRD), [reply])

    def test_a_member_that_was_passed_over_is_not_woken_later_and_has_one_notice(self):
        self.enterContext(patch.object(endpoint, "ask", self.busy_first))
        self.busy = True
        ask = self.say("@everyone please look")
        self.tick()
        self.tick(180)
        self.busy = False
        self.asked.clear()
        self.tick(30)
        self.tick(1800)
        self.assertNotIn(LIVE_SOCKET, self.asked)
        self.decline(FIRST, ask, "failed")
        self.tick()
        self.assertEqual([body for body in self.notices() if FIRST in body], [LATE])

    def busy_first(self, socket_path, *args, **fields):
        if self.busy and socket_path == LIVE_SOCKET:
            return Answer("refused", "busy", written=True)
        return self.endpoint(socket_path, *args, **fields)

    def test_the_working_line_of_an_ask_outside_a_turn_goes_to_the_others(self):
        single = self.say("@claude-a please look")
        self.set_order(False)
        before = self.say("@everyone please look")
        self.set_order()
        for ask in (single, before):
            self.assertEqual(self.rows("SELECT DISTINCT state FROM deliveries WHERE seq = ?", self.working(FIRST, ask)),
                             [("staged",)])

    def test_the_working_line_of_an_ordered_step_stays_hidden_when_the_setting_goes_off(self):
        ask = self.say("@everyone please look")
        self.set_order(False)
        self.assertEqual(self.rows("SELECT DISTINCT state FROM deliveries WHERE seq = ?", self.working(FIRST, ask)),
                         [("suppressed",)])

    def test_another_message_that_asked_nobody_stays_new(self):
        ask = self.say("@claude-a and @planner-b please look")
        self.apply(members={SECOND: {"paused": True}})
        side = self.say("@planner-b a side note")
        self.apply(members={SECOND: {"paused": False}})
        self.answer(FIRST, ask)
        self.tick()
        feed = self.read(SECOND)
        self.assertEqual(([item["seq"] for item in feed["triggers"]], feed.get("person_new")), ([ask], [side]))


class RouteTests(OrderCase):
    def test_a_save_answers_with_the_policy_and_a_second_device_is_told(self):
        status, answer = self.set_order(order=[SECOND, FIRST])
        self.assertEqual((status, answer), (200, {"policy": self.snapshot()["policy"]}))
        self.assertEqual([answer["policy"][key] for key in ("revision", "in_order", "order")], [1, True, [SECOND, FIRST]])
        record = json.loads(self.log.getvalue().splitlines()[-1])
        self.assertEqual([record.get(key) for key in ("action", "result", "room_id")], ["room_order", "accepted", "desk"])
        self.assertEqual(self.set_order(False, revision=0), (409, {"error": "stale_revision", "retry_after": None}))
        self.assertIs(self.settings_of()["in_order"], True)

    def test_a_refused_request_changes_nothing(self):
        before = self.settings_of()
        body = {"room": "desk", "revision": 0, "in_order": True, "order": None}
        cases = [(404, {"room": "attic"}), (409, {"room": "solo"}), (409, {"revision": None}), (409, {"revision": False}),
                 *((422, {"in_order": value}) for value in (None, 1, "true")),
                 *((422, {"order": value}) for value in (FIRST, {}, [FIRST, FIRST], [""], [7], ["x" * 65],
                                                         [str(number) for number in range(65)]))]
        for code, fields in cases:
            with self.subTest(fields=fields):
                self.assertEqual(self.request("order", {**body, **fields})[0], code)
        del body["order"]
        self.assertEqual(self.request("order", body)[0], 422)
        body["order"] = None
        self.assertEqual(self.request("order", body, origin="http://other.example.org")[0], 403)
        self.assertEqual(self.request("order", body, token="x" * 43)[0], 401)
        with patch.object(Device, "allowed", return_value=False):
            self.assertEqual(self.request("order", body)[0], 401)
        self.assertEqual(self.settings_of(), before)


class WithoutNameTests(OrderCase):
    def test_a_save_answers_with_the_policy_and_changes_what_the_room_asks(self):
        status, answer = self.request("without-name", {"room": "desk", "revision": 0, "without_name": "wake_everybody"})
        self.assertEqual((status, answer), (200, {"policy": self.snapshot()["policy"]}))
        self.assertEqual([answer["policy"][key] for key in ("revision", "without_name")], [1, "wake_everybody"])
        record = json.loads(self.log.getvalue().splitlines()[-1])
        self.assertEqual([record.get(key) for key in ("action", "result", "room_id")],
                         ["room_without_name", "accepted", "desk"])
        self.assertIs(self.snapshot()["room"]["needs_mention"], False)
        # With one agent left in between, a message without a name still asks everybody, and the room says nothing.
        for word in ("remove", "add"):
            self.assertEqual([self.call(word, member=member)[1]["needs_mention"] for member in (SECOND, THIRD)],
                             [False, False])
        self.assertFalse([body for body in self.notices() if body.startswith("Two agents")])
        self.assertEqual(self.request("without-name", {"room": "desk", "revision": 1,
                                                       "without_name": "wait"})[0], 200)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM room_policy WHERE key = 'without_name'"), [(0,)])
        self.assertIs(self.snapshot()["room"]["needs_mention"], True)

    def test_a_refused_request_changes_nothing(self):
        body = {"room": "desk", "revision": 0, "without_name": "wake_everybody"}
        cases = [(404, {"room": "attic"}), (409, {"room": "solo"}),
                 *((422, {"without_name": value}) for value in (None, "everybody", ["wait"]))]
        for code, fields in cases:
            with self.subTest(fields=fields):
                self.assertEqual(self.request("without-name", {**body, **fields})[0], code)
        self.assertEqual(self.request("without-name", {"room": "desk", "revision": 0})[0], 422)
        # A save moves the revision on, and the request that names the revision before it is stale.
        self.assertEqual(self.request("without-name", body)[0], 200)
        after = self.settings_of()
        with patch.object(Device, "allowed", return_value=False):
            self.assertEqual(self.request("without-name", body)[0], 401)
        self.assertEqual(self.request("without-name", body)[0], 409)
        self.assertEqual(self.settings_of(), after)


if __name__ == "__main__":
    unittest.main()
