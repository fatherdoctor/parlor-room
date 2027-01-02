"""The reply budget answers the ask that was made: one table of how each ask came and what the read and the post
answer.

Every row drives the real room code over a real store in a temporary folder and `pipeline.real_gates()`:

- the read is `members.Listener.read`, which reads `fanout.feed` and asks `policy.reply_allowed` with "mention" only
  when the feed's effective asks hold "mention" (a handoff joined by an operator mention reads as "mention");
- the post is `members.Listener.post`, which runs `pipeline.member_post` through every real gate (`triggers.consume`,
  `policy.gate_budget`, `store.append`, `fanout.stage`).

In every row the read's `may_reply` and the post agree: the read is true exactly when the post stores the reply, and
false exactly when the post refuses.
"""

import json
import os
import secrets
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from parlor_room.exchange import records as exchange_records
from parlor_room.room import members, pipeline, policy, store, wake
from parlor_room.room.pipeline import ExternalContext, PostContext, Principal, Refusal, real_gates
from parlor_room.site_config import RoomConfig, RoomExchange, RoomMember

NOW = 1797724800.0
RECENT_HANDOFF = NOW - 10
MOSS = Principal("moss", "agent")
KITE = Principal("kite", "agent")
OPERATOR = Principal("operator", "operator")
OUTSIDE_OPERATOR = Principal(exchange_records.OUTSIDE_PREFIX + "c4" * 6, "operator", "outside")
ROSTER = (RoomMember("moss", "moss", "x" * 40), RoomMember("kite", "kite", "x" * 40))


class ReplyBudgetCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.active = {member.member_id for member in ROSTER}
        self.count = 0
        for target, name, value in (
                (store, "CLOCK", lambda: NOW),
                (members, "roster", lambda tx: tx.room.members),
                (members, "active", lambda tx, member_id: member_id in self.active),
                (wake, "consider", lambda room_id, seq: None)):
            stand_in = patch.object(target, name, value)
            stand_in.start()
            self.addCleanup(stand_in.stop)
        self.addCleanup(store.configure, ())

    def next_id(self):
        self.count += 1
        return f"{self.count:032x}"

    def make_room(self, index, *, shared=False):
        place = self.folder / f"room{index}"
        block = (RoomExchange("north", str(place / "repo"), str(place / "pair"), str(place / "carrier.sock"),
                              os.getuid(), "North") if shared else None)
        room = RoomConfig("desk", "Desk", str(place / "desk.sqlite3"), "/nonexistent/desk.sock", ROSTER,
                          kind="shared" if shared else "local", form="group", exchange=block)
        store.configure((room,))
        gates = real_gates()
        if shared:
            gates.exchange_asks = lambda tx, stored, sender, sent: ["moss"]
        return room, gates

    def mark_handoff(self):
        with store.transaction("desk") as tx:
            tx.execute("INSERT INTO room_policy (member_id, key, value) VALUES (?, ?, ?)",
                       ("moss", "last_reply:handoff", json.dumps(RECENT_HANDOFF)))

    def open_trigger(self, member_id):
        with store.transaction("desk") as tx:
            row = tx.execute("SELECT trigger_id FROM reply_triggers WHERE member_id = ? AND state = 'open'",
                             (member_id,)).fetchone()
        return None if row is None else row["trigger_id"]

    def say(self, gates, body):
        ctx = PostContext("desk", OPERATOR, self.next_id(), body, device_owner=f"device-{self.count}")
        return pipeline.operator_post(gates, ctx)

    def build(self, index, kind, *, exhausted):
        room, gates = self.make_room(index, shared=kind == "external")
        if kind == "joined_handoff":
            with store.transaction("desk") as tx:
                policy.SECTION.apply(tx, {"room": {"preset": "scheduled", "handoffs": 1}}, 0)
        if exhausted:
            self.mark_handoff()
        if kind == "external":
            ctx = ExternalContext("desk", OUTSIDE_OPERATOR, self.next_id(), "@north/moss please look.", sent=NOW)
            with store.transaction("desk") as tx:
                pipeline.external_post(gates, tx, ctx)
        elif kind == "joined_handoff":
            self.say(gates, "@kite please look.")
            kite_trigger = self.open_trigger("kite")
            members.Listener(room).post(gates, KITE, {
                "trigger": kite_trigger, "client_msg_id": self.next_id(), "body": "@moss take this."})
            self.say(gates, "@moss and look too.")
        elif kind == "mention":
            self.say(gates, "@moss please look.")
        return room, gates

    def read(self, room, gates):
        answer, _ = members.Listener(room).read(gates, MOSS, {"limit": 20})
        return answer

    def post(self, room, gates, trigger_id):
        try:
            members.Listener(room).post(gates, MOSS, {
                "trigger": trigger_id, "client_msg_id": self.next_id(), "body": "Reviewed."})
        except Refusal as refusal:
            return refusal
        return None

    def test_the_reply_budget_answers_the_ask_that_was_made(self):
        rows = (
            {"name": "an external ask with the gap open", "kind": "external", "exhausted": False,
             "asks": ["external"], "may_reply": True, "refused": None},
            {"name": "an external ask with the gap exhausted", "kind": "external", "exhausted": True,
             "asks": ["external"], "may_reply": False, "refused": (429, "reply_rate_limited")},
            {"name": "a handoff trigger joined by an operator mention", "kind": "joined_handoff", "exhausted": True,
             "asks": ["mention"], "may_reply": True, "refused": None},
            {"name": "a plain mention", "kind": "mention", "exhausted": True,
             "asks": ["mention"], "may_reply": True, "refused": None},
            {"name": "no ask at all", "kind": "none", "exhausted": True,
             "asks": [], "may_reply": False, "refused": (409, "trigger_consumed")},
        )
        for index, row in enumerate(rows):
            with self.subTest(row["name"]):
                room, gates = self.build(index, row["kind"], exhausted=row["exhausted"])
                answer = self.read(room, gates)
                trigger_id = answer["triggers"][0]["trigger"] if answer["triggers"] else secrets.token_hex(16)
                refusal = self.post(room, gates, trigger_id)
                self.assertEqual([item["ask"] for item in answer["triggers"]], row["asks"], row["name"])
                self.assertEqual(answer["policy"]["may_reply"], refusal is None, row["name"])
                self.assertEqual(answer["policy"]["may_reply"], row["may_reply"], row["name"])
                if row["refused"] is None:
                    self.assertIsNone(refusal, row["name"])
                else:
                    self.assertIsNotNone(refusal, row["name"])
                    self.assertEqual((refusal.code, refusal.error), row["refused"], row["name"])


if __name__ == "__main__":
    unittest.main()
