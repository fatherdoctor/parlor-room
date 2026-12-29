"""The wake ledger: the rules by cause and kind, the shared file and its checks, the lock, and the clock.

Every member, room and time is invented. Each test has its own ledger in its own temporary folder.
"""

import fcntl
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room.room import pipeline, wake_ledger
from parlor_room.room.pipeline import Decision, WakeAnswer, WakeContext

from room_fakes import FakeRoom

ROOT = Path(__file__).resolve().parents[1]
NOW = 1797724800.0
YES = Decision(True)
UNAVAILABLE = Decision(False, "unavailable")


def floor(seconds):
    return Decision(False, "floor", seconds)


def action(number):
    return f"{number:032x}"


class LedgerCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="wake-ledger-test-")
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name) / "state"
        self.folder.mkdir(mode=0o700)
        self.path = self.folder / "wake-ledger.jsonl"
        self.lock = self.folder / "wake-ledger.jsonl.lock"
        # Puts the module back as it was, whatever the test configures.
        ledger = patch.object(wake_ledger, "LEDGER", wake_ledger.Ledger())
        ledger.start()
        self.addCleanup(ledger.stop)
        wake_ledger.configure(str(self.path))
        self.count = 0

    def charge(self, after=0, cause="auto", member="claude-a", kind="live", source="room:desk", number=None):
        """One charge with a new action ID, `after` seconds from NOW."""
        self.count += 1
        return wake_ledger.charge(member, action(number or self.count), cause, kind, source, NOW + after)

    def next(self, after=0, cause="auto", member="claude-a", kind="live"):
        return wake_ledger.next_allowed(member, cause, kind, NOW + after)

    def lines(self):
        return [json.loads(line) for line in self.path.read_text().splitlines()]

    def line(self, after=0, **fields):
        return {"member": "claude-a", "action": "f0" * 16, "at": NOW + after, "cause": "auto", "kind": "live",
                "source": "mailbox", **fields}

    def put(self, *lines):
        """The file as another wake source of the account leaves it."""
        self.path.write_text("".join(json.dumps(line) + "\n" for line in lines))
        self.path.chmod(0o600)


