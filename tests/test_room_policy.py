"""The reply policy over the real store and the real rate counter in a temporary folder.

`triggers.cancel` is a fake that records its calls, as the design asks (section 11, task 17). The table
`reply_triggers` is a stand-in with the columns of the room design, section 6.2, that
the policy reads, so these tests hold whatever the other modules store beside them. A reply is made as the member
pipeline makes it: the trigger is used and the budget gate runs in one transaction, and a refusal rolls both back.

All members, rooms, times and messages are invented. No test opens a socket, and every file is in a temporary
folder.
"""

import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from parlor_room.room import members, policy, store, triggers, wake_ledger
from parlor_room.room.pipeline import Decision, PostContext, Principal, Refusal, WakeContext
from parlor_room.site_config import RoomConfig, RoomMember

FIXTURES = Path(__file__).resolve().parent / "fixtures"

NOW = 1797724800.0
MINUTE, HOUR = 60, 3600

ROSTER = (RoomMember("claude-a", "claude-a", "ab" * 32),
          RoomMember(None, "planner-b", "cd" * 32, "/nonexistent/runner.sock", member_id="planner-b",
                     kind="runner"),
          RoomMember("codex-c", "codex-c", "ef" * 32),
          RoomMember("gemini-d", "gemini-d", "0a" * 32))
MEMBER_IDS = tuple(member.member_id for member in ROSTER)

EVERY_DAY = (0, 1, 2, 3, 4, 5, 6)
WORK_DAYS = (0, 1, 2, 3, 4)

ROOM_DEFAULTS = {"preset": "mentions", "without_name": "wait", "window": None, "handoff_gap": 60, "handoff_replies_per_hour": 6,
                 "room_handoff_replies_per_hour": 20, "operator_gap": None, "operator_replies_per_hour": None,
                 "handoffs": 0, "reply_wait": 180, "working_life": 14400, "in_order": False, "order": None}
MEMBER_DEFAULTS = {"paused": False, "window": None, "handoff_gap": None, "handoff_replies_per_hour": None,
                   "operator_gap": None, "operator_replies_per_hour": None, "auto_wakes_per_hour": None}

UNAVAILABLE = Decision(False, "policy_unavailable")


def utc(*parts):
    """A time of the clock from a date and a time in UTC."""
    return datetime(*parts, tzinfo=timezone.utc).timestamp()


def window(start, end, days=EVERY_DAY, zone="UTC"):
    return {"days": list(days), "start": start, "end": end, "zone": zone}


class PolicyCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="room-policy-test-")
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "rooms" / "desk.sqlite3"
        self.now = NOW
        self.count = 0
        self.cancels = []  # (where, reason), as the fake of `triggers.cancel` was called
        for target, name, value in (
                (store, "CLOCK", lambda: self.now),
                (members, "roster", lambda tx: tx.room.members),
                (triggers, "ensure_schema", self.trigger_schema),
                (triggers, "cancel", self.cancel),
                (wake_ledger, "LEDGER", wake_ledger.Ledger(str(Path(folder.name) / "wake-ledger.jsonl")))):
            stand_in = patch.object(target, name, value)
            stand_in.start()
            self.addCleanup(stand_in.stop)
        self.addCleanup(store.configure, ())
        store.configure((RoomConfig("desk", "Desk", str(path), "/nonexistent/desk.sock", ROSTER),))

    # The stand-ins.

    @staticmethod
    def trigger_schema(tx):
        tx.execute("CREATE TABLE IF NOT EXISTS reply_triggers (trigger_id TEXT PRIMARY KEY, member_id TEXT,"
                   " source TEXT, state TEXT, reason TEXT, opened_at REAL, asked_seq INTEGER)")

    def cancel(self, tx, where, reason):
        """The fake of `triggers.cancel`: it notes the call, cancels in the stand-in table and gives the pairs."""
        self.cancels.append((where, reason))
        (key, value), = where.items()
        sql = "SELECT trigger_id, member_id FROM reply_triggers WHERE state = 'open'"
        if key == "member":
            rows = tx.execute(sql + " AND member_id = ? ORDER BY rowid", (value,)).fetchall()
        else:
            self.assertEqual(where, {"all": True})
            rows = tx.execute(sql + " ORDER BY rowid").fetchall()
        found = [(row["trigger_id"], row["member_id"]) for row in rows]
        for trigger_id, _ in found:
            tx.execute("UPDATE reply_triggers SET state = 'cancelled', reason = ? WHERE trigger_id = ?",
                       (reason, trigger_id))
        return found

    # The calls.

    def next_id(self):
        self.count += 1
        return f"{self.count:032x}"

    def call(self, function, *args):
        """One call of the module in a transaction of its own."""
        with store.transaction("desk") as tx:
            return function(tx, *args)

    def run_sql(self, sql, params=()):
        with store.transaction("desk") as tx:
            return [dict(row) for row in tx.execute(sql, params)]

    def refused(self, code, error, function, *args):
        """The call refuses with this code and word; return the refusal."""
        with self.assertRaises(Refusal) as caught:
            self.call(function, *args)
        self.assertEqual((caught.exception.code, caught.exception.error), (code, error))
        return caught.exception

    def revision(self):
        return self.call(policy.SECTION.describe)["revision"]

    def apply(self, room=None, **own):
        """Apply a change on the current revision. A keyword names a member with `_` for `-`."""
        change = {}
        if room is not None:
            change["room"] = room
        if own:
            change["members"] = {name.replace("_", "-"): values for name, values in own.items()}
        return self.call(policy.SECTION.apply, change, self.revision())

    def invalid(self, change):
        """The change is refused as a whole, and nothing of it is kept."""
        before = self.call(policy.SECTION.describe)
        self.refused(422, "invalid_setting", policy.SECTION.preview, change)
        self.refused(422, "invalid_setting", policy.SECTION.apply, change, before["revision"])
        self.assertEqual(self.call(policy.SECTION.describe), before)

    def trigger(self, member_id="claude-a", source="handoff", opened_at=None):
        """An open trigger of the member, as if a message had opened it at this time; return its ID."""
        trigger_id = self.next_id()
        self.run_sql("INSERT INTO reply_triggers (trigger_id, member_id, source, state, opened_at)"
                     " VALUES (?, ?, ?, 'open', ?)",
                     (trigger_id, member_id, source, self.now if opened_at is None else opened_at))
        return trigger_id

    def state(self, trigger_id):
        row, = self.run_sql("SELECT state, reason FROM reply_triggers WHERE trigger_id = ?", (trigger_id,))
        return row["state"], row["reason"]

    def post(self, member_id="claude-a", trigger_id=None):
        return PostContext("desk", Principal(member_id, "agent"), self.next_id(), "Reviewed.",
                           trigger_id=trigger_id or "f" * 32)

    def reply(self, member_id="claude-a", source="handoff", trigger_id=None):
        """One final reply as the member pipeline makes it; return the ID of its trigger. A trigger that the test
        does not name opens now."""
        trigger_id = trigger_id or self.trigger(member_id, source)
        ctx = self.post(member_id, trigger_id)
        with store.transaction("desk") as tx:
            tx.execute("UPDATE reply_triggers SET state = 'consumed' WHERE trigger_id = ?", (trigger_id,))
            policy.gate_budget(tx, ctx)
        return trigger_id

    def limited(self, member_id="claude-a", source="handoff", trigger_id=None):
        """The reply is refused with `429 reply_rate_limited`; return its `retry_after`."""
        with self.assertRaises(Refusal) as caught:
            self.reply(member_id, source, trigger_id)
        self.assertEqual((caught.exception.code, caught.exception.error), (429, "reply_rate_limited"))
        return caught.exception.retry_after

    def may_reply(self, member_id="claude-a", source="handoff"):
        return self.call(policy.reply_allowed, member_id, source)

    def wake(self, member_id="claude-a", cause="auto"):
        return self.call(policy.allows_wake, WakeContext("desk", member_id, "a1" * 16, (), cause))

    def woken(self, at, member_id="claude-a", cause="auto"):
        """One line of the wake ledger, as an attempt of the room charges it."""
        self.assertEqual(wake_ledger.charge(member_id, self.next_id(), cause, "live", "room:desk", at),
                         Decision(True))

    def assert_wakes(self, cases):
        """At each time the policy gives this answer to a wake of claude-a."""
        for at, expected in cases:
            with self.subTest(at=datetime.fromtimestamp(at, timezone.utc).isoformat()):
                self.now = at
                self.assertEqual(self.wake(), expected)


