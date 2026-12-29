"""Arrival and rewrite tests of `tests/test_exchange_carrier.py`, split to stay within the line limit."""

import json
import random
import unittest
from unittest import mock

import exchange_fakes as fakes
from exchange_folder import FolderCarrier
from parlor_room.exchange import carrier, carrier_chunks, records
from test_exchange_carrier import FIRST, CarrierCase, Stopped, bodies, chunk, chunks_from, refuse, stop


class ArrivalTests(CarrierCase):
    def test_f14_a_gap_offers_the_missing_number_first(self):
        self.say(self.south, "one", "two", "three")
        self.south.once()
        site, real = self.north.site, self.north.site.need
        stale = [{"origin": site.partner, "epoch": 1, "need": 3, "newest_verified": 0, "state": "open",
                  "newer": None}]
        needs = iter([{**real(), "streams": stale}])
        site.need = lambda: next(needs, None) or real()
        self.north.once()
        self.assertEqual(["one", "two", "three"], bodies(site))

    def test_a_missing_number_is_waited_for(self):
        offers = [self.north.site.from_partner("message", n=n, body=str(n)) for n in (1, 2, 3, 4)]
        tip = self.south.write({FIRST: chunk(offers[0], offers[1], offers[3])})
        self.north.once()
        self.assertEqual(["1", "2"], bodies(self.north.site))
        for _ in range(2):
            self.assertEqual(("error", "gap"), self.north.report("fetch"))
            self.north.once()
        self.assertLess(self.north.server.requests.count("in"), 7)
        self.assertEqual(tip, self.south.write({FIRST: chunk(offers[0], offers[1], offers[3])}))
        self.south.write({FIRST: chunk(*offers)})
        self.north.once()
        self.assertEqual(["1", "2", "3", "4"], bodies(self.north.site))
        self.assertEqual(("ok", None), self.north.report("fetch"))

    def test_a_line_in_another_place_never_settles_a_number(self):
        one, two = (self.north.site.from_partner("message", n=n, body=str(n)) for n in (1, 2))
        for data in (chunk(two), chunk(two, one)):
            self.south.write({FIRST: data})
            self.north.once()
        self.assertEqual({}, self.north.site.border.counts)
        self.assertEqual(["1", "2"], bodies(self.north.site))

    def test_f15_a_stopped_partner_gets_everything_once_later(self):
        for text in ("one", "two", "three"):
            self.say(self.north, text)
            self.north.once()
        tip = self.north.ref.read_text()
        for _ in range(3):
            self.assertEqual("ok", self.north.once())
        self.assertEqual(tip, self.north.ref.read_text())
        self.assertEqual([1, 2, 3], self.north.numbers())
        self.south.once()
        self.south.once()
        self.assertEqual(["one", "two", "three"], bodies(self.south.site))

    def test_a_damaged_or_oversized_line_reaches_the_server_and_holds(self):
        good = self.north.site.from_partner("message", n=1)
        large = self.north.site.from_partner("message", n=1, size=200_000)
        changed = good._replace(line=good.line.replace(b"review", b"rewiew"))
        for data, why in ((chunk(changed), "bad_mac"), (b"no check value\n", "bad_mac"),
                          (chunk(large), "too_large")):
            with self.subTest(why=why, size=len(data)):
                self.south.write({FIRST: data})
                self.north.once()
                stream = self.north.site.stream(self.north.site.partner, 1)
                self.assertEqual(("held", why), (stream["state"], stream["held_why"]))
                self.north.server.requests.clear()
                self.north.once()
                self.assertFalse({"tip", "in"} & set(self.north.server.requests))
                self.north.site.inbox.again(self.north.site.room, self.north.site.partner, 1,
                                            pair=self.north.site.pair, held_n=stream["held_n"])
        self.south.write({FIRST: chunk(good)})
        self.north.once()
        self.assertEqual(1, len(self.north.site.messages))

    def test_a_newer_format_holds_and_stops_no_chat(self):
        site = self.north.site
        self.south.write({FIRST: chunk(site.from_partner("message", n=1), site.from_partner("message", n=2, v=2))})
        self.say(self.north, "goes out")
        self.assertEqual("ok", self.north.once())
        stream = site.stream(site.partner, 1)
        self.assertEqual((1, "newer_format"), (len(site.messages), stream["held_why"]))
        self.assertEqual([1], self.north.numbers())
        self.assertEqual({1: 2}, self.north.seen())
        # The partner's clean-up leaves only what this server cannot read. It passed the check: that is no jump back.
        self.south.write({carrier_chunks.chunk_path(1, 2): chunk(site.from_partner("message", n=2, v=2))})
        site.inbox.again(site.room, site.partner, 1, pair=site.pair, held_n=stream["held_n"])
        self.assertEqual("ok", self.north.once())
        self.assertEqual({1: 2}, self.north.seen())
        # Without it, the numbers did jump back, and that outlasts its return and a restart.
        whole = self.south.chunks()
        self.south.write({FIRST: chunk(site.from_partner("message", n=1))})
        self.assertEqual("habit_broken", self.north.once())
        self.south.write(whole)
        self.north.start()
        self.assertEqual("habit_broken", self.north.once())
        self.assertEqual(("habit_broken", "numbers_back"), self.north.report("fetch"))

    def test_a_newer_format_counts_before_the_search_below_it_has_ended(self):
        site = self.north.site
        good = chunk(site.from_partner("message", n=1))
        self.south.write({FIRST: good, **chunks_from(2, [
            site.from_partner("message", n=n, v=2) for n in range(2, 210)])})
        self.north.once()
        self.assertEqual((("error", "unverified"), {1: 209}), (self.north.report("fetch"), self.north.seen()))
        self.north.once()
        self.assertEqual(209, self.north.server.requests.count("tip"))      # down to the one that it can use
        self.south.write({FIRST: good})
        self.north.start()
        self.assertEqual("habit_broken", self.north.once())

    def test_a_newer_format_outlasts_a_carrier_that_never_heard_the_answer(self):
        site, stream = self.north.site, self.north.site.stream(self.north.site.partner, 1)
        good, *newer = [site.from_partner("message", n=n, v=1 + (n > 1)) for n in (1, 2, 3)]
        for state, before in (("open", [good]), ("held", [good, newer[0]])):
            with self.subTest(state):
                self.north.start()
                self.south.write({FIRST: chunk(*before)})
                self.assertEqual("ok", self.north.once())
                stream["state"] = "open"
                self.south.write({FIRST: chunk(good, *newer)})
                with mock.patch.object(self.north.loop, "_offer", side_effect=lambda verb, offer: (
                        site.inbox.tip(site.room, *offer, pair=site.pair), stop())):    # the server saved, and the carrier dies
                    with self.assertRaises(Stopped):
                        self.north.once()
                self.north.start()
                self.assertEqual(({1: len(before)}, {"epoch": 1, "n": 3}), (self.north.seen(), stream["newer"]))
                stream["state"] = state
                self.south.write({FIRST: chunk(good, newer[0])})
                self.assertEqual("habit_broken", self.north.once())
                self.south.write({FIRST: chunk(good, *newer)})
                self.north.start()
                self.assertEqual("habit_broken", self.north.once())
                # The owner accepts a branch without them. That is no new stop.
                self.south.write({FIRST: chunk(good)})
                self.north.clear()
                self.assertEqual("ok", self.north.once())
                self.assertEqual("ok", self.north.once())
                stream.update(state="open", newer=None)
                self.north.loop.journal.save(excused=None)

    def test_more_lines_than_a_partner_writes_are_not_read(self):
        self.say(self.north, "waits")
        for data in (b"\n" * records.CHUNK_READ_MAX, b"x\n" * 101):
            with self.subTest(size=len(data)):
                self.south.write({FIRST: data})
                with mock.patch.object(carrier_chunks, "chunk_offers") as built:
                    self.assertEqual("too_large", self.north.once())
                built.assert_not_called()
                self.assertEqual(("too_large", "chunk"), self.north.report("fetch"))
                self.north.once(5)
                self.assertFalse({"tip", "in"} & set(self.north.server.requests))
                self.assertFalse(self.north.ref.exists())

    def test_a_branch_of_any_length_crosses_a_window_at_a_time(self):
        north, site, count = self.north, self.north.site, 100_500
        model = site.from_partner("message", n=7777777)

        def envelope(n):
            line = model.line.replace(b"7777777", b"%d" % n)
            return model._replace(n=n, line=line, mac=site.seal(model.origin, 1, line))
        self.rekey()
        fakes.confirm(site)
        hello = site.from_partner("hello", n=1, epoch=2, confirmed=True, prev_last=count)
        self.south.write({**chunks_from(1, [envelope(n) for n in range(1, count + 1)]),
                          carrier_chunks.chunk_path(2, 1): chunk(hello)})
        # All of it is unread, and a new epoch waits behind it.
        stream = site.stream(site.partner, 1)
        for taken in (198, 398):
            north.start()
            self.assertEqual("ok", north.once())
            self.assertEqual((taken, taken + 1), (len(site.messages), stream["need"]))
        self.assertEqual(({1: count, 2: 1}, 1), (north.seen(), site.epoch))
        # Nearly all of it is settled.
        stream["need"] = count
        self.assertEqual("ok", north.once())
        self.assertEqual((399, 2), (len(site.messages), site.epoch))
        # No clean-up is allowed, and the next message goes out all the same.
        self.say(north, "goes out")
        site.outbox.rewrite += 1
        north.at["force"] = refuse("force_refused", "rule")
        self.assertEqual("force_refused", north.once(5))
        self.assertEqual([1], north.numbers())
        self.assertEqual("ok", north.once(5))
        self.assertEqual([1, 2], north.numbers())
        carrier.Journal(self.south.state, site.pair).save(expected=self.south.ref.read_text())
        self.south.start()
        fakes.confirm(self.south.site)
        self.south.site.outbox.mark_published(self.south.site.room, (2, 1), None, pair=self.south.site.pair)
        self.assertEqual("ok", self.south.once())
        self.assertEqual(["goes out"], bodies(self.south.site))

    def test_an_empty_line_is_no_envelope(self):
        one, two = (self.north.site.from_partner("message", n=n) for n in (1, 2))
        self.south.write({FIRST: chunk(one) + b"\n" + chunk(two)})
        self.assertEqual("ok", self.north.once())
        self.assertEqual(2, len(self.north.site.messages))

    def test_half_a_line_is_dropped(self):
        one, two = (self.north.site.from_partner("message", n=n) for n in (1, 2))
        self.south.write({FIRST: chunk(one, two)[:-1]})
        self.north.once()
        self.assertEqual(1, len(self.north.site.messages))
        self.assertEqual("open", self.north.site.stream(self.north.site.partner, 1)["state"])

    def test_a_chunk_file_above_256_kib_is_not_read(self):
        self.south.write({FIRST: b"a" * (records.CHUNK_READ_MAX + 1)})
        self.assertEqual("too_large", self.north.once())
        self.assertEqual(("too_large", "chunk"), self.north.report("fetch"))
        self.assertNotIn("in", self.north.server.requests)

    def test_other_names_are_passed_over(self):
        offer = self.north.site.from_partner("message", n=1)
        self.south.write({name: chunk(offer) for name in (
            "0000000001.jsonl", "v1/0000000001.jsonl", "v1/1/1.jsonl", "v2/1/0000000001.jsonl",
            "v1/01/0000000001.jsonl", "v1/4294967296/0000000001.jsonl", "v1/1/0000000001.jsonl.txt", "v1/1/0000000000.jsonl")})
        self.assertEqual("ok", self.north.once())
        self.assertFalse({"tip", "in"} & set(self.north.server.requests))

    def test_full_ends_the_pass_and_settles_nothing(self):
        self.say(self.south, "one", "two")
        self.south.once()
        self.north.site.broken = True
        self.north.once()
        self.assertEqual(("error", "unverified"), self.north.report("fetch"))
        self.assertEqual({}, self.north.site.seen)
        self.north.site.broken = False
        self.north.once()
        self.assertEqual(["one", "two"], bodies(self.north.site))

    def test_full_after_a_good_tip_fails_the_pass(self):
        self.say(self.south, "one", "two")
        self.south.once()
        inbox = self.north.site.inbox
        with mock.patch.object(inbox, "take", return_value="full"):
            self.assertEqual("error", self.north.once())
        self.assertEqual(("error", "full"), self.north.report("fetch"))
        self.assertEqual(1, self.north.site.stream(self.north.site.partner, 1)["need"])
        # The branch is confirmed: our own messages go out while the inbox stays full, however long that is.
        self.say(self.north, "three")
        with mock.patch.object(inbox, "take", return_value="full"):
            for _ in range(6):
                self.north.once(5)
        self.assertEqual({"published"}, {row["state"] for row in self.north.site.outbox.rows})
        for _ in range(2):
            self.assertEqual("ok", self.north.once(20))
        self.assertEqual(["one", "two"], bodies(self.north.site))

    def test_before_a_partner_is_known_the_first_envelope_of_four_branches(self):
        site = self.north.site
        self.say(self.south, "one", "two")
        self.south.once()
        other = FolderCarrier(self.shared, self.root / "elsewhere", site.pair)
        for name in "456789":
            offer = site.from_partner("hello", n=1)
            other.push(name * 16, other.build(None, {FIRST: chunk(offer, offer)}), None, False)
        # The first by name is a bad one: it takes one of the four places and does not hide the others.
        other.push("0" * 16, other.build(None, {FIRST: b"a" * (records.CHUNK_READ_MAX + 1)}), None, False)
        site.partner, offered = None, []
        site.inbox.take = lambda room, origin, epoch, n, line, mac, *, pair: offered.append((origin, n)) or "origin"
        with mock.patch("random.sample", lambda names, count: names):
            self.north.once()
        self.assertEqual([(self.south.site.site, 1), ("4" * 16, 1), ("5" * 16, 1)], offered)
        self.assertEqual(("too_large", "chunk"), self.north.report("fetch"))
        self.assertNotIn("tip", self.north.server.requests)

    def test_no_number_of_other_branches_hides_the_partner(self):
        site = self.north.site
        other = FolderCarrier(self.shared, self.root / "elsewhere", site.pair)
        site.partner, offered = None, []
        site.inbox.take = lambda room, origin, epoch, n, line, mac, *, pair: offered.append(origin) or "origin"
        empty = other.build(None, {"note.txt": b"nothing for a carrier"})
        hello = other.build(None, {FIRST: chunk(site.from_partner("hello", n=1))})
        for before in (4, 11, 30):
            with self.subTest(before=before):
                for number in range(before):
                    other.push(f"{number:016x}", empty, None, False)
                last = "e" * 16
                other.push(last, hello, None, False)
                self.north.start()
                offered.clear()
                with mock.patch("random.sample", lambda names, count: names):
                    for turn in range(before // records.PIN_OFFERS + 1):
                        self.assertNotIn(last, offered)
                        # A branch that comes later takes its turn after those that wait.
                        late = f"f{turn:015x}"
                        other.push(late, empty, None, False)
                        self.assertEqual("ok", self.north.once())
                        (other.branches / late).unlink()        # gone while it waits
                self.assertIn(last, offered)
                for branch in other.branches.iterdir():
                    branch.unlink()

    def test_a_carrier_that_starts_for_each_pass_gets_to_every_branch(self):
        site, looked = self.north.site, set()
        other = FolderCarrier(self.shared, self.root / "elsewhere", site.pair)
        hello = other.build(None, {FIRST: chunk(site.from_partner("hello", n=1))})
        for name in "123456789":
            other.push(name * 16, hello, None, False)
        site.partner = None
        site.inbox.take = lambda room, origin, epoch, n, line, mac, *, pair: looked.add(origin) or "origin"
        with mock.patch("random.sample", random.Random(5).sample):
            for _ in range(20):
                self.north.start()
                self.north.once()
        self.assertEqual(9, len(looked))


class RewriteTests(CarrierCase):
    def everything(self):
        return b"".join(path.read_bytes() for path in self.shared.rglob("*") if path.is_file())

    def removed(self):
        self.say(self.north, "one", "a harbor secret", "three")
        self.north.once()
        self.assertIn(b"harbor", self.everything())
        self.north.site.retention.remove(2)

    def check(self):
        self.assertNotIn(b"harbor", self.everything())
        self.assertEqual(["message", "gone", "message"], [line["type"] for line in self.north.lines()[:3]])
        self.assertIsNone(self.north.site.need()["rewrite"])

    def test_the_branch_holds_no_text_of_a_removed_message(self):
        self.removed()
        self.north.once()
        self.check()
        self.assertIn("force", self.north.steps)
        self.south.once()
        self.assertEqual(["one", "three"], bodies(self.south.site))

    def test_also_with_a_stop_before_published(self):
        for step in ("force", "pushed"):
            with self.subTest(step=step):
                self.north.site.outbox.rewrite += 1
                if step == "force":
                    self.removed()
                self.north.crash(step)
                self.assertIsNotNone(self.north.site.need()["rewrite"])
                self.north.once()
                self.check()

    def test_a_removal_while_a_commit_is_built_starts_it_again(self):
        self.say(self.north, "one", "a harbor secret", "three")

        def remove():
            del self.north.at["built"]
            self.north.site.retention.remove(2)
        self.north.at["built"] = remove
        self.north.once()
        self.check()
        self.assertEqual(1, self.north.steps.count("pushed"))

    def test_removals_without_end_do_not_hold_the_pass(self):
        self.say(self.north, "one")

        def another():
            self.assertLess(self.north.steps.count("built"), 10)
            self.north.site.outbox.rewrite += 1
        self.north.at["built"] = another
        self.assertEqual("error", self.north.once())
        self.assertEqual(("error", "rewrites"), self.north.report("push"))
        self.assertEqual((3, False), (self.north.steps.count("built"), self.north.ref.exists()))
        self.north.at.clear()
        self.assertEqual("ok", self.north.once(5))
        self.assertEqual([1], self.north.numbers())

    def test_a_removal_after_a_stop_drops_the_waiting_commit(self):
        self.say(self.north, "one", "a harbor secret", "three")
        self.north.crash("push")
        self.north.site.retention.remove(2)
        self.north.once()
        self.check()

    def test_a_rewrite_starts_at_the_oldest_kept_number(self):
        self.say(self.north, *["line"] * 5)
        self.north.once()
        self.north.site.outbox.oldest = records.Position(1, 3)
        self.north.site.outbox.rewrite += 1
        self.north.once()
        self.assertEqual(["v1/1/0000000003.jsonl"], list(self.north.chunks()))
        self.assertEqual([3, 4, 5], self.north.numbers())

    def budget(self, rows, size=10 ** 9):
        """Pages of two envelopes, and a small budget for one pass."""
        self.addCleanup(mock.patch.stopall)
        for name, value in (("records.OUT_LIMIT", 2), ("PUSH_ENVELOPES", rows), ("PUSH_BYTES", size)):
            mock.patch(f"parlor_room.exchange.carrier.{name}", value).start()

    def test_a_long_outbox_goes_out_in_parts(self):
        """The first push, also when a rewrite waits already, and the ones that add to the branch."""
        for rows, size in ((5, 10 ** 9), (100, 5 * 400), (100, 1)):       # one envelope always goes
            with self.subTest(rows=rows, size=size):
                self.budget(rows, size)
                self.say(self.north, *["long " * 20] * 12)
                self.north.site.outbox.rewrite += 1
                sizes = []
                for _ in range(20):
                    before = len(self.north.numbers()) if self.north.ref.exists() else 0
                    asked = self.north.server.requests.count("out")
                    self.north.once(records.PUSH_EVERY_SECONDS)
                    self.assertLessEqual(self.north.server.requests.count("out") - asked, 5)
                    numbers = self.north.numbers()
                    self.assertEqual(list(range(1, len(numbers) + 1)), numbers)
                    sizes.append(len(numbers) - before)
                self.assertEqual(len(self.north.site.outbox.rows), len(numbers))
                self.assertLessEqual(max(sizes), 5)

    def test_the_builds_of_one_pass_share_the_budget(self):
        self.say(self.north, *["text"] * 4)
        self.north.once()
        before = self.north.ref.read_text()
        self.budget(6)
        self.north.site.outbox.rewrite += 1

        def removed():
            self.north.at.clear()
            self.north.site.outbox.rewrite += 1
        self.north.at["built"] = removed
        asked = self.north.server.requests.count("out")
        self.assertEqual("error", self.north.once(5))
        self.assertEqual((before, ("error", "rewrites")), (self.north.ref.read_text(), self.north.report("push")))
        self.assertLessEqual(self.north.server.requests.count("out") - asked, 4)
        # The repository refused nothing: the same rewrite goes out with the budget of the next pass.
        self.assertTrue(self.north.site.reports[-1]["rewrite_supported"])
        self.assertEqual("ok", self.north.once(5))
        self.assertIsNone(self.north.site.need()["rewrite"])

    def test_a_later_build_of_a_pass_gets_no_free_envelope(self):
        self.say(self.north, *["text"] * 12)
        self.budget(5)

        def removed():
            self.north.at.clear()
            self.north.site.outbox.rewrite += 1
        self.north.at["built"] = removed
        self.north.once(5)
        self.assertFalse(self.north.ref.exists())
        self.assertEqual("ok", self.north.once(5))
        self.assertEqual([1, 2, 3, 4, 5], self.north.numbers())

    def test_a_rewrite_over_the_budget_pushes_nothing(self):
        self.say(self.north, *["text"] * 6)
        self.north.once()
        before = self.north.ref.read_text()
        self.budget(5)
        self.say(self.north, "seven")
        self.north.site.outbox.rewrite += 1
        self.north.steps.clear()
        self.assertEqual("too_large", self.north.once(5))
        self.assertEqual((before, ("too_large", "rewrite")), (self.north.ref.read_text(), self.north.report("push")))
        self.assertNotIn("built", self.north.steps)
        self.assertFalse(self.north.site.reports[-1]["rewrite_supported"])
        asked = self.north.server.requests.count("out")
        self.north.once(records.PUSH_EVERY_SECONDS - 1)
        self.assertEqual(asked, self.north.server.requests.count("out"))
        # Chat goes on, and the rewrite still waits. The next one fits.
        self.north.start()
        self.assertEqual("ok", self.north.once())
        self.assertEqual([1, 2, 3, 4, 5, 6, 7], self.north.numbers())
        self.assertIsNotNone(self.north.site.need()["rewrite"])
        self.north.site.outbox.oldest = records.Position(1, 3)
        self.north.site.outbox.rewrite += 1
        self.assertEqual("ok", self.north.once())
        self.assertEqual([3, 4, 5, 6, 7], self.north.numbers())
        self.assertIsNone(self.north.site.need()["rewrite"])

    def lost(self, gone, count):
        """The journal is lost, and with `gone` the branch too. The owner cleared the stop."""
        self.say(self.north, *["text"] * count)
        self.north.once()
        if gone:
            self.north.ref.unlink()
        (self.north.state / f"{self.north.site.pair}.json").unlink()
        self.north.start()
        self.assertEqual("habit_broken", self.north.once())
        self.north.clear()
        self.north.steps.clear()

    def test_a_branch_that_has_to_be_whole_is_built_in_parts_and_pushed_once(self):
        for gone, rows, size in ((False, 5, 10 ** 9), (True, 5, 10 ** 9), (False, 100, 1500), (True, 100, 1500)):
            with self.subTest(gone=gone, rows=rows):
                self.setUp()
                self.lost(gone, 13)
                self.budget(rows, size)
                self.assertEqual("ok", self.north.once())
                self.assertEqual(["fetch", "built", "push" if gone else "force", "pushed"], self.north.steps)
                self.assertEqual((list(range(1, 14)), [FIRST]), (self.north.numbers(), list(self.north.chunks())))
                self.assertIsNone(self.north.site.need()["rewrite"])
                self.assertIsNone(self.north.journal()["rebuild"])
                self.say(self.north, "next")
                self.assertEqual("ok", self.north.once())
                self.assertEqual("push", self.north.steps[-2])
                self.assertEqual(list(range(1, 15)), self.north.numbers())

    def test_a_part_that_names_an_earlier_end_ends_the_pass(self):
        """The parts together reach the end that the first one named, or the push would drop what is behind."""
        for gone in (False, True):
            for end, kept in ((10, 5), (5, 0)):
                with self.subTest(gone=gone, end=end):
                    self.setUp()
                    self.lost(gone, 13)
                    self.budget(5)
                    answer = self.north.server.answer

                    def shorter(raw):
                        request, reply = json.loads(raw), answer(raw)
                        if request["type"] == "out" and request["after"]["n"] >= 5:
                            files = [row for row in reply["files"] if row["n"] <= end]
                            reply = {"files": files, "more": len(files) == 2 and files[-1]["n"] < end,
                                     "through": {"epoch": 1, "n": end} if kept else None}
                        return reply
                    self.north.server.answer = shorter
                    self.assertEqual("no_server", self.north.once())
                    self.assertNotIn("built", self.north.steps)
                    self.north.server.answer = answer
                    self.assertEqual("ok", self.north.once())
                    self.assertEqual(list(range(1, 14)), self.north.numbers())

    def test_a_rewrite_that_ends_before_the_newest_published_one_ends_the_pass(self):
        """Only the first page names a short end. The rows behind it are on the branch, and no push may drop them."""
        for gone, lost, rows in ((False, True, 2), (True, True, 2), (False, False, 10)):
            with self.subTest(gone=gone, lost=lost):
                mock.patch.stopall()        # the budget of the case before
                self.setUp()
                if lost:
                    self.lost(gone, 4)
                else:
                    self.say(self.north, *["text"] * 4)
                    self.north.once()
                    self.north.site.outbox.rewrite += 1
                    self.north.steps.clear()
                self.budget(rows)
                before = self.north.ref.read_text() if self.north.ref.exists() else None
                published = self.north.server.requests.count("published")
                answer = self.north.server.answer

                def short(raw):
                    request, reply = json.loads(raw), answer(raw)
                    if request["type"] == "out" and request["after"]["n"] == 0:
                        reply["through"] = {"epoch": 1, "n": 3}
                    return reply
                self.north.server.answer = short
                self.assertEqual("no_server", self.north.once())
                self.assertEqual(before, self.north.ref.read_text() if self.north.ref.exists() else None)
                self.assertFalse({"built", "push", "force"} & set(self.north.steps))
                self.assertEqual(published, self.north.server.requests.count("published"))
                self.assertIsNone(self.north.journal()["stopped"])
                self.north.server.answer = answer
                self.north.steps.clear()
                self.assertEqual("ok", self.north.once())
                self.assertEqual(published + 1, self.north.server.requests.count("published"))
                self.assertIsNone(self.north.site.need()["rewrite"])
                self.assertEqual((1, [1, 2, 3, 4]),
                                 (self.north.steps.count("push" if gone else "force"), self.north.numbers()))
                self.assertEqual(records.Position(1, 4), self.north.site.outbox.published)

    def test_a_page_that_leaves_the_epoch_before_the_end_ends_the_pass(self):
        self.say(self.north, *["text"] * 13)
        answer = self.north.server.answer

        def leaves(raw):
            reply = answer(raw)
            if json.loads(raw)["type"] == "out":
                reply["files"] = [row if row["n"] < 9 else {**row, "epoch": 2, "n": row["n"] - 8}
                                  for row in reply["files"]]
            return reply
        self.north.server.answer = leaves
        self.assertEqual("no_server", self.north.once())
        self.assertFalse(self.north.ref.exists())
        self.north.server.answer = answer
        self.assertEqual("ok", self.north.once())
        self.assertEqual(list(range(1, 14)), self.north.numbers())

    def test_the_parts_of_a_branch_keep_the_chunk_files_of_one_build(self):
        self.say(self.north, *["text"] * 120)
        self.rekey()
        self.say(self.north, *["text"] * 30)
        self.north.once()
        before = self.north.chunks()
        self.lost(False, 0)
        self.budget(44)
        self.assertEqual("ok", self.north.once())
        self.assertEqual((before, 1), (self.north.chunks(), self.north.steps.count("force")))

    def test_above_the_parts_it_says_too_large_and_does_not_stop(self):
        for gone in (False, True):
            with self.subTest(gone=gone):
                self.setUp()
                self.lost(gone, 13)
                self.budget(3)
                before = self.north.ref.read_text() if not gone else None
                self.say(self.south, "from the partner")
                self.south.once()
                self.assertEqual("too_large", self.north.once())
                self.assertEqual(("too_large", "rewrite"), self.north.report("push"))
                self.assertEqual("ok", self.north.report("fetch")[0])
                self.assertEqual(["from the partner"], bodies(self.north.site))
                self.assertIsNone(self.north.journal()["stopped"])
                self.assertEqual(before, self.north.ref.read_text() if self.north.ref.exists() else None)
                self.assertNotIn("built", self.north.steps)
                # So much is not read on every pass, and the fetches go on.
                asked = self.north.server.requests.count("out")
                for _ in range(records.FETCH_QUIET_SECONDS // 20):
                    self.north.once(20)
                self.assertEqual(asked, self.north.server.requests.count("out"))
                self.assertGreater(self.north.steps.count("fetch"), 1)
                self.assertEqual("too_large", self.north.once())
                # A clean-up makes it fit.
                self.north.site.outbox.oldest = records.Position(1, 3)
                self.north.site.outbox.rewrite += 1
                self.assertEqual("ok", self.north.once())
                self.assertEqual(list(range(3, 14)), self.north.numbers())

    def test_a_refused_forced_push_keeps_chat_going(self):
        self.removed()

        def rule():
            self.assertEqual(1, self.north.steps.count("force"), "tried again")
            raise carrier.CarrierError("force_refused", "rule")
        self.north.at["force"] = rule
        self.say(self.north, "four")
        self.north.once()
        self.assertEqual(("force_refused", "rule"), self.north.report("push"))
        self.assertFalse(self.north.site.reports[-1]["rewrite_supported"])
        # The other way of pushing keeps the five seconds too.
        self.north.once(records.PUSH_EVERY_SECONDS - 1)
        self.assertNotIn("push", self.north.steps[self.north.steps.index("force"):])
        self.north.once(1)
        self.assertEqual([1, 2, 3, 4], self.north.numbers())
        self.assertIsNotNone(self.north.site.need()["rewrite"])
        # It is not tried again for this rewrite, after a restart too.
        self.north.start()
        self.say(self.north, "five")
        self.north.once()
        self.assertNotIn("force", self.north.steps)
        self.assertFalse(self.north.site.reports[-1]["rewrite_supported"])
        # The next rewrite tries, and this time the repository lets it.
        self.north.site.outbox.rewrite += 1
        self.north.once()
        self.check()
        self.assertTrue(self.north.site.reports[-1]["rewrite_supported"])


if __name__ == "__main__":
    unittest.main()