class RuleTests(LedgerCase):
    def test_the_line_has_the_written_form(self):
        self.assertEqual(self.charge(cause="operator"), YES)
        self.assertEqual(self.path.read_text(),
                         '{"member": "claude-a", "action": "' + action(1) + '", "at": 1797724800.0, '
                         '"cause": "operator", "kind": "live", "source": "room:desk"}\n')
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.lock.stat().st_mode & 0o777, 0o600)
        self.assertEqual(sorted(self.folder.iterdir()), [self.path, self.lock])

    def test_after_a_wake_of_any_cause_a_person_waits_2_seconds_and_an_automatic_wake_10(self):
        for kind in ("live", "runner"):
            for first in ("operator", "auto"):
                for second in ("operator", "auto"):
                    with self.subTest(kind=kind, first=first, second=second):
                        self.path.unlink(missing_ok=True)
                        self.assertEqual(self.charge(0, first, kind=kind), YES)
                        # A runner's automatic start after an automatic one waits for its own, longer rule.
                        end = 2 if second == "operator" else 20 if (kind, first) == ("runner", "auto") else 10
                        self.assertEqual(self.charge(1, second, kind=kind), floor(end - 1))
                        self.assertEqual(self.charge(end - 0.5, second, kind=kind), floor(0.5))
                        self.assertEqual(self.charge(end, second, kind=kind), YES)

    def test_3_seconds_after_a_wake_by_a_person_only_a_person_wakes(self):
        self.charge(0, "operator")
        self.assertEqual(self.charge(3, "auto"), floor(7))
        self.assertEqual(self.charge(3, "operator"), YES)

    def test_a_live_member_has_two_automatic_wakes_in_300_seconds(self):
        self.assertEqual(self.charge(0), YES)
        self.assertEqual(self.charge(100), YES)
        self.assertEqual(self.charge(120), floor(180))
        self.assertEqual(self.charge(299), floor(1))
        self.assertEqual(self.charge(300), YES)
        # The window rolls: the wake at 100 is now the older of the two.
        self.assertEqual(self.charge(320), floor(80))
        self.assertEqual(self.charge(400), YES)

    def test_the_longer_of_two_waits_counts(self):
        self.charge(0)
        self.charge(295)
        self.assertEqual(self.charge(296), floor(9))

    def test_a_runner_has_one_automatic_start_in_20_seconds(self):
        self.assertEqual(self.charge(0, kind="runner"), YES)
        self.assertEqual(self.charge(12, kind="runner"), floor(8))
        self.assertEqual(self.charge(20, kind="runner"), YES)
        self.assertEqual(self.charge(40, kind="runner"), YES)

    def test_the_automatic_rules_never_refuse_an_operator_wake(self):
        for kind in ("live", "runner"):
            with self.subTest(kind=kind):
                self.path.unlink(missing_ok=True)
                self.charge(0, kind=kind)
                self.charge(20, kind=kind)
                # An automatic wake is refused at this moment, and an operator-caused one is not.
                self.assertEqual(self.charge(30, kind=kind), floor(270 if kind == "live" else 10))
                self.assertEqual(self.charge(30, "operator", kind=kind), YES)
                for after in range(40, 400, 10):
                    self.assertEqual(self.charge(after, "operator", kind=kind), YES)

    def test_an_operator_wake_uses_no_automatic_place(self):
        self.charge(0, "operator")
        self.charge(10, "operator")
        self.assertEqual(self.charge(20), YES)
        self.assertEqual(self.charge(30), YES)
        self.assertEqual(self.charge(40), floor(280))

    def test_each_member_has_its_own_rules(self):
        self.assertEqual(self.charge(0), YES)
        self.assertEqual(self.charge(0, member="gemini-b"), YES)
        self.assertEqual(self.charge(1), floor(9))

    def test_a_refusal_adds_no_line(self):
        self.charge(0)
        before = self.path.read_bytes()
        self.charge(5)
        self.assertEqual(self.path.read_bytes(), before)

    def test_an_unknown_cause_is_automatic(self):
        self.assertEqual(self.charge(0, "invented"), YES)
        self.assertEqual(self.lines()[0]["cause"], "auto")
        self.charge(10, "invented")
        self.assertEqual(self.charge(20, "invented"), floor(280))

    def test_a_charge_that_would_spoil_the_file_is_refused_and_writes_nothing(self):
        good = ("claude-a", action(1), "auto", "live", "room:desk", NOW)
        for place, value in ((0, ""), (0, None), (1, 7), (3, "invented"), (3, ["live"]), (4, None),
                             (5, float("nan")), (5, float("inf")), (5, -1.0), (5, "now"), (5, True)):
            with self.subTest(place=place, value=value):
                args = list(good)
                args[place] = value
                self.assertEqual(wake_ledger.charge(*args), UNAVAILABLE)
                self.assertFalse(self.path.exists())
        self.assertEqual(wake_ledger.charge(*good), YES)

    def test_an_action_that_has_a_line_gets_no_second_one(self):
        self.charge(0, number=7)
        self.assertEqual(self.charge(100, number=7), UNAVAILABLE)
        self.assertEqual(self.charge(100, member="gemini-b", number=7), UNAVAILABLE)
        self.assertEqual(len(self.lines()), 1)

    def test_next_allowed_gives_the_wait_of_each_cause_and_charges_nothing(self):
        self.assertEqual((self.next(), self.next(cause="operator")), (0, 0))
        self.assertFalse(self.path.exists())
        self.charge(0)
        self.charge(155)
        before = self.path.read_bytes()
        self.assertEqual((self.next(156), self.next(156, "operator")), (144, 1))
        self.assertEqual((self.next(300), self.next(300, "operator")), (0, 0))
        self.assertEqual(self.next(160, member="gemini-b"), 0)
        self.assertEqual(self.path.read_bytes(), before)
        self.charge(0, member="planner-b", kind="runner")
        self.assertEqual(self.next(5, member="planner-b", kind="runner"), 15)
        self.assertEqual(self.next(1, "operator", "planner-b", "runner"), 1)


