"""The window and the budget tests of test_room_policy.py, split so that each file stays under 600 working lines.

The room of a temporary folder, the stand-in of `triggers.cancel` and the calls of the policy stay in
`test_room_policy.py`, as do the numbers of the clock that the two files read. Every test here is one of the tests
of that file, moved as it was: none is added, none is lost and no assertion changes.
"""

import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from parlor_room.room import policy, store
from parlor_room.room.pipeline import Decision
from parlor_room.site_config import valid_time_zone

from test_room_policy import HOUR, MEMBER_IDS, MINUTE, NOW, PolicyCase, WORK_DAYS, utc, window

ZONE = "America/Chicago"


class WindowTests(PolicyCase):
    def need_zone(self):
        if not valid_time_zone(ZONE):
            self.skipTest("this host has no time zone data")

    def test_a_reply_outside_the_window_is_refused_with_the_wait(self):
        # 2027-03-08 is a Monday.
        self.apply(room={"window": window("09:00", "17:00", WORK_DAYS)})
        ctx = self.post()
        self.now = utc(2027, 3, 8, 8, 59)
        self.assertEqual(self.refused(409, "outside_active_window", policy.gate_window, ctx).retry_after, 60)
        self.now = utc(2027, 3, 8, 9)
        self.assertIsNone(self.call(policy.gate_window, ctx))
        self.now = utc(2027, 3, 8, 16, 59, 59)
        self.assertIsNone(self.call(policy.gate_window, ctx))
        # The end is outside. Tuesday 09:00 is 16 hours away.
        self.now = utc(2027, 3, 8, 17)
        self.assertEqual(self.refused(409, "outside_active_window", policy.gate_window, ctx).retry_after,
                         16 * HOUR)
        self.assertEqual(self.wake(cause="operator"), Decision(False, "window", 16.0 * HOUR))
        # Friday 17:00: the window opens again on Monday.
        self.now = utc(2027, 3, 12, 17)
        self.assertEqual(self.wake(), Decision(False, "window", 64.0 * HOUR))

    def test_a_window_over_midnight_belongs_to_the_day_it_starts(self):
        # Friday 22:00 to Saturday 06:00. 2027-03-05 is a Friday.
        self.apply(room={"window": window("22:00", "06:00", (4,))})
        self.assert_wakes((
            (utc(2027, 3, 5, 21, 59), Decision(False, "window", 60.0)),
            (utc(2027, 3, 5, 22), Decision(True)),
            (utc(2027, 3, 6, 5, 59), Decision(True)),
            (utc(2027, 3, 6, 6), Decision(False, "window", 160.0 * HOUR)),
            # Saturday is not a day of the window.
            (utc(2027, 3, 6, 23), Decision(False, "window", 143.0 * HOUR))))

    def test_the_summary_says_when_the_room_is_active(self):
        # 2027-03-05 is a Friday, 2027-03-06 a Saturday and 2027-03-08 a Monday.
        cases = ((None, utc(2027, 3, 6, 12), True), (window("09:00", "17:00", WORK_DAYS), utc(2027, 3, 8, 10), True),
                 (window("09:00", "17:00", WORK_DAYS), utc(2027, 3, 6, 12), False),
                 (window("22:00", "06:00", (4,)), utc(2027, 3, 5, 23), True),
                 (window("22:00", "06:00", (4,)), utc(2027, 3, 6, 7), False))
        for setting, at, active in cases:
            with self.subTest(window=setting, at=datetime.fromtimestamp(at, timezone.utc).isoformat()):
                self.apply(room={"window": setting})
                self.now = at
                self.assertIs(self.call(policy.summary)["active"], active)

    def test_a_window_the_clock_cannot_read_is_unreadable(self):
        self.apply(room={"window": window("09:00", "17:00")})
        with patch.object(policy.Window, "open", side_effect=OSError("the clock cannot read")):
            self.refused(503, "policy_unavailable", policy.summary)

    def test_the_same_start_and_end_is_the_whole_day(self):
        # 2027-03-07 is a Sunday.
        self.apply(room={"window": window("00:00", "00:00", (6,))})
        self.assert_wakes((
            (utc(2027, 3, 6, 23, 59), Decision(False, "window", 60.0)),
            (utc(2027, 3, 7, 0), Decision(True)),
            (utc(2027, 3, 7, 23, 59, 59), Decision(True)),
            (utc(2027, 3, 8, 0), Decision(False, "window", 144.0 * HOUR))))

    def test_the_night_the_clocks_go_forward(self):
        """In Chicago 02:00 becomes 03:00 on 2027-03-14, at 08:00 UTC. Before it the zone is 6 hours behind UTC,
        after it 5."""
        self.need_zone()
        # The same clock time opens the window one hour of UTC earlier from that day on.
        self.apply(room={"window": window("09:00", "17:00", zone=ZONE)})
        self.assert_wakes((
            (utc(2027, 3, 13, 14, 59), Decision(False, "window", 60.0)),
            (utc(2027, 3, 13, 15), Decision(True)),
            (utc(2027, 3, 13, 22, 59, 59), Decision(True)),
            (utc(2027, 3, 14, 13, 59), Decision(False, "window", 60.0)),
            (utc(2027, 3, 14, 14), Decision(True)),
            (utc(2027, 3, 14, 21, 59, 59), Decision(True)),
            (utc(2027, 3, 14, 22), Decision(False, "window", 16.0 * HOUR))))
        # No clock reads 02:30 that night: the window opens when the clocks change, and ends at 04:00.
        self.apply(room={"window": window("02:30", "04:00", zone=ZONE)})
        self.assert_wakes((
            (utc(2027, 3, 13, 8, 29), Decision(False, "window", 60.0)),
            (utc(2027, 3, 13, 8, 30), Decision(True)),
            (utc(2027, 3, 14, 7, 59), Decision(False, "window", 60.0)),
            (utc(2027, 3, 14, 8), Decision(True)),
            (utc(2027, 3, 14, 8, 59, 59), Decision(True)),
            (utc(2027, 3, 14, 9), Decision(False, "window", 22.5 * HOUR))))
        self.now = utc(2027, 3, 14, 7, 59)
        self.assertEqual(self.refused(409, "outside_active_window", policy.gate_window, self.post()).retry_after,
                         60)

    def test_the_night_the_clocks_go_back(self):
        """In Chicago 02:00 becomes 01:00 on 2027-11-07, at 07:00 UTC. Before it the zone is 5 hours behind UTC,
        after it 6."""
        self.need_zone()
        self.apply(room={"window": window("09:00", "17:00", zone=ZONE)})
        self.assert_wakes((
            (utc(2027, 11, 6, 13, 59), Decision(False, "window", 60.0)),
            (utc(2027, 11, 6, 14), Decision(True)),
            (utc(2027, 11, 7, 14), Decision(False, "window", 1.0 * HOUR)),
            (utc(2027, 11, 7, 15), Decision(True)),
            (utc(2027, 11, 7, 22, 59, 59), Decision(True)),
            (utc(2027, 11, 7, 23), Decision(False, "window", 16.0 * HOUR))))
        # A window that ends after the change is one hour longer that night.
        self.apply(room={"window": window("01:30", "03:00", zone=ZONE)})
        self.assert_wakes((
            (utc(2027, 11, 6, 8), Decision(False, "window", 22.5 * HOUR)),
            (utc(2027, 11, 7, 6, 29), Decision(False, "window", 60.0)),
            (utc(2027, 11, 7, 6, 30), Decision(True)),
            (utc(2027, 11, 7, 7, 15), Decision(True)),
            (utc(2027, 11, 7, 8, 59, 59), Decision(True)),
            (utc(2027, 11, 7, 9), Decision(False, "window", 22.5 * HOUR))))
        # The hour that the clock shows twice is in a window once: 01:15 comes again and the window stays shut.
        self.apply(room={"window": window("00:30", "01:30", zone=ZONE)})
        self.assert_wakes((
            (utc(2027, 11, 7, 6, 29, 59), Decision(True)),
            (utc(2027, 11, 7, 6, 30), Decision(False, "window", 24.0 * HOUR)),
            (utc(2027, 11, 7, 7, 15), Decision(False, "window", 23.25 * HOUR))))
        self.now = utc(2027, 11, 7, 7, 15)
        self.refused(409, "outside_active_window", policy.gate_window, self.post())

    def test_a_member_has_a_window_of_its_own_inside_the_rooms(self):
        self.apply(room={"window": window("09:00", "17:00", WORK_DAYS)},
                   claude_a={"window": window("13:00", "15:00", WORK_DAYS)})
        # Monday 10:00: the room is open and claude-a is not.
        self.now = utc(2027, 3, 8, 10)
        self.assertEqual(self.refused(409, "outside_active_window", policy.gate_window,
                                      self.post("claude-a")).retry_after, 3 * HOUR)
        for cause in ("operator", "auto"):
            self.assertEqual(self.wake("claude-a", cause), Decision(False, "window", 3.0 * HOUR))
        self.assertEqual(self.may_reply("claude-a", "mention"), Decision(False, "window", 3.0 * HOUR))
        self.assertIsNone(self.call(policy.gate_window, self.post("codex-c")))
        self.assertEqual(self.wake("codex-c"), Decision(True))
        self.now = utc(2027, 3, 8, 13)
        self.assertIsNone(self.call(policy.gate_window, self.post("claude-a")))
        self.assertEqual(self.wake("claude-a"), Decision(True))

    def test_a_window_of_a_member_opens_nothing_outside_the_rooms(self):
        self.apply(room={"window": window("09:00", "17:00", WORK_DAYS)},
                   claude_a={"window": window("08:00", "10:00", WORK_DAYS)})
        # Monday 08:30: its own window is open, the room's is not.
        self.now = utc(2027, 3, 8, 8, 30)
        self.assertEqual(self.refused(409, "outside_active_window", policy.gate_window,
                                      self.post("claude-a")).retry_after, 30 * MINUTE)
        self.assertEqual(self.wake("claude-a"), Decision(False, "window", 30.0 * MINUTE))
        self.now = utc(2027, 3, 8, 9)
        self.assertEqual(self.wake("claude-a"), Decision(True))
        # 10:30: its own window is over. Both are open again on Tuesday at 09:00.
        self.now = utc(2027, 3, 8, 10, 30)
        self.assertEqual(self.wake("claude-a"), Decision(False, "window", 22.5 * HOUR))
        self.assertEqual(self.wake("codex-c"), Decision(True))

    def test_two_windows_that_never_meet_give_no_time(self):
        self.apply(room={"window": window("09:00", "12:00", (0,))},
                   claude_a={"window": window("13:00", "15:00", (0,))})
        self.now = utc(2027, 3, 8, 10)
        self.assertIsNone(self.refused(409, "outside_active_window", policy.gate_window,
                                       self.post("claude-a")).retry_after)
        self.assertEqual(self.wake("claude-a"), Decision(False, "window"))

    def test_a_window_of_another_form_is_refused(self):
        good = window("09:00", "17:00")
        cases = ({**good, "zone": "Mars/Olympus"}, {**good, "zone": ""}, {**good, "zone": 5},
                 {**good, "days": []}, {**good, "days": [7]}, {**good, "days": [1, 1]}, {**good, "days": [True]},
                 {**good, "days": "0"}, {**good, "start": "9:00"}, {**good, "end": "24:00"},
                 {**good, "start": "09:60"}, {**good, "start": 540}, {**good, "weeks": 2},
                 {key: value for key, value in good.items() if key != "zone"}, ["09:00", "17:00"], "always", 9)
        for value in cases:
            with self.subTest(window=value):
                self.invalid({"room": {"window": value}})
                self.invalid({"members": {"claude-a": {"window": value}}})

    def test_none_takes_the_window_away(self):
        self.apply(room={"window": window("09:00", "17:00", WORK_DAYS)})
        self.now = utc(2027, 3, 6, 12)
        self.assertEqual(self.wake().reason, "window")
        self.apply(room={"window": None})
        self.assertEqual(self.wake(), Decision(True))
        self.assertIsNone(self.call(policy.summary)["window"])


