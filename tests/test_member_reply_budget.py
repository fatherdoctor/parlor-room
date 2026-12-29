"""The reply budget answers the ask that was made: one table of how each ask came and what the read and the post
answer.

Every row drives the real code, over a real store in a temporary folder and the real gates of `pipeline.real_gates()`:

- the read is `members.Listener.read`, which reads the feed of `fanout.feed` and asks `policy.reply_allowed` with
  the source the feed makes of the ask. `fanout.feed` reads the source the post counts it by, under
  `policy.Room.SOURCE`: a handoff that an operator mention joined reads as `mention`.
- the post is `policy.gate_budget`, the one gate that refuses a reply with `429 reply_rate_limited`. It counts the
  kind of the trigger's source as `policy.Budget.kind` reads it.

In every row the read's `may_reply` and the post agree: the read is true exactly when the post stores the reply, and
false exactly when the post refuses with `429 reply_rate_limited`. The table holds every kind of ask -- an external
one with the gap open and with it exhausted, a handoff an operator mention joined under the preset "scheduled", a
plain mention, and no ask at all -- so a wrong answer to one cannot slip through.

The store's clock is fixed, the roster and the active set are stand-ins (the read needs no session), and the wake
controller is told nothing, so no test waits on a thread or on the clock that runs it.
"""

import json
import secrets
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from parlor_room.room import images, members, mentions, mutes, policy, store, wake
from parlor_room.room.pipeline import Message, PostContext, Principal, Refusal, real_gates
from parlor_room.site_config import RoomConfig, RoomMember

# The fixed clock of the store, as in the other room tests.
NOW = 1797724800.0
# The member that reads and replies. `kite` writes the handoff that an operator mention joined. The tokens are made
# at run time and never read here: the read and the post take the member from the roster and the clock, not from a
# token.
ROSTER = (RoomMember("moss", "moss", "x" * 40), RoomMember("kite", "kite", "x" * 40))
# The time of a handoff reply that is still inside the room's handoff gap (60 seconds by default), so the handoff
# kind is limited while the operator kind is not: `operator_gap` is null and `operator_replies_per_hour` is null by
# default, so a reply to the operator meets no gap and no hourly number.
RECENT_HANDOFF = NOW - 10


