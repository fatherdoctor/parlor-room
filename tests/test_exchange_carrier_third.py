"""Pass, timing, chunk and habit tests of `tests/test_exchange_carrier.py`, split to stay within the line limit."""

import io
import json
import shutil
import subprocess
import unittest
from unittest import mock

import exchange_fakes as fakes
from parlor_room.exchange import carrier_chunks, carrier_journal, records
from test_exchange_carrier import FIRST, CarrierCase, Ending, Stopped, bodies, chunk, chunks_from, refuse, stop


class PassTests(CarrierCase):
    def test_messages_cross_both_ways(self):
        self.say(self.north, "one", "two")
        self.say(self.south, "three")
        for house in (self.north, self.south, self.north):
            self.assertEqual("ok", house.once())
        self.assertEqual(["one", "two"], bodies(self.south.site))
        self.assertEqual(["three"], bodies(self.north.site))
        self.assertEqual({"published"}, {row["state"] for row in self.north.site.outbox.rows})
        self.assertEqual(("ok", None), self.north.report("push"))

    def test_tip_comes_before_in(self):
        self.say(self.south, "one", "two", "three")
        self.south.once()
        self.north.once()
        self.assertEqual(["need", "tip", "in", "in", "in"], self.north.server.requests[:5])
        self.assertEqual({1: 3}, self.north.seen())

    def test_short_reads_and_lost_answers_repeat_nothing(self):
        self.south.server.piece = 7
        self.say(self.north, "one", "two")
        self.north.once()
        for lost in range(1, 6):
            self.south.server.lose = 0
            answer, count = self.south.server.answer, iter(range(1, 100))

            def nth(raw, answer=answer, count=count, lost=lost):
                if next(count) == lost:
                    self.south.server.lose = 1
                return answer(raw)
            self.south.server.answer = nth
            self.south.once()
            self.south.server.answer = answer
        self.south.once()
        self.assertEqual(["one", "two"], bodies(self.south.site))

    def test_no_server_moves_nothing(self):
        self.say(self.north, "one")
        self.north.server.stop()
        self.assertEqual("no_server", self.north.once())
        self.assertEqual([], self.north.steps)
        self.north.server.start()
        self.north.once()
        self.assertEqual([1], self.north.numbers())

    def test_a_busy_server_is_asked_again_on_the_next_pass(self):
        with fakes.Caller(self.north.server.path) as other:
            other.ask({"type": "need"})
            self.assertEqual("no_server", self.north.once())
        self.assertEqual("ok", self.north.once())

    def test_unknown_api_stops_cleanly(self):
        self.say(self.north, "one")
        self.north.site.api = 2
        self.assertEqual("unsupported_api", self.north.loop.run(Ending(1)))
        self.assertEqual((["need"], []), (self.north.server.requests, self.north.steps))

    def test_a_bad_answer_is_a_failed_pass_and_the_next_one_goes_on(self):
        site, answer = self.north.site, self.north.server.answer
        self.say(self.north, "one", "two", "three")
        stream = site.need()["streams"][0]
        cases = [("need", {"api": api}) for api in (True, None, "1")]
        cases += [("need", {"repository": text}) for text in ("\ud800", "a\0b")]
        cases += [("need", {"streams": [{**stream, **change}]}) for change in (
            {"state": "other"}, {"epoch": records.MAX_EPOCH + 1}, {"newer": 3}, {"newer": {"epoch": 2, "n": 1}}, {"newer": {"epoch": 1}})]
        page = site.outbox.page(site.room, (1, 0), 50, pair=site.pair)
        one, two, three = page["files"]
        cases += [("out", {"files": files}) for files in ([], [one], [two, three],
            [one, three], [one, one], [one, {**two, "epoch": 2}], [one, {**two, "epoch": 3, "n": 1}])]
        cases += [("in", {"verdict": word}) for word in ("other", None, ["taken"])]
        for verb, change in cases:
            with self.subTest(verb=verb, change=str(change)[:60]):
                self.north.server.answer = lambda raw, verb=verb, change=change: (
                    answer(raw) if json.loads(raw)["type"] != verb
                    else change if verb == "in" else {**answer(raw), **change})
                if verb == "in":
                    self.south.write({FIRST: chunk(site.from_partner("message", n=1))})
                self.assertEqual("no_server", self.north.once())
                self.assertFalse(self.north.ref.exists())
                self.north.start()
                self.assertEqual("stopped", self.north.loop.run(Ending(1)))
        self.north.server.answer = answer
        self.assertEqual("ok", self.north.once())
        self.assertEqual(([1, 2, 3], 1), (self.north.numbers(), len(site.messages)))

    def test_no_error_of_the_carrier_ends_the_loop(self):
        make, good = self.north.make, self.north.site.repository

        def strict(repository, *args):
            if repository != good:
                raise ValueError(f"{repository} is no address")
            return make(repository, *args)
        self.north.loop.make = strict
        self.say(self.north, "one")
        with mock.patch("sys.stderr", io.StringIO()) as told:
            self.north.site.repository = "ftp://repository.invalid/x"
            self.assertEqual(["error"] * 2, [self.north.once() for _ in range(2)])
            self.assertEqual("stopped", self.north.loop.run(Ending(2)))
            self.assertEqual("The carrier cannot start: error (ValueError)\n", told.getvalue())
            self.north.site.repository = good
            self.assertEqual("ok", self.north.once())
            self.assertEqual([1], self.north.numbers())
            for step, name in (("fetch", "fetch"), ("built", "push"), ("push", "push")):
                for error in (ValueError, RuntimeError, OSError, subprocess.SubprocessError):
                    with self.subTest(step=step, error=error.__name__):
                        def fail(error=error):
                            trouble = error("/invented/path")
                            trouble.result = trouble.detail = "/invented/path"
                            raise trouble
                        self.north.at[step] = fail
                        self.say(self.north, "next")
                        self.assertEqual("error", self.north.once())
                        self.assertEqual(("error", "local"), self.north.report(name))
                        self.north.at.clear()
                        self.assertEqual("ok", self.north.once())
                        self.assertEqual("published", self.north.site.outbox.rows[-1]["state"])
        self.assertNotIn("invented", told.getvalue())

    def test_run_goes_on_until_it_is_stopped(self):
        ending = Ending(3)
        self.assertEqual("stopped", self.north.loop.run(ending))
        self.assertEqual([records.PUSH_EVERY_SECONDS] * 3, ending.waits)

    def test_a_cut_stops_every_operation(self):
        self.say(self.north, "one")
        self.north.site.state = "cut"
        self.assertEqual("cut", self.north.once())
        self.assertEqual([], self.north.steps)
        self.north.site.state = "confirmed"
        # The cut comes after the commit was built: the check right before the push sees it.
        self.north.at["built"] = lambda: setattr(self.north.site, "state", "cut")
        self.north.once()
        self.assertEqual(["fetch", "built"], self.north.steps)
        self.assertFalse(self.north.ref.exists())

    def test_a_failed_fetch_ends_the_pass_with_its_word(self):
        self.say(self.north, "one")
        for word in ("timeout", "too_large", "refused"):
            self.north.at["fetch"] = refuse(word, "pack")
            self.assertEqual(word, self.north.once())
            self.assertEqual((word, "pack"), self.north.report("fetch"))
            self.north.once(5)      # no fetch is due, and the branch may be anything: nothing is built
        self.assertEqual({"fetch"}, set(self.north.steps))
        self.north.at.clear()
        shutil.rmtree(self.shared)
        self.assertEqual("no_remote", self.north.once())
        self.assertFalse((self.north.state / f"{self.north.site.pair}.json").exists())

    def test_a_failed_fetch_ends_what_an_earlier_one_allowed(self):
        self.assertEqual("ok", self.north.once())
        self.say(self.north, "one")
        self.north.at["fetch"] = refuse("too_large")
        self.assertEqual("too_large", self.north.once())
        for _ in range(3):
            self.north.once(5)
        self.assertEqual({"fetch"}, set(self.north.steps))
        self.north.at.clear()
        self.assertEqual("ok", self.north.once(5))
        self.assertEqual([1], self.north.numbers())

    def test_a_server_that_names_no_epoch_is_reported(self):
        self.say(self.south, "one")
        self.south.once()
        real = self.north.site.need
        self.north.site.need = lambda: {**real(), "streams": []}
        self.north.once()
        self.assertEqual(("error", "no_stream"), self.north.report("fetch"))

    def test_a_report_is_what_the_socket_takes(self):
        self.north.site.now += 0.75                 # a clock with parts of a second
        for detail, said in ((None, None), ("disk_full", "disk_full"), ("no-route", None), ("a" * 32, "a" * 32),
                             ("a" * 33, None), ("Two words", None), ("", None), (7, None),
                             ("/srv/invented/path: no such file", None)):
            with self.subTest(detail=detail):
                self.north.at["fetch"] = refuse("invented", detail)
                self.north.once()
                self.assertEqual(("error", said), self.north.report("fetch"))
                self.assertIs(int, type(self.north.site.reports[-1]["fetch"]["at"]))
        self.north.write({"note.txt": b"not ours"})
        self.north.at.clear()
        self.assertEqual("habit_broken", self.north.once())
        self.assertIs(int, type(self.north.site.reports[-1]["fetch"]["at"]))

    def test_the_largest_envelopes_cross_one_page_each(self):
        for text in ("one", "two", "three"):
            row = self.north.site.outbox.add("message", body=text, x={"pad": ""})
            pad = "a" * (records.MAX_LINE - len(row["line"]))
            self.north.site.outbox.rows.pop()
            row = self.north.site.outbox.add("message", body=text, x={"pad": pad})
            self.assertEqual(records.MAX_LINE, len(row["line"]))
        self.north.once()
        self.assertEqual(3, self.north.server.requests.count("out"))
        self.south.once()
        self.assertEqual(["one", "two", "three"], bodies(self.south.site))

    def test_unavailable_ends_the_pass_and_the_next_one_goes_on(self):
        self.say(self.north, "one")
        self.say(self.south, "two")
        self.south.once()
        answer = self.north.server.answer
        for verb in ("need", "tip", "in", "out", "published"):
            with self.subTest(verb=verb):
                self.north.server.answer = lambda raw, verb=verb: (
                    {"error": "unavailable"} if json.loads(raw)["type"] == verb else answer(raw))
                self.assertEqual("no_server", self.north.once())
        self.north.server.answer = answer
        self.assertEqual("ok", self.north.once())
        self.assertEqual([1], self.north.numbers())
        self.assertEqual(["two"], bodies(self.north.site))


