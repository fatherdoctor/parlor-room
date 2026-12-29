"""The wake controller: endpoint answers, operator nudges, reminders and runner batching.

The setup, the stand-ins and the constants are those of `test_room_wake.py`. A test makes each pass itself (`tick`).
All members, rooms and messages are invented.
"""

import unittest
from unittest.mock import patch

from parlor_room.room import members, store, triggers, wake
from parlor_room.room.pipeline import Refusal

try:
    from . import test_room_wake as base
except ImportError:
    import test_room_wake as base

# Only names without tests: a class with tests under a name here would run twice.
WakeCase, automation = base.WakeCase, base.automation
NOW, REPEAT, STOP = base.NOW, base.REPEAT, base.STOP
SOCKETS = base.SOCKETS
ACCEPTED, BUSY, OFF, UNCONFIRMED, NO_ANSWER = base.ACCEPTED, base.BUSY, base.OFF, base.UNCONFIRMED, base.NO_ANSWER


class AnswerTests(WakeCase):
    def test_after_busy_the_looks_come_after_5_10_20_and_30_seconds(self):
        self.answer = BUSY
        trigger_id = self.ask()
        for _ in range(71):
            self.tick()
            self.now += 1
        self.assertEqual(self.times(), [0, 5, 15, 35, 65])
        self.assertEqual(set(self.causes()), {"operator"})
        row = self.row(trigger_id)
        self.assertEqual((row["state"], row["reason"]), ("deferred", "busy"))
        # A wake that came back `busy` used no place in any limit.
        self.assertEqual(self.ledger_lines(), [])

    def test_after_busy_an_idle_note_causes_the_attempt_in_the_same_second(self):
        self.answer = BUSY
        trigger_id = self.ask()
        self.tick()
        self.answer = ACCEPTED
        self.signals.clear()
        wake.nudge("desk", "claude-a")
        self.assertEqual(self.signals, [("desk", "claude-a")])
        self.tick(nudged=("claude-a",))
        self.assertEqual((self.times(), self.row(trigger_id)["state"]), ([0, 0], "sent"))
        # A second note inside 5 seconds causes no pass of its own, and the next pass of the timer has it.
        wake.nudge("desk", "claude-a")
        self.assertEqual((len(self.signals), wake.Controller.of("desk").nudged), (1, {"claude-a"}))
        self.now += 5
        wake.nudge("desk", "claude-a")
        self.assertEqual(len(self.signals), 2)

    def test_a_note_with_no_waiting_wake_does_nothing(self):
        self.ask()
        self.tick()
        self.tick(nudged=("claude-a", "codex-c"))
        self.assertEqual(len(self.asked), 1)

    def test_a_busy_automatic_wake_is_asked_again_no_sooner_than_30_seconds_later(self):
        handed = self.hand_to()
        self.answer = BUSY
        start = self.now
        for _ in range(301):
            self.tick()
            self.now += 1
        # Eleven clean "no" answers: each gave the floor and the cap back.
        self.assertEqual(self.times("codex-c", start), list(range(0, 301, 30)))
        self.assertEqual(set(self.causes()[1:]), {"auto"})
        self.assertEqual(self.cap(), 0)
        self.assertEqual([line["member"] for line in self.ledger_lines()], ["claude-a"])
        self.answer = ACCEPTED
        self.tick(29)
        self.assertEqual((self.row(handed)["state"], self.cap()), ("sent", 1))

    def test_a_clean_no_never_clears_the_line_of_a_newer_wake(self):
        self.hand_to()

        def busy_while_another_source_wakes():
            self.ledger_add("codex-c")
            return BUSY

        self.answer = busy_while_another_source_wakes
        self.tick()
        self.assertEqual([(line["member"], line["source"]) for line in self.ledger_lines()],
                         [("claude-a", "room:desk"), ("codex-c", "mailbox")])

    def test_after_off_for_an_ask_of_everyone_the_looks_come_every_15_seconds(self):
        self.active = {"claude-a"}
        trigger_id = self.ask("@everyone please answer")
        self.answer = OFF
        for _ in range(101):
            self.tick()
            self.now += 1
        self.assertEqual(self.times(), [0, 15, 30, 45, 60])
        self.assertEqual(set(self.causes()), {"operator"})
        row = self.row(trigger_id)
        self.assertEqual((row["state"], row["reason"], row["earliest"]), ("deferred", "off", NOW + 360))

    def test_uncertain_is_never_sent_again_and_a_new_mention_gets_its_own_wake(self):
        self.answer = UNCONFIRMED
        first = self.ask()
        self.tick()
        self.assertEqual(self.row(first)["state"], "uncertain")
        # The charge stays.
        self.assertEqual(len(self.ledger_lines()), 1)
        self.answer = ACCEPTED
        for seconds in (5, 30, 300, REPEAT):
            self.tick(seconds)
            self.tick(nudged=("claude-a",))
        self.assertEqual(len(self.asked), 1)
        second = self.ask()
        self.tick()
        self.assertEqual((len(self.asked), self.states()), (2, {first: "uncertain", second: "sent"}))
        self.assertNotEqual(self.asked[0]["id"], self.asked[1]["id"])

    def test_a_request_with_no_answer_keeps_its_charges(self):
        handed = self.hand_to()
        self.answer = NO_ANSWER
        self.tick()
        self.assertEqual((self.row(handed)["state"], self.cap()), ("uncertain", 1))
        self.assertIn("codex-c", [line["member"] for line in self.ledger_lines()])
        self.answer = ACCEPTED
        self.tick(600)
        self.assertEqual(len(self.times("codex-c")), 1)


