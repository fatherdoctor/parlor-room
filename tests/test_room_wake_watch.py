"""The watch of the owner's side that sends the `idle` note (design, section 4.4).

The clock is simulated, and `is_idle` and `signal` are fakes. The transcript is an invented file in a temporary
folder. The tests call `step()` themselves; no test starts a thread.
"""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from parlor_room.room import wake_watch


class WatchCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "invented.jsonl"
        self.path.write_text("one invented line\n")
        self.fd = os.open(self.path, os.O_RDONLY)
        self.addCleanup(os.close, self.fd)
        self.now = 5000.0
        self.began = self.now
        self.idle = False
        self.asked = []
        self.signals = []
        self.watch = wake_watch.Watch(self.fd, self.is_idle, self.signal, clock=lambda: self.now)

    def is_idle(self):
        self.asked.append(self.now - self.began)
        if isinstance(self.idle, Exception):
            raise self.idle
        return self.idle

    def signal(self):
        self.signals.append(self.now - self.began)

    def grow(self):
        with self.path.open("a") as transcript:
            transcript.write("another invented line\n")

    def look(self, seconds=2):
        """One look, then the clock moves on."""
        going = self.watch.step()
        self.now += seconds
        return going

    def assert_ended(self):
        """Later looks do nothing at all, whatever the file and the session do."""
        asked, signals = list(self.asked), list(self.signals)
        self.idle = True
        with patch.object(wake_watch.os, "fstat") as fstat:
            for _ in range(10):
                self.assertIs(self.look(), False)
        fstat.assert_not_called()
        self.assertEqual((self.asked, self.signals), (asked, signals))


class LookTests(WatchCase):
    def test_the_module_is_built(self):
        self.assertIs(wake_watch.BUILT, True)

    def test_each_look_is_one_fstat_and_reads_no_text(self):
        with patch.object(wake_watch.os, "fstat", wraps=os.fstat) as fstat:
            for count in range(1, 11):
                self.assertIs(self.look(), True)
                self.assertEqual(fstat.call_count, count)
        fstat.assert_called_with(self.fd)
        self.assertEqual(os.lseek(self.fd, 0, os.SEEK_CUR), 0)

    def test_a_file_that_grows_causes_no_idle_check(self):
        self.idle = True
        for _ in range(30):
            self.grow()
            self.assertIs(self.look(), True)
        self.assertEqual((self.asked, self.signals), ([], []))

    def test_a_change_of_the_time_alone_counts_as_a_change(self):
        self.idle = True
        for second in range(30):
            os.utime(self.path, (1797724800 + second, 1797724800 + second))
            self.assertIs(self.look(), True)
        self.assertEqual((self.asked, self.signals), ([], []))

    def test_one_look_is_not_enough(self):
        self.idle = True
        self.assertIs(self.look(), True)
        self.assertEqual(self.asked, [])

    def test_a_quiet_file_with_a_dialog_is_checked_every_10_seconds_and_never_signalled(self):
        for _ in range(31):
            self.assertIs(self.look(), True)
        self.assertEqual(self.asked, [2, 12, 22, 32, 42, 52])
        self.assertEqual(self.signals, [])

    def test_more_frequent_looks_make_no_more_checks(self):
        for _ in range(42):
            self.look(seconds=0.5)
        self.assertEqual(self.asked, [0.5, 10.5, 20.5])

    def test_a_change_makes_the_next_check_wait_for_two_equal_looks(self):
        for _ in range(6):
            self.look()
        self.assertEqual(self.asked, [2])
        self.grow()
        self.look()
        self.assertEqual(self.asked, [2])
        self.look()
        self.assertEqual(self.asked, [2, 14])

    def test_a_change_between_two_checks_does_not_shorten_the_10_seconds(self):
        self.look()
        self.look()
        self.grow()
        for _ in range(5):
            self.look()
        self.assertEqual(self.asked, [2, 12])