class BudgetTests(PolicyCase):
    def test_six_replies_to_operator_mentions_in_one_minute_all_pass_with_the_defaults(self):
        for number in range(6):
            self.now = NOW + 10 * number
            self.reply(source="mention")
        self.assertEqual(self.may_reply(source="mention"), Decision(True))
        # Six more in one second pass too, and the replies before it do not count against a handoff.
        for number in range(6):
            self.reply(source="mention")
        self.assertEqual(self.may_reply(source="mention"), Decision(True))
        self.assertEqual(self.may_reply(source="handoff"), Decision(True))
        self.reply(source="handoff")

    def test_the_gap_between_two_handoff_replies_of_one_member(self):
        self.reply()
        self.now = NOW + 20
        waiting = self.trigger()
        self.assertEqual(self.limited(trigger_id=waiting), 40)
        # The refusal rolled the use of the trigger back, and no work is done for a reply that would be refused.
        self.assertEqual(self.state(waiting), ("open", None))
        self.assertEqual(self.may_reply(), Decision(False, "reply_limit", 40.0))
        # The gap is the member's own: another member replies, and so does this one to the operator.
        self.reply("codex-c")
        self.reply(source="mention")
        self.assertEqual(self.may_reply(source="mention"), Decision(True))
        self.now = NOW + 59
        self.assertEqual(self.limited(trigger_id=waiting), 1)
        self.now = NOW + 60
        self.assertEqual(self.may_reply(), Decision(True))
        self.reply(trigger_id=waiting)

    def test_two_replies_to_triggers_that_one_wake_covered_pass_in_the_same_second(self):
        first, second, third = self.trigger(), self.trigger(), self.trigger()
        self.now = NOW + 30
        self.reply(trigger_id=first)
        self.assertEqual(self.may_reply(), Decision(True))
        self.reply(trigger_id=second)
        self.reply(trigger_id=third)
        # A trigger that opened after the member's reply before is held by the gap.
        self.now = NOW + 40
        later = self.trigger()
        self.assertEqual(self.may_reply(), Decision(False, "reply_limit", 50.0))
        self.assertEqual(self.limited(trigger_id=later), 50)
        self.now = NOW + 90
        self.reply(trigger_id=later)

    def test_the_seventh_handoff_reply_in_an_hour_is_429(self):
        for number in range(6):
            self.now = NOW + MINUTE * number
            self.reply()
        self.now = NOW + 6 * MINUTE
        seventh = self.trigger()
        self.assertEqual(self.limited(trigger_id=seventh), HOUR - 6 * MINUTE)
        self.assertEqual(self.state(seventh), ("open", None))
        self.assertEqual(self.may_reply(), Decision(False, "reply_limit", float(HOUR - 6 * MINUTE)))
        # The number is one member's. A reply to the operator is not counted by it.
        self.reply("codex-c")
        self.reply(source="mention")
        # The refused reply was not counted: there is room when the first reply leaves the hour.
        self.now = NOW + HOUR - 1
        self.assertEqual(self.limited(trigger_id=seventh), 1)
        self.now = NOW + HOUR
        self.reply(trigger_id=seventh)

    def test_the_twenty_first_handoff_reply_of_the_room_in_an_hour_is_429(self):
        # Four members in turn, 20 seconds apart: each replies every 80 seconds, five times.
        for number in range(20):
            self.now = NOW + 20 * number
            self.reply(MEMBER_IDS[number % 4])
        self.now = NOW + 400
        waiting = self.trigger("claude-a")
        self.assertEqual(self.limited("claude-a", trigger_id=waiting), HOUR - 400)
        self.assertEqual(self.may_reply("claude-a"), Decision(False, "reply_limit", float(HOUR - 400)))
        self.assertEqual(self.may_reply("codex-c"), Decision(False, "reply_limit", float(HOUR - 400)))
        # A reply to the operator is counted by none of the three.
        for member_id in MEMBER_IDS:
            self.assertEqual(self.may_reply(member_id, "mention"), Decision(True))
            self.reply(member_id, "mention")
        self.now = NOW + HOUR
        self.reply("claude-a", trigger_id=waiting)

    def test_the_administrator_lowers_the_room_number(self):
        self.apply(room={"room_handoff_replies_per_hour": 3})
        self.reply("claude-a")
        self.now = NOW + 1
        self.reply("codex-c")
        self.now = NOW + 61
        self.reply("claude-a")
        self.now = NOW + 62
        self.assertEqual(self.limited("codex-c"), HOUR - 62)

    def test_a_reply_to_a_trigger_that_cannot_be_read_counts_as_a_handoff_reply(self):
        for source in ("invented", None):
            with self.subTest(source=source):
                self.now += HOUR
                self.reply(source=source)
                self.now += 20
                self.assertEqual(self.limited(source=source), 40)
        # A trigger that is in no table.
        self.now += HOUR
        with store.transaction("desk") as tx:
            policy.gate_budget(tx, self.post(trigger_id="e" * 32))
        self.now += 20
        self.assertEqual(self.refused(429, "reply_rate_limited", policy.gate_budget,
                                      self.post(trigger_id="d" * 32)).retry_after, 40)

    def test_a_handoff_trigger_that_an_operator_mention_joined_is_the_operators_ask(self):
        self.reply()
        joined = self.trigger()
        self.run_sql("UPDATE reply_triggers SET asked_seq = 7 WHERE trigger_id = ?", (joined,))
        self.assertEqual(self.may_reply(source="mention"), Decision(True))
        self.reply(trigger_id=joined)

    def test_a_gap_for_replies_to_the_operator_denies_before_the_post_would_be_refused(self):
        self.apply(room={"operator_gap": 120})
        self.reply(source="mention")
        self.now = NOW + 30
        waiting = self.trigger(source="mention")
        # `reply_allowed` says no first, with the time, so the room wakes nobody for this reply.
        self.assertEqual(self.may_reply(source="mention"), Decision(False, "reply_limit", 90.0))
        self.assertEqual(self.limited(source="mention", trigger_id=waiting), 90)
        # Another member, and a handoff reply of this one, are not held by it.
        self.assertEqual(self.may_reply("codex-c", "mention"), Decision(True))
        self.assertEqual(self.may_reply(source="handoff"), Decision(True))
        self.now = NOW + 120
        self.assertEqual(self.may_reply(source="mention"), Decision(True))
        self.reply(source="mention", trigger_id=waiting)

    def test_a_number_for_replies_to_the_operator_denies_before_the_post_would_be_refused(self):
        self.apply(room={"operator_replies_per_hour": 2})
        self.reply(source="mention")
        self.now = NOW + 100
        self.assertEqual(self.may_reply(source="mention"), Decision(True))
        self.reply(source="mention")
        self.now = NOW + 200
        self.assertEqual(self.may_reply(source="mention"), Decision(False, "reply_limit", float(HOUR - 200)))
        self.assertEqual(self.limited(source="mention"), HOUR - 200)
        self.assertEqual(self.may_reply("codex-c", "mention"), Decision(True))
        self.reply("codex-c", "mention")
        self.now = NOW + HOUR
        self.assertEqual(self.may_reply(source="mention"), Decision(True))
        self.reply(source="mention")

    def test_a_member_has_a_limit_for_replies_to_the_operator_of_its_own(self):
        self.apply(claude_a={"operator_replies_per_hour": 1, "operator_gap": 30})
        self.reply("claude-a", "mention")
        self.reply("codex-c", "mention")
        self.now = NOW + 10
        self.assertEqual(self.may_reply("claude-a", "mention"), Decision(False, "reply_limit", float(HOUR - 10)))
        self.assertEqual(self.limited("claude-a", "mention"), HOUR - 10)
        # The room has none, so the others have none.
        self.assertEqual(self.may_reply("codex-c", "mention"), Decision(True))
        self.reply("codex-c", "mention")

    def test_a_members_own_number_wins_over_the_rooms(self):
        # Lower than the room's 6 an hour, and a shorter gap than the room's 60 seconds.
        self.apply(claude_a={"handoff_replies_per_hour": 2, "handoff_gap": 10})
        self.reply("claude-a")
        self.reply("codex-c")
        self.now = NOW + 10
        self.reply("claude-a")
        self.assertEqual(self.limited("codex-c"), 50)
        self.now = NOW + 20
        self.assertEqual(self.limited("claude-a"), HOUR - 20)
        self.assertEqual(self.may_reply("claude-a"), Decision(False, "reply_limit", float(HOUR - 20)))

    def test_a_members_own_number_may_be_higher_than_the_rooms(self):
        self.apply(codex_c={"handoff_replies_per_hour": 8})
        for number in range(8):
            self.now = NOW + MINUTE * number
            self.reply("codex-c")
        self.now = NOW + 8 * MINUTE
        self.assertEqual(self.limited("codex-c"), HOUR - 8 * MINUTE)

    def test_a_members_own_number_stays_under_the_ceiling(self):
        for values in ({"handoff_replies_per_hour": 61}, {"handoff_replies_per_hour": 0}, {"handoff_gap": 9},
                       {"handoff_gap": HOUR + 1}, {"operator_gap": 0}, {"operator_replies_per_hour": 0},
                       {"handoff_replies_per_hour": 6.0}, {"handoff_gap": True},
                       # The room's number is the room's alone.
                       {"room_handoff_replies_per_hour": 10}):
            with self.subTest(values=values):
                self.invalid({"members": {"claude-a": values}})
        self.apply(claude_a={"handoff_replies_per_hour": 60, "handoff_gap": 10})
        described = self.call(policy.SECTION.describe)["members"]["claude-a"]
        self.assertEqual((described["handoff_replies_per_hour"], described["handoff_gap"]), (60, 10))

    def test_the_rooms_numbers_stay_under_the_ceilings(self):
        for values in ({"handoff_replies_per_hour": 61}, {"room_handoff_replies_per_hour": 121},
                       {"handoff_gap": 9}, {"handoff_gap": 0}, {"handoff_replies_per_hour": 0},
                       {"room_handoff_replies_per_hour": 0}, {"operator_gap": -1}):
            with self.subTest(values=values):
                self.invalid({"room": values})
        self.apply(room={"handoff_replies_per_hour": 60, "room_handoff_replies_per_hour": 120, "handoff_gap": 10})
        self.assertEqual(self.revision(), 1)

    def test_none_gives_a_member_the_rooms_number_again(self):
        self.apply(claude_a={"handoff_gap": 10})
        self.reply()
        self.apply(claude_a={"handoff_gap": None})
        self.now = NOW + 10
        self.assertEqual(self.limited(), 50)
        self.assertIsNone(self.call(policy.SECTION.describe)["members"]["claude-a"]["handoff_gap"])

    def test_a_clock_that_was_set_back_holds_a_reply_for_one_gap_and_no_more(self):
        self.reply()
        self.now = NOW - HOUR
        waiting = self.trigger()
        self.assertEqual(self.limited(trigger_id=waiting), 60)
        # The corrected time holds although the refused post rolled back: the gap ages from that read.
        self.now = NOW - HOUR + 30
        self.assertEqual(self.limited(trigger_id=waiting), 30)
        self.now = NOW - HOUR + 60
        self.reply(trigger_id=waiting)


if __name__ == "__main__":
    unittest.main()