class NudgeTests(WakeCase):
    """The operator's press, `wake.nudge(..., by_operator=True)`."""

    def press(self, member_id="claude-a"):
        return wake.nudge("desk", member_id, by_operator=True)

    def refused(self, member_id="claude-a"):
        with self.assertRaises(Refusal) as caught:
            self.press(member_id)
        return caught.exception.code, caught.exception.error

    def test_a_press_makes_one_fresh_attempt_after_a_wake_that_nobody_read(self):
        for answer, state in ((ACCEPTED, "sent"), (UNCONFIRMED, "uncertain")):
            with self.subTest(state=state):
                self.asked.clear()
                self.answer = answer
                trigger_id = self.ask("@codex-c please look", "codex-c")
                self.tick()
                self.assertEqual(self.row(trigger_id)["state"], state)
                self.now += wake.OPEN_SECONDS
                self.answer = ACCEPTED
                self.assertEqual([self.press("codex-c"), self.press("codex-c")], [{"state": "sent"}] * 2)
                self.tick()
                self.tick()
                self.assertEqual((len(self.asked), self.causes()[-1]), (2, "operator"))
                self.assertEqual(self.press("codex-c"), {"state": "later", "retry_after": wake.OPEN_SECONDS})
                self.read("codex-c")
                self.now += wake.OPEN_SECONDS

    def test_a_draft_or_a_running_turn_is_busy_and_the_wake_still_comes(self):
        self.answer = BUSY
        trigger_id = self.ask()
        self.tick()
        self.assertEqual(self.press(), {"state": "busy"})
        self.assertEqual(self.signals[-1], ("desk", "claude-a"))
        self.answer = ACCEPTED
        self.tick(nudged=("claude-a",))
        self.assertEqual((len(self.asked), self.row(trigger_id)["state"]), (2, "sent"))
        self.now += wake.OPEN_SECONDS
        with patch.object(members, "summary", lambda tx: [{"id": "claude-a", "running": True}]):
            self.assertEqual(self.press(), {"state": "busy"})

    def test_the_floor_and_a_closed_window_answer_later(self):
        self.ledger_add("claude-a", after=-4)
        self.ask()
        self.assertEqual(self.press(), {"state": "later", "retry_after": 6})
        self.window_opens = self.now + 600
        self.assertEqual(self.press(), {"state": "later", "retry_after": 600})
        self.assertEqual(self.asked, [])

    def test_without_an_unread_ask_there_is_nothing_to_wake_for(self):
        self.assertEqual(self.press(), {"state": "nothing"})
        self.say("Good morning.")
        self.assertEqual(self.press(), {"state": "nothing"})
        self.ask()
        self.read()
        self.signals.clear()
        self.assertEqual((self.press(), self.signals), ({"state": "nothing"}, []))

    def test_a_member_that_may_not_or_cannot_be_woken_is_refused(self):
        self.say("@everyone please answer")
        self.signals.clear()
        self.hidden.add("claude-a")
        self.paused.add("codex-c")
        self.assertEqual({member_id: self.refused(member_id) for member_id in (
            "claude-a", "codex-c", "gemini-d", "nobody-z")}, {
            "claude-a": (409, "muted"), "codex-c": (409, "member_paused"), "gemini-d": (503, "unavailable"),
            "nobody-z": (404, "unknown_member")})
        self.assertEqual(self.signals, [])


