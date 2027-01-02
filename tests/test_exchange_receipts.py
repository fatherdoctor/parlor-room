"""Receipts and the state of an own message (docs/designs/v05-exchange-room.md).

One table per promise, with the like cases together. Every site, member and text is invented, every pairing
value is made at run time, and every folder is a temporary one. Nothing here reaches a host.
"""

import json
import secrets
import unittest

from parlor_room.exchange import outbox, records, receipts
from parlor_room.room import api as room_api, catalog

import exchange_fakes as fakes
from exchange_fakes import FIXTURE, ROOM
from test_exchange_api import ApiCase, call


def says(through, listed_from, named=()):
    """One receipt of the partner, as the four fields of section 3.2: every number from `listed_from` to
    `through` is settled, and each `(epoch, n, why)` of `named` was not taken."""
    return {"through": fakes.position(through), "listed_from": fakes.position(listed_from),
            "not_taken": [{"epoch": epoch, "n": n, "why": why} for epoch, n, why in named], "counts": {}}


def states(rows):
    """The state of each row of `exchange_outbox`, in order."""
    return [row["state"] for row in rows]


class StateTests(unittest.TestCase):
    """The five states of section 3.10, in the order that one row of `exchange_outbox` moves through them."""

    def setUp(self):
        self.north, self.south = fakes.two_sites()

    def test_the_states_of_one_row(self):
        north = self.north
        made = [north.outbox.add("message") for _ in range(3)]
        self.assertEqual(states(made), ["queued"] * 3)
        # The carrier's push was accepted, and saying it twice changes nothing (F4).
        receipts.published(north.outbox.rows, records.Position(1, 2), north.now)
        self.assertEqual(states(made), ["published", "published", "queued"])
        receipts.published(north.outbox.rows, records.Position(1, 3), north.now)
        self.assertEqual(states(made), ["published"] * 3)
        # Published for ten minutes and no receipt says what became of it.
        north.now += records.UNCONFIRMED_SECONDS - 1
        self.assertEqual(receipts.unconfirmed(north.outbox.rows, north.now), [])
        self.assertEqual(states(made), ["published"] * 3)
        north.now += 1
        self.assertEqual(states(receipts.unconfirmed(north.outbox.rows, north.now)), ["unconfirmed"] * 3)
        # A receipt moves the rows that it covers and names, and leaves the row above `through` alone.
        receipts.apply(north.outbox.rows, says((1, 2), (1, 1), [(1, 2, "late")]))
        self.assertEqual(states(made), ["taken", "not_taken", "unconfirmed"])
        self.assertEqual([row["why"] for row in made], [None, "late", None])
        # A row that is taken or not taken does not change again.
        receipts.apply(north.outbox.rows, says((1, 3), (1, 1)))
        self.assertEqual(states(made), ["taken", "not_taken", "taken"])

    def test_a_number_outside_the_range_keeps_its_state(self):
        """A receipt says nothing about a single number below `listed_from` or above `through` (3.2, 3.10)."""
        # (name, the receipt of the partner, the state of each row afterwards)
        cases = [("a refusal below `listed_from`", says((1, 3), (1, 2), [(1, 1, "rate")]),
                  ["published", "taken", "taken"]),
                 ("a refusal above `through`", says((1, 2), (1, 1), [(1, 3, "rate")]),
                  ["taken", "taken", "published"]),
                 ("a refusal inside the range", says((1, 3), (1, 2), [(1, 2, "rate")]),
                  ["published", "not_taken", "taken"])]
        for name, receipt_fields, wanted in cases:
            with self.subTest(name):
                north = fakes.two_sites()[0]
                made = [north.outbox.add("message") for _ in range(3)]
                receipts.published(north.outbox.rows, records.Position(1, 3), north.now)
                receipts.apply(north.outbox.rows, receipt_fields)
                self.assertEqual(states(made), wanted)

    def test_what_the_page_shows_of_one_row(self):
        north = self.north
        made = north.outbox.add("message")
        # (the state of section 3.10, the reason of the row, what `outbound` shows of it)
        cases = [("queued", None, {"state": "queued"}), ("published", None, {"state": "published"}),
                 ("taken", None, {"state": "taken"}),
                 ("not_taken", "rate", {"state": "not_taken", "why": "rate"}),
                 ("unconfirmed", None, {"state": "unconfirmed"})]
        for state, why, shown in cases:
            with self.subTest(state=state):
                made.update(state=state, why=why)
                self.assertEqual(receipts.outbound(made), shown)
        # A row with no reason shows no reason, whatever its state.
        made.update(state="not_taken", why=None)
        self.assertEqual(receipts.outbound(made), {"state": "not_taken"})

    def test_unconfirmed_after_ten_minutes_sends_nothing(self):
        north = self.north
        made = north.outbox.add("message")
        receipts.published(north.outbox.rows, records.Position(1, 1), north.now)
        kept = (made["line"], made["mac"], made["n"], made["published_at"])
        offered = [fakes.offered(offer) for offer in north.outbox.offers()]
        page = north.outbox.page(ROOM, records.Position(1, 0), records.OUT_LIMIT, pair=north.pair)
        north.now += records.UNCONFIRMED_SECONDS
        self.assertEqual(states(receipts.unconfirmed(north.outbox.rows, north.now)), ["unconfirmed"])
        # Nothing is sent because of it: no new number, no new bytes, and nothing new for the carrier.
        self.assertEqual((made["line"], made["mac"], made["n"], made["published_at"]), kept)
        self.assertEqual([fakes.offered(offer) for offer in north.outbox.offers()], offered)
        self.assertEqual(north.outbox.published, records.Position(1, 0))
        self.assertEqual(north.outbox.page(ROOM, records.Position(1, 0), records.OUT_LIMIT, pair=north.pair), page)
        self.assertEqual(len(north.outbox.rows), 1)
        self.assertIsNone(receipts.receipt(north.seen.values(), None, north.now))

    def test_a_settled_row_does_not_move_back(self):
        """F4: `published` may be said twice, and a row that a receipt settled does not move back."""
        north = self.north
        made = [north.outbox.add("message") for _ in range(2)]
        receipts.published(north.outbox.rows, records.Position(1, 1), north.now)
        published_at = made[0]["published_at"]
        receipts.apply(north.outbox.rows, says((1, 1), (1, 1)))
        self.assertEqual(states(made), ["taken", "queued"])
        # The carrier says `published` again, for the whole stream.
        self.assertEqual(receipts.published(north.outbox.rows, records.Position(1, 2), north.now + 100), [made[1]])
        self.assertEqual((states(made), made[0]["published_at"]), (["taken", "published"], published_at))