class TimeTests(CarrierCase):
    def fetches(self, house, seconds):
        """The seconds, from now, at which the house fetched, with one pass each second."""
        found = []
        for second in range(1, seconds + 1):
            before = house.steps.count("fetch")
            house.once(1)
            if house.steps.count("fetch") > before:
                found.append(second)
        return found

    def test_fetch_times(self):
        self.north.once(0)
        self.assertEqual([300, 600], self.fetches(self.north, 610))
        # A message goes out: every 20 seconds for five minutes, then every 300 again.
        self.say(self.north, "one")
        found = self.fetches(self.north, 900)
        self.assertEqual([10 + 20 * step for step in range(15)], found[:15])
        self.assertEqual([590, 890], found[15:])

    def test_a_message_that_arrives_makes_the_fetches_come_sooner(self):
        self.north.once(0)
        self.say(self.south, "one")
        self.south.once()
        self.assertEqual([300, 320, 340], self.fetches(self.north, 350))

    def test_push_at_most_every_five_seconds(self):
        self.north.once(0)
        pushed = []
        for second in range(1, 21):
            self.say(self.north, "line")
            before = self.north.steps.count("push")
            self.north.once(1)
            if self.north.steps.count("push") > before:
                pushed.append(second)
        self.assertEqual([1, 6, 11, 16], pushed)

    def test_one_pass_hands_in_200_envelopes_or_4_mib(self):
        self.say(self.south, *["line"] * 450)
        self.south.once()
        for want, offers in ((199, 200), (399, 200), (450, 51)):       # one `tip` goes first, once
            self.north.once()
            self.assertEqual((want, offers), (len(self.north.site.messages), len(self.north.offers)))

    def test_the_bytes_of_one_pass(self):
        offers = [self.north.site.from_partner("message", n=n, size=90_000) for n in range(1, 61)]
        self.south.write({carrier_chunks.chunk_path(1, offer.n): chunk(offer) for offer in offers})
        self.north.once()
        self.assertEqual(records.PASS_BYTES // 90_000 - 1, len(self.north.site.messages))
        self.assertEqual(records.PASS_BYTES // 90_000 * 90_000, sum(self.north.offers))
        self.north.once()
        self.assertEqual(60, len(self.north.site.messages))


class ChunkTests(CarrierCase):
    def test_a_new_file_after_100_envelopes(self):
        self.say(self.north, *["line"] * 99)
        self.north.once()
        self.say(self.north, *["line"] * 102)
        self.north.once()
        chunks = self.north.chunks()
        self.assertEqual([FIRST, "v1/1/0000000101.jsonl", "v1/1/0000000201.jsonl"], list(chunks))
        self.assertEqual([100, 100, 1], [data.count(b"\n") for data in chunks.values()])
        self.assertEqual(list(range(1, 202)), self.north.numbers())
        self.assertEqual(["fetch", "built", "push", "pushed"], self.north.steps[-4:])

    def test_a_new_file_at_64_kib(self):
        def envelope(n, size):
            return (1, n, b"x" * (size - records.MAC_HEX - 2), "0" * records.MAC_HEX)
        half = records.CHUNK_BYTES // 2
        full = carrier_chunks.chunk_files([envelope(1, half), envelope(2, half), envelope(3, 100)])
        self.assertEqual([records.CHUNK_BYTES, 100], [len(data) for data in full.values()])
        over = carrier_chunks.chunk_files([envelope(1, half), envelope(2, half + 1)])
        self.assertEqual([FIRST, "v1/1/0000000002.jsonl"], list(over))

    def test_a_90_kib_message_has_its_own_file(self):
        self.say(self.north, "before")
        self.north.site.outbox.add("message", body="large", x={"pad": "a" * 90 * 1024})
        self.say(self.north, "after")
        self.north.once()
        self.assertEqual([1, 1, 1], [data.count(b"\n") for data in self.north.chunks().values()])
        self.south.once()
        self.assertEqual(["before", "large", "after"], bodies(self.south.site))

    def test_a_new_epoch_has_its_own_folder(self):
        lines = [(1, 9, b"a", "0" * 64), (2, 1, b"b", "0" * 64)]
        self.assertEqual(["v1/1/0000000009.jsonl", "v1/2/0000000001.jsonl"], list(carrier_chunks.chunk_files(lines)))

    def test_nothing_is_added_after_half_a_line(self):
        files = carrier_chunks.chunk_files([(1, 2, b"b", "0" * 64)], FIRST, b"half")
        self.assertEqual(["v1/1/0000000002.jsonl"], list(files))


class HabitTests(CarrierCase):
    """An unexpected commit on the own branch, or partner numbers that jump back, stop the carrier."""

    def test_an_unexpected_commit_on_the_own_branch(self):
        self.say(self.north, "one")
        self.north.once()
        self.north.write({"note.txt": b"not ours"})
        self.say(self.north, "two")
        self.assertEqual("habit_broken", self.north.once())
        self.assertEqual(("habit_broken", "own_branch"), self.north.report("fetch"))

    def test_a_strange_commit_that_was_seen_once_is_never_forgotten(self):
        """It is there, the transfer fails, it is taken back, and the carrier starts again."""
        self.say(self.north, "one")
        self.north.once()
        own = self.north.ref.read_text()
        self.north.write({"note.txt": b"not ours"})
        self.north.at["transfer"] = refuse("timeout")
        self.assertEqual("habit_broken", self.north.once())
        self.north.ref.write_text(own)
        self.say(self.north, "two")
        self.north.start()
        for _ in range(3):
            self.assertEqual("habit_broken", self.north.once())
        self.assertEqual([], self.north.steps)

    def test_a_commit_that_appears_between_fetch_and_push(self):
        self.say(self.north, "one")
        self.north.once()
        self.say(self.north, "two")
        self.north.at["built"] = lambda: self.north.write({"note.txt": b"not ours"})
        self.assertEqual("habit_broken", self.north.once())
        self.assertEqual({}, self.north.chunks())

    def back(self, files):
        """North has seen five numbers of South. Then South's branch holds only `files`."""
        self.offers = [self.north.site.from_partner("message", n=n) for n in range(1, 6)]
        self.south.write({FIRST: chunk(*self.offers)})
        self.assertEqual("ok", self.north.once())
        self.south.write(files(self.offers))
        return self.north.once()

    def test_the_partners_numbers_jump_back(self):
        self.assertEqual("habit_broken", self.back(lambda offers: {FIRST: chunk(*offers[:4])}))
        self.assertEqual(("habit_broken", "numbers_back"), self.north.report("fetch"))

    def test_an_empty_or_removed_partner_branch_is_a_jump_back(self):
        self.assertEqual("habit_broken", self.back(lambda offers: {}))
        self.north.clear()
        self.south.ref.unlink()
        self.assertEqual("ok", self.north.once())
        self.assertIsNone(self.north.journal()["seen"])

    def test_a_removed_partner_branch_stops(self):
        self.say(self.south, "one")
        self.south.once()
        self.north.once()
        self.south.ref.unlink()
        self.assertEqual("habit_broken", self.north.once())

    def test_no_number_of_forged_lines_hides_the_jump(self):
        def files(offers):
            self.say(self.north, "waits")
            return {FIRST: chunk(*offers[:3]), **chunks_from(900, self.forged(250))}
        self.assertEqual("error", self.back(files))
        self.assertEqual(("error", "unverified"), self.north.report("fetch"))
        for _ in range(3):
            self.north.once(5)      # no fetch is due: nothing goes out meanwhile
        self.assertFalse(self.north.ref.exists())
        self.assertEqual("habit_broken", self.north.once(20))
        self.assertEqual(("habit_broken", "numbers_back"), self.north.report("fetch"))
        self.assertFalse(self.north.ref.exists())

    def test_when_only_forged_lines_are_left_it_stops(self):
        self.assertEqual("habit_broken", self.back(lambda offers: {FIRST: chunk(*self.forged(9))}))

    def long_absence(self):
        """The border of a server that settles as `late` what is far below the newest number that it knows."""
        site = self.north.site
        stream = site.stream(site.partner, 1)
        site.border.allow = lambda tx, payload: ("late" if stream["newest_verified"] - stream["need"]
                                                 > site.border.settings["long_absence"] else None)
        return site, stream

    def test_a_replay_in_a_later_file_is_not_the_newest_number(self):
        site, stream = self.long_absence()
        good = [site.from_partner("message", n=n) for n in range(1, 521)]
        self.south.write({**chunks_from(1, good),
                          carrier_chunks.chunk_path(1, 521): chunk(good[1], site.from_partner("message", n=521, v=2))})
        self.north.once()
        self.assertEqual({1: 521}, self.north.seen())       # signed, but not a number that the server can use
        self.assertEqual((520, {"late": 19}), (stream["newest_verified"], site.border.counts))

    def test_a_number_beyond_the_end_of_an_epoch_hides_nothing(self):
        site, stream = self.long_absence()
        good = [site.from_partner("message", n=n) for n in range(1, 521)]
        site.closed[1], site.partner_epoch = {"last": 520, "distrust": False}, 2
        beyond = site.from_partner("message", n=521, epoch=1)._replace(mac="0" * 64)
        self.south.write(chunks_from(1, good + [beyond]))
        for _ in range(4):
            self.north.once()
        self.assertEqual((520, {"late": 19}), (stream["newest_verified"], site.border.counts))
        self.assertEqual((521, 501), (stream["need"], len(site.messages)))

    def test_a_hold_does_not_hide_the_jump(self):
        site, forged = self.north.site, self.forged(1)

        def files(offers):
            site.stream(site.partner, 1).update(state="held", held_why="fork", held_n=5)
            self.say(self.north, "waits")
            return {FIRST: chunk(*offers[:4], *forged)}
        self.assertEqual("habit_broken", self.back(files))
        self.assertEqual(("habit_broken", "numbers_back"), self.north.report("fetch"))
        self.assertFalse(self.north.ref.exists())

    def test_more_epochs_than_one_pass_can_ask_about(self):
        site, count = self.north.site, 205
        site.partner_epoch = count
        for epoch in range(1, count + 1):
            site.stream(site.partner, epoch)
            if epoch < count:
                site.closed[epoch] = {"last": 2, "distrust": False}
        self.south.write({carrier_chunks.chunk_path(epoch, 1): chunk(*(site.from_partner("message", n=n, epoch=epoch)
                                                               for n in (1, 2))) for epoch in range(1, count + 1)})
        taken = []
        for _ in range(4):
            self.north.once()
            taken.append(len(site.messages))
        self.assertEqual([0, 195, 395, 410], taken)

    def test_epochs_that_a_stranger_invents_cost_nothing(self):
        site = self.north.site
        self.south.write({FIRST: chunk(*(site.from_partner("message", n=n) for n in (1, 2))),
                          **{carrier_chunks.chunk_path(epoch, 1): b"invented\n" for epoch in range(2, 300)}})
        self.assertEqual("ok", self.north.once())
        self.assertEqual((2, 3), (len(site.messages), len(self.north.offers)))

    def test_no_backlog_before_the_newest_number_is_known(self):
        site, stream = self.long_absence()
        good = [site.from_partner("message", n=n, body=str(n)) for n in range(1, 521)]
        self.south.write({**chunks_from(1, good), **chunks_from(900, self.forged(210))})
        self.north.once()
        self.assertEqual((0, {}), (stream["newest_verified"], site.seen))
        # A new commit of the partner does not start the search again.
        good.append(site.from_partner("message", n=521, body="521"))
        self.south.write({**self.south.chunks(), carrier_chunks.chunk_path(1, 501): chunk(*good[500:])})
        self.north.once()
        self.assertEqual(521, stream["newest_verified"])
        self.assertEqual({"late": 20}, site.border.counts)
        self.assertEqual("21", bodies(site)[0])
        # What was refused once is not asked again: of 210 forged lines, one is offered, and is a gap.
        for _ in range(3):
            self.north.once()
        self.assertEqual(1, len(self.north.offers))

    def test_what_tip_said_is_kept_only_for_lines_that_are_there(self):
        site = self.north.site
        good = [site.from_partner("message", n=n) for n in (1, 2)]
        for turn in range(4):
            forged = [offer._replace(mac=f"{turn:064x}") for offer in self.forged(450)]
            self.south.write({FIRST: chunk(*good), **chunks_from(900, forged)})
            self.north.once()
            self.assertEqual(("error", "unverified"), self.north.report("fetch"))
            self.assertLessEqual(len(self.north.loop.tipped), 200)
        # The same branch for longer: each pass goes on where the one before ended. A copy costs nothing.
        self.south.write({FIRST: chunk(*good), **chunks_from(900, forged), **chunks_from(5000, forged[-1:] * 250)})
        for _ in range(2):
            self.assertEqual({}, site.seen)
            self.north.once()
        self.assertEqual(({1: 2}, 2), (self.north.seen(), len(site.messages)))
        site.stream(site.partner, 1)["state"], site.partner_epoch = "closed", 2
        self.north.once()
        self.assertEqual({}, self.north.loop.tipped)

    def test_a_restart_that_lost_the_answer_to_tip_still_sees_the_jump(self):
        self.say(self.south, "one", "two", "three")
        self.south.once()
        branch, answer = self.south.chunks(), self.north.server.answer

        def lost(raw):
            if json.loads(raw)["type"] == "tip":
                self.north.server.lose = 1
            return answer(raw)
        self.north.server.answer = lost
        self.assertEqual("no_server", self.north.once())
        self.north.server.answer = answer
        self.assertIsNone(self.north.journal()["seen"])
        self.south.write({FIRST: b"".join(branch[FIRST].splitlines(True)[:2])})
        self.north.start()
        self.assertEqual("habit_broken", self.north.once())
        # The owner accepts the branch as it is. The server still has the higher number, and that is no new stop.
        self.north.clear()
        self.assertEqual("ok", self.north.once())
        self.north.start()
        self.assertEqual("ok", self.north.once())
        self.assertEqual({1: 2}, self.north.seen())
        self.south.write({FIRST: branch[FIRST].splitlines(True)[0]})
        self.assertEqual("habit_broken", self.north.once())

    def test_a_cleared_stop_is_not_over_until_the_branch_is_whole(self):
        self.say(self.north, "one", "two")
        self.north.once()
        self.north.write({"note.txt": b"not ours"})
        self.north.once()
        self.say(self.north, "three")
        self.north.clear()
        self.north.at["force"] = stop       # the need of a rebuild outlasts a restart
        with self.assertRaises(Stopped):
            self.north.once()
        self.north.start()
        self.north.at["force"] = refuse("force_refused", "rule")
        for _ in range(3):
            self.assertEqual("habit_broken", self.north.once())
            self.assertEqual(("habit_broken", "rebuild_refused"), self.north.report("push"))
        self.assertEqual("queued", self.north.site.outbox.rows[-1]["state"])
        self.assertNotIn("push", self.north.steps)
        self.north.at.clear()
        self.north.clear()
        self.assertEqual("ok", self.north.once())
        self.assertEqual([1, 2, 3], self.north.numbers())
        # Whole again: a later refusal is the ordinary one.
        self.north.site.outbox.rewrite += 1
        self.north.at["force"] = refuse("force_refused", "rule")
        self.assertEqual("force_refused", self.north.once())

    def test_a_stop_of_the_partners_branch_needs_no_rebuild_of_the_own_one(self):
        self.say(self.north, "one")
        self.assertEqual("habit_broken", self.back(lambda offers: {FIRST: chunk(*offers[:4])}))
        self.north.clear()
        self.north.at["force"] = refuse("force_refused", "rule")
        self.say(self.north, "two")
        self.assertEqual("force_refused", self.north.once())
        self.assertEqual("ok", self.north.once())
        self.assertEqual([1, 2], self.north.numbers())

    def test_a_held_stream_stops_neither_chat_nor_the_check_of_the_numbers(self):
        self.say(self.south, "one", "two", "three")
        self.south.once()
        self.north.once()
        site = self.north.site
        site.stream(site.partner, 1).update(state="held", held_why="fork", held_n=3)
        self.say(self.north, "goes out")
        self.assertEqual("ok", self.north.once())
        self.assertEqual([1], self.north.numbers())
        self.south.write({FIRST: self.south.chunks()[FIRST].splitlines(True)[0]})
        self.assertEqual("habit_broken", self.north.once())

    def test_an_epoch_that_the_server_does_not_name_hides_no_jump(self):
        invented = {"v1/2/0000000001.jsonl": b"invented\n"}
        self.say(self.north, "waits")
        self.south.write({FIRST: chunk(self.north.site.from_partner("message", n=1))})
        self.assertEqual("habit_broken", self.back(lambda offers: invented))
        self.south.write({FIRST: chunk(*self.offers)})
        self.north.start()
        self.assertEqual("habit_broken", self.north.once())

    def test_a_forged_high_number_does_not_hide_the_jump(self):
        def files(offers):
            forged = self.north.site.from_partner("message", n=900)._replace(mac="0" * 64)
            return {FIRST: chunk(*offers[:3], forged)}
        self.assertEqual("habit_broken", self.back(files))
        self.assertEqual(5, self.north.site.stream(self.north.site.partner, 1)["newest_verified"])

    def test_a_forged_high_number_is_no_mark(self):
        def files(offers):
            return {FIRST: chunk(*offers), **chunks_from(900, self.forged(1) * 250)}     # copies hide nothing
        self.back(files)
        self.assertEqual(("error", "gap"), self.north.report("fetch"))      # 6 is missing before 900
        self.assertEqual({1: 5}, self.north.seen())

    def test_a_clean_up_of_the_partner_is_no_jump(self):
        self.assertEqual("ok", self.back(lambda offers: {carrier_chunks.chunk_path(1, 4): chunk(*offers[3:])}))

    def test_a_stop_that_the_disk_refuses_holds_and_is_written_later(self):
        self.north.write({"note.txt": b"not ours"})
        with mock.patch.object(carrier_journal, "write_atomic", side_effect=OSError):
            for _ in range(2):
                self.assertEqual("habit_broken", self.north.once())
        self.north.ref.unlink()
        self.assertEqual("habit_broken", self.north.once())
        self.north.start()
        self.assertEqual("habit_broken", self.north.once())

    def test_a_stop_outlasts_a_restart_and_ends_only_on_a_higher_resume(self):
        self.say(self.north, "one")
        self.north.once()
        self.north.write({"note.txt": b"not ours"})
        self.say(self.north, "two")
        self.say(self.south, "three")
        self.south.once()
        self.north.once()
        for _ in range(2):
            self.north.start()
            self.north.site.outbox.rewrite += 1         # a rewrite alone clears nothing
            self.north.site.reports.clear()
            self.assertEqual("habit_broken", self.north.once())
            self.assertEqual([], self.north.steps)
            self.assertEqual(("habit_broken", "own_branch"), self.north.report("push"))
        self.north.clear()
        self.assertEqual("ok", self.north.once())
        self.assertEqual([1, 2], self.north.numbers())
        self.assertFalse((self.north.tree / "note.txt").exists())
        self.assertEqual(["three"], bodies(self.north.site))
        self.north.start()
        self.assertEqual("ok", self.north.once())

    def test_after_a_clear_nothing_is_pushed_before_a_finished_fetch(self):
        self.say(self.north, "one")
        self.north.once()
        self.north.write({"note.txt": b"not ours"})
        self.north.once()
        self.north.clear()
        self.north.at["fetch"] = refuse("timeout")
        self.north.steps.clear()
        for later in (20, 5, 5, 5, 5):
            self.north.once(later)
        self.assertEqual(["fetch", "fetch"], self.north.steps)
        self.assertIsNotNone(self.north.journal()["stopped"])

    def test_a_cleared_stop_is_no_longer_reported(self):
        self.north.write({"note.txt": b"not ours"})
        self.assertEqual("habit_broken", self.north.once())
        self.north.clear()
        self.assertEqual("ok", self.north.once())
        self.assertEqual([("ok", None)] * 2, [self.north.report(name) for name in ("fetch", "push")])

    def test_a_lost_journal_is_not_cleared_by_an_older_resume(self):
        self.say(self.north, "one")
        self.north.site.outbox.resume = 3
        self.north.once()
        (self.north.state / f"{self.north.site.pair}.json").unlink()
        self.north.start()
        for _ in range(2):
            self.assertEqual("habit_broken", self.north.once())
        self.north.clear()
        self.assertEqual("ok", self.north.once())


if __name__ == "__main__":
    unittest.main()