class SharedFileTests(LedgerCase):
    def test_a_line_of_another_source_counts_and_stays(self):
        other = self.line(0, note="kept")
        self.put(other)
        self.assertEqual(self.charge(1, "operator"), floor(1))
        self.assertEqual(self.charge(10), YES)
        self.assertEqual(self.charge(20), floor(280))
        self.assertEqual(self.lines()[0], other)

    def test_two_rooms_share_the_rules_of_one_member(self):
        self.charge(0, source="room:desk")
        self.charge(10, source="room:claude-direct")
        self.assertEqual(self.charge(20, source="room:desk"), floor(280))

    def test_a_line_without_a_known_cause_counts_as_automatic(self):
        without = self.line(0, action="f1" * 16)
        del without["cause"]
        self.put(without, self.line(10, action="f2" * 16, cause="invented"))
        self.assertEqual(self.charge(30), floor(270))
        self.assertEqual(self.charge(30, "operator"), YES)

    def test_the_order_of_the_lines_does_not_matter(self):
        self.put(self.line(100, action="f1" * 16), self.line(0, action="f2" * 16))
        self.assertEqual(self.charge(101, "operator"), floor(1))
        self.assertEqual(self.charge(150), floor(150))

    def test_a_line_older_than_an_hour_is_dropped(self):
        self.put(self.line(-3601, action="f1" * 16), self.line(-3600, action="f2" * 16))
        self.assertEqual(self.charge(0), YES)
        self.assertEqual([line["action"] for line in self.lines()], ["f2" * 16, action(1)])

    def test_void_takes_out_its_own_line_only(self):
        other = self.line(0, member="gemini-b")
        self.put(other)
        self.charge(0, number=1)
        self.charge(20, number=2)
        self.assertIsNone(wake_ledger.void(action(1)))
        self.assertEqual([line["action"] for line in self.lines()], [other["action"], action(2)])
        # The place of the voided wake is free again, and the newer wake still holds its floor.
        self.assertEqual(self.charge(25, number=3), floor(5))
        self.assertEqual(self.charge(30, number=3), YES)

    def test_void_of_an_unknown_action_changes_nothing(self):
        self.assertIsNone(wake_ledger.void(action(9)))
        self.assertFalse(self.path.exists())
        self.charge(0)
        before = self.path.stat().st_ino
        wake_ledger.void(action(9))
        self.assertEqual(self.path.stat().st_ino, before)

    def test_a_voided_wake_can_go_again_at_once(self):
        self.charge(0, number=1)
        wake_ledger.void(action(1))
        self.assertEqual(self.lines(), [])
        self.assertEqual(self.charge(1), YES)

    def test_the_ledger_outlasts_a_restart(self):
        self.charge(0)
        wake_ledger.configure(str(self.path))
        self.assertEqual(self.charge(5), floor(5))


class ClockTests(LedgerCase):
    HOUR = 3600

    def test_a_clock_set_back_delays_an_operator_wake_by_two_seconds(self):
        self.charge(self.HOUR, "operator")
        self.assertEqual(self.charge(0, "operator"), floor(2))
        # The refusal wrote the time back: from there the line ages.
        self.assertEqual(self.lines()[0]["at"], NOW)
        self.assertEqual(self.charge(1, "operator"), floor(1))
        self.assertEqual(self.charge(2, "operator"), YES)

    def test_a_clock_set_back_delays_an_automatic_wake_by_one_window(self):
        for kind, times, window in (("live", (0, 100), 300), ("runner", (0,), 20)):
            with self.subTest(kind=kind):
                self.path.unlink(missing_ok=True)
                for after in times:
                    self.assertEqual(self.charge(self.HOUR + after, kind=kind), YES)
                self.assertEqual(self.charge(0, kind=kind), floor(window))
                self.assertEqual(self.charge(window - 1, kind=kind), floor(1))
                self.assertEqual(self.charge(window, kind=kind), YES)

    def test_the_read_of_the_allowance_writes_the_time_back_too(self):
        self.charge(self.HOUR, "operator")
        self.assertEqual(self.next(0, "operator"), 2)
        self.assertEqual(self.lines()[0]["at"], NOW)
        self.assertEqual(self.next(2, "operator"), 0)

    def test_a_late_line_of_another_member_is_written_back_too(self):
        self.put(self.line(self.HOUR, member="gemini-b"))
        self.assertEqual(self.charge(0), YES)
        self.assertEqual([line["at"] for line in self.lines()], [NOW, NOW])


