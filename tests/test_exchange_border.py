"""The receiving room's border, with the contract inbox and a temporary room."""

import json
import secrets
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import exchange_fakes as fakes
from exchange_shapes import FIELD_CHECKS
from parlor_room.exchange import api_settings, border, envelope, records, retention, roster
from parlor_room.room import policy, store
from parlor_room.room.pipeline import Message, Refusal
from parlor_room.site_config import RoomConfig


DAY = 86400
HOUR = 3600


class Arrival:
    """Adapt the fake inbox's callbacks to the open room transaction and mirror its settled rows."""

    def __init__(self, tx):
        self.tx = tx
        self.site = fakes.FakeSite()
        self.site.border = self
        self.first, self.second = [row["crossing_id"] for row in self.site.roster.rows[:2]]
        self.member = records.OUTSIDE_PREFIX + self.first
        self.tx.now = fakes.NOW

    def allow(self, tx, payload):
        return border.allow(self.tx, payload)

    def count(self, tx, reason):
        border.count(self.tx, reason)

    def save(self, name, row):
        columns = records.TABLES[name].columns
        placeholders = ",".join("?" for _ in columns)
        self.tx.execute(f"INSERT OR REPLACE INTO {name} ({','.join(columns)}) VALUES ({placeholders})",
                        tuple(row[key] for key in columns))

    def take(self, offer):
        self.site.now = self.tx.now
        self.payload = json.loads(offer.line)
        stream = self.site.stream(offer.origin, offer.epoch)
        self.save("exchange_streams", stream)
        result = self.site.inbox.take(fakes.ROOM, *offer, pair=self.site.pair)
        if result in records.VERDICTS_SETTLING:
            row = self.site.seen[offer.origin, offer.epoch, offer.n]
            seen = {}
            if result == "taken" and row["type"] == "message":
                message = Message(records.OUTSIDE_PREFIX + row["sender"], "agent", secrets.token_hex(16),
                                  self.payload["body"])
                row["seq"] = store.append(self.tx, message).seq
                seen = self.payload["seen"]
            self.save("exchange_seen", dict(row, seen_epoch=seen.get("epoch"), seen_n=seen.get("n")))
        return result

    def send(self, name="message", **fields):
        fields.setdefault("sent", self.tx.now)
        return self.take(self.site.from_partner(name, **fields))

    def set(self, **values):
        for name, value in values.items():
            self.tx.execute("INSERT OR REPLACE INTO exchange_settings VALUES (?, ?)", (name, value))

    def rule(self, name, value, member=None):
        self.tx.execute("INSERT OR REPLACE INTO room_policy (member_id, key, value) VALUES (?, ?, ?)",
                        (self.member if member is None else member, name, json.dumps(value)))

    def messages(self):
        return self.tx.execute("SELECT COUNT(*) FROM messages").fetchone()[0]


class BorderTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.room = RoomConfig(fakes.ROOM, "North", str(folder / "room.sqlite3"), str(folder / "room.sock"),
                               (), kind="shared")
        store.configure((self.room,))
        self.addCleanup(store.configure, ())
        with store.transaction(fakes.ROOM) as tx:
            border.ensure_schema(tx)
            for name in ("exchange_streams", "exchange_seen"):
                table = records.TABLES[name]
                tx.execute(f"CREATE TABLE {name} ({','.join(table.columns)}, PRIMARY KEY ({','.join(table.primary)}))")

    @contextmanager
    def arrival(self):
        with store.transaction(fakes.ROOM) as tx:
            tx.execute("SAVEPOINT example")
            yield Arrival(tx)
            tx.execute("ROLLBACK TO example")
            tx.execute("RELEASE example")

    def test_limits(self):
        self.enterContext(patch.dict(FIELD_CHECKS["roster"], members=envelope.FIELD_CHECKS["roster"]["members"]))
        # Section 3.9 in order. For the unbuilt carrier, check its fixed contract.
        defaults = fakes.FakeSite().border.settings

        def boundary(name, limit, reason):
            return name, self.boundary, (name, limit, reason)

        rows = (
            ("socket", self.socket_line, ()),
            boundary("payload", records.MAX_LINE, "too_large"),
            ("chunk", self.assertEqual, ((records.CHUNK_ENVELOPES, records.CHUNK_BYTES, records.CHUNK_READ_MAX),
                                         (100, 65536, 262144))),
            boundary("body", records.MAX_BODY, "shape"),
            boundary("member_per_hour", defaults["member_per_hour"], "rate"),
            boundary("gap", 60, "rate"),
            boundary("partner_per_hour", defaults["partner_per_hour"], "rate"),
            boundary("partner_per_minute", defaults["partner_per_minute"], "rate"),
            ("controls", self.controls, ()),
            ("outside members", self.places, (defaults["max_outside_members"],)),
            boundary("roster", records.ROSTER_BYTES, "shape"),
            boundary("members", records.ROSTER_PEOPLE, "shape"),
            ("hours, pause and mute", self.settled, ()),
            boundary("late_days", defaults["late_days"] * DAY, "late"),
            boundary("long_absence", defaults["long_absence"], "late"),
            ("external asks", self.check_settings, ("asks_per_member_hour", "asks_room_hour")),
            ("images", self.images, ()),
            boundary("keep_external_days", defaults["keep_external_days"] * DAY, "pruned"),
            ("fetch", self.assertEqual, ((records.FETCH_SECONDS, records.FETCH_PACK_BYTES,
                                          records.PASS_ENVELOPES, records.PASS_BYTES), (60, 32 << 20, 200, 4 << 20))),
            ("clone", self.assertEqual, (records.CLONE_BYTES, 256 << 20)),
            ("passes", self.assertEqual, ((records.PUSH_EVERY_SECONDS, records.FETCH_BUSY_SECONDS,
                                           records.FETCH_BUSY_FOR, records.FETCH_QUIET_SECONDS), (5, 20, 300, 300))),
        )
        for label, check, args in rows:
            with self.subTest(row=label):
                check(*args)

    def places(self, limit):
        with self.arrival() as room:
            roster.ensure_schema(room.tx)
            people = roster.Roster(room.tx, room.site.pair,
                                   max_outside_members=border.settings(room.tx)["max_outside_members"])
            statement = json.loads(room.site.from_partner("roster").line)
            sample = statement["members"][0]
            statement["members"] = [dict(sample, id=secrets.token_hex(6), handle=name.lower(), name=name)
                                    for name in ("Rivet", "Moss", "Kite", "Scout", "Pebble")]
            people.hello(json.loads(room.site.from_partner("hello").line))
            people.receive(statement)
            blocked = people.outside_blocks(people.members())
            for index, member in enumerate(statement["members"], 1):
                self.assertEqual(people.confirmed(member["id"]), index <= limit)
                self.assertEqual(blocked.get(member["id"]), None if index <= limit else "no_free_place")

    def boundary(self, label, limit, refusal):
        for delta in (-1, 0, 1):
            with self.subTest(limit=label, delta=delta), self.arrival() as room:
                amount = limit + delta
                kind, fields = "message", {}
                if label in ("payload", "roster"):
                    fields["size"] = amount
                    if label == "roster":
                        kind = "roster"
                elif label == "members":
                    kind = "roster"
                    member = fakes.FIXTURE["envelopes"][kind]["members"][0]
                    fields["members"] = [dict(member, id=secrets.token_hex(6)) for _ in range(amount)]
                elif label == "body":
                    fields["body"] = "x" * amount
                elif label == "late_days":
                    fields["sent"] = room.tx.now - amount
                elif label == "long_absence":
                    tip = room.site.from_partner(n=amount + 1)
                    self.assertTrue(room.site.inbox.tip(fakes.ROOM, *tip, pair=room.site.pair)["ok"])
                elif label == "gap":
                    room.rule(policy.INBOUND_GAP, limit)
                    self.assertEqual(room.send(), "taken")
                    room.tx.now += limit - delta
                elif label == "keep_external_days":
                    self.assertEqual(room.send(), "taken")
                    room.tx.now += amount
                    self.assertEqual(retention.prune_external(room.tx, room.site.pair), int(delta > 0))
                    self.assertEqual(room.messages(), int(delta <= 0))
                    continue
                else:
                    if label == "partner_per_hour":
                        room.set(member_per_hour=records.BORDER["member_per_hour"].ceiling)
                    for _ in range(amount - 1):
                        self.assertEqual(room.send(), "taken")
                        if label != "partner_per_minute":
                            room.tx.now += 60
                before = room.messages()
                self.assertEqual(room.send(kind, **fields), refusal if delta > 0 else "taken")
                self.assertEqual(room.messages(), before + int(delta <= 0 and kind == "message"))
                self.assertEqual(border.counts(room.tx), {refusal: 1} if delta > 0 else {})
                if label == "payload" and delta > 0:
                    self.assertEqual(room.site.stream(room.site.partner, 1)["state"], "held")

    def test_settings(self):
        with store.transaction(fakes.ROOM) as tx:
            self.assertEqual(border.settings(tx), fakes.FakeSite().border.settings)
        self.check_settings(*(name for name in records.BORDER if not name.startswith("asks_")))

    def check_settings(self, *names):
        for name in names:
            limit = records.BORDER[name]
            if type(limit.default) is bool:
                continue
            for delta in (-1, 0, 1):
                with self.subTest(name=name, delta=delta):
                    value = limit.ceiling + delta
                    body = {"revision": 0, "preview": True, "change": {name: value}}
                    if delta <= 0:
                        self.assertEqual(api_settings.posted(self.room, body)["settings"][name]["value"], value)
                    else:
                        with self.assertRaises(Refusal) as caught:
                            api_settings.posted(self.room, body)
                        self.assertEqual(caught.exception.code, 422)

    def socket_line(self):
        path = Path(self.room.member_socket)
        with fakes.StandInServer(fakes.FakeSite(), path):
            for delta in (-1, 0, 1):
                request = b'{"type":"need"}'
                answer = fakes.ask(path, request.ljust(records.SOCKET_LINE_MAX + delta - 1) + b"\n")
                self.assertEqual(answer.get("error"), "too_large" if delta > 0 else None)

    def controls(self):
        with self.arrival() as room:
            room.set(paused_outside=True, partner_per_hour=0)
            room.tx.execute("INSERT INTO mutes VALUES (?, ?)", (room.member, room.tx.now))
            self.assertEqual(room.send(), "paused")
            for kind in records.CONTROL_TYPES:
                with self.subTest(kind=kind):
                    self.assertIsNone(border.allow(room.tx, json.loads(room.site.from_partner(kind).line)))
                    self.assertEqual(room.send(kind), "taken")
            self.assertEqual(border.counts(room.tx), {"paused": 1})
            self.assertEqual(room.messages(), 0)

    def settled(self):
        for reason in ("rate", "paused", "muted", "window", "room_paused", "member_paused"):
            with self.subTest(reason=reason), self.arrival() as room:
                if reason == "rate":
                    room.rule(policy.INBOUND_PER_HOUR, 1)
                    self.assertEqual(room.send(), "taken")
                elif reason == "paused":
                    room.set(paused_outside=True)
                elif reason == "muted":
                    room.tx.execute("INSERT INTO mutes VALUES (?, ?)", (room.member, room.tx.now))
                elif reason == "window":
                    room.rule("window", {"days": [6], "start": "00:10", "end": "23:59", "zone": "UTC"})
                elif reason == "room_paused":
                    room.rule("preset", "paused", policy.ROOM)
                else:
                    room.rule("paused", True)
                offer = room.site.from_partner()
                before = room.messages()
                verdict = "paused" if reason.endswith("paused") else reason
                self.assertEqual(room.take(offer), verdict)
                room.tx.now += HOUR
                room.set(paused_outside=False)
                room.tx.execute("DELETE FROM mutes")
                if reason in ("member_paused", "room_paused"):
                    room.tx.execute("DELETE FROM room_policy")
                self.assertEqual(room.take(offer), "duplicate")
                self.assertEqual(room.messages(), before)
                self.assertEqual(border.counts(room.tx), {verdict: 1})
                self.assertEqual(room.send(), "taken")

    def test_unreadable_state_never_settles(self):
        for name in ("exchange_settings", "exchange_counts", "exchange_seen", "exchange_streams",
                     "mutes", "room_policy", "rate_buckets", "invalid"):
            with self.subTest(name=name), self.arrival() as room:
                self.assertEqual(room.send(), "taken")
                if name == "invalid":
                    room.set(paused_outside=2)
                else:
                    room.tx.execute(f"DROP TABLE {name}")
                self.assertEqual(border.allow(room.tx, json.loads(room.site.from_partner().line)), "full")
                self.assertEqual(room.messages(), 1)

    def test_flood(self):
        with self.arrival() as room:
            total = 10000
            self.assertTrue(room.site.inbox.tip(fakes.ROOM, *room.site.from_partner(n=total),
                                                pair=room.site.pair)["ok"])
            for start in range(0, total, records.PASS_ENVELOPES):
                for _ in range(min(records.PASS_ENVELOPES, total - start)):
                    self.assertIn(room.send(), ("taken", "rate", "late"))
                room.tx.now += 60
            counts = border.counts(room.tx)
            self.assertEqual(room.messages(), records.BORDER["member_per_hour"].default)
            self.assertEqual(counts["late"], total - records.BORDER["long_absence"].default - 1)
            self.assertEqual(sum(counts.values()) + room.messages(), total)
            self.assertEqual(room.site.stream(room.site.partner, 1)["need"], total + 1)
            self.assertEqual(room.tx.execute("SELECT COUNT(*) FROM exchange_counts").fetchone()[0], len(counts))
            room.tx.now += records.COUNT_DAYS * DAY
            border.count(room.tx, "shape")
            self.assertEqual(border.counts(room.tx), {"shape": 1})

    def test_backlog_uses_sent_and_sender_even_after_refusal_and_pruning(self):
        with self.arrival() as room:
            room.set(member_per_hour=2)
            start = room.tx.now - DAY
            room.set(paused_outside=True)
            self.assertEqual(room.send(sent=start), "paused")
            room.set(paused_outside=False)
            self.assertEqual(room.send(sent=start + 1), "taken")
            room.tx.execute("DELETE FROM messages")
            self.assertEqual(room.send(sent=start + 2), "rate")
            self.assertEqual(room.send(sender=room.second, sent=start + 2), "taken")
            for hour in range(1, 24):
                self.assertEqual(room.send(sent=start + hour * HOUR + 2), "taken")
            self.assertEqual(room.messages(), 24)
            self.assertEqual(border.counts(room.tx), {"paused": 1, "rate": 1})

    def test_backlog_windows_include_out_of_order_times(self):
        for name, seconds in (("partner_per_minute", 60), ("partner_per_hour", HOUR),
                              (policy.INBOUND_GAP, 45)):
            with self.subTest(name=name), self.arrival() as room:
                start = room.tx.now - DAY
                if name == policy.INBOUND_GAP:
                    room.rule(name, seconds)
                    sender = room.first
                else:
                    room.set(**{name: 1})
                    sender = room.second
                self.assertEqual(room.send(sent=start), "taken")
                self.assertEqual(room.send(sender=sender, sent=start - seconds + 1), "rate")
                self.assertEqual(room.send(sender=sender, sent=start + seconds), "taken")

    def test_false_times_and_small_tips_cannot_reset_the_daily_allowance(self):
        with self.arrival() as room:
            room.set(long_absence=3)
            start = room.tx.now - DAY
            for index, expected in enumerate(("taken", "taken", "taken", "late")):
                self.assertEqual(room.send(sent=start + index * HOUR), expected)
            room.tx.now += DAY
            self.assertEqual(room.send(sent=start + 4 * HOUR), "taken")

    def test_live_budget_and_backlog_have_separate_clocks(self):
        with self.arrival() as room:
            room.set(partner_per_minute=1)
            self.assertEqual(room.send(), "taken")
            self.assertEqual(room.send(sent=room.tx.now - records.BACKLOG_SECONDS), "rate")
            # Leave a whole minute between these times because even refusals count.
            self.assertEqual(room.send(sent=room.tx.now - records.BACKLOG_SECONDS - 60), "taken")
            self.assertEqual(room.send(sent=room.tx.now + DAY), "rate")
            room.tx.now += 60
            self.assertEqual(room.send(sender=room.second), "taken")

    def test_a_failed_partner_charge_does_not_spend_the_members_budget(self):
        with self.arrival() as room:
            room.set(partner_per_minute=1, member_per_hour=1)
            self.assertEqual(room.send(), "taken")
            self.assertEqual(room.send(sender=room.second), "rate")
            room.tx.now += 60
            self.assertEqual(room.send(sender=room.second), "taken")

    def test_a_full_budget_is_free_one_hour_after_the_clock_was_set_back(self):
        with self.arrival() as room:
            room.set(member_per_hour=1)
            self.assertEqual(room.send(), "taken")
            room.tx.now -= DAY
            self.assertEqual(room.send(), "rate")
            room.tx.now += HOUR
            self.assertEqual(room.send(), "taken")

    def images(self):
        with self.arrival() as room:
            self.assertEqual(room.send(image={"withheld": True}), "taken")
            self.assertEqual(room.send(image={"bytes": "x"}), "shape")
            self.assertEqual(room.messages(), 1)
            self.assertEqual(border.counts(room.tx), {"shape": 1})
