"""The owner's stamp file: its rules by cause and kind, its checks, and what outlasts a restart.

All times are invented and given to `take`. Every file is in a folder of the test.
"""

import ast
import fcntl
import os
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from parlor_room import private
from parlor_room.room import wake_stamp
from parlor_room.room.wake_stamp import Limits, Taken, give_back, take

ROOT = Path(__file__).resolve().parents[1]
NOW = 1797724800.0
UNAVAILABLE = Taken(False, "unavailable")

# One process that takes COUNT wakes of one cause on its own clock and goes on when a rule lets it.
WORKER = """
import sys
from parlor_room.room.wake_stamp import Limits, take
path, cause, now, count = sys.argv[1], sys.argv[2], float(sys.argv[3]), int(sys.argv[4])
print("ready", flush=True)
sys.stdin.readline()
while count:
    taken = take(path, cause, "runner", Limits(), now)
    if taken.allowed:
        count -= 1
    elif taken.reason == "floor":
        now += taken.retry_after
"""


def floor(seconds):
    return Taken(False, "floor", float(seconds))


class StampCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="wake-stamp-test-")
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.path = self.folder / "wake.stamp"

    def put(self, *lines, mode=0o600):
        """Write lines given as (seconds from NOW, letter)."""
        self.path.write_text("".join(f"{NOW + at!r} {letter}\n" for at, letter in lines), encoding="ascii")
        self.path.chmod(mode)

    def lines(self):
        """The lines of the file as (seconds from NOW, letter)."""
        return [(float(line.split()[0]) - NOW, line.split()[1])
                for line in self.path.read_text(encoding="ascii").splitlines()]

    def take(self, cause="operator", kind="live", at=0, limits=Limits()):
        return take(str(self.path), cause, kind, limits, NOW + at)

    def assert_floor_then_free(self, seconds, **ask):
        """The wake is refused for exactly so many seconds, and the refusal changes no line."""
        before = self.path.read_bytes()
        self.assertEqual(self.take(**ask), floor(seconds))
        self.assertEqual(self.take(**ask, at=seconds - 0.5), floor(0.5))
        self.assertEqual(self.path.read_bytes(), before)
        self.assertIs(self.take(**ask, at=seconds).allowed, True)


