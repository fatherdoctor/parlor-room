"""The wake of a session that has said nothing yet: there is no transcript, and the wake line makes it.

Claude Code makes the file of a conversation with its first message. Until then only the registered process in
front of the registered pane says whose terminal it is. The panes are those of `test_room_wake_paste.py`: a
synthetic one, and a small composer in a real tmux server. Every session and text is invented.
"""

import contextlib
import io
import os
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room import gemini_terminal, terminal_owner
from parlor_room.room import wake_owner, wake_paste
from parlor_room.room.wake_owner import ClaudeWakeGate, GeminiWakeGate
from parlor_room.room.wake_paste import WAKE_LINE
from parlor_room.room.wake_stamp import Limits

try:
    from . import test_room_wake_paste as panes
except ImportError:  # `discover -s tests` loads each file as a top-level module.
    import test_room_wake_paste as panes


ACCEPTED = {"accepted": True}


def refused(reason):
    return {"accepted": False, "reason": reason}


def endpoint(kind, root, config):
    wake = SimpleNamespace(stamp_file=str(root / "wake.stamp"), member_file=None, member=None, limits=Limits())
    return kind(config, wake)


@unittest.skipIf(os.geteuid() == 0, "the owner gate must run without root")
class FirstWakeTests(unittest.TestCase):
    """The wake gate of the endpoint over a synthetic pane, with its real stamp file."""

    def setUp(self):
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.fresh()

    def fresh(self, written=False):
        self.case = panes.PasteTests()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.root, self.pane, self.transcript = self.case.root, self.case.pane, self.case.transcript
        if not written:
            self.transcript.unlink()
        self.gate = self.make_gate()

    def make_gate(self, kind=ClaudeWakeGate):
        held = self.case.gate
        config = {"provider": "gemini" if kind is GeminiWakeGate else "claude",
                  "owner_tag": self.pane.tag, "session_name": "desk-helper",
                  "owner_process": {"pid": held.owner_pid, "start_ticks": held.owner_ticks},
                  "tmux_socket": str(self.root / "native.sock"), "gate_socket": str(self.root / "wake.sock"),
                  "transcript": str(self.transcript), "input_lock": str(self.root / "input.lock"),
                  "caller_uid": os.geteuid(), "pane": "%1", "automatic": held.automatic}
        gate = endpoint(kind, self.root, config)
        gate.call = self.pane.call
        return gate

    def short(self, stack, seconds=0.5):
        stack.enter_context(patch.object(wake_paste, "DEADLINE", seconds))

    def places(self):
        """The wakes that the stamp file counts."""
        try:
            return len((self.root / "wake.stamp").read_text().splitlines())
        except FileNotFoundError:
            return 0

    def assert_nothing_typed(self):
        self.assertEqual((self.pane.pasted, self.pane.entered, self.places()), ([], [], 0))

    def test_the_wake_line_is_the_first_message_and_its_record_is_the_receipt(self):
        self.assertIsNone(self.gate.transcript_identity)
        self.assertEqual(self.gate.wake("auto"), ACCEPTED)
        self.assertEqual((self.pane.pasted, self.pane.entered, self.places()), ([WAKE_LINE], [WAKE_LINE], 1))
        info = self.transcript.stat()
        self.assertEqual(self.gate.transcript_identity, (info.st_dev, info.st_ino))
        # The file is pinned now, so the rules of a pinned file hold from here on.
        (self.root / "other.jsonl").write_text("")
        os.replace(self.root / "other.jsonl", self.transcript)
        self.assertEqual(self.gate.wake("auto"), refused("unavailable"))
        self.assertEqual(self.pane.pasted, [WAKE_LINE])

    def test_the_file_that_comes_after_enter(self):
        def late(stack, record):
            timer = threading.Timer(0.2, record, (WAKE_LINE,))
            stack.callback(timer.join)
            self.pane.before(panes.is_enter, timer.start)

        def never(stack, record):
            self.short(stack)

        def other_text(stack, record):
            self.short(stack)
            self.pane.before(panes.is_enter, lambda: record("Hello, Moss"))

        def as_a_link(stack, record):
            self.short(stack)

            def link():
                # Its target holds the very row that the wake waits for.
                self.pane.transcript = self.root / "elsewhere.jsonl"
                record(WAKE_LINE)
                self.transcript.symlink_to(self.pane.transcript)

            self.pane.before(panes.is_enter, link)

        def of_another_account(stack, record):
            self.short(stack)
            real = os.fstat

            def foreign(fd):
                info = real(fd)
                if self.transcript.exists() and info.st_ino == self.transcript.stat().st_ino:
                    values = list(info)
                    values[4] += 1
                    return os.stat_result(values)
                return info

            stack.enter_context(patch.object(wake_owner.os, "fstat", side_effect=foreign))
            self.pane.before(panes.is_enter, lambda: record(WAKE_LINE))

        def of_an_ended_process(stack, record):
            self.short(stack)

            def end():
                record(WAKE_LINE)
                self.gate.owner_ticks += 1

            self.pane.before(panes.is_enter, end)

        for prepare, answer, pinned in ((late, ACCEPTED, True), (never, refused("unconfirmed"), False),
                                        (other_text, refused("unconfirmed"), True),
                                        (as_a_link, refused("unconfirmed"), False),
                                        (of_another_account, refused("unconfirmed"), False),
                                        (of_an_ended_process, refused("unconfirmed"), False)):
            with self.subTest(prepare.__name__), contextlib.ExitStack() as stack:
                self.fresh()
                self.pane.records = False
                prepare(stack, self.pane.record)
                self.assertEqual(self.gate.wake("auto"), answer)
                self.assertEqual((self.pane.pasted, self.pane.entered), ([WAKE_LINE], [WAKE_LINE]))
                self.assertEqual(self.gate.transcript_identity is not None, pinned)
                self.assertEqual(self.places(), 1)

    def test_a_file_that_comes_before_the_paste_stops_this_wake_and_the_next_one_uses_it(self):
        self.pane.before(panes.is_load, lambda: self.pane.record("Hello, Kite"))
        self.assertEqual(self.gate.wake("auto"), refused("unknown"))
        self.assert_nothing_typed()
        self.assertEqual(self.gate.wake("auto"), ACCEPTED)
        self.assertEqual((self.pane.pasted, self.places()), ([WAKE_LINE], 1))

    def test_with_no_file_only_the_registered_process_is_woken(self):
        def started_again():
            self.gate.owner_ticks += 1

        def another_pane_process():
            self.gate.pane_ticks += 1

        def another_program():
            self.pane.program = "bash"

        def another_tag():
            self.pane.tag = "d5" * 16

        for change in (started_again, another_pane_process, another_program, another_tag):
            with self.subTest(change.__name__):
                self.fresh()
                change()
                # Another agent in the same tmux session would be found, and with a file it would be taken.
                with patch("parlor_room.terminal_owner.RegisteredGate.rediscover", return_value=True) as found:
                    self.assertFalse(self.gate.wake("auto")["accepted"])
                found.assert_not_called()
                self.assert_nothing_typed()

    def test_the_process_that_ends_after_the_paste_gets_no_enter(self):
        self.pane.after_paste = lambda: setattr(self.gate, "owner_ticks", self.gate.owner_ticks + 1)
        self.assertEqual(self.gate.wake("auto"), refused("unconfirmed"))
        self.assertEqual((self.pane.pasted, self.pane.entered), ([WAKE_LINE], []))

    def test_a_file_that_was_there_and_is_gone_is_not_a_new_conversation(self):
        self.fresh(written=True)
        self.transcript.unlink()
        self.assertEqual(self.gate.wake("auto"), refused("unavailable"))
        # Another process was found for the file, and the file went away before it was pinned.
        self.fresh(written=True)
        with patch.object(self.gate, "owner_current", return_value=False), \
                patch("parlor_room.terminal_owner.RegisteredGate.rediscover",
                      side_effect=lambda: self.transcript.unlink() or True):
            self.assertEqual(self.gate.wake("auto"), refused("unavailable"))
        self.assertEqual(self.gate.wake("auto"), refused("unavailable"))
        self.assert_nothing_typed()

    def test_where_an_endpoint_starts_with_no_file(self):
        (self.root / "real").mkdir()
        (self.root / "alias").symlink_to(self.root / "real")
        (self.root / "dangling.jsonl").symlink_to(self.root / "nowhere.jsonl")
        for name, path, kind, starts in (
                ("no file yet", self.transcript, ClaudeWakeGate, True),
                ("no folder", self.root / "absent" / "view.jsonl", ClaudeWakeGate, False),
                ("a folder that is a link", self.root / "alias" / "view.jsonl", ClaudeWakeGate, False),
                ("a file that is a link", self.root / "dangling.jsonl", ClaudeWakeGate, False),
                ("a folder", self.root / "real", ClaudeWakeGate, False),
                ("another provider", self.transcript, GeminiWakeGate, False)):
            with self.subTest(name):
                self.transcript = path
                if starts:
                    self.assertTrue(self.make_gate(kind).no_file_yet())
                else:
                    with self.assertRaisesRegex(ValueError, "transcript"):
                        self.make_gate(kind)
        with patch("parlor_room.transcript.os.path.realpath", side_effect=lambda path: path), \
                patch("parlor_room.room.wake_owner.os.geteuid", return_value=os.geteuid() + 1):
            self.transcript = self.root / "view.jsonl"
            self.assertFalse(self.gate.no_file_yet())  # The folder is one of another account.

    def test_after_clear_the_new_conversation_is_woken_before_its_first_message(self):
        self.fresh(written=True)
        before = self.transcript.read_text()
        self.pane.transcript = self.root / "after-clear.jsonl"
        self.assertTrue(self.gate.follow(self.pane.transcript))
        self.assertEqual(self.gate.wake("auto"), ACCEPTED)
        self.assertEqual(len(self.pane.transcript.read_text().splitlines()), 1)
        self.assertEqual(self.transcript.read_text(), before)

    def test_no_send_gate_starts_for_another_process_while_there_is_no_file(self):
        for module, name in ((terminal_owner, "RegisteredGate"), (gemini_terminal, "GeminiGate")):
            for written in (False, True):
                with self.subTest(name, written=written):
                    self.fresh(written=written)
                    gate = self.gate
                    gate.owner_ticks += 1  # The registered process is gone.
                    with patch.object(module, name, lambda config, gate=gate: gate), \
                            patch.object(module, "read_registration", return_value={}), \
                            patch.object(module, "serve") as serve, \
                            patch.object(gate, "rediscover", return_value=True), \
                            patch("sys.argv", ["gate", "registration.json"]):
                        if written:
                            module.main()
                        else:
                            with self.assertRaisesRegex(SystemExit, "moved"):
                                module.main()
                    self.assertEqual(serve.called, written)


@unittest.skipUnless(os.path.exists("/usr/bin/tmux") and os.geteuid(), "requires non-root tmux")
class FirstWakeTmuxTests(unittest.TestCase):
    """The same in a real tmux server, whose composer makes the file at Enter."""

    def test_the_first_message_of_a_real_pane_is_the_wake_line(self):
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        case = panes.ScratchTmuxTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.transcript.unlink()
        root = Path(case.root)
        self.enterContext(patch.object(panes, "ClaudeGate", lambda config: endpoint(ClaudeWakeGate, root, config)))
        case.start()
        self.assertFalse(case.transcript.exists())
        self.assertEqual(case.gate.wake("auto"), ACCEPTED)
        self.assertEqual(case.records(), [WAKE_LINE])


if __name__ == "__main__":
    unittest.main()