class ModuleTests(PolicyCase):
    def test_the_module_has_its_settings_section(self):
        for call in ("describe", "preview", "apply"):
            with self.subTest(call=call):
                self.assertTrue(callable(getattr(policy.SECTION, call)))

    def test_the_table_and_its_version(self):
        self.assertEqual(self.run_sql("SELECT version FROM schema_versions WHERE module = 'policy'"),
                         [{"version": 1}])
        self.assertEqual([row["name"] for row in self.run_sql("PRAGMA table_info(room_policy)")],
                         ["member_id", "key", "value"])
        self.assertIs(self.call(policy.healthy), True)

    def test_a_new_room_has_the_defaults_and_revision_0(self):
        described = self.call(policy.SECTION.describe)
        self.assertEqual((described["revision"], described["room"]), (0, ROOM_DEFAULTS))
        self.assertEqual(described["members"], {member_id: MEMBER_DEFAULTS for member_id in MEMBER_IDS})
        limits = described["limits"]
        self.assertEqual((limits["handoff_gap"][0], limits["handoff_replies_per_hour"][1],
                          limits["room_handoff_replies_per_hour"][1]), (10, 60, 120))
        self.assertEqual((limits["handoffs"], limits["reply_wait"], limits["working_life"]),
                         ([0, 5], [60, 900], [1 * HOUR, 12 * HOUR]))

    def test_the_summary_has_the_shape_of_the_fixture(self):
        with open(FIXTURES / "room_snapshot.json", encoding="utf-8") as handle:
            expected = json.load(handle)["policy"]
        found = self.call(policy.summary)
        # The fixture is a room after seven changes; a new room has every other value of it.
        self.assertEqual({**found, "revision": expected["revision"]}, expected)
        self.assertEqual(found["revision"], 0)
        self.apply(room={"preset": "scheduled", "window": window("09:00", "17:00", WORK_DAYS), "handoffs": 2,
                         "reply_wait": 240, "working_life": 2 * HOUR})
        found = json.loads(json.dumps(self.call(policy.summary)))
        self.assertEqual(sorted(found), sorted(expected))
        # `self.now` (2026-12-20) is a Sunday: outside the window of the working days, so the room is not active.
        self.assertEqual(found, {"revision": 1, "preset": "scheduled", "paused": False, "active": False,
                                 "without_name": "wait", "window": window("09:00", "17:00", WORK_DAYS),
                                 "handoffs": 2, "reply_wait": 240, "working_life": 2 * HOUR, "in_order": False,
                                 "order": None, "may_send": True, "send_reason": None})

    def assert_nothing_is_allowed(self):
        self.assertIs(self.call(policy.healthy), False)
        for gate in (policy.gate_pause, policy.gate_window, policy.gate_budget):
            with self.subTest(gate=gate.__name__):
                self.refused(503, "policy_unavailable", gate, self.post())
        self.refused(503, "policy_unavailable", policy.summary)
        self.refused(503, "policy_unavailable", policy.SECTION.describe)
        self.refused(503, "policy_unavailable", policy.SECTION.apply, {"room": {"handoffs": 1}}, 0)
        for cause in ("operator", "auto"):
            self.assertEqual(self.wake(cause=cause), UNAVAILABLE)
        for source in ("mention", "handoff"):
            self.assertEqual(self.may_reply(source=source), UNAVAILABLE)
        self.assertEqual(self.call(policy.allows_handoff, self.post()), 0)

    def test_a_stored_value_outside_its_limits_refuses_every_check(self):
        self.apply(room={"handoffs": 5})
        rows = (("", "handoffs", "9"), ("", "handoff_gap", "5"), ("", "room_handoff_replies_per_hour", "500"),
                ("", "preset", '"open"'), ("", "window", "not json"), ("", "invented", "1"),
                ("", "revision", "-1"), ("claude-a", "handoff_replies_per_hour", "61"),
                ("claude-a", "handoffs", "2"), ("claude-a", "last_reply:handoff", '"soon"'))
        for member_id, key, value in rows:
            with self.subTest(member_id=member_id, key=key):
                before = self.run_sql("SELECT value FROM room_policy WHERE member_id = ? AND key = ?",
                                      (member_id, key))
                self.run_sql("INSERT OR REPLACE INTO room_policy (member_id, key, value) VALUES (?, ?, ?)",
                             (member_id, key, value))
                self.assert_nothing_is_allowed()
                self.run_sql("DELETE FROM room_policy WHERE member_id = ? AND key = ?", (member_id, key))
                for row in before:
                    self.run_sql("INSERT INTO room_policy (member_id, key, value) VALUES (?, ?, ?)",
                                 (member_id, key, row["value"]))
                self.assertIs(self.call(policy.healthy), True)
        self.assertEqual(self.call(policy.allows_handoff, self.post()), 5)

    def test_without_its_table_nothing_is_allowed(self):
        self.assertIs(self.call(policy.healthy), True)
        self.run_sql("DROP TABLE room_policy")
        self.assert_nothing_is_allowed()