class CheckTests(LedgerCase):
    def assert_unavailable(self):
        """No wake of any cause, no error from the other two calls."""
        for cause in ("operator", "auto"):
            self.assertEqual(self.charge(1000, cause), UNAVAILABLE)
        self.assertIsNone(wake_ledger.void("f0" * 16))
        self.assertEqual(self.next(1000), 0)

    def test_a_call_before_configure_is_unavailable(self):
        with patch.object(wake_ledger, "LEDGER", wake_ledger.Ledger()):
            self.assert_unavailable()
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_configure_touches_no_file(self):
        self.assertIsNone(wake_ledger.configure("/nonexistent/wake-ledger.jsonl"))
        self.assert_unavailable()

    def test_a_link_refuses_and_its_target_stays(self):
        target = self.folder / "target"
        for name in (self.path, self.lock):
            for text in ("", None):
                with self.subTest(name=name.name, dangling=text is None):
                    target.unlink(missing_ok=True)
                    self.lock.unlink(missing_ok=True)
                    if text is not None:
                        target.write_text(text)
                        target.chmod(0o600)
                    name.symlink_to(target)
                    self.assert_unavailable()
                    self.assertTrue(name.is_symlink())
                    self.assertEqual(target.read_text() if target.exists() else None, text)
                    name.unlink()

    def test_a_linked_folder_refuses(self):
        link = self.folder.with_name("linked")
        link.symlink_to(self.folder)
        wake_ledger.configure(str(link / self.path.name))
        self.assert_unavailable()
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_a_wrong_mode_refuses(self):
        self.assertEqual(self.charge(), YES)
        for path, right, wrong in ((self.path, 0o600, (0o640, 0o604, 0o660, 0o400, 0o700)),
                                   (self.lock, 0o600, (0o644, 0o620)),
                                   (self.folder, 0o700, (0o750, 0o755, 0o701, 0o1700))):
            for mode in wrong:
                with self.subTest(path=path.name, mode=oct(mode)):
                    path.chmod(mode)
                    try:
                        self.assert_unavailable()
                    finally:
                        path.chmod(right)
        self.assertEqual(len(self.lines()), 1)
        self.assertEqual(self.charge(1000), YES)

    def test_a_wrong_owner_refuses(self):
        self.charge()
        real = os.fstat
        for path in (self.path, self.lock, self.folder):
            inode = path.stat().st_ino

            def fstat(descriptor, inode=inode):
                info = real(descriptor)
                if info.st_ino != inode:
                    return info
                return SimpleNamespace(st_mode=info.st_mode, st_uid=info.st_uid + 1)

            with self.subTest(path=path.name):
                with patch.object(wake_ledger.os, "fstat", fstat):
                    self.assert_unavailable()
        self.assertEqual(len(self.lines()), 1)
        self.assertEqual(self.charge(1000), YES)

    def test_a_name_that_is_not_a_regular_file_refuses(self):
        os.mkfifo(self.path, 0o600)
        self.assert_unavailable()
        self.path.unlink()
        self.path.mkdir(mode=0o700)
        self.assert_unavailable()

    def test_a_line_of_another_form_refuses_and_the_file_stays(self):
        good = json.dumps(self.line())
        missing = {key: value for key, value in self.line().items() if key != "action"}
        cases = {"not JSON": "wake", "cut off": good[:-9], "an empty line": "", "a list": "[]",
                 "no action": json.dumps(missing), "deep": "[" * 100_000,
                 **{f"{key} {value!r}": json.dumps(self.line(**{key: value}))
                    for key, value in (("member", 7), ("member", ""), ("kind", "invented"), ("source", None),
                                       ("at", "now"), ("at", True), ("at", None), ("at", float("nan")),
                                       ("at", float("inf")), ("at", -1))}}
        for name, row in cases.items():
            with self.subTest(name):
                self.path.write_text(f"{row}\n{good}\n")
                self.path.chmod(0o600)
                before = self.path.read_bytes()
                self.assert_unavailable()
                self.assertEqual(self.path.read_bytes(), before)
        self.path.write_bytes(b"\xff\n")
        self.assert_unavailable()

    def test_a_write_that_fails_allows_no_wake(self):
        with patch.object(wake_ledger, "write_atomic", side_effect=OSError("invented")):
            self.assertEqual(self.charge(0), UNAVAILABLE)
        self.assertFalse(self.path.exists())
        self.charge(0, number=1)
        with patch.object(wake_ledger, "write_atomic", side_effect=OSError("invented")):
            self.assertIsNone(wake_ledger.void(action(1)))
        # The line stays: the member waits, and gets no wake too many.
        self.assertEqual(self.charge(5), floor(5))