class ReceiptOutTests(unittest.TestCase):
    """A receipt that a site makes from what it holds of the partner's stream (section 3.10)."""

    def setUp(self):
        self.north, self.south = fakes.two_sites()

    def test_the_range_of_a_receipt(self):
        """`listed_from` is above the last missing verdict and the refusals that one receipt cannot name."""
        held = [{"epoch": 1, "n": n, "verdict": None} for n in (1, 2, 3)]
        self.assertEqual(receipts.listed_from(held, records.Position(1, 3)), records.Position(1, 1))
        refused = [{"epoch": 1, "n": n, "verdict": "rate"} for n in range(1, 61)]
        self.assertEqual(receipts.listed_from(refused, records.Position(1, 60)), records.Position(1, 11))
        self.assertEqual(receipts.listed_from([held[0], held[2]], records.Position(1, 3)), records.Position(1, 3))
        # A `through` with no verdict at or below it leaves an empty range.
        self.assertEqual(receipts.listed_from(held, records.Position(1, 0)), records.Position(1, 1))
        self.assertEqual(receipts.listed_from([], records.Position(1, 5)), records.Position(1, 6))

    def test_a_statement_makes_no_receipt(self):
        north = self.north
        for name in ("hello", "roster", "receipt"):
            self.assertEqual(north.inbox.take(ROOM, *north.from_partner(name), pair=north.pair), "taken")
        self.assertIsNone(receipts.receipt(north.seen.values(), None, north.now))
        self.assertIsNone(receipts.receipt(north.seen.values(), None, north.now, daily=True))
        # The daily pass reports a statement after a day, but never a receipt alone.
        later = north.now + records.RECEIPT_DAILY_SECONDS
        daily = receipts.start_pass(north.seen.values(), None, later, daily=True)
        self.assertEqual(daily.fields["through"], {"epoch": 1, "n": 3})
        alone = [row for row in north.seen.values() if row["type"] == "receipt"]
        self.assertIsNone(receipts.receipt(alone, None, later, daily=True))
        # A message beside the statements does make one.
        self.assertEqual(north.inbox.take(ROOM, *north.from_partner("message"), pair=north.pair), "taken")
        made = receipts.receipt(north.seen.values(), None, north.now)
        self.assertEqual(set(made), set(records.TYPE_FIELDS["receipt"][0]))
        self.assertEqual(made["through"], {"epoch": 1, "n": 4})
        self.assertEqual(made["not_taken"], [])

    def test_the_start_pass_writes_from_stored_state(self):
        """F10: the start pass compares the settled cursor with the record that is stored and writes one."""
        north, south = self.north, self.south
        for _ in range(2):
            south.outbox.add("message")
        for offer in south.outbox.offers():
            self.assertEqual(north.inbox.take(ROOM, *offer, pair=north.pair), "taken")
        at = north.now
        first = receipts.start_pass(north.seen.values(), None, at)
        self.assertIsNotNone(first)
        self.assertEqual(first.fields["through"], {"epoch": 1, "n": 2})
        self.assertEqual(first.fields["listed_from"], {"epoch": 1, "n": 1})
        self.assertEqual(set(first.record), set(receipts.REPORTED_FIELDS))
        # Nothing settled since the record: the pass writes nothing, whatever the clock says.
        self.assertIsNone(receipts.start_pass(north.seen.values(), first.record, at + 3600))
        # A restart writes the same receipt from the same stored rows, and never from memory.
        self.assertEqual(receipts.start_pass(north.seen.values(), None, at).fields, first.fields)
        # At most one in 30 seconds.
        south.outbox.add("message")
        self.assertEqual(north.inbox.take(ROOM, *south.outbox.offers()[-1], pair=north.pair), "taken")
        self.assertIsNone(receipts.start_pass(north.seen.values(), first.record, at + 10))
        later = receipts.start_pass(north.seen.values(), first.record, at + 30)
        self.assertEqual(later.fields["through"], {"epoch": 1, "n": 3})
        self.assertEqual(later.fields["listed_from"], {"epoch": 1, "n": 1})
        # The daily pass waits a day for an advance that is still unreported, and then writes the same one.
        self.assertIsNone(receipts.start_pass(north.seen.values(), first.record,
                                              at + records.RECEIPT_DAILY_SECONDS - 1, daily=True))
        daily = receipts.start_pass(north.seen.values(), first.record,
                                    at + records.RECEIPT_DAILY_SECONDS, daily=True)
        self.assertEqual(daily.fields["through"], {"epoch": 1, "n": 3})

    def test_a_lost_and_a_repeated_receipt(self):
        """F5: a receipt is cumulative, so it may be lost or repeated."""
        north, south = self.north, self.south
        for _ in range(3):
            south.outbox.add("message")
        receipts.published(south.outbox.rows, records.Position(1, 3), south.now)
        # North takes the first two of South's envelopes; the receipt that says so is lost on the way.
        for offer in south.outbox.offers()[:2]:
            self.assertEqual(north.inbox.take(ROOM, *offer, pair=north.pair), "taken")
        lost = receipts.start_pass(north.seen.values(), None, north.now)
        self.assertEqual(lost.fields["through"], {"epoch": 1, "n": 2})
        # The third arrives later, and the next receipt covers the same numbers again.
        self.assertEqual(north.inbox.take(ROOM, *south.outbox.offers()[2], pair=north.pair), "taken")
        north.now += records.RECEIPT_EVERY_SECONDS
        later = receipts.start_pass(north.seen.values(), lost.record, north.now)
        self.assertEqual(later.fields["through"], {"epoch": 1, "n": 3})
        self.assertEqual(later.fields["listed_from"], lost.fields["listed_from"])
        # South holds only the second: a lost receipt costs nothing.
        receipts.apply(south.outbox.rows, later.fields)
        self.assertEqual(states(south.outbox.rows), ["taken"] * 3)
        # And a receipt that arrives twice changes nothing the second time.
        before = [dict(row) for row in south.outbox.rows]
        receipts.apply(south.outbox.rows, later.fields)
        self.assertEqual([dict(row) for row in south.outbox.rows], before)

    def test_sixty_refusals_in_one_pass(self):
        """The older refusals stay not confirmed and are never shown as Taken (section 3.10)."""
        north, south = self.north, self.south
        for _ in range(60):
            south.outbox.add("message")
        north.border.refuse[FIXTURE["envelopes"]["message"]["sender"]] = "rate"
        for offer in south.outbox.offers():
            self.assertEqual(north.inbox.take(ROOM, *offer, pair=north.pair), "rate")
        made = receipts.receipt(north.seen.values(), None, north.now)
        self.assertEqual(made["through"], {"epoch": 1, "n": 60})
        self.assertEqual(made["listed_from"], {"epoch": 1, "n": 11})
        self.assertEqual([item["n"] for item in made["not_taken"]], list(range(11, 61)))
        self.assertEqual(made["counts"], {"rate": records.RECEIPT_NOT_TAKEN})
        # South's own rows: the newest 50 are not taken, and the older 10 are not confirmed.
        receipts.published(south.outbox.rows, records.Position(1, 60), south.now)
        receipts.apply(south.outbox.rows, made)
        south.now += records.UNCONFIRMED_SECONDS
        receipts.unconfirmed(south.outbox.rows, south.now)
        self.assertEqual(states(south.outbox.rows[:10]), ["unconfirmed"] * 10)
        self.assertEqual(set(states(south.outbox.rows[10:])), {"not_taken"})
        self.assertNotIn("taken", states(south.outbox.rows))

    def test_a_receipt_after_a_key_change(self):
        """A receipt of one epoch moves no row of the other (section 3.3)."""
        # (name, the receipt of the partner, the state of each row afterwards)
        cases = [("a receipt of the old epoch", says((1, 1), (1, 1), [(1, 1, "rate")]),
                  ["not_taken", "published", "published"]),
                 ("a receipt of the new epoch", says((2, 2), (2, 2)),
                  ["published", "published", "taken"]),
                 ("a receipt spanning both epochs", says((2, 2), (1, 1)),
                  ["published", "published", "published"])]
        for name, receipt_fields, wanted in cases:
            with self.subTest(name):
                north, south = fakes.two_sites()
                south.outbox.add("message")                    # (1, 1): the last message of the old epoch
                south.keys.accept(north.keys.rekey())
                fakes.confirm(south)                           # the one hello of the new epoch at (2, 1)
                south.outbox.add("message")                    # it waits for the new epoch
                south.keys.switch(south.pair, 2, 1, settled=0)  # the old epoch ends at its last number
                self.assertEqual([(row["epoch"], row["n"], row["type"]) for row in south.outbox.rows],
                                 [(1, 1, "message"), (2, 1, "hello"), (2, 2, "message")])
                receipts.published(south.outbox.rows, records.Position(2, 2), south.now)
                receipts.apply(south.outbox.rows, receipt_fields)
                self.assertEqual(states(south.outbox.rows), wanted)

    def test_a_made_receipt_covers_one_epoch(self):
        """The old epoch is reported first, also what it settles after the `hello` of the new one."""
        seen, record = [{"epoch": 2, "n": 1, "type": "hello", "verdict": "taken", "taken_at": 0}], None
        # (when, the message that settles then, the start of the receipt that follows)
        for now, through, start in ((0, (1, 1), (1, 1)), (30, (2, 2), (2, 1)), (60, (1, 2), (1, 1))):
            seen.append({**fakes.position(through), "type": "message", "verdict": "taken", "taken_at": now})
            fields, record = receipts.start_pass(seen, record, now)
            self.assertEqual((fields["through"], fields["listed_from"]),
                             (fakes.position(through), fakes.position(start)))
        self.assertIsNone(receipts.start_pass(seen, record, now + records.RECEIPT_EVERY_SECONDS))

    def test_a_refusal_with_an_unknown_reason_is_not_taken(self):
        made = self.south.outbox.add("message")
        receipts.apply([made], says((1, 1), (1, 1), [(1, 1, "newer_word")]))
        self.assertEqual((made["state"], made["why"]), ("not_taken", None))


