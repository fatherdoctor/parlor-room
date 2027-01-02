"""The carrier's loop against the stand-in server, with a shared folder in place of the shared repository.

All sites and text are invented. `House` is one site with its server, its carrier and a clock that the test
moves; two of them share one folder."""

import base64
import io
import json
import shutil
import tempfile
import unittest
import weakref
from pathlib import Path
from unittest import mock

import exchange_fakes as fakes
from exchange_folder import FolderCarrier
from parlor_room.exchange import carrier, carrier_chunks, records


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

    def settled(self, house, numbers):
        self.assertEqual("ok", house.once())
        self.assertEqual(numbers, house.numbers())
        self.assertEqual({"published"}, {row["state"] for row in house.site.outbox.rows})
        self.assertIsNone(house.journal()["pending"])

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


class RestartTests(CarrierCase):
    """F3, F4 and F43: the process ends at a step, and a new one finds only what is on the disk."""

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


class PairingTests(CarrierCase):
    """The first exchange of a pairing and a key change, with both sites, a new process at every pass."""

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


if __name__ == "__main__":
    unittest.main()