class ReminderTests(WakeCase):
    def test_one_repeat_at_30_minutes_then_a_notice_and_stopped_15_minutes_later(self):
        trigger_id = self.ask()
        self.tick()
        self.tick(REPEAT - 1)
        self.assertEqual(len(self.asked), 1)
        self.tick(1)
        self.assertEqual((self.times(), self.causes()), ([0, REPEAT], ["operator", "auto"]))
        self.assertEqual((self.row(trigger_id)["state"], self.cap()), ("repeated", 1))
        self.tick(STOP - 1)
        self.assertEqual((self.row(trigger_id)["state"], self.notices()), ("repeated", []))
        self.assertEqual(self.summary()["automation"], automation())
        self.tick(1)
        self.assertEqual(self.row(trigger_id)["state"], "stopped")
        self.assertEqual(self.notices(), ["Wakes stopped for @claude-a: no response."])
        self.assertEqual(self.summary()["automation"], automation("stopped", "no_response"))
        self.tick(60)
        self.tick(nudged=("claude-a",))
        self.assertEqual((len(self.asked), len(self.notices())), (2, 1))

    def test_a_read_alone_does_not_stop_the_repeat(self):
        self.ask()
        self.tick()
        self.read()
        self.tick(REPEAT)
        self.assertEqual(len(self.asked), 2)

    def test_an_ack_that_covers_the_trigger_stops_the_repeat(self):
        seq = self.say("@claude-a please review the plan")
        trigger_id = self.trigger_at("claude-a", seq)
        self.tick()
        self.read()
        self.assertEqual(self.acknowledge(seq)["acked_through"], seq)
        self.tick(REPEAT)
        self.tick(STOP)
        self.assertEqual((len(self.asked), self.row(trigger_id)["state"], self.notices()), (1, "sent", []))

    def test_an_earlier_ack_keeps_the_reminder(self):
        earlier = self.say("Good morning.")
        self.ask()
        self.tick()
        self.read()
        self.assertEqual(self.acknowledge(earlier)["acked_through"], earlier)
        self.tick(REPEAT)
        self.assertEqual(len(self.asked), 2)

    def test_a_runner_member_gets_no_repeat(self):
        trigger_id = self.ask("@planner-b please plan", "runner-7")
        self.tick()
        self.assertEqual((self.asked[0]["socket"], self.ledger_lines()[0]["kind"]), (SOCKETS["runner-7"], "runner"))
        self.tick(REPEAT - 1)
        self.assertEqual(self.row(trigger_id)["state"], "sent")
        self.tick(1)
        self.assertEqual((len(self.asked), self.row(trigger_id)["state"]), (1, "stopped"))
        self.assertEqual(self.notices(), ["Wakes stopped for @planner-b: no response."])

    def test_a_stopped_member_gets_no_automatic_wake_until_the_operator_mentions_it(self):
        stopped = self.ask("@codex-c please look", "codex-c")
        self.tick()
        self.tick(REPEAT)
        self.tick(STOP)
        self.assertEqual((len(self.asked), self.row(stopped)["state"]), (2, "stopped"))
        handed = self.hand_to()
        self.tick()
        row = self.row(handed)
        self.assertEqual((len(self.asked), row["state"], row["reason"]), (3, "deferred", "stopped"))
        mention = self.ask("@codex-c are you there?", "codex-c")
        self.tick()
        self.assertEqual((len(self.asked), self.causes()[-1]), (4, "operator"))
        self.assertEqual(self.states()[handed], "sent")
        self.assertEqual(self.states()[mention], "sent")
        self.assertEqual(self.summary()["automation"], automation())