class RuleTests(StampCase):
    def test_a_missing_file_allows_the_first_wake(self):
        for cause, letter in (("operator", "o"), ("auto", "a")):
            for kind in ("live", "runner"):
                with self.subTest(cause=cause, kind=kind):
                    self.path.unlink(missing_ok=True)
                    self.assertEqual(self.take(cause, kind), Taken(True, line=f"1797724800.0 {letter}"))
                    self.assertEqual(self.path.read_text(encoding="ascii"), f"1797724800.0 {letter}\n")
                    self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)

    def test_after_a_wake_of_any_cause_a_person_waits_2_seconds_and_an_automatic_wake_10(self):
        for before, cause, kind, wait in (("o", "operator", "live", 1), ("o", "operator", "runner", 1),
                                          ("a", "operator", "live", 1), ("a", "operator", "runner", 1),
                                          ("o", "auto", "live", 9), ("o", "auto", "runner", 9),
                                          ("a", "auto", "live", 9)):
            with self.subTest(before=before, cause=cause, kind=kind):
                self.put((-1, before))
                self.assert_floor_then_free(wait, cause=cause, kind=kind)

    def test_3_seconds_after_a_wake_by_a_person_only_a_person_wakes(self):
        self.put((-3, "o"))
        self.assertEqual(self.take("auto"), floor(7))
        self.assertIs(self.take("operator").allowed, True)

    def test_two_automatic_wakes_of_a_live_session_in_300_seconds(self):
        self.put((-200, "a"), (-150, "o"))
        self.assertIs(self.take("auto").allowed, True)
        self.put((-200, "a"), (-150, "o"), (-100, "a"))
        self.assert_floor_then_free(100, cause="auto")

    def test_one_automatic_start_of_a_runner_in_20_seconds(self):
        self.put((-15, "a"))
        self.assert_floor_then_free(5, cause="auto", kind="runner")

    def test_an_operator_wake_is_never_refused_by_the_automatic_rules(self):
        for kind in ("live", "runner"):
            with self.subTest(kind=kind):
                self.put((-30, "a"), (-20, "a"), (-10, "a"))
                self.assertIs(self.take("operator", kind, limits=Limits(auto_per_hour=1)).allowed, True)

    def test_the_wait_is_the_one_of_the_rule_that_ends_last(self):
        self.put((-250, "a"), (-3, "a"))
        self.assert_floor_then_free(50, cause="auto")
        self.put((-295, "a"), (-3, "a"))
        self.assert_floor_then_free(7, cause="auto")

    def test_the_operator_wakes_of_a_live_session_in_an_hour(self):
        lines = [(-2400 + 20 * step, "o") for step in range(120)]
        self.put(*lines[1:])
        self.assertIs(self.take().allowed, True)
        self.put(*lines)
        self.assert_floor_then_free(1200)
        self.put(*lines)
        self.assertIs(self.take("auto").allowed, True)
        # The number is for a live session. A runner has a number for all of its starts.
        self.put(*lines)
        self.assertIs(self.take(kind="runner").allowed, True)
        self.put((-60, "o"), (-30, "o"))
        self.assert_floor_then_free(3540, limits=Limits(operator_per_hour=2))

    def test_the_automatic_starts_of_a_runner_in_an_hour(self):
        limits = Limits(auto_per_hour=30, total_per_hour=60)
        lines = [(-1500 + 50 * step, "a") for step in range(30)]
        self.put(*lines[1:])
        self.assertIs(self.take("auto", "runner", limits=limits).allowed, True)
        self.put(*lines)
        self.assert_floor_then_free(2100, cause="auto", kind="runner", limits=limits)
        self.put(*lines)
        self.assertIs(self.take("operator", "runner", limits=limits).allowed, True)

    def test_a_runner_refuses_the_61st_start_of_either_cause(self):
        limits = Limits(total_per_hour=60)
        for step in range(60):
            cause = ("operator", "auto")[step % 2]
            self.assertIs(self.take(cause, "runner", 50 * step, limits).allowed, True)
        for cause in ("operator", "auto"):
            with self.subTest(cause=cause):
                self.assertEqual(self.take(cause, "runner", 3000, limits), floor(600))
        self.assertEqual(len(self.lines()), 60)
        self.assertIs(self.take("operator", "runner", 3600, limits).allowed, True)

    def test_a_line_of_more_than_an_hour_leaves_the_file(self):
        self.put((-5000, "o"), (-3600, "a"), (-3599, "o"))
        self.assertIs(self.take().allowed, True)
        self.assertEqual(self.lines(), [(-3599, "o"), (0, "o")])

    def test_two_endpoints_that_name_one_file_share_the_numbers(self):
        limits = Limits(operator_per_hour=2)
        self.assertIs(self.take(limits=limits).allowed, True)
        self.assertEqual(self.take(at=1, limits=limits), floor(1))
        self.assertIs(take(self.path, "operator", "live", limits, NOW + 10).allowed, True)
        self.assertEqual(self.take(at=20, limits=limits), floor(3580))

    def test_a_full_file_waits_and_is_never_made_unreadable(self):
        self.put(*[(-3500 + step, "o") for step in range(400)])
        self.assert_floor_then_free(100, kind="runner")
        self.assertEqual(len(self.lines()), 400)

    def test_a_limit_is_a_whole_number_from_1_to_336(self):
        for name in ("operator_per_hour", "auto_per_hour", "total_per_hour"):
            for value in (0, 337, -1, True, 1.5, "60"):
                with self.subTest(name=name, value=value), self.assertRaises(ValueError):
                    Limits(**{name: value})
            for value in (1, 336, None):
                with self.subTest(name=name, value=value):
                    self.assertEqual(getattr(Limits(**{name: value}), name), value)

    def test_another_cause_or_kind_is_an_error_and_writes_nothing(self):
        for cause, kind in (("o", "live"), (None, "live"), ("operator", "windows"), ("auto", None)):
            with self.subTest(cause=cause, kind=kind), self.assertRaises(ValueError):
                self.take(cause, kind)
        self.assertEqual(list(self.folder.iterdir()), [])


