"""The carrier's loop against the stand-in server, with a shared folder in place of the shared repository.

All sites and text are invented. `House` is one site with its server, its carrier and a clock that the test
moves; two of them share one folder."""

import base64
import io
import json
import random
import shutil
import subprocess
import tempfile
import unittest
import weakref
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import exchange_fakes as fakes
from exchange_folder import FolderCarrier
from parlor_room.exchange import carrier, carrier_chunks, carrier_journal, records


class Stopped(BaseException):
    """The carrier process ends here."""


class Carrier(FolderCarrier):
    """The folder carrier, with what a test makes go wrong at one step of its house."""

    def __init__(self, *args):
        super().__init__(*args)
        self.at = {}            # step -> something to call instead of going on
        self.steps = []         # what was called, in order

    def _step(self, name):
        self.steps.append(name)
        if name in self.at:
            self.at[name]()

    def hold(self):
        if "hold" in self.at:
            self.at["hold"]()

    def fetch(self, site, known):
        self._step("fetch")
        return super().fetch(site, known)

    def _copy(self, tip, source, target):
        if target == self.local and "transfer" in self.at:
            self.at["transfer"]()
        super()._copy(tip, source, target)

    def has(self, tip):
        if "has" in self.at:
            self.at["has"]()
        return super().has(tip)

    def build(self, parent, files):
        tip = super().build(parent, files)
        self._step("built")
        return tip

    def push(self, site, tip, expected, force):
        self._step("force" if force else "push")
        super().push(site, tip, expected, force)
        self._step("pushed")


class Ending:
    """The event that ends `run`, set after some waits that take no time."""

    def __init__(self, passes):
        self.passes, self.waits = passes, []

    def is_set(self):
        return len(self.waits) >= self.passes

    def wait(self, seconds):
        self.waits.append(seconds)


def strict_errors(request):
    """What the real socket refuses of a request, and the stand-in in part lets pass: every number is a whole number
    in its range, and `detail` is null or one short word."""
    def whole(value, low):
        return type(value) is int and low <= value < 2 ** 63
    found = []
    for name in ("fetch", "push"):
        report = request.get(name)
        if report and not (whole(report["at"], 0) and (report["detail"] is None or
                                                       records.STATUS_DETAIL.fullmatch(report["detail"]))):
            found.append(report)
    if request["type"] in ("tip", "in") and not (whole(request["epoch"], 1) and request["epoch"] <= records.MAX_EPOCH
                                                 and whole(request["n"], 1)):
        found.append(request)
    return found


def stop():
    raise Stopped


def refuse(word, detail=None):
    def step():
        raise carrier.CarrierError(word, detail)
    return step


class House:
    def __init__(self, test, site, shared, root):
        self.test, self.site, self.shared, self.state = test, site, shared, root / "state"
        site.repository = str(shared)
        self.server = fakes.StandInServer(site, root / "carrier.sock").start()
        test.addCleanup(self.server.stop)
        self.refused, self.offers, answer = [], [], self.server.answer

        def strict(raw):
            request = json.loads(raw)
            self.refused += strict_errors(request)
            if request["type"] in ("tip", "in"):
                self.offers.append(len(base64.b64decode(request["line"])))
            return answer(raw)
        self.server.answer = strict
        test.addCleanup(lambda: test.assertEqual([], self.refused))
        self.time = 1000
        self.start()

    def start(self):
        """A new carrier process: it knows what is on the disk, and nothing else."""
        self.loop = carrier.Loop(self.server.path, self.state, self.make, clock=lambda: self.site.now,
                                 ticks=lambda: self.time)
        self.at, self.steps = {}, []

    def make(self, *args):
        made = Carrier(*args)
        made.at, made.steps = self.at, self.steps
        return made

    def once(self, later=400):
        """One pass, by default after so long a time that both a fetch and a push are due."""
        self.time += later
        self.offers.clear()
        word = self.loop.once()
        # The loop goes on after any error of its carrier, so also after a failed check in a step of this file.
        self.test.assertNotIn("AssertionError", self.loop.told or "")
        # Every envelope that reached the socket counts, whatever the server said of it.
        self.test.assertLessEqual(len(self.offers), records.PASS_ENVELOPES)
        self.test.assertLessEqual(sum(self.offers), records.PASS_BYTES)
        return word

    def crash(self, step):
        self.at[step] = stop
        with self.test.assertRaises(Stopped):
            self.once()
        self.start()

    @property
    def ref(self):
        return self.shared / "branches" / (records.BRANCH_PREFIX + self.site.pair) / self.site.site

    @property
    def tree(self):
        return self.shared / "commits" / self.ref.read_text() / "tree"

    def chunks(self):
        return {str(path.relative_to(self.tree)): path.read_bytes() for path in sorted(self.tree.rglob("*.jsonl"))}

    def lines(self):
        """The payloads on this site's branch, in order."""
        return [json.loads(line[65:]) for data in self.chunks().values() for line in data.splitlines()]

    def numbers(self):
        return [line["n"] for line in self.lines()]

    def write(self, files):
        """Somebody else puts a commit with only these files on this site's branch."""
        other = FolderCarrier(self.shared, self.state.parent / "elsewhere", self.site.pair)
        tip = other.build(None, files)
        other.push(self.site.site, tip, self.ref.read_text() if self.ref.exists() else None, True)
        return tip

    def report(self, name):
        return self.site.reports[-1][name]["result"], self.site.reports[-1][name]["detail"]

    def journal(self):
        return json.loads((self.state / f"{self.site.pair}.json").read_text())

    def seen(self):
        """`{epoch: n}` of the evidence in the journal."""
        return {int(epoch): kept[0] for epoch, kept in (self.journal()["seen"] or {}).items()}

    def clear(self):
        self.site.outbox.resume += 1
        self.site.outbox.rewrite += 1