class CrossingSnapshotTests(ApiCase):
    def test_room_snapshot_marks_replies_that_crossed(self):
        catalog.open_catalog(self.settings)
        self.addCleanup(catalog.close_catalog)
        self.ready()
        first, last = self.local(), self.local()
        events = room_api.ROUTES["GET", "/api/room/events"].handler
        cases = ((first["n"] - 1, 2), (first["n"], 1), (last["n"], 0))
        replies = []
        for n, (seen, _) in enumerate(cases, start=3):
            through = (last["epoch"], seen)
            outbox.mark_published(ROOM, through, None, pair=self.site.pair)
            replies.append(self.offer(n, "message", sender=self.sender, msg_id=secrets.token_hex(16),
                                      kind="message", body="A reply", seen=dict(epoch=through[0], n=seen)))
        for reply in replies:
            self.take(reply)
        stream = call(events, role="viewer", settings=self.settings)
        external = json.loads(next(stream.snapshots))["exchange"]["external"]
        self.assertEqual({row["origin_n"]: row["crossed"] for row in external.values()},
                         {n: count for n, (_, count) in enumerate(cases, start=3)})


class CrossedTests(unittest.TestCase):
    """F23: two messages cross, and the page marks where the two orders differ."""

    def test_crossed_from_seen(self):
        north, _ = fakes.two_sites()
        for _ in range(2):
            north.outbox.add("message")
        receipts.published(north.outbox.rows, records.Position(1, 2), north.now)
        north.now += 1
        at = north.now
        # (name, the `seen` that the message of the partner named, the count)
        cases = [("it had taken both of them", (1, 2), 0), ("it had taken one of them", (1, 1), 1),
                 ("it had taken none of them", (1, 0), 2)]
        for name, seen_place, want in cases:
            with self.subTest(name):
                self.assertEqual(receipts.crossed(seen_place, north.outbox.rows, at), want)
        # A row that this site has not published yet had not arrived there, so it counts for none.
        north.now += 10
        north.outbox.add("message")
        self.assertEqual(receipts.crossed((1, 0), north.outbox.rows, at), 2)
        receipts.published(north.outbox.rows, records.Position(1, 3), north.now)
        self.assertEqual(receipts.crossed((1, 0), north.outbox.rows, north.now), 3)