class EndTests(WatchCase):
    def test_ready_sends_one_signal_and_ends_the_watch(self):
        self.idle = True
        self.assertIs(self.look(), True)
        self.assertIs(self.look(), False)
        self.assertEqual((self.asked, self.signals), ([2], [2]))
        self.assert_ended()

    def test_ready_after_a_dialog_sends_the_signal_at_the_next_check(self):
        for _ in range(3):
            self.look()
        self.idle = True
        while self.look():
            pass
        self.assertEqual((self.asked, self.signals), ([2, 12], [12]))

    def test_a_word_in_place_of_true_is_not_ready(self):
        self.idle = "busy"
        for _ in range(3):
            self.assertIs(self.look(), True)
        self.assertEqual((self.asked, self.signals), ([2], []))

    def test_a_signal_that_raises_ends_the_watch_without_a_second_try(self):
        tried = []

        def signal():
            tried.append(self.now)
            raise OSError("the invented room does not answer")

        self.watch = wake_watch.Watch(self.fd, self.is_idle, signal, clock=lambda: self.now)
        self.idle = True
        self.assertIs(self.look(), True)
        self.assertIs(self.look(), False)
        self.assert_ended()
        self.assertEqual(len(tried), 1)

    def test_stop_ends_the_watch(self):
        self.look()
        self.watch.stop()
        self.assert_ended()
        self.assertEqual((self.asked, self.signals), ([], []))
        self.watch.stop()

    def test_a_stop_during_the_idle_check_sends_no_signal(self):
        def is_idle():
            self.watch.stop()
            return True

        self.watch = wake_watch.Watch(self.fd, is_idle, self.signal, clock=lambda: self.now)
        self.assertIs(self.look(), True)
        self.assertIs(self.look(), False)
        self.assertEqual(self.signals, [])

    def test_the_watch_ends_by_itself_after_60_minutes(self):
        for _ in range(1800):
            self.assertIs(self.look(), True)
        self.assertEqual(self.now - self.began, 3600)
        self.assertEqual((len(self.asked), self.asked[-1]), (360, 3592))
        self.assert_ended()
        self.assertEqual(self.signals, [])

    def test_a_growing_file_does_not_extend_the_60_minutes(self):
        for _ in range(60):
            self.grow()
            self.assertIs(self.look(seconds=60), True)
        self.assert_ended()

    def test_a_held_input_lock_is_a_busy_session(self):
        self.idle = BlockingIOError("the lock is held")
        for _ in range(3):
            self.assertIs(self.look(), True)
        self.idle = True
        while self.look():
            pass
        self.assertEqual((self.asked, self.signals), ([2, 12], [12]))

    def test_an_idle_check_that_fails_ends_the_watch_with_no_signal(self):
        self.idle = RuntimeError("the invented pane is gone")
        self.assertIs(self.look(), True)
        self.assertIs(self.look(), False)
        self.assertEqual((self.asked, self.signals), ([2], []))
        self.assert_ended()

    def test_a_transcript_that_cannot_be_looked_at_ends_the_watch(self):
        self.idle = True
        with patch.object(wake_watch.os, "fstat", side_effect=OSError("bad descriptor")):
            self.assertIs(self.look(), False)
        self.assert_ended()
        self.assertEqual(self.signals, [])


class ThreadTests(WatchCase):
    """`start()` with a fake thread: the test runs the thread's body itself."""

    def test_start_looks_every_2_seconds_in_one_daemon_thread(self):
        with patch.object(wake_watch.threading, "Thread") as thread:
            self.watch.start()
            with self.assertRaises(RuntimeError):
                self.watch.start()
        thread.assert_called_once()
        self.assertIs(thread.call_args.kwargs["daemon"], True)
        thread.return_value.start.assert_called_once_with()

        waits = []

        def wait(seconds):
            waits.append(seconds)
            self.now += seconds
            self.idle = self.now - self.began >= 12
            return False

        with patch.object(self.watch._ended, "wait", wait):
            thread.call_args.kwargs["target"]()
        self.assertEqual(waits, [2] * 6)
        self.assertEqual((self.asked, self.signals), ([2, 12], [12]))

    def test_a_stop_ends_the_wait_between_two_looks(self):
        with patch.object(wake_watch.threading, "Thread") as thread:
            self.watch.start()
        waits = []

        def wait(seconds):
            waits.append(seconds)
            self.watch.stop()
            return self.watch._ended.is_set()

        with patch.object(self.watch._ended, "wait", wait), \
                patch.object(wake_watch.os, "fstat", wraps=os.fstat) as fstat:
            thread.call_args.kwargs["target"]()
        self.assertEqual(waits, [2])
        self.assertEqual(fstat.call_count, 1)


if __name__ == "__main__":
    unittest.main()