def bodies(site):
    return [message["body"] for message in site.messages]


def chunk(*offers):
    return b"".join(offer.mac.encode() + b" " + offer.line + b"\n" for offer in offers)


FIRST = "v1/1/0000000001.jsonl"


def chunks_from(first, offers):
    """Chunk files of 100 lines, the first one named by `first`."""
    return {carrier_chunks.chunk_path(1, first + at): chunk(*offers[at:at + 100]) for at in range(0, len(offers), 100)}


class CarrierCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.shared = self.root / "shared"
        self.shared.mkdir()
        self.north, self.south = (self.house(site) for site in fakes.two_sites())

    def house(self, site):
        root = self.root / site.site_slug
        root.mkdir()
        return House(self, site, self.shared, root)

    def rekey(self, distrust=False):
        self.south.site.keys.accept(self.north.site.keys.rekey(distrust))

    def forged(self, count):
        return [self.north.site.from_partner("message", n=900 + n)._replace(mac="0" * 64) for n in range(count)]

    def say(self, house, *texts):
        for text in texts:
            house.site.outbox.add("message", body=text)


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


class RestartTests(CarrierCase):
    """F3, F4 and F43: the process ends at a step, and a new one finds only what is on the disk."""

    def settled(self, house, numbers):
        self.assertEqual("ok", house.once())
        self.assertEqual(numbers, house.numbers())
        self.assertEqual({"published"}, {row["state"] for row in house.site.outbox.rows})
        self.assertIsNone(house.journal()["pending"])

    def test_f3_a_stop_before_the_push(self):
        self.say(self.north, "one")
        self.north.once()
        self.say(self.north, "two")
        self.north.crash("push")
        self.assertEqual([1], self.north.numbers())
        waiting = self.north.journal()["pending"]
        self.assertEqual([1, 2], waiting["through"])
        self.settled(self.north, [1, 2])
        # The same commit went, and nothing was built again.
        self.assertEqual(waiting["candidate"], self.north.ref.read_text())
        self.assertNotIn("built", self.north.steps)

    def test_f4_a_stop_before_published(self):
        self.say(self.north, "one")
        self.north.crash("pushed")
        self.assertEqual(["queued"], [row["state"] for row in self.north.site.outbox.rows])
        self.say(self.north, "two")
        self.settled(self.north, [1, 2])

    def test_f4_a_lost_answer_to_published(self):
        self.say(self.north, "one")
        self.north.at["pushed"] = lambda: setattr(self.north.server, "lose", 1)
        self.assertEqual("no_server", self.north.once())
        self.north.at.clear()
        self.assertIsNotNone(self.north.journal()["pending"])
        self.settled(self.north, [1])
        self.assertEqual(2, self.north.server.requests.count("published"))

    def test_f43_an_unclear_push_is_compared_before_any_other(self):
        self.say(self.north, "one")
        self.north.at["pushed"] = refuse("timeout")        # accepted, and the answer was lost
        self.assertEqual("timeout", self.north.once())
        self.north.at.clear()
        self.say(self.north, "two")
        self.north.steps.clear()
        self.north.once(5)
        self.assertEqual([], self.north.steps)
        self.settled(self.north, [1, 2])
        self.assertEqual(1, self.north.steps.count("pushed"))
        self.assertEqual(("ok", None), self.north.report("push"))

    def test_f43_the_journal_outlives_the_local_copy(self):
        self.say(self.north, "one")
        self.north.once()
        clone = self.north.state / f"{self.north.site.pair}.clone"
        self.say(self.north, "two")
        self.north.crash("push")
        shutil.rmtree(clone)
        self.settled(self.north, [1, 2])
        self.say(self.north, "three")
        self.north.crash("pushed")
        shutil.rmtree(clone)
        self.settled(self.north, [1, 2, 3])
        # And removed between two passes of one process.
        shutil.rmtree(clone)
        self.say(self.north, "four")
        self.north.once(5)
        self.assertEqual("ok", self.north.once(5))
        self.assertEqual([1, 2, 3, 4], self.north.numbers())

    def test_a_published_commit_that_is_taken_back_stops(self):
        """The server heard of the push, its answer was lost, and then somebody puts the branch back."""
        north = self.north

        def rewrite():
            north.site.retention.remove(1)
        for name, change in (("message", lambda: self.say(north, "two")), ("rewrite", rewrite)):
            with self.subTest(name):
                self.say(north, "one")
                self.assertEqual("ok", north.once())
                before = north.ref.read_text()
                kept = self.root / name
                shutil.copytree(self.shared / "commits" / before, kept)
                change()
                north.at["pushed"] = lambda: setattr(north.server, "lose", 1)
                self.assertEqual("no_server", north.once())
                after = north.ref.read_text()
                shutil.copytree(kept, self.shared / "commits" / before, dirs_exist_ok=True)
                north.ref.write_text(before)
                shutil.rmtree(north.state / f"{north.site.pair}.clone", ignore_errors=True)
                north.start()
                self.assertEqual("habit_broken", north.once())
                self.assertEqual(("habit_broken", "own_branch"), north.report("push"))
                north.ref.write_text(after)
                north.start()
                self.assertEqual("habit_broken", north.once())
                north.clear()
                self.assertEqual("ok", north.once())
                self.assertEqual([row["n"] for row in north.site.outbox.rows], north.numbers())

    def test_a_rewrite_with_nothing_new_that_never_arrived_is_pushed_again(self):
        self.say(self.north, "one")
        self.north.once()
        self.north.site.retention.remove(1)
        self.north.crash("force")
        self.assertEqual("ok", self.north.once())
        self.assertEqual("gone", self.north.lines()[0]["type"])

    def test_a_waiting_push_that_ends_before_the_newest_published_one_is_built_again(self):
        self.say(self.north, *["text"] * 4)
        self.north.once()
        self.north.site.outbox.oldest = records.Position(1, 3)
        self.north.site.outbox.rewrite += 1
        self.north.crash("force")
        kept = self.north.journal()
        kept["pending"]["through"] = [1, 3]
        (self.north.state / f"{self.north.site.pair}.json").write_text(json.dumps(kept))
        self.north.start()
        self.north.steps.clear()
        self.assertEqual("ok", self.north.once())
        self.assertEqual((1, 1), (self.north.steps.count("built"), self.north.steps.count("force")))
        self.assertEqual([3, 4], self.north.numbers())

    def test_f43_any_other_tip_stops(self):
        self.say(self.north, "one")
        self.north.once()
        self.say(self.north, "two")
        self.north.crash("push")
        self.north.write({"note.txt": b"not ours"})
        self.assertEqual("habit_broken", self.north.once())
        self.assertEqual(("habit_broken", "own_branch"), self.north.report("push"))
        self.assertNotIn("push", self.north.steps)

    def test_a_lost_or_damaged_journal_of_an_existing_branch_stops(self):
        self.say(self.north, "one")
        self.north.once()
        path = self.north.state / f"{self.north.site.pair}.json"
        for damage in (path.unlink, lambda: path.write_text("{"), lambda: path.write_text('{"expected": 1}')):
            with self.subTest():
                damage()
                self.north.start()
                self.assertEqual("habit_broken", self.north.once())
                self.assertEqual("journal_lost", self.north.journal()["stopped"]["why"])
        path.unlink()
        self.north.ref.unlink()             # the branch is gone too, and the server knows that there was one
        self.north.start()
        self.assertEqual("habit_broken", self.north.once())

    def test_a_journal_with_a_key_that_is_no_epoch_is_a_lost_one(self):
        self.say(self.south, "one")
        self.say(self.north, "one")
        self.south.once()
        self.north.once()
        path, sound = self.north.state / f"{self.north.site.pair}.json", self.north.journal()
        for name, value in (("seen", sound["seen"]["1"]), ("excused", [1, 1])):
            for key in ("one", "", "0", "01", "-1", "1.0", "\u0661"):
                with self.subTest(name=name, key=key):
                    path.write_text(json.dumps({**sound, name: {key: value}}))
                    self.north.start()
                    self.assertEqual("habit_broken", self.north.once())
                    self.assertEqual("journal_lost", self.north.journal()["stopped"]["why"])

    def test_a_folder_that_cannot_be_held_is_an_error_of_the_pass(self):
        """`has` raises then. False means only that the commit is gone, and the next pass fetches it again."""
        self.say(self.north, "one")
        self.north.once()
        for detail in ("busy", "strange_folder"):
            with self.subTest(detail=detail):
                self.say(self.north, "next")
                before = self.north.numbers()
                self.north.at["has"] = refuse("error", detail)
                self.assertEqual("error", self.north.once())
                self.assertEqual(("error", detail), self.north.report("push"))
                self.north.at.clear()
                self.assertEqual("ok", self.north.once())
                self.assertEqual([*before, len(before) + 1], self.north.numbers())

    def test_the_folder_of_the_carrier_holds_no_file_of_the_loop(self):
        folders, make = [], self.north.make

        def made(repository, folder, pair):
            folders.append(folder)
            self.assertFalse(folder.exists())
            return make(repository, folder, pair)
        self.north.loop.make = made
        self.say(self.north, "one")
        self.assertEqual("ok", self.north.once())
        self.assertEqual({folders[0].name, f"{self.north.site.pair}.json"},
                         {path.name for path in self.north.state.iterdir()})
        self.assertEqual({"commits"}, {path.name for path in folders[0].iterdir()})

    def test_a_push_of_setup_check_that_never_arrived_is_no_strange_tip(self):
        """The server counts its number as published, as `setup-check` names the lowest one."""
        pending = {"candidate": "c" * 40, "through": [1, 0], "rewrite": None, "generation": 0}
        carrier.Journal(self.north.state, self.north.site.pair).save(pending=pending)
        self.say(self.north, "one")
        self.settled(self.north, [1])

    def test_a_tip_that_setup_check_recorded_is_the_carriers_own(self):
        tip = self.north.write({})
        carrier.Journal(self.north.state, self.north.site.pair).save(expected=tip)
        self.say(self.north, "one")
        self.settled(self.north, [1])
        self.north.write({"note.txt": b"not ours"})
        self.assertEqual("habit_broken", self.north.once())
        self.north.clear()
        self.assertEqual("ok", self.north.once())

    def test_a_start_during_a_setup_waits_for_its_journal(self):
        """`setup-check` holds the folder, pushes a commit and writes the journal last."""
        self.say(self.north, "one")
        journal, tips = carrier.Journal(self.north.state, self.north.site.pair), []
        self.north.at["hold"] = refuse("error", "busy")
        with mock.patch("sys.stderr", io.StringIO()) as told:
            for _ in range(2):
                self.assertEqual("error", self.north.once())
                tips.append(self.north.write({}))
        # It has no hold, so the status is not its own: another carrier may have said that it stopped.
        self.assertEqual([], self.north.site.reports)
        self.assertEqual("The carrier cannot start: error (busy)\n", told.getvalue())

        def ends():         # the setup ends while the loop asks for the hold
            journal.save(expected=tips[-1])
        self.north.at["hold"] = ends
        self.assertEqual([], self.north.steps)
        self.settled(self.north, [1])

    def test_the_old_carrier_lets_go_before_a_new_one_holds(self):
        self.north.once()
        old = weakref.ref(self.north.loop.carrier)
        self.north.site.pair, self.north.site.outbox = "1f" * 8, fakes.FakeOutbox(self.north.site)
        self.north.at["hold"] = lambda: self.assertIsNone(old())
        self.assertEqual("ok", self.north.once())

    def test_the_copy_of_an_ended_pairing_goes(self):
        self.say(self.north, "one")
        self.settled(self.north, [1])
        old = self.north.state / f"{self.north.site.pair}.clone"
        for cut in (True, False):
            with self.subTest(cut=cut):
                self.assertTrue(old.is_dir())
                if cut:
                    self.north.site.state = "cut"
                    self.assertEqual("cut", self.north.once())
                    self.assertFalse(old.exists())
                    self.north.site.state = "confirmed"
                    self.assertEqual("ok", self.north.once())
                else:
                    self.north.site.pair, self.north.site.outbox = "1f" * 8, fakes.FakeOutbox(self.north.site)
                    self.assertEqual("ok", self.north.once())
                    self.assertFalse(old.exists())
                self.assertTrue(old.with_suffix(".json").is_file())

    def test_a_server_of_another_api_stops_also_during_the_removal(self):
        (self.north.state / f"{'1f' * 8}.clone").mkdir(parents=True)

        def newer(_, ended):
            self.north.site.api = 2
            ended()
        self.north.site.state = "cut"
        with mock.patch.object(Carrier, "remove", newer):
            self.assertEqual("unsupported_api", self.north.loop.run(Ending(1)))

    def test_a_folder_that_cannot_be_used_is_told(self):
        def full():
            raise OSError("no space")
        self.north.at["hold"] = full
        with mock.patch("sys.stderr", io.StringIO()) as told:
            self.assertEqual("error", self.north.once())
        self.assertIn("(local)", told.getvalue())
        self.assertNotIn("no space", told.getvalue())

    def test_a_second_pairing_has_its_own_journal(self):
        self.say(self.north, "one")
        self.north.once()
        self.north.site.pair, self.north.site.outbox = "1f" * 8, fakes.FakeOutbox(self.north.site)
        self.say(self.north, "first of the new pair")
        self.settled(self.north, [1])
        self.assertEqual(2, len(list(self.north.state.glob("*.json"))))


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


