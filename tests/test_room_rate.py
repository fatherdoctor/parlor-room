"""The rolling-window counter, over a real store in a temporary folder. All buckets and actions are invented."""

import tempfile
import unittest
from collections import namedtuple
from pathlib import Path
from unittest.mock import patch

from parlor_room.room import rate, store
from parlor_room.room.pipeline import Refusal

NOW = 1797724800.0
BUCKET = "human_post:device-1"

Room = namedtuple("Room", "id database kind")


class RateTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.now = NOW
        clock = patch.object(store, "CLOCK", lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        store.configure([Room("desk", str(Path(folder.name) / "desk.sqlite3"), "local")])
        self.addCleanup(store.configure, ())

    def charge(self, action_id, bucket=BUCKET, limit=2, window_s=60):
        with store.transaction("desk") as tx:
            return rate.charge(tx, bucket, action_id, limit, window_s)

    def retry_after(self, limit=2, window_s=60):
        with store.transaction("desk") as tx:
            return rate.retry_after(tx, BUCKET, limit, window_s)

    def test_the_module_is_built(self):
        self.assertIs(rate.BUILT, True)

    def test_a_full_window_refuses_until_the_oldest_charge_leaves_it(self):
        self.assertIs(self.charge("a"), True)
        self.now += 20
        self.assertIs(self.charge("b"), True)
        self.assertIs(self.charge("c"), False)
        self.now = NOW + 59
        self.assertIs(self.charge("c"), False)
        self.now = NOW + 60
        self.assertIs(self.charge("c"), True)
        self.assertIs(self.charge("d"), False)

    def test_one_action_counts_once_and_passes_in_a_full_window(self):
        for action_id in ("a", "a", "b", "a", "b"):
            self.assertIs(self.charge(action_id), True)
        self.assertIs(self.charge("c"), False)

    def test_an_action_that_left_the_window_counts_again(self):
        self.charge("a")
        self.now += 60
        self.assertIs(self.charge("a", limit=1), True)
        self.assertIs(self.charge("b", limit=1), False)

    def test_a_limit_of_zero_allows_nothing(self):
        self.assertIs(self.charge("a", limit=0), False)
        self.assertEqual(self.retry_after(limit=0), 60)

    def test_two_buckets_do_not_share_a_count(self):
        self.charge("a", limit=1)
        self.assertIs(self.charge("a", bucket="human_post:device-2", limit=1), True)
        self.assertIs(self.charge("b", limit=1), False)

    def test_a_short_window_does_not_forget_the_charges_of_a_longer_one(self):
        self.charge("a", window_s=3600)
        self.now += 120
        self.assertIs(self.charge("b", limit=1, window_s=60), True)
        self.assertIs(self.charge("c", limit=2, window_s=3600), False)

    def test_old_charges_are_deleted(self):
        self.charge("a")
        self.now += 3600
        self.charge("b")
        with store.transaction("desk") as tx:
            rows = tx.execute("SELECT action_id FROM rate_buckets").fetchall()
        self.assertEqual([row[0] for row in rows], ["b"])

    def test_a_charge_rolls_back_with_its_transaction(self):
        with self.assertRaises(Refusal):
            with store.transaction("desk") as tx:
                self.assertIs(rate.charge(tx, BUCKET, "a", 1, 60), True)
                raise Refusal(422, "invalid_message")
        self.assertIs(self.charge("b", limit=1), True)

    def test_a_released_charge_frees_its_place_once(self):
        self.charge("a")
        self.charge("b")
        with store.transaction("desk") as tx:
            rate.release(tx, BUCKET, "a")
            rate.release(tx, BUCKET, "a")
        self.assertIs(self.charge("c"), True)
        self.assertIs(self.charge("d"), False)

    def test_a_release_of_an_unknown_action_changes_nothing(self):
        self.charge("a")
        self.charge("b")
        with store.transaction("desk") as tx:
            rate.release(tx, BUCKET, "z")
            rate.release(tx, "human_post:device-2", "a")
        self.assertIs(self.charge("c"), False)

    def test_the_wait_is_whole_seconds_until_there_is_room(self):
        self.assertEqual(self.retry_after(), 0)
        self.charge("a")
        self.now += 10.5
        self.charge("b")
        self.assertEqual(self.retry_after(), 50)
        self.assertEqual(self.retry_after(limit=3), 0)
        # With a lower limit both charges must leave.
        self.assertEqual(self.retry_after(limit=1), 60)
        self.now += 50
        self.assertEqual(self.retry_after(), 0)

    def test_with_the_clock_set_back_a_full_bucket_is_free_after_one_window(self):
        self.charge("a")
        self.charge("b")
        self.now = NOW - 3600
        self.assertIs(self.charge("c"), False)
        self.assertEqual(self.retry_after(), 60)
        self.now += 60
        self.assertIs(self.charge("c"), True)

    def test_the_corrected_time_outlives_the_refusal_that_found_it(self):
        self.charge("a")
        self.charge("b")
        self.now = NOW - 3600
        # As the pipeline does: a full bucket raises, and the transaction rolls back.
        with self.assertRaises(Refusal):
            with store.transaction("desk") as tx:
                tx.execute("INSERT INTO rate_buckets VALUES ('other', 'x', 1)")
                self.assertIs(rate.charge(tx, BUCKET, "c", 2, 60), False)
                raise Refusal(429, "rate_limited", rate.retry_after(tx, BUCKET, 2, 60))
        with store.transaction("desk") as tx:
            rows = tx.execute("SELECT bucket, at FROM rate_buckets").fetchall()
        # Only the correction stayed.
        self.assertEqual([tuple(row) for row in rows], [(BUCKET, NOW - 3600)] * 2)
        self.now += 60
        self.assertIs(self.charge("c"), True)

    def test_healthy_needs_the_table(self):
        with store.transaction("desk") as tx:
            self.assertIs(rate.healthy(tx), True)
            tx.execute("DROP TABLE rate_buckets")
            self.assertIs(rate.healthy(tx), False)
        self.assertIs(rate.healthy(None), False)


if __name__ == "__main__":
    unittest.main()