class PresetTests(PolicyCase):
    def test_mentions_only_is_the_default_and_lets_a_reply_and_a_wake_pass(self):
        self.assertEqual(self.call(policy.summary)["preset"], "mentions")
        ctx = self.post()
        self.assertIsNone(self.call(policy.gate_pause, ctx))
        self.assertIsNone(self.call(policy.gate_window, ctx))
        self.reply(source="mention")
        for cause in ("operator", "auto"):
            self.assertEqual(self.wake(cause=cause), Decision(True))
        for source in ("mention", "handoff"):
            self.assertEqual(self.may_reply(source=source), Decision(True))
        # No preset turns handoffs on.
        self.assertEqual(self.call(policy.allows_handoff, ctx), 0)
        self.assertEqual(self.cancels, [])

    def test_scheduled_defers_a_wake_to_the_next_window(self):
        # 2027-03-06 is a Saturday.
        self.now = utc(2027, 3, 6, 12)
        held = self.trigger(source="mention")
        self.apply(room={"preset": "scheduled", "window": window("09:00", "17:00", WORK_DAYS)})
        found = self.call(policy.summary)
        self.assertEqual((found["preset"], found["paused"]), ("scheduled", False))
        # Monday 09:00 is 45 hours away. The trigger waits for it: nothing is cancelled.
        for cause in ("operator", "auto"):
            self.assertEqual(self.wake(cause=cause), Decision(False, "window", 45.0 * HOUR))
        self.assertEqual(self.may_reply(source="mention"), Decision(False, "window", 45.0 * HOUR))
        self.assertEqual((self.cancels, self.state(held)), ([], ("open", None)))
        self.now = utc(2027, 3, 8, 9)
        self.assertEqual(self.wake(), Decision(True))
        self.assertEqual(self.may_reply(source="mention"), Decision(True))
        self.assertEqual(self.call(policy.allows_handoff, self.post()), 0)

    def test_paused_refuses_replies_and_wakes_and_leaves_the_room_readable(self):
        self.apply(room={"preset": "paused"})
        found = self.call(policy.summary)
        self.assertEqual((found["preset"], found["paused"], found["may_send"]), ("paused", True, True))
        for member_id in MEMBER_IDS:
            with self.subTest(member_id=member_id):
                self.refused(409, "room_paused", policy.gate_pause, self.post(member_id))
                for cause in ("operator", "auto"):
                    self.assertEqual(self.wake(member_id, cause), Decision(False, "room_paused"))
                for source in ("mention", "handoff"):
                    self.assertEqual(self.may_reply(member_id, source), Decision(False, "room_paused"))

    def test_a_paused_room_cancels_open_triggers(self):
        opened = [self.trigger("claude-a", "mention"), self.trigger("codex-c", "handoff"),
                  self.trigger("claude-a", "mention")]
        applied = self.apply(room={"preset": "paused"})
        self.assertEqual(self.cancels, [({"all": True}, "paused")])
        self.assertEqual([self.state(trigger_id) for trigger_id in opened], [("cancelled", "paused")] * 3)
        self.assertEqual(applied.cancelled, ((opened[0], "claude-a"), (opened[1], "codex-c"),
                                             (opened[2], "claude-a")))
        self.assertEqual((applied.revision, applied.runners), (1, ()))

    def test_the_end_of_a_pause_of_the_room_releases_nothing(self):
        held = self.trigger()
        self.apply(room={"preset": "paused"})
        applied = self.apply(room={"preset": "mentions"})
        self.assertEqual((applied.cancelled, applied.runners), ((), ()))
        self.assertEqual(self.cancels, [({"all": True}, "paused")])
        self.assertEqual(self.state(held), ("cancelled", "paused"))
        self.assertIsNone(self.call(policy.gate_pause, self.post()))
        self.assertEqual(self.wake(), Decision(True))

    def test_another_word_is_no_preset(self):
        for preset in ("open", "Paused", "", 1, True, ["paused"]):
            with self.subTest(preset=preset):
                self.invalid({"room": {"preset": preset}})
        self.assertEqual(self.cancels, [])