class LinkTests(unittest.TestCase):
    """The `link` word of the snapshot and the `link_reason` behind it (section 3.12)."""

    def report(self, at, fetch, push="ok", detail=None, supported=True):
        return {"fetch": {"at": at, "result": fetch, "detail": detail},
                "push": {"at": at, "result": push, "detail": None}, "rewrite_supported": supported}

    def test_the_word_of_the_link_and_its_reason(self):
        now = fakes.NOW
        held = {"origin": "0" * 16, "epoch": 1, "need": 4, "state": "held", "held_why": "bad_mac", "held_n": 3}
        # (name, the state, the held stream, the reports, the word, the reason)
        cases = [
            ("a fetch that worked a moment ago", "confirmed", None, [self.report(now, "ok")], "current", None),
            ("a fetch that worked twice the fetch time ago", "confirmed", None,
             [self.report(now - 2 * records.FETCH_SECONDS, "ok")], "slow", None),
            ("no fetch that worked for 15 minutes", "confirmed", None,
             [self.report(now - records.AWAY_SECONDS, "ok")], "away", None),
            ("a site that heard nothing from its carrier", "confirmed", None, [], "away", None),
            ("a fetch over the pack limit", "confirmed", None,
             [self.report(now - 10, "ok"), self.report(now, "too_large", detail="pack")], "current", "too_large"),
            ("the repository refused a clean-up rewrite", "confirmed", None,
             [self.report(now, "ok", "force_refused")], "current", "force_refused"),
            ("a break of the habit", "confirmed", None,
             [self.report(now, "too_large", "habit_broken")], "stopped", "habit_broken"),
            ("a secret at the push", "confirmed", None,
             [self.report(now, "ok", "secret_blocked")], "stopped", "secret_blocked"),
            ("a held stream", "confirmed", held, [self.report(now, "ok")], "held", None),
            ("a held stream and an oversized fetch", "confirmed", held,
             [self.report(now, "too_large", detail="pack")], "held", "too_large"),
            ("a cut", "cut", None, [self.report(now, "ok")], "cut", None),
            ("a pairing that is not confirmed", "accepted", None, [], "pending", None),
        ]
        for name, state, stream, reports, word, reason in cases:
            with self.subTest(name):
                self.assertEqual(receipts.link(reports, now, state=state, held=stream), (word, reason))
                self.assertIn(word, records.LINK_WORDS)
        self.assertTrue(all(reason is None or reason in records.LINK_REASONS
                            for _, _, _, _, _, reason in cases))

    def test_rewrite_supported_is_the_newest_word_of_the_carrier(self):
        self.assertTrue(receipts.rewrite_supported([]))
        self.assertTrue(receipts.rewrite_supported([self.report(fakes.NOW, "ok")]))
        self.assertFalse(receipts.rewrite_supported([self.report(fakes.NOW, "ok"),
                                                     self.report(fakes.NOW, "ok", supported=False)]))
        self.assertTrue(receipts.rewrite_supported([self.report(fakes.NOW, "ok", supported=False),
                                                    self.report(fakes.NOW, "ok")]))