class GiveBackTests(StampCase):
    def test_a_line_taken_out_restores_the_file(self):
        self.put((-900, "o"), (-400, "a"))
        before = self.path.read_bytes()
        taken = self.take("auto")
        self.assertNotEqual(self.path.read_bytes(), before)
        self.assertIsNone(give_back(str(self.path), taken.line))
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)

    def test_the_first_line_taken_out_leaves_the_next_wake_free(self):
        give_back(self.path, self.take().line)
        self.assertEqual(self.lines(), [])
        self.assertIs(self.take(at=1).allowed, True)

    def test_only_the_named_line_goes_and_only_once(self):
        first = self.take("operator", "runner").line
        self.take("auto", "runner", 10)
        give_back(self.path, first)
        self.assertEqual(self.lines(), [(10, "a")])
        for line in (first, "", None, "a line"):
            with self.subTest(line=line):
                give_back(self.path, line)
                self.assertEqual(self.lines(), [(10, "a")])

    def test_one_of_two_equal_lines_stays(self):
        self.put((0, "o"), (0, "o"))
        give_back(self.path, f"{NOW!r} o")
        self.assertEqual(self.lines(), [(0, "o")])

    def test_a_file_that_fails_its_checks_is_left_alone(self):
        self.put((0, "o"), mode=0o644)
        self.assertIsNone(give_back(self.path, f"{NOW!r} o"))
        self.assertEqual(self.lines(), [(0, "o")])

    def test_a_missing_file_stays_missing(self):
        give_back(self.path, f"{NOW!r} o")
        self.assertFalse(self.path.exists())


class ClockTests(StampCase):
    def test_a_clock_set_back_waits_one_window(self):
        self.put((-100, "o"), (0, "o"))
        self.assertEqual(self.take(at=-3600), floor(2))
        # Written back by the refused look. Else the next look would wait again.
        self.assertEqual(self.lines(), [(-3600, "o"), (-3600, "o")])
        self.assertEqual(self.take(at=-3599), floor(1))
        self.assertIs(self.take(at=-3598).allowed, True)
        self.assertEqual(self.lines(), [(-3600, "o"), (-3600, "o"), (-3598, "o")])

    def test_a_clock_set_back_holds_automatic_wakes_for_their_window(self):
        self.put((-100, "a"), (0, "a"))
        self.assertEqual(self.take("auto", at=-3600), floor(300))
        self.assertEqual(self.take("auto", at=-3301), floor(1))
        self.assertIs(self.take("auto", at=-3300).allowed, True)

    def test_only_the_lines_ahead_of_the_clock_change(self):
        self.put((-500, "a"), (50, "o"))
        self.assertEqual(self.take(), floor(2))
        self.assertEqual(self.lines(), [(-500, "a"), (0, "o")])

    def test_a_time_that_cannot_be_written_back_is_unavailable(self):
        self.put((50, "o"))
        with patch.object(wake_stamp.os, "replace", side_effect=OSError("full")):
            self.assertEqual(self.take(), UNAVAILABLE)
        self.assertEqual(self.lines(), [(50, "o")])

    def test_a_clock_without_a_usable_time_is_unavailable(self):
        for now in (float("nan"), float("inf"), -1.0, 1e15):
            with self.subTest(now=now):
                self.assertEqual(take(self.path, "operator", "live", Limits(), now), UNAVAILABLE)
        self.assertFalse(self.path.exists())