class HabitTests(CarrierCase):
    """F33."""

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


class PairingTests(CarrierCase):
    """The first exchange of a pairing and a key change, with both sites, a new process at every pass."""

    def rounds(self, *houses, count=1):
        for _ in range(count):
            for house in houses:
                house.start()
                self.assertEqual("ok", house.once())
                self.assertEqual(("ok", None), house.report("fetch"))

    def invited(self):
        shared = self.root / "new"
        shared.mkdir()
        houses = []
        for site in fakes.invited_sites():
            root = shared / site.site_slug
            root.mkdir()
            houses.append(House(self, site, shared, root))
        return houses

    def test_the_first_exchange(self):
        north, south = houses = self.invited()
        self.assertIsNone(north.site.partner)
        self.rounds(south, north, south)
        self.assertEqual(south.site.site, north.site.partner)
        self.rounds(north)
        for house in houses:
            fakes.confirm(house.site)
        self.rounds(south, north, south)
        self.say(north, "one")
        self.say(south, "two")
        self.rounds(north, south, north)
        self.assertEqual((["two"], ["one"]), (bodies(north.site), bodies(south.site)))

    def test_a_second_site_is_offered_until_confirm(self):
        """The partner is pinned, and then another site uses the invitation too."""
        north, south = self.invited()
        self.rounds(south, north)
        self.assertEqual((south.site.site, None), (north.site.partner, north.site.second_origin))
        other, third = FolderCarrier(north.shared, self.root / "elsewhere", north.site.pair), "ab" * 8
        hello = north.site.from_partner("hello", n=1, origin=third)
        other.push(third, other.build(None, {FIRST: chunk(hello)}), None, False)
        self.rounds(north)
        self.assertEqual((south.site.site, third), (north.site.partner, north.site.second_origin))
        # A branch of the partner that cannot be read does not hide it, and a bad one of a stranger ends no pass.
        north.site.second_origin = None
        bad = other.build(None, {FIRST: b"a" * (records.CHUNK_READ_MAX + 1)})
        other.push("cd" * 8, bad, None, False)
        self.rounds(north)
        north.site.second_origin = None
        other.push(south.site.site, bad, south.ref.read_text(), True)
        self.assertEqual("too_large", north.once())
        self.assertEqual(third, north.site.second_origin)

    def test_a_full_inbox_for_a_second_site_does_not_hold_up_the_partner(self):
        north, south = self.invited()
        self.rounds(south, north)
        other, third = FolderCarrier(north.shared, self.root / "elsewhere", north.site.pair), "ab" * 8
        hello = north.site.from_partner("hello", n=1, origin=third)
        other.push(third, other.build(None, {FIRST: chunk(hello)}), None, False)
        settled, taken, take = [], [], north.loop._in

        def full(offer):
            taken.append(offer.origin)
            if offer.origin == third:
                raise carrier.CarrierError("error", "full")
            return take(offer)
        with mock.patch.object(north.loop, "_in", full), mock.patch.object(
                north.loop, "_settle", side_effect=lambda *found: settled.append(1) or {}):
            north.once()
        self.assertEqual(([third], [1]), (taken, settled))

    def test_the_first_to_confirm_gets_what_came_with_the_hello_of_the_other(self):
        """`tip` refuses the higher numbers until the second `hello` is taken. One carrier runs all the time."""
        north, site = self.north, self.north.site
        offers, tip = [site.from_partner("message" if n > 2 else "hello", n=n) for n in (1, 2, 3, 4)], site.inbox.tip

        def strict(room, origin, epoch, n, line, mac):
            if n > 2 and site.stream(origin, epoch)["need"] <= 2:
                return {"ok": False, "verdict": "unpaired"}
            return tip(room, origin, epoch, n, line, mac)
        site.inbox.tip = strict
        for count in (1, 4):
            self.south.write({FIRST: chunk(*offers[:count])})
            self.assertEqual("ok", north.once())
        for _ in range(3):
            north.once()
        self.assertEqual((2, ("ok", None)), (len(site.messages), north.report("fetch")))

    def test_a_key_change_loses_and_repeats_nothing(self):
        north, south = self.north, self.south
        self.say(north, "n1")
        self.say(south, "s1")
        self.rounds(north, south, north)
        self.say(south, *["old"] * 250)         # more of the old epoch than one pass takes
        self.rekey()
        fakes.confirm(south.site)
        self.say(south, "s-new")
        self.rounds(south, north, count=3)
        # North did not confirm yet: it drains the old epoch and takes nothing of the new one.
        self.assertEqual((1, 251), (north.site.epoch, len(north.site.messages)))
        self.say(north, "n2")
        fakes.confirm(north.site)
        self.say(north, "n-new")
        self.rounds(north, south, count=4)
        self.assertEqual((2, 2), (north.site.epoch, south.site.epoch))
        self.assertEqual(["n1", "n2", "n-new"], bodies(south.site))
        self.assertEqual(["s1", *["old"] * 250, "s-new"], bodies(north.site))
        for house in (north, south):
            self.assertEqual({2: 2}, house.seen())
            self.assertEqual({"v1/1", "v1/2"}, {path.rpartition("/")[0] for path in house.chunks()})
            self.assertEqual({"published"}, {row["state"] for row in house.site.outbox.rows})
            self.assertEqual("closed", house.site.stream(house.site.partner, 1)["state"])
            self.assertEqual({}, house.site.border.counts)

    def test_a_clean_up_during_a_key_change_is_no_jump_back(self):
        """It keeps the newest envelope of an epoch until the partner confirmed one of a later epoch."""
        north, south = self.north, self.south

        def clean_up(*oldest):
            south.site.outbox.oldest = records.Position(*oldest)
            south.site.outbox.rewrite += 1
            self.rounds(south, north, count=2)
        self.say(south, "one", "two")
        self.rounds(south, north)
        self.rekey()
        fakes.confirm(south.site)
        clean_up(1, 2)
        self.assertEqual(["v1/1/0000000002.jsonl", "v1/2/0000000001.jsonl"], sorted(south.chunks()))
        fakes.confirm(north.site)
        self.rounds(north, south)
        clean_up(2, 1)
        self.assertEqual(["v1/2/0000000001.jsonl"], list(south.chunks()))

    def test_the_old_epoch_comes_first_when_the_new_one_opened_early(self):
        """The new `hello` is taken while the old epoch lacks a number: that is a gap, and it ends by itself."""
        north, south = self.north, self.south
        self.say(south, "one", "two", "three")
        self.rekey()
        fakes.confirm(north.site)
        fakes.confirm(south.site)
        south.once()
        whole = south.chunks()
        lines = whole[FIRST].splitlines(True)
        south.write({**whole, FIRST: lines[0]})
        north.once()
        self.assertEqual((2, ["one"]), (north.site.epoch, bodies(north.site)))
        north.once()                            # the partner is silent, and `need` alone tells of the rest
        self.assertEqual(("error", "gap"), north.report("fetch"))
        new = north.site.from_partner("message", n=2, epoch=2, body="new")
        path = "v1/2/0000000001.jsonl"
        south.write({FIRST: lines[0], path: whole[path] + chunk(new)})     # nothing of the old epoch tells of 2
        for _ in range(2):
            north.once()
            self.assertEqual(("error", "gap"), north.report("fetch"))
        south.write({**whole, FIRST: lines[0] + lines[2], path: whole[path] + chunk(new)})
        north.once()
        self.assertEqual(("error", "gap"), north.report("fetch"))
        south.write({**whole, path: whole[path] + chunk(new)})
        self.rounds(north)
        self.assertEqual(["one", "two", "three", "new"], bodies(north.site))

    def test_a_new_epoch_does_not_hide_that_the_old_one_went_back(self):
        north, south = self.north, self.south
        self.say(south, *["old"] * 250)
        self.rekey()
        fakes.confirm(north.site)
        fakes.confirm(south.site)
        south.once()
        whole, path = south.chunks(), "v1/2/0000000001.jsonl"
        south.write({FIRST: whole[FIRST].splitlines(True)[0], path: whole[path]})
        north.once()                            # takes the new `hello`, and lacks the rest of the old epoch
        south.write(whole)
        north.once()
        self.assertEqual((2, {1: 250, 2: 1}), (north.site.epoch, north.seen()))
        self.assertEqual("open", north.site.stream(north.site.partner, 1)["state"])
        south.write({name: data for name, data in whole.items() if name != max(set(whole) - {path})})
        self.assertEqual("habit_broken", north.once())
        south.write(whole)
        north.start()
        self.assertEqual("habit_broken", north.once())
        self.assertEqual(("habit_broken", "numbers_back"), north.report("fetch"))

    def test_a_removal_by_the_partner_while_its_stream_is_held(self):
        north, site = self.north, self.north.site
        offers = [site.from_partner("message", n=n) for n in range(1, 11)]
        offers[7] = offers[7]._replace(mac="0" * 64)
        self.south.write({FIRST: chunk(*offers)})
        north.once()
        stream = site.stream(site.partner, 1)
        held = {"state": "held", "held_why": "bad_mac", "held_n": 8, "need": 8}
        self.assertEqual(held, {name: stream[name] for name in held})
        self.say(north, "goes out")
        gone = [site.from_partner("gone", n=10), site.from_partner("tombstone", n=11)]
        self.south.write({FIRST: chunk(*offers[:9], *gone)})
        north.start()
        self.assertEqual("ok", north.once())
        self.assertEqual(([1], {1: 11}, 7), (north.numbers(), north.seen(), len(site.messages)))
        self.assertEqual(held, {name: stream[name] for name in held})
        # A jump back is one all the same.
        self.south.write({FIRST: chunk(*offers[:9], *self.forged(1))})
        self.assertEqual("habit_broken", north.once())

    def test_what_one_epoch_does_not_tell_hides_no_jump_of_another(self):
        site = self.north.site
        for epoch in (1, 2):
            site.stream(site.partner, epoch)
        offers = [[site.from_partner("message", n=n, epoch=epoch) for n in (1, 2)] for epoch in (1, 2)]
        path = carrier_chunks.chunk_path(2, 1)
        site.partner_epoch, site.closed[1] = 2, {"last": 9, "distrust": False}
        self.south.write({FIRST: chunk(*offers[0]), path: chunk(*offers[1])})
        self.north.once()
        self.assertEqual({1: 2, 2: 2}, self.north.seen())
        forged = offers[0][1]._replace(mac="0" * 64)
        site.stream(site.partner, 1).update(state="held", held_why="fork", held_n=2)
        self.south.write({FIRST: chunk(offers[0][0], forged), path: chunk(offers[1][0])})
        self.assertEqual("habit_broken", self.north.once())

    def test_a_held_old_epoch_is_no_missing_number_of_the_new_one(self):
        north, south = self.north, self.south
        self.say(south, "one", "two")
        self.rekey()
        fakes.confirm(north.site)
        fakes.confirm(south.site)
        south.once()
        whole, path = south.chunks(), "v1/2/0000000001.jsonl"
        new = north.site.from_partner("message", n=2, epoch=2)
        lines = whole[FIRST].splitlines(True)
        south.write({FIRST: lines[0] + lines[1].replace(b"two", b"owt"), path: whole[path] + chunk(new)})
        for _ in range(2):
            self.assertEqual("ok", north.once())
        self.assertEqual("held", north.site.stream(north.site.partner, 1)["state"])
        self.assertEqual(["one"], bodies(north.site))

    def test_a_distrusted_epoch_is_no_jump_back(self):
        north, south = self.north, self.south
        self.say(south, "one")
        self.rounds(south, north)
        self.rekey(distrust=True)
        fakes.confirm(north.site)
        self.say(south, "too late")
        self.rounds(south, north, count=2)
        self.assertEqual(["one"], bodies(north.site))
        fakes.confirm(south.site)
        self.say(south, "new")
        self.rounds(south, north, south, north)
        self.assertEqual(["one", "new"], bodies(north.site))

    def test_an_epoch_that_opens_after_tip_gives_only_its_hello(self):
        """Nothing told the server the newest number of that epoch yet, so the backlog waits for the next pass."""
        north, south = self.north, self.south
        self.rekey()
        fakes.confirm(south.site)
        fakes.confirm(north.site)
        south.once()
        path = "v1/2/0000000001.jsonl"
        new = [north.site.from_partner("message", n=n, epoch=2, body="new") for n in (2, 3)]
        south.write({path: south.chunks()[path] + chunk(*new)})
        north.site.next["confirmed"], answer = False, north.server.answer

        def confirmed(raw):
            try:
                return answer(raw)
            finally:
                if json.loads(raw)["type"] == "tip":
                    north.site.next["confirmed"] = True
        north.server.answer = confirmed
        north.once()
        self.assertEqual((2, []), (north.site.epoch, bodies(north.site)))
        north.server.answer = answer
        north.once()
        self.assertEqual(["new"] * 2, bodies(north.site))
        self.assertEqual(3, north.site.stream(north.site.partner, 2)["newest_verified"])

    def test_a_refusal_before_confirm_is_no_proof_of_anything(self):
        """A server may answer `unpaired` for all but a `hello` until its owner confirms."""
        north, site = self.north, self.north.site
        site.state, tip, confirms = "accepted", site.inbox.tip, []
        good = [site.from_partner("hello" if n == 1 else "message", n=n) for n in (1, 2, 3)]

        def strict(room, origin, epoch, n, line, mac, *, pair):
            if n > 1 and site.state != "confirmed":
                return {"ok": False, "verdict": "unpaired"}
            if confirms:
                site.state = confirms.pop()         # the owner confirms just now
            return tip(room, origin, epoch, n, line, mac, pair=pair)
        site.inbox.tip = strict
        self.south.write({FIRST: chunk(good[0])})
        self.assertEqual("ok", north.once())
        self.south.write({FIRST: chunk(*good[1:])})
        self.assertEqual("error", north.once())
        self.assertEqual(("error", "unverified"), north.report("fetch"))
        self.south.write({FIRST: chunk(*good)})
        north.loop.journal.save(seen=None)
        confirms.append("confirmed")
        north.once()
        self.assertEqual(("confirmed", 1), (site.state, len(site.messages)))     # one, and not the backlog
        north.once()
        self.assertEqual((2, 3), (len(site.messages), site.stream(site.partner, 1)["newest_verified"]))


