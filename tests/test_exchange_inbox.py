"""One real receiving room and offers from an invented partner."""

import json
import os
import secrets
import sqlite3
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from parlor_room import exchange
from parlor_room.exchange import inbox, keys, outbox, records, roster
from parlor_room.room import members, mentions, pipeline, policy, store, triggers, wake
from parlor_room.room.roster import Handles
from parlor_room.site_config import RoomConfig, RoomExchange, RoomMember

from exchange_fakes import FakeSite, FIXTURE, NOW, ROOM

AGENT, OPERATOR = FIXTURE["envelopes"]["roster"]["members"]
LOCAL = "rivet"
TEXT = "Check the draft @review"


class InboxTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name)
        self.site = FakeSite()
        config = RoomExchange("north", self.site.repository, str(path / "pair"), str(path / "carrier.sock"),
                              os.getuid(), "North")
        self.file = keys.Keys(config.pair_file, ROOM, "north", "North", clock=lambda: NOW)
        self.file.invite()
        row = self.file.record()
        self.pair = self.site.pair = row["pair"]
        self.site.pairings[1] = bytes.fromhex(row[records.PAIR_FILE_PRIVATE[0]])
        self.offer = self.site.from_partner
        self.room = RoomConfig(ROOM, "North", str(path / "room" / "room.db"), str(path / "member.sock"),
                               (RoomMember(LOCAL, "review", secrets.token_hex(32)),
                                RoomMember("moss", "check", secrets.token_hex(32))), kind="shared", exchange=config)
        store.configure((self.room,))
        self.addCleanup(store.configure, ())
        module = exchange.module
        self.enterContext(patch.object(exchange, "module", lambda name: self if name == "border" else module(name)))
        self.enterContext(patch.object(store, "CLOCK", lambda: NOW))
        self.enterContext(patch.object(members, "active", lambda tx, member: member in (LOCAL, "moss")))
        self.wake = self.enterContext(patch.object(wake, "consider"))
        self.enterContext(patch.object(inbox, "audit"))

    @staticmethod
    def ensure_schema(tx):
        for name in ("exchange_settings", "exchange_counts"):
            table = records.TABLES[name]
            tx.execute(f"CREATE TABLE IF NOT EXISTS {name} ({','.join(table.columns)},"
                       f"PRIMARY KEY ({','.join(table.primary)}))")

    def allow(self, tx, payload):
        return self.site.border.allow(tx, payload)

    def take(self, offer):
        return inbox.take(ROOM, *offer, pair=self.pair)

    def tip(self, offer):
        return inbox.tip(ROOM, *offer, pair=self.pair)

    def streams(self):
        return inbox.streams(ROOM, pair=self.pair)

    def rows(self, table):
        with store.transaction(ROOM) as tx:
            return [dict(row) for row in tx.execute(f"SELECT * FROM {table} ORDER BY rowid")]

    def posts(self):
        return [row for row in self.rows("messages") if row["kind"] != "notice"]

    def confirm(self):
        row = self.file.record()
        self.file.confirm(self.pair, row["revision"], apply=lambda *_: None, through=0, settled=2, prev_last=0)

    def ready(self):
        self.assertEqual(self.take(self.offer("hello")), "taken")
        self.confirm()
        with store.transaction(ROOM) as tx:
            book = roster.Roster(tx, self.pair)
            book.sync_local([dict(AGENT, member_id=LOCAL, name="Rivet"),
                             dict(AGENT, member_id="moss", name="Moss", handle="check")])
            confirmed = [{k: m[k] for k in records.ROSTER_CONFIRMED_FIELDS} for m in book.statement()["members"]]
        self.assertEqual(self.take(self.offer("roster", n=2, confirmed=confirmed,
                                              members=[dict(AGENT, handle="juniper"), OPERATOR])), "taken")

    def saw_local_roster(self):
        with store.transaction(ROOM) as tx:
            position = outbox.number(tx, self.file.record(), "roster", roster.Roster(tx, self.pair).statement())
        return {"epoch": position.epoch, "n": position.n}

    def rekey(self, distrust=False):
        self.file.rekey(distrust=distrust)
        pending = self.file.record()["next"]
        self.site.pairings[pending["epoch"]] = bytes.fromhex(pending[records.PAIR_FILE_PRIVATE[0]])

    def test_verdict_table(self):
        self.ready()
        valid = self.offer("message", n=3, body=TEXT)
        bad = valid._replace(mac="0" * records.MAC_HEX)
        # Each row starts at the cursor left by the previous one.
        cases = [
            ("origin", self.offer(origin=self.file.record()["site"])),
            ("epoch_closed", self.offer(epoch=2)),
            ("gap", self.offer("checkpoint", n=4)),
            ("too_large", self.offer(n=3, size=records.MAX_LINE + 1)),
            ("held", valid),
            ("bad_mac", bad),
            ("skipped", None),
            ("shape", valid._replace(n=4)),
            ("unknown_type", self.offer(n=5, type="poll", body=TEXT)),
            ("unknown_kind", self.offer(n=6, sender=OPERATOR["id"], kind="approve", body=TEXT)),
            ("unknown_member", self.offer(n=7, sender="2" * 12, body=TEXT)),
            *[(reason, self.offer(n=n, body=TEXT))
              for n, reason in enumerate(("rate", "paused", "muted", "window", "late"), 8)],
            ("newer_format", self.offer(n=13, v=2, body=TEXT)),
            ("taken", self.offer("gone", n=13)),
            ("duplicate", self.offer("gone", n=13)),
            ("fork", self.offer("hello", n=2)),
            ("old", self.offer("hello")),
            ("full", self.offer(n=14, body=TEXT)),
            ("unpaired", self.offer(epoch=2)),
            ("distrusted", self.offer(n=14)),
            ("cut", self.offer(n=14)),
        ]
        self.assertEqual({v for v, _ in cases}, set(records.VERDICTS))
        for expected, offer in cases:
            with self.subTest(verdict=expected):
                if expected in ("rate", "paused", "muted", "window", "late"):
                    self.site.border.refuse[AGENT["id"]] = expected
                else:
                    self.site.border.refuse.clear()
                if expected == "old":
                    with store.transaction(ROOM) as tx:
                        tx.execute("DELETE FROM exchange_seen WHERE n=1")
                if expected == "unpaired":
                    self.rekey(distrust=True)
                if expected == "distrusted":
                    self.confirm()
                if expected == "cut":
                    self.file.cut()
                before = self.streams()[0]
                with patch.object(mentions, "parse", side_effect=AssertionError):
                    if expected == "skipped":
                        result = inbox.skip(ROOM, self.site.partner, 1, pair=self.pair, held_n=3)
                    elif expected == "full":
                        with patch.object(pipeline, "external_post", side_effect=sqlite3.OperationalError):
                            result = self.take(offer)
                    else:
                        result = self.take(offer)
                self.assertEqual(result, expected)
                after = self.streams()[0]
                self.assertEqual(after["need"], before["need"] + int(expected in records.VERDICTS_SETTLING))
                if expected in records.VERDICTS_HOLDING:
                    self.assertEqual(after["state"], "held")
                if expected in ("held", "newer_format", "fork"):
                    if expected != "held":
                        with self.assertRaises(ValueError):
                            inbox.skip(ROOM, self.site.partner, 1, pair=self.pair, held_n=offer.n)
                    inbox.again(ROOM, self.site.partner, 1, pair=self.pair, held_n=offer.n)
                if expected == "skipped":
                    self.assertEqual(after["newest_verified"], 2)
        self.wake.assert_not_called()
        with store.transaction(ROOM) as tx:
            self.assertNotIn(TEXT, "\n".join(tx.connection.iterdump()))
        counts = {r["reason"] for r in self.rows("exchange_counts")}
        self.assertEqual(counts, set(records.VERDICTS_HOLDING + records.NOT_TAKEN_REASONS))

    def test_stop_before_and_after_commit_and_replacements(self):
        self.ready()
        offer = self.offer(n=3)
        with patch.object(store.Transaction, "commit", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.take(offer)
        self.assertEqual((self.streams()[0]["need"], len(self.rows("exchange_seen")), self.posts()),
                         (3, 2, []))
        self.wake.assert_not_called()
        with patch.object(pipeline, "external_wake", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.take(offer)
        store.configure((self.room,))
        for replacement, expected in (
                (offer, "duplicate"), (self.offer("gone", n=3, body=TEXT), "shape"),
                (self.offer("gone", n=3), "duplicate"), (self.offer("gone", n=4), "taken"),
                (self.offer(n=4), "duplicate"), (self.offer(n=5, body=TEXT), "shape"),
                (self.offer("gone", n=3)._replace(mac="0" * records.MAC_HEX), "bad_mac")):
            with self.subTest(expected=expected):
                self.assertEqual(self.take(replacement), expected)
        message, = self.posts()
        seen = self.rows("exchange_seen")[2]
        self.assertEqual((message["standing"], message["sender_id"], seen["seq"], seen["hop"], seen["sender_site"]),
                         (None, records.OUTSIDE_PREFIX + AGENT["id"], message["seq"], 1, self.site.partner_slug))
        self.assertEqual(self.streams()[0]["need"], 6)

    def test_tip_on_hold_and_highest_newer_format_survive_restart(self):
        self.ready()
        self.assertEqual(self.take(self.offer(n=8, size=records.MAX_LINE + 1)), "too_large")
        self.assertEqual(self.streams()[0]["state"], "open")
        self.assertEqual(self.take(self.offer(n=3, v=2)), "newer_format")
        for n in (9, 7):
            self.assertEqual(self.tip(self.offer(n=n, v=2)), {"ok": False, "verdict": "newer_format"})
        self.assertEqual(self.tip(self.offer(n=19)._replace(mac="")), {"ok": False, "verdict": "bad_mac"})
        self.assertEqual(self.tip(self.offer(n=12)._replace(n=18)), {"ok": False, "verdict": "shape"})
        for n in (11, 8):
            self.assertEqual(self.tip(self.offer(n=n)), {"ok": True, "newest": 11})
        store.configure((self.room,))
        self.assertEqual(self.streams(), [dict(origin=self.site.partner, epoch=1, need=3, newest_verified=11,
                                               state="held", newer=dict(epoch=1, n=9))])
        self.assertEqual(self.take(self.offer(n=3)), "held")
        with self.assertRaises(ValueError):
            inbox.skip(ROOM, self.site.partner, 1, pair=self.pair, held_n=3)

    def test_pending_hello_and_drain(self):
        self.ready()
        self.rekey()
        hello = self.offer("hello", epoch=2, prev_last=3)
        self.assertEqual(self.take(hello), "unpaired")
        self.confirm()
        for offer in (self.offer(epoch=2), self.offer("hello", epoch=2, confirmed=False),
                      self.offer("hello", epoch=2, hop=1), self.offer(epoch=2, type="poll")):
            with self.subTest(offer_type=json.loads(offer.line)["type"]):
                self.assertFalse(self.tip(offer)["ok"])
                self.assertEqual(self.take(offer), "unpaired")
                self.assertEqual(self.streams()[1]["newest_verified"], 0)
        with patch.object(keys.Keys, "switch", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.take(hello)
        store.configure((self.room,))
        self.assertEqual([(s["epoch"], s["state"], s["need"]) for s in self.streams()],
                         [(1, "open", 3), (2, "open", 2)])
        self.assertEqual(self.file.record()["epoch"], 2)
        self.assertEqual(self.take(self.offer(epoch=2, n=2)), "gap")
        self.assertEqual(self.take(self.offer(n=3)), "taken")
        self.assertEqual(self.streams()[0]["state"], "closed")
        self.assertFalse(self.file.record()["closed"])
        self.assertEqual(self.take(self.offer("gone", epoch=2, n=2)), "taken")

    def test_old_epoch_closes_when_its_last_number_settles_during_an_interrupted_switch(self):
        self.ready()
        self.rekey()
        self.confirm()
        with patch.object(keys.Keys, "switch", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.take(self.offer("hello", epoch=2, prev_last=3))
        store.configure((self.room,))
        self.assertEqual(self.file.record()["epoch"], 1)
        # No `streams` in between: it would finish the switch first.
        self.assertEqual(self.take(self.offer(n=3)), "taken")
        row = self.file.record()
        self.assertEqual((row["epoch"], row["closed"], "next" in row), (2, [], False))
        self.assertEqual([(s["epoch"], s["state"], s["need"]) for s in self.streams()],
                         [(1, "closed", 4), (2, "open", 2)])

    def test_only_hello_and_one_partner_before_confirmation(self):
        self.assertEqual(self.take(self.offer()), "unpaired")
        self.assertEqual(self.streams(), [])
        self.assertEqual(self.take(self.offer("hello", confirmed=False)), "taken")
        self.assertEqual(self.take(self.offer("roster", n=2)), "unpaired")
        self.assertEqual(self.rows("exchange_members"), [])
        other = secrets.token_hex(8)
        self.assertEqual(self.take(self.offer("hello", origin=other)), "origin")
        self.assertEqual(self.file.record()["partner"], self.site.partner)
        self.assertEqual(inbox.second_origin(ROOM, pair=self.pair), other)
        for changes in ({}, {"kind": "poll"}, {"hop": 1}):
            self.assertEqual(self.take(self.offer(n=2, **changes)), "unpaired")
        self.confirm()
        self.assertEqual(self.take(self.offer(n=2)), "unpaired")
        self.assertEqual(self.take(self.offer("hello", n=2)), "taken")

    def test_numbers_and_tombstone_bounds(self):
        self.ready()
        big = 1 << 63
        for n, offer in enumerate((self.offer(n=3, sent=big),
                                   self.offer("roster", n=4, members=[dict(AGENT, rev=big)]),
                                   self.offer("tombstone", n=5, target=dict(epoch=1, n=5)),
                                   self.offer("tombstone", n=6, target=dict(epoch=1, n=7))), 3):
            with self.subTest(n=n):
                self.assertEqual(self.take(offer), "shape")
                self.assertEqual(self.streams()[0]["need"], n + 1)
        self.assertEqual(self.rows("exchange_counts")[0]["count"], 4)
        self.assertEqual(self.posts(), [])
        self.assertEqual(self.take(self.offer(n=7, x={"count": big})), "taken")
        self.site.border.settings["paused_outside"] = True
        self.assertEqual(self.take(self.offer(n=8)), "paused")
        self.assertEqual(self.take(self.offer("tombstone", n=9, target=dict(epoch=1, n=7))), "taken")
        self.assertEqual(len(self.rows("exchange_deleted")), 1)
        self.assertNotEqual(self.posts()[0]["body"], FIXTURE["envelopes"]["message"]["body"])

    def test_room_refusal_rolls_back_partial_post_and_settles(self):
        self.ready()
        with patch.object(pipeline.real_gates().fanout, "stage", side_effect=pipeline.Refusal(422, "invalid_message")):
            self.assertEqual(self.take(self.offer(n=3)), "shape")
        self.assertFalse(self.posts())
        self.assertEqual(self.take(self.offer(n=4)), "taken")

    def test_asks(self):
        self.ready()
        seen = self.saw_local_roster()
        cases = [
            (TEXT, OPERATOR, 0, False),
            (TEXT, OPERATOR, 0, True),
            ("@north/review", OPERATOR, 0, False),
            ("`@review`", OPERATOR, 0, False),
            ("> @review", OPERATOR, 0, False),
            ("\\@review", OPERATOR, 0, False),
            (TEXT, OPERATOR, -1200, False),
            (TEXT, OPERATOR, 3600, False),
            ("@everyone", OPERATOR, 0, False),
            ("@everyone", AGENT, 0, False),
            ("@everyone", OPERATOR, 0, True),
            ("@everyone", OPERATOR, 0, False),
            (TEXT, OPERATOR, 0, True),
            (TEXT, OPERATOR, 0, True),
            (TEXT, OPERATOR, 0, False),
            (TEXT, AGENT, 0, False),
        ]
        for n, (body, sender, offset, asked) in enumerate(cases, 3):
            with self.subTest(n=n):
                with store.transaction(ROOM) as tx:
                    if n == 4:
                        roster.Roster(tx, self.pair).asks(LOCAL, True)
                    if sender == AGENT and body == TEXT:
                        roster.Roster(tx, self.pair).asks(LOCAL, False)
                    if n == 12:
                        tx.execute("INSERT INTO exchange_settings VALUES ('outside_everyone',1)")
                offer = self.offer(n=n, msg_id=secrets.token_hex(16), sender=sender["id"], sent=NOW + offset, body=body, seen=seen)
                self.assertEqual(self.take(offer), "taken")
                seq = self.rows("messages")[-1]["seq"]
                actual = [(r["member_id"], r["source"]) for r in self.rows("reply_triggers") if r["trigger_seq"] == seq]
                self.assertEqual(actual, [(LOCAL, records.TRIGGER_SOURCE)] if asked else [])

    def test_only_fresh_everyone_opens_a_whole_room_ask(self):
        self.ready()
        with store.transaction(ROOM) as tx:
            roster.Roster(tx, self.pair).asks(LOCAL, True)
            tx.execute("INSERT INTO exchange_settings VALUES ('outside_everyone',1)")
        for n, body, sent in ((3, "@everyone", NOW - 1200), (4, "@all", NOW)):
            with self.subTest(body=body, sent=sent):
                offer = self.offer(n=n, sender=OPERATOR["id"], msg_id=secrets.token_hex(16), body=body, sent=sent)
                self.assertEqual(self.take(offer), "taken")
                self.assertEqual(self.rows("reply_triggers"), [])
        offer = self.offer(n=5, sender=OPERATOR["id"], msg_id=secrets.token_hex(16), body="@everyone")
        self.assertEqual(self.take(offer), "taken")
        trigger, = self.rows("reply_triggers")
        self.assertEqual((trigger["member_id"], trigger["trigger_seq"], trigger["source"]),
                         (LOCAL, self.rows("messages")[-1]["seq"], records.TRIGGER_SOURCE))

    def test_everyone_continues_in_local_order_after_a_restart(self):
        self.ready()
        with store.transaction(ROOM) as tx:
            for member in (LOCAL, "moss"):
                roster.Roster(tx, self.pair).asks(member, True)
            tx.execute("INSERT INTO exchange_settings VALUES ('outside_everyone',1)")
            tx.execute("INSERT INTO room_policy (member_id,key,value) VALUES (?,'order',?)",
                       (policy.ROOM, json.dumps(["moss", LOCAL])))
        self.assertEqual(self.take(self.offer(n=3, sender=OPERATOR["id"], body="@everyone")), "taken")
        first, = self.rows("reply_triggers")
        self.assertEqual(first["member_id"], "moss")
        with store.transaction(ROOM) as tx:
            triggers.decline(tx, first["trigger_id"], "moss", "declined")
        store.configure((self.room,))
        self.streams()
        self.assertEqual([(row["member_id"], row["source"]) for row in self.rows("reply_triggers")],
                         [("moss", records.TRIGGER_SOURCE), (LOCAL, records.TRIGGER_SOURCE)])

    def test_everyone_passes_over_an_open_ask_in_the_scheduled_preset(self):
        self.ready()
        seen = self.saw_local_roster()
        with store.transaction(ROOM) as tx:
            for member in (LOCAL, "moss"):
                roster.Roster(tx, self.pair).asks(member, True)
            tx.execute("INSERT INTO exchange_settings VALUES ('outside_everyone',1)")
            for key, value in (("order", ["moss", LOCAL]), ("preset", "scheduled")):
                tx.execute("INSERT INTO room_policy (member_id,key,value) VALUES (?,?,?)",
                           (policy.ROOM, key, json.dumps(value)))
        for n, body in ((3, "@check"), (4, "@everyone")):
            self.assertEqual(self.take(self.offer(n=n, msg_id=secrets.token_hex(16), sender=OPERATOR["id"],
                                                  body=body, seen=seen)), "taken")
        first, second = (row["seq"] for row in self.posts())
        self.assertEqual([(row["member_id"], row["trigger_seq"], row["round"]) for row in self.rows("reply_triggers")],
                         [("moss", first, 0), (LOCAL, second, 1)])

    def test_everyone_keeps_a_later_member_whose_open_ask_ends_before_its_turn(self):
        self.ready()
        seen = self.saw_local_roster()
        with store.transaction(ROOM) as tx:
            for member in (LOCAL, "moss"):
                roster.Roster(tx, self.pair).asks(member, True)
            tx.execute("INSERT INTO exchange_settings VALUES ('outside_everyone',1)")
            for key, value in (("order", [LOCAL, "moss"]), ("preset", "scheduled")):
                tx.execute("INSERT INTO room_policy (member_id,key,value) VALUES (?,?,?)",
                           (policy.ROOM, key, json.dumps(value)))
        for n, body in ((3, "@check"), (4, "@everyone")):
            self.assertEqual(self.take(self.offer(n=n, msg_id=secrets.token_hex(16), sender=OPERATOR["id"],
                                                  body=body, seen=seen)), "taken")
        with store.transaction(ROOM) as tx:
            for row in tx.execute("SELECT trigger_id, member_id FROM reply_triggers ORDER BY rowid").fetchall():
                triggers.decline(tx, row["trigger_id"], row["member_id"], "declined")
        self.streams()
        first, second = (row["seq"] for row in self.posts())
        self.assertEqual([(row["member_id"], row["trigger_seq"], row["round"]) for row in self.rows("reply_triggers")],
                         [("moss", first, 0), (LOCAL, second, 1), ("moss", second, 2)])

    def test_pair_and_cut_are_checked_inside_each_transaction(self):
        self.ready()
        original = store.transaction
        for call in (self.take, self.tip, self.streams):
            for change in ("cut", "replace"):
                with self.subTest(call=call.__name__, change=change):
                    saved = self.file.file.path.read_bytes()

                    @contextmanager
                    def changed(room):
                        self.file.cut()
                        if change == "replace":
                            self.file.invite()
                        with original(room) as tx:
                            yield tx

                    before = self.streams()
                    args = () if call == self.streams else (self.offer(n=3),)
                    with patch.object(store, "transaction", changed):
                        if change == "replace":
                            with self.assertRaises(records.StalePair):
                                call(*args)
                        else:
                            expected = before if not args else "cut" if call == self.take else dict(ok=False, verdict="cut")
                            self.assertEqual(call(*args), expected)
                    self.file.file.path.write_bytes(saved)
                    self.assertEqual(self.streams(), before)
        self.assertFalse(self.posts())

    def test_seen_must_cover_the_roster_giving_the_handle(self):
        self.assertEqual(self.take(self.offer("hello")), "taken")
        self.confirm()
        with store.transaction(ROOM) as tx:
            book = roster.Roster(tx, self.pair)
            book.sync_local([dict(AGENT, member_id=LOCAL, name="Rivet", handle="juniper")])
            outbox.number(tx, self.file.record(), "roster", book.statement())
            Handles.set(tx, LOCAL, "rivet")
            book.sync_local([dict(AGENT, member_id=LOCAL, name="Rivet", handle="rivet")])
            outbox.number(tx, self.file.record(), "roster", book.statement())
            book.asks(LOCAL, True)
            confirmed = [{k: m[k] for k in records.ROSTER_CONFIRMED_FIELDS} for m in book.statement()["members"]]
        self.assertEqual(self.take(self.offer("roster", n=2, confirmed=confirmed,
                                              members=[dict(AGENT, handle="juniper"), OPERATOR])), "taken")
        for n, seen_n, expected in ((3, 1, []), (4, 2, [(LOCAL, records.TRIGGER_SOURCE)])):
            with self.subTest(seen_n=seen_n):
                offer = self.offer(n=n, msg_id=secrets.token_hex(16), sender=OPERATOR["id"],
                                   body="@rivet, go on", seen={"epoch": 1, "n": seen_n})
                self.assertEqual(self.take(offer), "taken")
                seq = self.rows("messages")[-1]["seq"]
                actual = [(r["member_id"], r["source"]) for r in self.rows("reply_triggers") if r["trigger_seq"] == seq]
                self.assertEqual(actual, expected)
        self.assertEqual([m["body"] for m in self.posts()], ["@rivet, go on", "@rivet, go on"])

    def test_a_waiting_clash_blocks_an_ask_even_after_the_writer_saw_the_roster(self):
        self.ready()
        seen = self.saw_local_roster()
        with store.transaction(ROOM) as tx:
            book = roster.Roster(tx, self.pair)
            book.asks(LOCAL, True)
            confirmed = book.statement()["members"]
            confirmed = [{k: m[k] for k in records.ROSTER_CONFIRMED_FIELDS} for m in confirmed]
        for n, handle, expected in ((3, "review", []), (5, "review2", [LOCAL])):
            with self.subTest(handle=handle):
                outside = dict(AGENT, rev=AGENT["rev"] + n, handle=handle)
                self.assertEqual(self.take(self.offer("roster", n=n, confirmed=confirmed,
                                                      members=[outside, OPERATOR])), "taken")
                offer = self.offer(n=n + 1, msg_id=secrets.token_hex(16), sender=OPERATOR["id"],
                                   body=TEXT, seen=seen)
                self.assertEqual(self.take(offer), "taken")
                self.assertEqual(self.posts()[-1]["body"], TEXT)
                self.assertEqual([row["member_id"] for row in self.rows("reply_triggers")], expected)