class RunnerTests(WakeCase):
    """A runner answers at most eight asks in one call, and it gets no repeat."""

    def end_asks(self):
        with store.transaction("desk") as tx:
            triggers.cancel(tx, {"all": True}, "stopped")
        self.asked.clear()
        self.now += wake.OPEN_SECONDS

    def test_one_wake_covers_eight_asks_and_the_ninth_gets_the_next_one(self):
        for early in (9, 1):  # so many asks before the wake, and the others while it is open
            with self.subTest(early=early):
                asks = [self.ask(f"@planner-b question {number}", "runner-7") for number in range(early)]
                self.tick()
                asks += [self.ask(f"@planner-b question {number}", "runner-7") for number in range(early, 9)]
                self.tick(5)
                states = self.states()
                self.assertEqual([states.get(ask) for ask in asks], ["sent"] * 8 + [None])
                self.read("runner-7")
                self.tick(5, nudged=("runner-7",))
                self.assertEqual((len(self.asked), self.asked[-1]["sending"]), (2, asks[8:]))
                self.end_asks()

    def test_an_operators_ask_behind_eight_handoffs_is_no_automatic_wake(self):
        self.handoffs = 5
        for reason in ("room_cap", "stopped"):
            with self.subTest(reason):
                if reason == "room_cap":
                    self.fill_cap()
                else:
                    self.ask("@planner-b please plan", "runner-7")
                    self.tick()
                    self.tick(REPEAT)
                handed = [self.trigger_at("runner-7", self.reply(self.ask(), body="@planner-b what do you think?"))
                          for _ in range(8)]
                self.tick()
                self.assertEqual({self.row(ask)["reason"] for ask in handed}, {reason})
                self.asked.clear()
                mention = self.ask("@planner-b are you there?", "runner-7")
                self.tick()
                self.assertEqual((self.causes(), sorted(self.asked[0]["sending"])), (["operator"], sorted(handed)))
                self.read("runner-7")
                self.tick(20, nudged=("runner-7",))
                self.assertEqual((self.causes(), self.asked[-1]["sending"]), (["operator"] * 2, [mention]))
                self.end_asks()

    def test_a_busy_runner_with_an_operators_ask_behind_eight_handoffs_is_asked_at_the_usual_times(self):
        self.handoffs = 5
        for _ in range(8):
            self.reply(self.ask(), body="@planner-b what do you think?")
        self.answer = BUSY
        self.tick()
        self.ask("@planner-b are you there?", "runner-7")
        for _ in range(4):
            self.tick(1)
        self.assertEqual((self.times(), self.causes()), ([0, 1], ["auto", "operator"]))

    def test_an_idle_note_brings_one_more_wake_for_a_runners_ask_that_is_unread(self):
        for member_id, handle, read, causes in (("runner-7", "planner-b", False, ["operator", "auto"]),
                                                ("runner-7", "planner-b", True, ["operator"]),
                                                ("claude-a", "claude-a", False, ["operator"])):
            with self.subTest(member=member_id, read=read):
                self.ask(f"@{handle} please plan", member_id)
                self.tick()
                if read:
                    self.read(member_id)
                self.tick(20, nudged=(member_id,))
                self.tick(20)
                self.assertEqual(self.causes(), causes)
                self.end_asks()


if __name__ == "__main__":
    unittest.main()
