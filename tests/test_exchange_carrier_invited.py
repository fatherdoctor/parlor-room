"""The carrier between the invitation and the first messages: who is offered, and what waits."""

import unittest
from unittest import mock

from exchange_folder import FolderCarrier
from parlor_room.exchange import carrier, records
from test_exchange_carrier import FIRST, CarrierCase, chunk


class InvitedTests(CarrierCase):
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

        def strict(room, origin, epoch, n, line, mac, *, pair):
            if n > 2 and site.stream(origin, epoch)["need"] <= 2:
                return {"ok": False, "verdict": "unpaired"}
            return tip(room, origin, epoch, n, line, mac, pair=pair)
        site.inbox.tip = strict
        for count in (1, 4):
            self.south.write({FIRST: chunk(*offers[:count])})
            self.assertEqual("ok", north.once())
        for _ in range(3):
            north.once()
        self.assertEqual((2, ("ok", None)), (len(site.messages), north.report("fetch")))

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


if __name__ == "__main__":
    unittest.main()
