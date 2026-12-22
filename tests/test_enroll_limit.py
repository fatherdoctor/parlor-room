import sys
import threading
import unittest

from parlor_room.enroll_limit import Limit


PEER = "192.0.2.7"
OTHER = "192.0.2.8"


class LimitTests(unittest.TestCase):
    def setUp(self):
        self.now = 1000.0
        self.limit = Limit(clock=lambda: self.now)

    def reserve(self, peer, times):
        return [self.limit.reserve(peer) for _ in range(times)]

    def test_sixth_try_waits_until_the_first_place_ends(self):
        for _ in range(5):
            self.assertEqual(self.limit.reserve(PEER), 0)
            self.now += 2.5
        # The first place ends at 1060 and the clock is at 1012.5.
        self.assertEqual(self.limit.reserve(PEER), 48)
        self.now += 48
        self.assertEqual(self.limit.reserve(PEER), 0)
        # The window rolls: only the first place has ended, and the second ends at 1062.5.
        self.assertEqual(self.limit.reserve(PEER), 2)

    def test_refused_tries_take_no_place(self):
        self.reserve(PEER, 5)
        self.now += 10
        self.assertEqual(self.reserve(PEER, 100), [50] * 100)
        # The window of the site has its other 25 places.
        for number in range(25):
            self.assertEqual(self.limit.reserve(f"198.51.100.{number}"), 0)
        self.now += 50
        self.assertEqual(self.limit.reserve(PEER), 0)

    def test_success_gives_its_place_back(self):
        self.reserve(PEER, 4)
        for _ in range(5):
            self.now += 1
            self.assertEqual(self.limit.reserve(PEER), 0)
            self.limit.give_back(PEER)
        # The four failures still count, so one more failure fills the window.
        self.assertEqual(self.limit.reserve(PEER), 0)
        self.assertEqual(self.limit.reserve(PEER), 55)

    def test_give_back_without_a_place_does_nothing(self):
        self.reserve(PEER, 5)
        self.limit.give_back(OTHER)
        self.assertEqual(self.limit.reserve(PEER), 60)
        self.assertEqual(self.reserve(OTHER, 6), [0] * 5 + [60])

    def test_second_peer_has_its_own_window(self):
        self.reserve(PEER, 6)
        self.assertEqual(self.limit.reserve(OTHER), 0)

    def test_site_window(self):
        for number in range(10):
            self.assertEqual(self.reserve(f"198.51.100.{number}", 3), [0] * 3)
        self.now += 20
        self.assertEqual(self.limit.reserve(PEER), 40)
        self.limit.give_back("198.51.100.4")
        self.assertEqual(self.limit.reserve(PEER), 0)
        self.assertEqual(self.limit.reserve(OTHER), 40)

    def test_both_forms_of_an_address_are_one_peer(self):
        mapped = "::ffff:" + PEER
        self.assertEqual(self.reserve(PEER, 3) + self.reserve(mapped, 2), [0] * 5)
        self.assertEqual([self.limit.reserve(PEER), self.limit.reserve(mapped)], [60, 60])
        self.limit.give_back(mapped)
        self.assertEqual(self.limit.reserve(PEER), 0)

    def test_many_threads_at_once(self):
        # Switch threads as often as possible, so that a missing lock shows.
        self.addCleanup(sys.setswitchinterval, sys.getswitchinterval())
        sys.setswitchinterval(1e-6)
        start = threading.Barrier(40)
        answers = []

        def attempt():
            start.wait()
            answers.append(self.limit.reserve(PEER))

        threads = [threading.Thread(target=attempt) for _ in range(40)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sorted(answers), [0] * 5 + [60] * 35)


if __name__ == "__main__":
    unittest.main()
