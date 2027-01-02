"""The limits that a shared room holds for one outside member (docs/designs/v05-exchange-room.md, section 7,
task 21).

One table per promise, with the like cases together. The room is a real shared one in a temporary folder, and the
partner is the fake South of `exchange_fakes`, whose roster states the outside members. Every site, member and
text is invented, every private value is made at run time, and no test connects to a remote host.
"""

import hashlib
import json
import secrets
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from parlor_room.exchange import records
from parlor_room.room import policy, store
from parlor_room.room.pipeline import Decision, Refusal
from parlor_room.site_config import RoomConfig, RoomMember

import exchange_fakes as fakes
from exchange_fakes import NOW, ROOM

# An agent of this site, and the value that stands behind the name of each member of the room.
AGENT = "kite-session"
AGENT_VALUE, OUTSIDE_VALUE = secrets.token_hex(32), secrets.token_hex(32)
# A member that this room does not hold: a crossing ID of 12 hex digits, as `records.CROSSING_ID` reads them.
STRANGER = records.OUTSIDE_PREFIX + secrets.token_hex(6)
# `NOW` is midnight on a Sunday in UTC, so day 6 is today, and this window opens ten minutes after it.
SUNDAY = {"days": [6], "start": "00:10", "end": "23:59", "zone": "UTC"}
WHOLE_DAY = {"days": [0, 1, 2, 3, 4, 5, 6], "start": "00:00", "end": "00:00", "zone": "UTC"}

UNAVAILABLE = Decision(False, "policy_unavailable")


def secret(value):
    """The check value of a member: made here from a value of this run, and never written out."""
    return hashlib.sha256(value.encode()).hexdigest()


class OutsideCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="policy-outside-")
        self.addCleanup(folder.cleanup)
        self.now = NOW
        clock = patch.object(store, "CLOCK", lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        self.addCleanup(store.configure, ())
        # The partner's roster states its outside members; the room holds the first of them under its own ID.
        self.north = fakes.FakeSite()
        row = self.north.roster.rows[0]
        self.crossing, self.outside = row["crossing_id"], row["member_id"]
        members = (RoomMember(AGENT, "review", secret(AGENT_VALUE)),
                   RoomMember(None, None, secret(OUTSIDE_VALUE), member_id=self.outside, kind=row["kind"],
                              site="outside", label=row["name"]))
        store.configure((RoomConfig(ROOM, "North and South", str(Path(folder.name) / "exchange.sqlite3"),
                                    str(Path(folder.name) / "member.sock"), members, kind="shared"),))

    def tx(self):
        return store.transaction(ROOM)

    def value(self, member_id, key, value):
        """One row of `room_policy`, as the settings route writes it."""
        with self.tx() as tx:
            tx.execute("INSERT OR REPLACE INTO room_policy (member_id, key, value) VALUES (?, ?, ?)",
                       (member_id, key, json.dumps(value)))

    def cleared(self, member_id=None):
        """Take the stored values away: those of one member, or every one."""
        with self.tx() as tx:
            if member_id is None:
                tx.execute("DELETE FROM room_policy")
            else:
                tx.execute("DELETE FROM room_policy WHERE member_id = ?", (member_id,))


class OutsideMemberTests(OutsideCase):
    def test_the_ID_of_an_outside_member_is_the_prefix_and_the_crossing_ID(self):
        self.assertEqual(self.outside, records.OUTSIDE_PREFIX + self.crossing)
        self.assertTrue(records.CROSSING_ID.fullmatch(self.crossing))
        # The stranger is invented here: its crossing ID has the shape of the records, and no roster holds it.
        self.assertTrue(records.CROSSING_ID.fullmatch(STRANGER.removeprefix(records.OUTSIDE_PREFIX)))
        self.assertTrue(self.north.roster.confirmed(self.crossing))
        self.assertNotIn(STRANGER, [row["member_id"] for row in self.north.roster.rows])
        # The prefix is part of the key: the two numbers of one outside member are held under `out.<crossing ID>`,
        # and the same numbers under the crossing ID alone are another member's, and hold for nobody else.
        self.value(self.crossing, policy.INBOUND_GAP, 30)
        with self.tx() as tx:
            policy.mark_inbound(tx, self.crossing)
        with self.tx() as tx:
            self.assertEqual(policy.inbound_allowed(tx, self.outside), Decision(True))
            self.assertEqual(policy.inbound_allowed(tx, self.crossing), Decision(False, "rate", 30.0))


class InboundNumbersTests(OutsideCase):
    def test_the_two_numbers_are_the_shared_names_with_their_own_limits(self):
        self.assertEqual(list(policy.INBOUND_KEYS), list(records.INBOUND_POLICY))
        self.assertEqual(policy.INBOUND_KEYS[records.INBOUND_POLICY[0]][1],
                         (1, records.BORDER["member_per_hour"].ceiling))
        self.assertEqual(policy.INBOUND_KEYS[policy.INBOUND_GAP][1], (1, 24 * policy.HOUR))
        for spec in policy.INBOUND_KEYS.values():
            # `None` is the border's number for the first and no gap for the second.
            self.assertIsNone(spec[2])
        # The reply controls show none of them: a member of the roster shows the keys of `MEMBER_KEYS` alone.
        with self.tx() as tx:
            shown = policy.SECTION.describe(tx)["members"][self.outside]
        self.assertEqual(set(shown), set(policy.MEMBER_KEYS))

    def test_a_value_for_a_member_that_is_not_on_the_roster_is_refused(self):
        for key in policy.INBOUND_KEYS:
            change = {"members": {STRANGER: {key: 12}}}
            calls = (("checked", lambda tx: policy.SECTION.checked(tx, change)),
                     ("preview", lambda tx: policy.SECTION.preview(tx, change)),
                     ("apply", lambda tx: policy.SECTION.apply(tx, change, 0)))
            for word, call in calls:
                with self.subTest(key=key, entry=word):
                    with self.tx() as tx:
                        with self.assertRaises(Refusal) as refused:
                            call(tx)
                    self.assertEqual((refused.exception.code, refused.exception.error), (422, "invalid_setting"))
        # The same value for a member that the room holds is taken, and held under its ID.
        with self.tx() as tx:
            revision = policy.SECTION.describe(tx)["revision"]
            applied = policy.SECTION.apply(tx, {"members": {self.outside: {policy.INBOUND_GAP: 30}}}, revision)
        self.assertEqual(applied.revision, revision + 1)
        with self.tx() as tx:
            self.assertEqual(policy.Rules(tx).own_inbound(self.outside), {policy.INBOUND_GAP: 30})

    def test_the_number_in_an_hour_is_held_for_the_border_and_changes_no_answer(self):
        """`border` charges that number with `rate.charge` when it stores a message (design, section 3.9), so this
        module holds it under the member ID and reads no count of messages here."""
        for value in (1, 12, 60):
            with self.subTest(value=value):
                self.cleared()
                self.value(self.outside, policy.INBOUND_PER_HOUR, value)
                with self.tx() as tx:
                    self.assertEqual(policy.Rules(tx).own_inbound(self.outside),
                                     {policy.INBOUND_PER_HOUR: value})
                    self.assertEqual(policy.inbound_allowed(tx, self.outside), Decision(True))

    def test_a_gap_of_hours_is_a_value_of_the_room(self):
        """Section 3.9 gives "any" as the ceiling of the gap of one outside member, so a gap of hours is taken and
        held, and only a value outside the limits this module does hold is refused."""
        for value in (1, 30, 2 * policy.HOUR, 24 * policy.HOUR):
            with self.subTest(value=value):
                with self.tx() as tx:
                    revision = policy.SECTION.describe(tx)["revision"]
                    applied = policy.SECTION.apply(
                        tx, {"members": {self.outside: {policy.INBOUND_GAP: value}}}, revision)
                self.assertEqual(applied.revision, revision + 1)
                with self.tx() as tx:
                    self.assertEqual(policy.Rules(tx).own_inbound(self.outside), {policy.INBOUND_GAP: value})
                    self.assertTrue(policy.healthy(tx))
                    self.assertEqual(policy.inbound_allowed(tx, self.outside), Decision(True))
        for value in (0, -1, 24 * policy.HOUR + 1, 1.5, "30"):
            with self.subTest(value=value):
                with self.tx() as tx:
                    with self.assertRaises(Refusal) as refused:
                        policy.SECTION.checked(tx, {"members": {self.outside: {policy.INBOUND_GAP: value}}})
                self.assertEqual((refused.exception.code, refused.exception.error), (422, "invalid_setting"))

    def test_a_stored_number_outside_its_limits_is_unreadable(self):
        for key, value in ((policy.INBOUND_GAP, 0), (policy.INBOUND_GAP, 24 * policy.HOUR + 1),
                           (policy.INBOUND_PER_HOUR, 0), (policy.INBOUND_PER_HOUR, 61)):
            with self.subTest(key=key, value=value):
                self.cleared()
                self.value(self.outside, key, value)
                with self.tx() as tx:
                    self.assertFalse(policy.healthy(tx))
                    self.assertEqual(policy.inbound_allowed(tx, self.outside), UNAVAILABLE)


class InboundLimitsTests(OutsideCase):
    def test_the_gap_of_one_outside_member(self):
        """The member's own `inbound_gap`, and no gap while it is `None` (design, section 3.9). The gap of the
        room's handoff replies is another number: it is stored and marked beside this one, and must not hold."""
        # The first message of one outside member is allowed: a gap holds between two messages, and none was stored.
        self.value(self.outside, policy.INBOUND_GAP, 30)
        with self.tx() as tx:
            self.assertEqual(policy.inbound_allowed(tx, self.outside), Decision(True))
        self.value(policy.ROOM, "handoff_gap", policy.HOUR)
        for gap, after, allowed, earliest in ((None, 60, True, None), (30, 0, False, 30.0),
                                              (30, 29, False, 1.0), (30, 30, True, None), (30, 45, True, None)):
            with self.subTest(gap=gap, after=after):
                self.cleared(self.outside)
                self.now = NOW
                if gap is not None:
                    self.value(self.outside, policy.INBOUND_GAP, gap)
                with self.tx() as tx:
                    policy.Rules.read(tx).mark_reply(self.outside, "handoff")
                    policy.mark_inbound(tx, self.outside)
                self.now = NOW + after
                with self.tx() as tx:
                    decision = policy.inbound_allowed(tx, self.outside)
                self.assertEqual(decision, Decision(True) if allowed else Decision(False, "rate", earliest))

    def test_the_gap_counts_in_the_time_the_message_was_sent(self):
        """Section 3.9 counts a backlog in the time of `sent`, so the caller gives that time and not the time of
        the arrival: a message that was sent an hour ago ages the gap from there."""
        self.value(self.outside, policy.INBOUND_GAP, 30)
        with self.tx() as tx:
            policy.mark_inbound(tx, self.outside, at=NOW - policy.HOUR)
        with self.tx() as tx:
            self.assertEqual(policy.inbound_allowed(tx, self.outside), Decision(True))
        self.cleared(self.outside)
        self.value(self.outside, policy.INBOUND_GAP, 2 * policy.HOUR)
        with self.tx() as tx:
            policy.mark_inbound(tx, self.outside, at=NOW - policy.HOUR)
        with self.tx() as tx:
            self.assertEqual(policy.inbound_allowed(tx, self.outside), Decision(False, "rate", float(policy.HOUR)))

    def test_the_pause_of_the_room_and_of_one_outside_member(self):
        for preset, own, expected in ((None, None, None), ("paused", None, "room_paused"),
                                      (None, True, "member_paused"), ("paused", True, "member_paused")):
            with self.subTest(preset=preset, member=own):
                self.cleared()
                if preset is not None:
                    self.value(policy.ROOM, "preset", preset)
                if own is not None:
                    self.value(self.outside, "paused", own)
                with self.tx() as tx:
                    decision = policy.inbound_allowed(tx, self.outside)
                self.assertEqual(decision, Decision(True) if expected is None else Decision(False, expected))

    def test_the_window_of_the_room_and_of_one_outside_member(self):
        """The member is active only where both windows are open, as everywhere in this module."""
        for room, own, after, earliest in ((None, None, 0, None), (SUNDAY, None, 0, 600.0),
                                           (None, SUNDAY, 0, 600.0), (SUNDAY, SUNDAY, 0, 600.0),
                                           (WHOLE_DAY, SUNDAY, 600, None)):
            with self.subTest(after=after, room=room is not None, member=own is not None):
                self.cleared()
                if room is not None:
                    self.value(policy.ROOM, "window", room)
                if own is not None:
                    self.value(self.outside, "window", own)
                self.now = NOW + after
                with self.tx() as tx:
                    decision = policy.inbound_allowed(tx, self.outside)
                self.assertEqual(decision, Decision(True) if earliest is None
                                 else Decision(False, "window", earliest))

    def test_a_reply_to_an_external_trigger_is_a_handoff_reply(self):
        """A reply to an `external` trigger, which an outside message opened, is a handoff reply (design,
        section 3.8). The reply side of the member and its message side are counted apart: the mark that a stored
        reply leaves holds no message gap, and the mark that a message leaves holds no reply."""
        for source, kind in (("mention", "operator"), ("handoff", "handoff"), (records.TRIGGER_SOURCE, "handoff"),
                             ("unknown", "handoff"), (None, "handoff")):
            with self.subTest(source=source):
                self.assertEqual(policy.Budget.kind(source), kind)
        self.cleared(self.outside)
        self.value(self.outside, policy.INBOUND_GAP, 30)
        with self.tx() as tx:
            policy.Rules.read(tx).mark_reply(self.outside, policy.Budget.kind(records.TRIGGER_SOURCE))
            self.assertEqual(policy.inbound_allowed(tx, self.outside), Decision(True))
        self.cleared(self.outside)
        with self.tx() as tx:
            policy.mark_inbound(tx, self.outside)
            self.assertEqual(policy.reply_allowed(tx, self.outside, records.TRIGGER_SOURCE), Decision(True))


if __name__ == "__main__":
    unittest.main()