class SnapshotTests(unittest.TestCase):
    """The `exchange` key of the room snapshot (section 3.12)."""

    def setUp(self):
        self.north, self.south = fakes.two_sites()

    def test_the_snapshot_key_equals_the_contract_fixture(self):
        north, south = self.north, self.south
        expected = FIXTURE["snapshot"]
        for seq in (402, 415, 417):
            north.next_seq = seq
            north.outbox.add("message")
        north.retention.remove(1)
        receipts.published(north.outbox.rows, records.Position(1, 3), expected["last_out"])
        receipts.apply(north.outbox.rows, says((1, 2), (1, 2), [(1, 2, "rate")]))
        north.stream(north.partner, 1)["need"] = 97
        north.next_seq = 418
        seen_place = records.Position(1, 1)
        offer = north.from_partner("message", n=97, seen=fakes.position(seen_place))
        self.assertEqual(north.inbox.take(ROOM, *offer, pair=north.pair), "taken")
        reports = [{name: {"at": expected[field], "result": "ok", "detail": None}
                    for name, field in (("fetch", "last_in"), ("push", "last_out"))}]
        reports[0]["rewrite_supported"] = True
        value = receipts.snapshot(north.seen.values(), north.streams.values(), north.outbox.rows,
                                  {"rate": 37, "late": 0}, reports, north.now, pair=north.pair,
                                  state=north.state, site_slug=north.site_slug,
                                  partner={"site": south.site, "slug": south.site_slug, "label": south.label},
                                  crossings={418: seen_place}, removed=north.retention.rows)
        self.assertEqual(value, expected)

    def test_a_site_that_heard_nothing_from_its_carrier(self):
        """No report at all: the link is `away`, and no time is shown that never happened."""
        north, south = self.north, self.south
        value = receipts.snapshot(north.seen.values(), north.streams.values(), north.outbox.rows,
                                  north.border.counts, [], north.now, pair=north.pair, state=north.state,
                                  site_slug=north.site_slug,
                                  partner={"site": south.site, "slug": south.site_slug, "label": south.label},
                                  unsent=[{"pair": north.pair, "seq": 7, "why": "secret"}])
        self.assertEqual((value["link"], value["link_reason"]), ("away", None))
        self.assertIsNone(value["last_in"])
        self.assertIsNone(value["last_out"])
        self.assertTrue(value["rewrite_supported"])
        self.assertIsNone(value["held"])
        self.assertEqual((value["external"], value["outbound"], value["not_taken_here"], value["removed"]),
                         ({}, {"7": {"state": "not_sent", "why": "secret"}}, {}, []))


if __name__ == "__main__":
    unittest.main()