class HandoffTests(PolicyCase):
    def test_the_handoff_default_is_0(self):
        self.assertEqual(self.call(policy.allows_handoff, self.post()), 0)
        self.assertEqual(self.call(policy.summary)["handoffs"], 0)

    def test_the_setting_goes_from_0_to_5(self):
        for rounds in (5, 1, 0):
            with self.subTest(rounds=rounds):
                self.apply(room={"handoffs": rounds})
                found = self.call(policy.allows_handoff, self.post())
                self.assertEqual((type(found), found), (int, rounds))
                self.assertEqual(self.call(policy.summary)["handoffs"], rounds)

    def test_6_is_refused(self):
        self.apply(room={"handoffs": 2})
        for rounds in (6, -1, 2.0, "2", True, [2]):
            with self.subTest(rounds=rounds):
                self.invalid({"room": {"handoffs": rounds}})
        self.assertEqual(self.call(policy.allows_handoff, self.post()), 2)

    def test_a_paused_room_answers_0(self):
        self.apply(room={"handoffs": 5})
        self.apply(room={"preset": "paused"})
        self.assertEqual(self.call(policy.allows_handoff, self.post()), 0)
        # The number is kept for the end of the pause.
        self.assertEqual(self.call(policy.summary)["handoffs"], 5)
        self.apply(room={"preset": "scheduled"})
        self.assertEqual(self.call(policy.allows_handoff, self.post()), 5)

    def test_the_reply_of_a_paused_member_hands_nothing_off(self):
        self.apply(room={"handoffs": 5}, claude_a={"paused": True})
        self.assertEqual(self.call(policy.allows_handoff, self.post("claude-a")), 0)
        self.assertEqual(self.call(policy.allows_handoff, self.post("codex-c")), 5)

    def test_the_reply_wait_of_a_turn(self):
        self.assertEqual(self.call(policy.summary)["reply_wait"], 180)
        for seconds in (60, 900):
            self.apply(room={"reply_wait": seconds})
            self.assertEqual(self.call(policy.summary)["reply_wait"], seconds)
        for seconds in (59, 901, 0, 180.0, "180", True):
            with self.subTest(seconds=seconds):
                self.invalid({"room": {"reply_wait": seconds}})
        self.apply(room={"reply_wait": None})
        self.assertEqual(self.call(policy.summary)["reply_wait"], 180)

    def test_the_answers_in_order(self):
        def shown():
            found = self.call(policy.summary)
            return found["revision"], found["in_order"], found["order"]

        # An ID that is not in the room is no error: the turn skips it.
        for revision, (change, wanted) in enumerate((
                ({"in_order": True}, (True, None)), ({"order": ["codex-c", "gone-z"]}, (True, ["codex-c", "gone-z"])),
                ({"in_order": False}, (False, ["codex-c", "gone-z"])), ({"order": []}, (False, [])),
                ({"in_order": None, "order": None}, (False, None))), 1):
            with self.subTest(change=change):
                self.apply(room=change)
                self.assertEqual(shown(), (revision, *wanted))
        for change in ({"in_order": 1}, {"in_order": "true"}, {"order": "codex-c"}, {"order": ["codex-c"] * 2},
                       {"order": [None]}, {"order": [""]}, {"order": ["x" * 65]}, {"order": [str(n) for n in range(65)]}):
            with self.subTest(change=change):
                self.invalid({"room": change})
        self.invalid({"members": {"claude-a": {"in_order": True}}})

    def test_the_life_of_an_acknowledged_trigger(self):
        self.assertEqual(self.call(policy.summary)["working_life"], 4 * HOUR)
        for seconds in (1 * HOUR, 12 * HOUR):
            self.apply(room={"working_life": seconds})
            self.assertEqual(self.call(policy.summary)["working_life"], seconds)
        for seconds in (1 * HOUR - 1, 12 * HOUR + 1, 4, "4", True):
            with self.subTest(seconds=seconds):
                self.invalid({"room": {"working_life": seconds}})
        # It is the room's: a member has none of its own.
        self.invalid({"members": {"claude-a": {"working_life": 2 * HOUR}}})