class ReplyBudgetCase(unittest.TestCase):
    roster = ROSTER
    form = "group"

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        self.active = {member.member_id for member in self.roster}
        self.count = 0
        for target, name, value in (
                (members, "roster", lambda tx: tx.room.members),
                (members, "active", lambda tx, member_id: member_id in self.active),
                (mutes, "hides", lambda tx, member_id, message: False),
                (mentions, "parse", lambda body, roster: [m.member_id for m in roster if "@" + m.handle in body]),
                (images, "describe", lambda tx, seqs: {}),
                (wake, "consider", lambda room_id, seq: None)):
            stand_in = patch.object(target, name, value)
            stand_in.start()
            self.addCleanup(stand_in.stop)
        clock = patch.object(store, "CLOCK", lambda: NOW)
        clock.start()
        self.addCleanup(clock.stop)
        self.addCleanup(store.configure, ())

    def build(self, index, *, source, sender_id=None, sender_role=None, body=None, standing=None,
              asked_body=None, last_handoff=None, preset=None):
        """One fresh room and database, with the ask of one row stored in them. `source` None stores no ask at all.
        Return `(room, gates, trigger_id)`, the ID of the open trigger, or None when there is no ask."""
        database = Path(self.folder) / f"room{index}" / "desk.sqlite3"
        room = RoomConfig("desk", "Desk", str(database), "/nonexistent/desk.sock", self.roster, form=self.form)
        store.configure((room,))
        gates = real_gates()
        trigger_id = None
        if source is not None:
            with store.transaction("desk") as tx:
                if preset is not None:
                    tx.execute("INSERT INTO room_policy (member_id, key, value) VALUES (?, ?, ?)",
                               ("", "preset", json.dumps(preset)))
                if last_handoff is not None:
                    tx.execute("INSERT INTO room_policy (member_id, key, value) VALUES (?, ?, ?)",
                               ("moss", "last_reply:handoff", json.dumps(last_handoff)))
                self.count += 1
                stored = store.append(tx, Message(sender_id, sender_role, f"{self.count:032x}", body,
                                                  standing=standing))
                asked_seq = None
                if asked_body is not None:
                    # The operator mention that joined the open handoff: a later message, so `asked_seq` is above
                    # `trigger_seq`, as `triggers.Rows.attach` writes it.
                    self.count += 1
                    asked = store.append(tx, Message("operator", "operator", f"{self.count:032x}", asked_body,
                                                     standing="local"))
                    asked_seq = asked.seq
                tx.execute("INSERT INTO deliveries (seq, member_id, state, offline, mentioned)"
                           " VALUES (?, ?, 'staged', 0, 1)", (stored.seq, "moss"))
                trigger_id = secrets.token_hex(16)
                tx.execute('INSERT INTO reply_triggers (trigger_id, member_id, trigger_seq, source_sender_id, source,'
                           ' root_seq, "round", state, opened_at, expires_at, life, wake_due, asked_seq)'
                           " VALUES (?, ?, ?, ?, ?, ?, 0, 'open', ?, ?, ?, 1, ?)",
                           (trigger_id, "moss", stored.seq, sender_id, source, stored.seq, NOW, NOW + 3600, 3600,
                            asked_seq))
        return room, gates, trigger_id

    def read(self, room, gates):
        """The `policy` key of one `read` answer, as the member socket gets it."""
        answer, _ = members.Listener(room).read(gates, Principal("moss", "agent"), {"limit": 20})
        return answer["policy"]

    def post(self, trigger_id):
        """The refusal of `policy.gate_budget` for one reply to `trigger_id`, or None when it would store it."""
        ctx = PostContext("desk", Principal("moss", "agent"), secrets.token_hex(16), "Reviewed.",
                          trigger_id=trigger_id)
        try:
            with store.transaction("desk") as tx:
                policy.gate_budget(tx, ctx)
        except Refusal as refusal:
            return refusal
        return None

    def test_the_reply_budget_answers_the_ask_that_was_made(self):
        rows = (
            # An ask of the other site is a handoff reply, as `policy.Budget.kind` reads `external`. With the gap
            # open (no handoff reply yet) the read is true and the post stores it.
            {"name": "an external ask with the gap open", "source": "external", "sender_id": "operator",
             "sender_role": "operator", "body": "Please look.", "standing": "local",
             "may_reply": True, "refused": None},
            # The same ask with the handoff gap exhausted: the read is false and the post refuses with 429. Were the
            # read to answer the mention budget instead, it would say true while the post still refused.
            {"name": "an external ask with the gap exhausted", "source": "external", "sender_id": "operator",
             "sender_role": "operator", "body": "Please look.", "standing": "local",
             "last_handoff": RECENT_HANDOFF, "may_reply": False, "refused": (429, "reply_rate_limited")},
            # A handoff an operator mention joined, under the preset "scheduled": the feed reads it as the
            # operator's ask, so the read answers the mention budget and the post counts the mention. Were the feed
            # to read the raw source, the read would answer the handoff budget (limited by the gap above) while the
            # post still stored the reply.
            {"name": "a handoff trigger joined by an operator mention", "source": "handoff", "sender_id": "kite",
             "sender_role": "agent", "body": "@moss take this.", "standing": None,
             "asked_body": "@moss and look too.", "preset": "scheduled", "last_handoff": RECENT_HANDOFF,
             "may_reply": True, "refused": None},
            # A plain mention: the operator's ask, answered by the mention budget, which the gap above leaves open.
            {"name": "a plain mention", "source": "mention", "sender_id": "operator", "sender_role": "operator",
             "body": "@moss please look.", "standing": "local", "last_handoff": RECENT_HANDOFF,
             "may_reply": True, "refused": None},
            # No ask at all: the feed makes no ask, the read answers the handoff budget, and the post counts no
            # trigger as the handoff. Both are true, for the gap is open.
            {"name": "no ask at all", "source": None, "may_reply": True, "refused": None},
        )
        for index, row in enumerate(rows):
            with self.subTest(row["name"]):
                room, gates, trigger_id = self.build(index, **{key: row[key] for key in (
                    "source", "sender_id", "sender_role", "body", "standing", "asked_body", "last_handoff",
                    "preset") if key in row})
                read = self.read(room, gates)
                refusal = self.post(trigger_id)
                # The read and the post answer the same ask the same way.
                self.assertEqual(read["may_reply"], refusal is None, row["name"])
                # And each answers as the table says.
                self.assertEqual(read["may_reply"], row["may_reply"], row["name"])
                if row["refused"] is None:
                    self.assertIsNone(refusal, row["name"])
                else:
                    self.assertIsNotNone(refusal, row["name"])
                    self.assertEqual((refusal.code, refusal.error), row["refused"], row["name"])


if __name__ == "__main__":
    unittest.main()