"""What a carrier removes from its own computer: the clone of an ended pairing, and text that a rewrite took out."""

import io
import os
import unittest
from unittest import mock
from unittest.mock import patch

import exchange_fakes as fakes
from parlor_room.exchange import carrier_journal
from test_exchange_carrier import Carrier, CarrierCase, Ending
from test_exchange_carrier_git import ANY, FIRST, LINE, NORTH, PAIR, SOUTH, URL, GitCase, LoopCase

if os.name != "nt":
    from parlor_room.exchange.carrier_git import CarrierError, GitCarrier


class EndedTests(CarrierCase):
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


class RewrittenTests(GitCase):
    def test_a_rewrite_takes_the_old_text_out_of_the_clone(self):
        """Also when the reply of the push was lost, and the look after it failed too."""
        real = GitCarrier._git
        for lost in ((), ("push",), ("push", "look")):
            def git(carrier, row, *more, lost=lost, **values):
                answer = real(carrier, row, *more, **values)
                if row in lost:
                    raise CarrierError("timeout")
                return answer
            with self.subTest(lost=lost):
                carrier = self.carrier()
                self.publish(carrier, {FIRST: b"0" * 64 + b" a line to remove\n"}, self.tip(), force=True)
                old = carrier.fetch(NORTH, ANY)[NORTH]
                self.assertTrue(carrier.has(old))
                new = carrier.build(None, {FIRST: LINE})
                with patch.object(GitCarrier, "_git", git):
                    if "look" in lost:
                        self.says("timeout", None, carrier.push, NORTH, new, old, True)
                    else:
                        carrier.push(NORTH, new, old, True)
                self.assertEqual(carrier.fetch(NORTH, {new}), {NORTH: new})
                self.assertFalse(carrier.has(old))
                kept = self.git("cat-file", "--batch", "--batch-all-objects", where=None,
                                env={"GIT_DIR": str(carrier.clone)})
                self.assertNotIn(b"a line to remove", kept)
                self.assertEqual(carrier.read(new, FIRST), LINE)


class CloneTests(LoopCase):
    def test_messages_cross_after_a_setup_try_and_a_rewrite_removes(self):
        north, south = self.sites
        path = self.top / "state0"
        carrier = GitCarrier(URL, path / f"{PAIR}.clone", PAIR)
        self.assertEqual(carrier.setup_check(NORTH, SOUTH, carrier_journal.Journal(path, PAIR), 0), ("ok", "pending", "ok"))
        for site in self.sites:
            for name in ("hello", "roster", "message"):
                site.outbox.add(name)
        carrier.close()
        self.turn()
        self.turn()
        self.assertEqual([len(site.messages) for site in self.sites], [1, 1])
        self.assertEqual({row["state"] for site in self.sites for row in site.outbox.rows}, {"published"})
        north.outbox.add("message", body="a line to remove")
        self.turn()
        self.assertIn(b"a line to remove", b"".join(self.files().values()))
        north.retention.remove(4)
        self.turn()
        self.assertNotIn(b"a line to remove", b"".join(self.files().values()))
        self.assertEqual((len(self.history()), north.outbox.rewritten), (1, 1))

    def test_only_the_clones_of_ended_pairings_go(self):
        """Each under its own lock. What is held, linked, or not the carrier's own stays, and so does each journal."""
        state, own = self.top / "state0", self.top / "state0" / f"{PAIR}.clone"
        self.turn()
        for name in ("1", "2"):
            made = GitCarrier(URL, state / f"{name * 16}.clone", name * 16)
            made._ready()
            if name == "1":
                made.close()                    # and the other one is held
            (state / f"{name * 16}.json").write_text("{}")
        for folder in (state / f"{'3' * 16}.clone", state / "note.clone", self.top / "elsewhere"):
            folder.mkdir()
            (folder / "note.txt").write_text("not of a carrier")
        links = {state / f"{'4' * 16}.clone": self.top / "elsewhere", state / f"{'5' * 16}.clone": own}
        for link, target in links.items():
            link.symlink_to(target)
        before = {path.name for path in state.iterdir()}
        inode = (own / "clone").stat().st_ino
        self.sites[0].outbox.add("hello")
        with patch("sys.stderr", io.StringIO()):
            self.turn()
        self.assertEqual(before - {path.name for path in state.iterdir()}, {f"{'1' * 16}.clone"})
        self.assertEqual((own / "clone").stat().st_ino, inode)
        for folder in (f"{'3' * 16}.clone", "note.clone", "../elsewhere"):
            self.assertEqual([path.name for path in (state / folder).iterdir()], ["note.txt"])
        made.close()                            # let go, and the same process of the loop tries again
        with patch("sys.stderr", io.StringIO()):
            self.turn()
        self.assertFalse((state / f"{'2' * 16}.clone").exists())
        # An answer of the server that is old by now: the pairing of today keeps its copy, also when nobody holds it.
        need = self.loops[0]._need()
        self.loops[0].carrier = self.loops[0].opened = None
        with patch("sys.stderr", io.StringIO()):
            self.loops[0]._remove_ended({**need, "pair": "9" * 16})
            self.loops[0]._remove_ended({**need, "state": "cut"})
        self.assertEqual((own / "clone").stat().st_ino, inode)
        self.sites[0].state = "cut"
        with patch("sys.stderr", io.StringIO()):
            self.turn("cut", "ok")
        self.assertEqual({path.name for path in state.glob("*.clone") if not path.is_symlink()},
                         {f"{'3' * 16}.clone", "note.clone"})
        self.assertEqual({path.name for path in state.glob("*.json")},
                         {f"{pair}.json" for pair in ("1" * 16, "2" * 16, PAIR)})


if __name__ == "__main__":
    unittest.main()
