"""`POST /api/room/limits` over the real server of test_room_menu_api.py: the pause, the window and the handoff
number. The member endpoint and the wake controller are stand-ins. All names are invented."""

import json
import unittest
from unittest.mock import patch

from parlor_room.room import wake
from parlor_room.routes import Device

from test_room_menu_api import LIVE_SOCKET, MenuCase

WINDOW = {"days": [0, 1, 2, 3, 4], "start": "09:00", "end": "17:00", "zone": "UTC"}


class LimitsTests(MenuCase):
    def save(self, **body):
        body.setdefault("revision", self.policy()["revision"])
        return self.request("limits", {"room": "desk", **body})

    def policy(self):
        return self.snapshot()["policy"]

    def tick(self, seconds=0):
        """One pass of the room, with the members that the controller was signalled for. The thread that would move
        those notes into the pass never runs in a test, and `signal` is a stand-in that only notes them."""
        self.now += seconds
        wake.Controller.run("desk", tuple(wake.Controller.of("desk").nudged))

    def test_a_pause_stores_and_asks_nobody_and_its_end_releases_nothing(self):
        self.say("@claude-a please review the plan")
        (old,) = [row[0] for row in self.rows("SELECT trigger_id FROM reply_triggers")]
        status, answer = self.save(paused=True)
        self.assertEqual((status, answer["policy"]["paused"], answer["policy"]["preset"]), (200, True, "paused"))
        self.say("@claude-a and now?")
        self.assertEqual(self.rows("SELECT COUNT(*) FROM messages"), [(2,)])
        self.assertEqual(self.rows("SELECT state, reason FROM reply_triggers ORDER BY rowid"), [("cancelled", "paused")])
        self.refused(409, "room_paused", self.reply, old)
        self.assertEqual(self.save(paused=False)[0], 200)
        self.say("@claude-a welcome back")
        self.assertEqual(self.rows("SELECT state FROM reply_triggers ORDER BY rowid"), [("cancelled",), ("open",)])
        # An unpause of a room that is not paused checks the revision: 200 and no write, and 409 when it is stale.
        before = self.policy()
        self.assertEqual(self.save(paused=False), (200, {"policy": self.policy()}))
        self.assertEqual(self.policy(), before)
        self.assertEqual(self.save(paused=False, revision=99)[0], 409)

    def test_a_closed_window_stores_and_asks_but_wakes_nobody(self):
        # `NOW` is a Sunday: the window of the working days is closed.
        self.assertEqual(self.save(window=WINDOW)[0], 200)
        self.assertIs(self.policy()["active"], False)
        self.say("@claude-a please look")
        self.assertEqual(self.rows("SELECT state, reason FROM reply_triggers"), [("open", None)])
        self.tick()
        self.assertEqual(self.asked, [])
        self.signals.clear()
        self.assertEqual(self.save(window=None)[0], 200)
        self.assertIs(self.policy()["active"], True)
        # The open hours release the wake that the closed ones held, and each agent of the room is named to the
        # controller; the clock stays where it is, so the wake does not wait for the old opening time.
        self.assertEqual(sorted(self.signals), [("desk", "claude-a"), ("desk", "planner-b")])
        wake.Controller.of("desk").nudged.update(member_id for _, member_id in self.signals)
        self.tick()
        self.assertEqual(self.asked, [LIVE_SOCKET])

    def test_a_pause_or_a_handoff_change_names_nobody_to_the_controller(self):
        self.signals.clear()
        for fields in ({"paused": True}, {"paused": False}, {"handoffs": 2}, {"handoffs": 1}):
            with self.subTest(fields=fields):
                self.assertEqual(self.save(**fields)[0], 200)
                self.assertEqual(self.signals, [])

    def test_two_keys_in_one_body_count_one_revision_and_the_store_keeps_them(self):
        revision = self.policy()["revision"]
        status, answer = self.save(paused=False, handoffs=2)
        self.assertEqual((status, answer["policy"]["handoffs"], answer["policy"]["revision"]), (200, 2, revision + 1))
        (record,) = [json.loads(line) for line in self.log.getvalue().splitlines()]
        self.assertEqual([record.get(key) for key in ("action", "result", "room_id")], ["room_limits", "accepted", "desk"])
        self.assertNotIn("handoffs", record)
        self.assertNotIn(2, record.values())
        self.restart()
        self.assertEqual((self.policy()["handoffs"], self.policy()["revision"]), (2, revision + 1))

    def test_a_refusal_changes_nothing(self):
        short = {"days": [0], "start": "09:00", "end": "17:00"}
        cases = [(409, {"room": "solo", "handoffs": 2}), (422, {}), (409, {"handoffs": 2, "revision": 99}),
                 (404, {"room": "attic", "handoffs": 2}), (422, {"paused": "true"}), (422, {"paused": None}),
                 *[(422, {"handoffs": value}) for value in (6, -1, True, None)],
                 *[(422, {"window": value}) for value in
                   (short, {**short, "days": [], "zone": "UTC"}, {**short, "zone": "Mars/Olympus"})]]
        before = self.policy()
        for code, fields in cases:
            with self.subTest(fields=fields):
                self.assertEqual((self.save(**fields)[0], self.policy()), (code, before))
        body = {"room": "desk", "revision": self.policy()["revision"], "handoffs": 2}
        self.assertEqual(self.request("limits", body, origin="http://other.example.org")[0], 403)
        self.assertEqual(self.request("limits", body, token="x" * 43)[0], 401)
        with patch.object(Device, "allowed", return_value=False):
            self.assertEqual(self.request("limits", body)[0], 401)
        self.assertEqual(self.policy(), before)
        # No word of the table or of the three requests above stores a change, so the controller hears of no member.
        self.assertEqual(self.signals, [])


if __name__ == "__main__":
    unittest.main()