# One wake source in a process of its own. It says when it is ready, and starts when it is told to.
SOURCE = """
import sys
from parlor_room.room import wake_ledger
path, letter, now = sys.argv[1], sys.argv[2], float(sys.argv[3])
wake_ledger.LOCK_WAIT = 30.0
wake_ledger.configure(path)
print("ready", flush=True)
sys.stdin.readline()
def charge(member, number):
    return wake_ledger.charge(member, letter * 30 + f"{number:02d}", "auto", "live", "room:" + letter, now).allowed
print(sum(charge(f"{letter}-{number}", number) for number in range(12)), int(charge("shared", 99)), flush=True)
"""


class LockTests(LedgerCase):
    def test_two_processes_that_charge_at_once_both_keep_their_lines(self):
        sources = [subprocess.Popen([sys.executable, "-c", SOURCE, str(self.path), letter, str(NOW)], cwd=ROOT,
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) for letter in "ab"]
        try:
            for source in sources:
                self.assertEqual(source.stdout.readline(), "ready\n")
            for source in sources:
                source.stdin.write("\n")
                source.stdin.flush()
            answers = [source.communicate(timeout=60)[0].split() for source in sources]
        finally:
            for source in sources:
                source.kill()
                source.communicate()
        self.assertEqual([answer[0] for answer in answers], ["12", "12"])
        # Both asked for the same member: one of them got the wake.
        self.assertEqual(sorted(answer[1] for answer in answers), ["0", "1"])
        members = [line["member"] for line in self.lines()]
        self.assertEqual(sorted(members),
                         sorted([f"{letter}-{number}" for letter in "ab" for number in range(12)] + ["shared"]))

    def test_a_lock_that_another_source_keeps_is_waited_for_and_then_refuses(self):
        self.charge(0, number=1)
        before = self.path.read_bytes()
        with open(self.lock, "r+") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            with patch.object(wake_ledger, "LOCK_WAIT", 0.03):
                self.assertEqual(self.charge(1000), UNAVAILABLE)
                self.assertIsNone(wake_ledger.void(action(1)))
                self.assertEqual(self.next(5), 0)
            self.assertEqual(self.path.read_bytes(), before)

            def let_go(seconds):
                fcntl.flock(held, fcntl.LOCK_UN)

            with patch.object(wake_ledger.time, "sleep", side_effect=let_go) as sleep:
                self.assertEqual(self.charge(1000), YES)
            sleep.assert_called_once_with(wake_ledger.LOCK_POLL)


class PipelineTests(LedgerCase):
    """The real ledger in the wake pipeline, with a fake of every other module."""

    def setUp(self):
        super().setUp()
        self.fakes = FakeRoom()
        self.fakes.wake_ledger = wake_ledger
        clock = patch.object(pipeline, "CLOCK", lambda: NOW)
        clock.start()
        self.addCleanup(clock.stop)

    def attempt(self, number, cause="auto"):
        return pipeline.wake_attempt(self.fakes, WakeContext("desk", "claude-a", action(number), ("message 412",),
                                                             cause, "live"))

    def test_a_busy_member_keeps_its_place_and_a_woken_one_waits(self):
        self.fakes.wake.answer = WakeAnswer("refused", "busy")
        self.assertEqual(self.attempt(1), YES)
        self.assertEqual(self.lines(), [])
        self.fakes.wake.answer = WakeAnswer("accepted")
        self.assertEqual(self.attempt(2), YES)
        self.assertEqual([line["source"] for line in self.lines()], ["room:desk"])
        self.assertEqual(self.attempt(3, "operator"), floor(2))
        self.assertEqual(self.fakes.wake.asked, [action(1), action(2)])

    def test_an_unavailable_ledger_asks_nobody(self):
        self.folder.chmod(0o755)
        self.assertEqual(self.attempt(1, "operator"), UNAVAILABLE)
        self.assertEqual(self.fakes.wake.asked, [])


if __name__ == "__main__":
    unittest.main()