class MemberPauseTests(PolicyCase):
    def test_the_post_of_a_paused_member_is_409_member_paused(self):
        self.apply(claude_a={"paused": True})
        self.refused(409, "member_paused", policy.gate_pause, self.post("claude-a"))
        for cause in ("operator", "auto"):
            self.assertEqual(self.wake("claude-a", cause), Decision(False, "member_paused"))
        for source in ("mention", "handoff"):
            self.assertEqual(self.may_reply("claude-a", source), Decision(False, "member_paused"))
        self.assertIs(self.call(policy.SECTION.describe)["members"]["claude-a"]["paused"], True)
        # The room itself is not paused.
        self.assertIs(self.call(policy.summary)["paused"], False)

    def test_a_pause_of_one_member_cancels_its_open_triggers_and_touches_no_other(self):
        mine = [self.trigger("claude-a", "mention"), self.trigger("claude-a", "handoff")]
        other = self.trigger("codex-c", "mention")
        applied = self.apply(claude_a={"paused": True})
        self.assertEqual(self.cancels, [({"member": "claude-a"}, "member_paused")])
        self.assertEqual([self.state(trigger_id) for trigger_id in mine], [("cancelled", "member_paused")] * 2)
        self.assertEqual(applied.cancelled, ((mine[0], "claude-a"), (mine[1], "claude-a")))
        self.assertEqual(self.state(other), ("open", None))
        for member_id in ("planner-b", "codex-c", "gemini-d"):
            with self.subTest(member_id=member_id):
                self.assertIsNone(self.call(policy.gate_pause, self.post(member_id)))
                self.assertEqual(self.wake(member_id), Decision(True))
                self.assertEqual(self.may_reply(member_id, "mention"), Decision(True))
                self.assertIs(self.call(policy.SECTION.describe)["members"][member_id]["paused"], False)
        self.reply("codex-c", "mention", other)

    def test_the_end_of_a_members_pause_releases_nothing(self):
        held = self.trigger("claude-a", "mention")
        self.apply(claude_a={"paused": True})
        applied = self.apply(claude_a={"paused": False})
        self.assertEqual((applied.cancelled, applied.runners), ((), ()))
        # No second call, and the cancelled trigger stays cancelled.
        self.assertEqual(self.cancels, [({"member": "claude-a"}, "member_paused")])
        self.assertEqual(self.state(held), ("cancelled", "member_paused"))
        self.assertIsNone(self.call(policy.gate_pause, self.post("claude-a")))
        self.assertEqual(self.wake("claude-a"), Decision(True))
        self.assertIs(self.call(policy.SECTION.describe)["members"]["claude-a"]["paused"], False)

    def test_none_ends_a_members_pause_too(self):
        self.apply(claude_a={"paused": True})
        self.apply(claude_a={"paused": None})
        self.assertIsNone(self.call(policy.gate_pause, self.post("claude-a")))
        self.assertEqual(len(self.cancels), 1)

    def test_a_members_own_pause_is_read_before_the_rooms(self):
        self.apply(room={"preset": "paused"}, claude_a={"paused": True})
        self.assertEqual(self.cancels, [({"all": True}, "paused"), ({"member": "claude-a"}, "member_paused")])
        self.refused(409, "member_paused", policy.gate_pause, self.post("claude-a"))
        self.refused(409, "room_paused", policy.gate_pause, self.post("codex-c"))
        self.assertEqual(self.wake("claude-a"), Decision(False, "member_paused"))
        self.assertEqual(self.wake("codex-c"), Decision(False, "room_paused"))
        # The end of the room's pause leaves the member paused.
        self.apply(room={"preset": "mentions"})
        self.refused(409, "member_paused", policy.gate_pause, self.post("claude-a"))
        self.assertIsNone(self.call(policy.gate_pause, self.post("codex-c")))

    def test_a_pause_returns_the_runner_members_whose_triggers_it_cancelled(self):
        first = self.trigger("planner-b", "mention")
        live = self.trigger("claude-a", "mention")
        second = self.trigger("planner-b", "handoff")
        applied = self.apply(room={"preset": "paused"})
        # Each runner once, and no live member: the room cannot end a session's own turn.
        self.assertEqual(applied.runners, ("planner-b",))
        self.assertEqual(applied.cancelled, ((first, "planner-b"), (live, "claude-a"), (second, "planner-b")))

    def test_a_pause_of_a_runner_member_returns_it(self):
        held = self.trigger("planner-b", "mention")
        self.trigger("claude-a", "mention")
        applied = self.apply(planner_b={"paused": True})
        self.assertEqual((applied.runners, applied.cancelled), (("planner-b",), ((held, "planner-b"),)))
        # A runner with no open trigger has no call to stop.
        self.apply(planner_b={"paused": False})
        self.assertEqual(self.apply(planner_b={"paused": True}).runners, ())

    def test_a_pause_of_a_live_member_returns_no_runner(self):
        self.trigger("claude-a", "mention")
        self.trigger("planner-b", "mention")
        self.assertEqual(self.apply(claude_a={"paused": True}).runners, ())

    def test_a_pause_is_a_flag(self):
        for value in (1, "yes", "true", 0, []):
            with self.subTest(value=value):
                self.invalid({"members": {"claude-a": {"paused": value}}})
        self.invalid({"room": {"paused": True}})
        self.assertEqual(self.cancels, [])