class CheckTests(StampCase):
    def assert_unavailable(self):
        """Both causes are refused, also when every limit would be over."""
        for cause in ("operator", "auto"):
            for at in (0, 7200):
                self.assertEqual(self.take(cause, at=at), UNAVAILABLE)

    def test_a_link_is_refused(self):
        self.put((-900, "o"))
        target = self.folder / "other.stamp"
        self.path.rename(target)
        before = target.read_bytes()
        self.path.symlink_to(target)
        self.assert_unavailable()
        self.assertEqual(target.read_bytes(), before)
        # A link to nothing is not a missing file.
        target.unlink()
        self.assert_unavailable()
        self.assertTrue(self.path.is_symlink())

    def test_another_kind_of_file_is_refused(self):
        os.mkfifo(self.path, 0o600)
        self.assert_unavailable()
        self.path.unlink()
        self.path.mkdir(0o700)
        self.assert_unavailable()

    def test_a_wrong_mode_is_refused(self):
        for mode in (0o644, 0o640, 0o660, 0o700, 0o400):
            with self.subTest(mode=oct(mode)):
                self.path.unlink(missing_ok=True)
                self.put((-900, "o"), mode=mode)
                self.assert_unavailable()
                self.assertEqual(self.lines(), [(-900, "o")])

    def test_a_wrong_owner_is_refused(self):
        self.put((-900, "o"))
        real = os.fstat

        def other_owner(descriptor):
            fields = list(real(descriptor))
            fields[stat.ST_UID] += 1
            return os.stat_result(fields)

        with patch.object(wake_stamp.os, "fstat", side_effect=other_owner):
            self.assert_unavailable()
        self.assertEqual(self.lines(), [(-900, "o")])
        self.assertIs(self.take().allowed, True)

    def test_a_folder_that_others_can_write_or_own_is_refused(self):
        for mode in (0o770, 0o707):
            with self.subTest(mode=oct(mode)):
                self.folder.chmod(mode)
                self.assert_unavailable()
        self.folder.chmod(0o700)
        with patch.object(wake_stamp.os, "geteuid", return_value=os.geteuid() + 1):
            self.assert_unavailable()
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_a_missing_folder_is_refused_and_not_made(self):
        path = self.folder / "none" / "wake.stamp"
        self.assertEqual(take(path, "operator", "live", Limits(), NOW), UNAVAILABLE)
        self.assertFalse(path.parent.exists())

    def test_a_bad_line_is_refused(self):
        good = f"{NOW - 900!r} o\n".encode()
        for bad in (b"\n", b"a line\n", b"1797724000.0\n", b"1797724000.0 x\n", b"1797724000.0 O\n", b"nan o\n",
                    b"inf a\n", b"-5.0 o\n", b"1e9 o\n", b"1_797_724_000.0 o\n", b"1797724000.0  o\n",
                    b" 1797724000.0 o\n", b"1797724000.0 o \n", b"1797724000.0 o\r\n", b"1797724000.0 o a\n",
                    b"\xd9\xa1.0 o\n", b"\xff\n", b"1797724000.0 o", b"1797724", b"\0" * 20):
            with self.subTest(bad=bad):
                self.path.write_bytes(good + bad)
                self.path.chmod(0o600)
                self.assert_unavailable()
                self.assertEqual(self.path.read_bytes(), good + bad)

    def test_lines_out_of_order_are_refused(self):
        self.put((-500, "o"), (-900, "a"))
        self.assert_unavailable()
        self.assertEqual(self.lines(), [(-500, "o"), (-900, "a")])

    def test_more_than_400_lines_are_refused(self):
        # All of them are old, so 400 lines are no limit and 401 lines are a file that nobody here wrote.
        self.put(*[(-9000 + step, "o") for step in range(401)])
        self.assert_unavailable()
        self.put(*[(-9000 + step, "o") for step in range(400)])
        self.assertIs(self.take().allowed, True)
        self.path.write_bytes(b"1" * 1_000_000)
        self.assert_unavailable()

    def test_a_stamp_that_cannot_be_written_or_synced_is_no_stamp(self):
        self.put((-900, "o"))
        for call in ("replace", "fsync"):
            with self.subTest(call=call), patch.object(wake_stamp.os, call, side_effect=OSError("full")):
                self.assertEqual(self.take(), UNAVAILABLE)
            self.assertEqual(self.lines(), [(-900, "o")])
        self.assertEqual(sorted(path.name for path in self.folder.iterdir()), ["wake.stamp", "wake.stamp.lock"])

    def test_the_line_is_synced_before_it_takes_its_name(self):
        order = []
        sync, replace = os.fsync, os.replace
        with patch.object(wake_stamp.os, "fsync", side_effect=lambda fd: order.append("sync") or sync(fd)), \
                patch.object(wake_stamp.os, "replace",
                             side_effect=lambda *names: order.append("replace") or replace(*names)):
            self.assertIs(self.take().allowed, True)
        self.assertEqual(order, ["sync", "replace", "sync"])