class SecretTests(CarrierCase):
    def test_the_configuration_has_no_place_for_a_key(self):
        path = self.root / "carrier.json"
        good = {"carrier_socket": self.north.server.path, "state_folder": str(self.north.state)}
        path.write_text(json.dumps(good))
        self.assertEqual(good, carrier.read_config(path))
        marked = "/marked-value"
        for wrong in (*({**good, name: marked} for name in ("secret", "local_secret", "key", "token", "pair_file")),
                      {"carrier_socket": good["carrier_socket"]}, {**good, "state_folder": "state"}, [], 1):
            with self.subTest(wrong=wrong):
                path.write_text(json.dumps(wrong))
                with self.assertRaises(ValueError) as refused:
                    carrier.read_config(path)
                self.assertNotIn(marked, str(refused.exception))

    def test_run_reads_the_file_and_uses_the_carrier_it_is_given(self):
        path = self.root / "carrier.json"
        path.write_text(json.dumps({"carrier_socket": self.north.server.path,
                                    "state_folder": str(self.north.state)}))
        self.north.site.api = 2
        with mock.patch.object(carrier, "threading", SimpleNamespace(Event=lambda: Ending(1))):
            self.assertEqual("unsupported_api", carrier.run(path, Carrier))

    def test_no_key_reaches_the_state_of_the_carrier(self):
        self.say(self.north, "one")
        self.say(self.south, "two")
        for house in (self.north, self.south, self.north):
            house.once()
        kept = b"".join(path.read_bytes() for path in self.north.state.rglob("*") if path.is_file())
        self.assertIn(b"two", kept)
        for key in (self.north.site.pairing, self.north.site.keys.local):
            self.assertNotIn(key.hex().encode(), kept)
            self.assertNotIn(key, kept)
        self.assertEqual(0o600, (self.north.state / f"{self.north.site.pair}.json").stat().st_mode & 0o777)


if __name__ == "__main__":
    unittest.main()