class MemberWakeTests(PolicyCase):
    def test_a_member_has_a_lower_number_of_automatic_wakes_in_an_hour(self):
        # Two automatic wakes in the last hour. They count whatever became of their rows in the wake table.
        self.woken(NOW - 61 * MINUTE)
        self.woken(NOW - 30 * MINUTE)
        self.woken(NOW - 10 * MINUTE)
        self.woken(NOW - 5 * MINUTE, cause="operator")
        self.woken(NOW - 2 * MINUTE, member_id="codex-c")
        self.assertEqual(self.wake(), Decision(True))
        self.apply(claude_a={"auto_wakes_per_hour": 3})
        self.assertEqual(self.wake(), Decision(True))
        self.apply(claude_a={"auto_wakes_per_hour": 2})
        # There is room when the older of the two leaves the hour.
        self.assertEqual(self.wake(), Decision(False, "floor", 30.0 * MINUTE))
        self.assertEqual(self.wake(cause="invented"), Decision(False, "floor", 30.0 * MINUTE))
        # The operator's own ask is not held by it, and no other member is.
        self.assertEqual(self.wake(cause="operator"), Decision(True))
        self.assertEqual(self.wake("codex-c"), Decision(True))
        self.apply(claude_a={"auto_wakes_per_hour": 1})
        self.assertEqual(self.wake(), Decision(False, "floor", 50.0 * MINUTE))
        self.now = NOW + 30 * MINUTE
        self.assertEqual(self.wake(), Decision(False, "floor", 20.0 * MINUTE))
        self.now = NOW + 50 * MINUTE
        self.assertEqual(self.wake(), Decision(True))

    def test_the_number_of_wakes_is_a_members_and_has_limits(self):
        for values in ({"auto_wakes_per_hour": 0}, {"auto_wakes_per_hour": 337}, {"auto_wakes_per_hour": "2"},
                       {"auto_wakes_per_hour": True}):
            with self.subTest(values=values):
                self.invalid({"members": {"claude-a": values}})
        # The wake numbers of the room's side are not settings.
        self.invalid({"room": {"auto_wakes_per_hour": 2}})
        self.apply(claude_a={"auto_wakes_per_hour": 336})

    def test_a_ledger_that_cannot_be_read_allows_no_automatic_wake(self):
        self.apply(claude_a={"auto_wakes_per_hour": 2})
        wake_ledger.LEDGER.path = None
        self.assertEqual(self.wake(), UNAVAILABLE)
        self.assertEqual(self.wake(cause="operator"), Decision(True))