class LockTests(StampCase):
    def hold(self):
        descriptor = os.open(f"{self.path}.lock", os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, descriptor)
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        return descriptor

    def test_a_call_waits_for_the_lock_and_then_reads(self):
        held = self.hold()
        answers = []
        with patch.object(wake_stamp, "LOCK_WAIT", 30):
            waiting = threading.Thread(target=lambda: answers.append(self.take(at=1)))
            waiting.start()
            waiting.join(0.2)
            self.assertEqual((answers, self.path.exists()), ([], False))
            # The holder's line counts for the call that waited.
            self.put((0, "o"))
            fcntl.flock(held, fcntl.LOCK_UN)
            waiting.join(30)
        self.assertEqual(answers, [floor(1)])

    def test_a_lock_that_stays_held_is_unavailable(self):
        self.put((-900, "o"))
        self.hold()
        with patch.object(wake_stamp, "LOCK_WAIT", 0.05):
            self.assertEqual(self.take(), UNAVAILABLE)
            self.assertIsNone(give_back(self.path, f"{NOW - 900!r} o"))
        self.assertEqual(self.lines(), [(-900, "o")])

    def test_a_link_in_place_of_the_lock_is_refused(self):
        Path(f"{self.path}.lock").symlink_to(self.folder / "elsewhere")
        self.assertEqual(self.take(), UNAVAILABLE)
        self.assertFalse((self.folder / "elsewhere").exists())

    def start(self, cause, count):
        worker = subprocess.Popen([sys.executable, "-c", WORKER, str(self.path), cause, repr(NOW), str(count)],
                                  cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.addCleanup(worker.stdout.close)
        self.addCleanup(worker.wait)
        self.addCleanup(worker.kill)
        self.assertEqual(worker.stdout.readline(), "ready\n")
        return worker

    def test_two_processes_that_take_at_once_both_keep_their_lines(self):
        # 40 each stay inside one hour of the invented clock, so no line leaves by its age.
        workers = [self.start(cause, 40) for cause in ("operator", "auto")]
        for worker in workers:
            worker.stdin.write("go\n")
            worker.stdin.close()
        for worker in workers:
            self.assertEqual(worker.wait(120), 0)
        letters = [letter for _, letter in self.lines()]
        self.assertEqual((letters.count("o"), letters.count("a")), (40, 40))

    def test_the_limit_holds_after_a_restart(self):
        worker = self.start("auto", 2)
        worker.stdin.write("go\n")
        worker.stdin.close()
        self.assertEqual(worker.wait(60), 0)
        # That process is gone; its two lines, 20 seconds apart, are not.
        self.assertEqual(self.lines(), [(0, "a"), (20, "a")])
        self.assertEqual(self.take("auto", at=40), floor(260))
        self.assertEqual(self.take("operator", at=21), floor(1))


class ModuleTests(unittest.TestCase):
    def test_only_private_and_the_standard_library_are_needed(self):
        for module in (wake_stamp, private):
            with self.subTest(module=module.__name__):
                self.check_imports(module)

    def check_imports(self, module):
        tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
        names = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names.update(alias.name.partition(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                if module is wake_stamp and node.level == 2 and node.module is None:
                    self.assertEqual([alias.name for alias in node.names], ["private"])
                    continue
                self.assertEqual(node.level, 0)
                names.add(node.module.partition(".")[0])
        self.assertTrue(names)
        self.assertLessEqual(names, set(sys.stdlib_module_names))


if __name__ == "__main__":
    unittest.main()