class SettingsTests(PolicyCase):
    def test_a_preview_changes_nothing(self):
        held = self.trigger()
        before = self.call(policy.SECTION.describe)
        change = {"room": {"preset": "paused", "handoffs": 2, "handoff_gap": 30},
                  "members": {"claude-a": {"paused": True, "handoff_replies_per_hour": 3}}}
        shown = self.call(policy.SECTION.preview, change)
        self.assertEqual(shown["revision"], 0)
        self.assertEqual(shown["room"], {**ROOM_DEFAULTS, "preset": "paused", "handoffs": 2, "handoff_gap": 30})
        self.assertEqual(shown["members"]["claude-a"],
                         {**MEMBER_DEFAULTS, "paused": True, "handoff_replies_per_hour": 3})
        self.assertEqual(shown["members"]["codex-c"], MEMBER_DEFAULTS)
        self.assertIn("Agents may ask each other, at most 2 times for each of your messages.", shown["notes"])
        self.assertEqual(len(shown["notes"]), 3)
        # Nothing was written and nothing was cancelled.
        self.assertEqual(self.call(policy.SECTION.describe), before)
        self.assertEqual((self.cancels, self.state(held)), ([], ("open", None)))
        self.assertIsNone(self.call(policy.gate_pause, self.post()))

    def test_an_apply_writes_the_change_and_counts_the_revision(self):
        applied = self.apply(room={"handoffs": 3, "handoff_gap": 30}, codex_c={"handoff_gap": 15})
        self.assertEqual((applied.revision, applied.runners, applied.cancelled), (1, (), ()))
        described = self.call(policy.SECTION.describe)
        self.assertEqual(described["revision"], 1)
        self.assertEqual(described["room"], {**ROOM_DEFAULTS, "handoffs": 3, "handoff_gap": 30})
        self.assertEqual(described["members"]["codex-c"], {**MEMBER_DEFAULTS, "handoff_gap": 15})
        self.assertEqual(described["members"]["claude-a"], MEMBER_DEFAULTS)
        self.assertEqual(self.apply(room={"handoffs": None}).revision, 2)
        self.assertEqual(self.call(policy.SECTION.describe)["room"], {**ROOM_DEFAULTS, "handoff_gap": 30})
        self.assertEqual(self.call(policy.summary)["revision"], 2)

    def test_a_stale_revision_is_409(self):
        self.apply(room={"handoffs": 1})
        before = self.call(policy.SECTION.describe)
        for revision in (0, 2, -1, None, "1", 1.0, True):
            with self.subTest(revision=revision):
                self.refused(409, "stale_revision", policy.SECTION.apply, {"room": {"preset": "paused"}}, revision)
                self.assertEqual(self.call(policy.SECTION.describe), before)
        self.assertEqual(self.cancels, [])
        self.assertEqual(self.call(policy.SECTION.apply, {"room": {"handoffs": 2}}, 1).revision, 2)

    def test_a_change_of_another_form_is_refused_whole(self):
        self.apply(room={"handoffs": 1})
        for change in (None, [], "paused", {}, {"room": {}}, {"members": {}}, {"room": {}, "members": {}},
                       {"room": []}, {"members": []}, {"room": {"handoffs": 2}, "extra": 1},
                       {"room": {"invented": 1}}, {"room": {"revision": 9}},
                       {"room": {"last_reply:handoff": 0}},
                       # `None` takes back a setting and nothing else.
                       {"room": {"revision": None}}, {"room": {"invented": None}},
                       {"members": {"claude-a": {"last_reply:handoff": None}}},
                       {"members": {"claude-a": {"handoffs": None}}},
                       {"members": {"visitor-z": {"paused": True}}}, {"members": {"": {"paused": True}}},
                       {"members": {"operator": {"paused": True}}}, {"members": {"claude-a": {}}},
                       {"members": {"claude-a": []}}, {"members": {"claude-a": {"handoffs": 2}}},
                       {"members": {"claude-a": {"preset": "paused"}}},
                       # One good value does not carry a bad one.
                       {"room": {"handoffs": 2, "reply_wait": 5}},
                       {"room": {"handoffs": 2}, "members": {"claude-a": {"handoff_gap": 1}}}):
            with self.subTest(change=change):
                self.invalid(change)
        self.assertEqual(self.call(policy.allows_handoff, self.post()), 1)
        self.assertEqual(self.cancels, [])

    def test_a_change_of_one_room_stays_in_that_room(self):
        folder = tempfile.TemporaryDirectory(prefix="room-policy-test-")
        self.addCleanup(folder.cleanup)
        rooms = tuple(RoomConfig(room_id, room_id.title(), str(Path(folder.name) / "rooms" / f"{room_id}.sqlite3"),
                                 f"/nonexistent/{room_id}.sock", ROSTER) for room_id in ("desk", "attic"))
        store.configure(rooms)
        self.apply(room={"preset": "paused"})
        with store.transaction("attic") as tx:
            self.assertEqual(policy.summary(tx)["preset"], "mentions")
            self.assertIsNone(policy.gate_pause(tx, self.post()))


if __name__ == "__main__":
    unittest.main()
