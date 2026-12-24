"""The wake of a session that has said nothing yet: there is no transcript, and the wake line makes it.

Claude Code makes the file of a conversation with its first message. Until then only the registered process in
front of the registered pane says whose terminal it is. The panes are those of `test_room_wake_paste.py`: a
synthetic one, and a small composer in a real tmux server; their test cases are in
`test_room_wake_paste_typing.py`. Every session and text is invented.
"""

import contextlib
import io
import json
import os
import re
import shlex
import signal
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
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
    from . import test_room_wake_paste_typing as typing_panes
except ImportError:  # `discover -s tests` loads each file as a top-level module.
    import test_room_wake_paste as panes
    import test_room_wake_paste_typing as typing_panes


MARKED = re.compile(re.escape(WAKE_LINE) + r" \(wake [0-9a-f]{10}\)")
ACCEPTED = {"accepted": True}


def refused(reason):
    return {"accepted": False, "reason": reason}


def endpoint(kind, root, config):
    registration = root / "registration.json"
    if not registration.exists():
        registration.write_text("{}")
    wake = SimpleNamespace(registration=str(registration), stamp_file=str(root / "wake.stamp"), member_file=None,
                           member=None, limits=Limits())
    return kind(config, wake)


@unittest.skipIf(os.geteuid() == 0, "the owner gate must run without root")
class FirstWakeTests(unittest.TestCase):
    """The wake gate of the endpoint over a synthetic pane, with its real stamp file."""

    def setUp(self):
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.fresh()

    def fresh(self, written=False):
        self.case = typing_panes.PasteTests()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.root, self.pane, self.transcript = self.case.root, self.case.pane, self.case.transcript
        self.pane.record = lambda text, timestamp=None: self.record(text)
        self.transcript.unlink()
        if written:
            self.record("Hello, Pebble", timestamp="2020-01-01T00:00:00Z")
        self.gate = self.make_gate()

    def record(self, text, **changes):
        """One operator row, as Claude Code writes it: with the session ID that names the file."""
        row = {"type": "user", "sessionId": self.transcript.stem, "timestamp": datetime.now(timezone.utc).isoformat(),
               "message": {"role": "user", "content": text}, **changes}
        with self.pane.transcript.open("a", encoding="utf-8") as out:
            out.write(json.dumps({key: value for key, value in row.items() if value is not None}) + "\n")

    def assert_line(self, entered=True):
        """The fixed line went out once, with a number of its own."""
        self.assertEqual(len(self.pane.pasted), 1)
        self.assertRegex(self.pane.pasted[0], f"^{MARKED.pattern}$")
        self.assertEqual(self.pane.entered, self.pane.pasted if entered else [])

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
        self.assert_line()
        self.assertEqual(self.places(), 1)
        info = self.transcript.stat()
        self.assertEqual(self.gate.transcript_identity, (info.st_dev, info.st_ino))
        # The file is pinned now, so the rules of a pinned file hold from here on.
        (self.root / "other.jsonl").write_text("")
        os.replace(self.root / "other.jsonl", self.transcript)
        self.assertEqual(self.gate.wake("auto"), refused("unavailable"))
        self.assert_line()

    def test_each_attempt_has_a_number_of_its_own_and_a_pinned_session_gets_the_line_alone(self):
        self.gate.wake("auto")
        first = self.pane.pasted[0]
        self.pane.status_line = "Ready"
        self.pane.record = lambda text, timestamp=None: self.record(text)
        with patch.object(wake_owner, "CLOCK", lambda: time.time() + 60):
            self.assertEqual(self.gate.wake("auto"), ACCEPTED)
        self.assertEqual(self.pane.pasted, [first, WAKE_LINE])
        self.fresh()
        self.gate.wake("auto")
        self.assertNotEqual(self.pane.pasted[0], first)

    def test_the_file_that_comes_after_enter(self):
        """The file is pinned, and the wake counts, only for the row of this attempt."""
        now = datetime.now(timezone.utc)

        def at_enter(action):
            self.pane.before(panes.is_enter, action)

        def typed():
            return self.pane.pasted[0]

        def late(stack):
            timer = threading.Timer(0.2, lambda: self.record(typed()))
            stack.callback(timer.join)
            at_enter(timer.start)

        def after_other_rows(stack):
            at_enter(lambda: (self.record("Hello, Moss"), self.record(typed())))

        def never(stack):
            pass

        def a_strangers_file(stack):
            # Another agent of the same account makes a file at the path, before this session does.
            at_enter(lambda: self.record("Hello, Moss"))

        def the_fixed_line_alone(stack):
            at_enter(lambda: self.record(WAKE_LINE))

        def another_attempt(stack):
            at_enter(lambda: self.record(WAKE_LINE + " (wake 0123456789)"))

        def an_old_file(stack):
            # Written before the wake, with the same text, and moved to the path.
            old = self.root / "old.jsonl"
            row = {"type": "user", "sessionId": "view", "message": {"role": "user", "content": WAKE_LINE}}
            old.write_text(json.dumps({**row, "timestamp": now.isoformat()}) + "\n" + json.dumps(row) + "\n")
            at_enter(lambda: os.replace(old, self.transcript))

        def no_time(stack):
            at_enter(lambda: self.record(typed(), timestamp=None))

        def a_time_before_the_paste(stack):
            at_enter(lambda: self.record(typed(), timestamp=(now - timedelta(seconds=1)).isoformat()))

        def another_session(stack):
            at_enter(lambda: self.record(typed(), sessionId="another"))

        def no_session(stack):
            at_enter(lambda: self.record(typed(), sessionId=None))

        def as_a_link(stack):
            def link():
                # Its target holds the very row that the wake waits for.
                self.pane.transcript = self.root / "elsewhere.jsonl"
                self.record(typed())
                self.transcript.symlink_to(self.pane.transcript)

            at_enter(link)

        def of_another_account(stack):
            real = os.fstat

            def foreign(fd):
                info = real(fd)
                if self.transcript.exists() and info.st_ino == self.transcript.stat().st_ino:
                    values = list(info)
                    values[4] += 1
                    return os.stat_result(values)
                return info

            stack.enter_context(patch.object(wake_owner.os, "fstat", side_effect=foreign))
            at_enter(lambda: self.record(typed()))

        def of_an_ended_process(stack):
            def end():
                self.record(typed())
                self.gate.owner_ticks += 1

            at_enter(end)

        def swapped_after_the_row(stack):
            real = self.gate.pin_first

            def pin_first(fd, number):
                (self.root / "other.jsonl").write_text("")
                os.replace(self.root / "other.jsonl", self.transcript)
                return real(fd, number)

            stack.enter_context(patch.object(self.gate, "pin_first", pin_first))
            at_enter(lambda: self.record(typed()))

        for prepare, taken in ((late, True), (after_other_rows, True), (never, False), (a_strangers_file, False),
                               (the_fixed_line_alone, False), (another_attempt, False), (an_old_file, False),
                               (no_time, False), (a_time_before_the_paste, False), (another_session, False),
                               (no_session, False), (as_a_link, False), (of_another_account, False),
                               (of_an_ended_process, False), (swapped_after_the_row, False)):
            with self.subTest(prepare.__name__), contextlib.ExitStack() as stack:
                self.fresh()
                self.pane.records = False
                if not taken:
                    self.short(stack)
                prepare(stack)
                self.assertEqual(self.gate.wake("auto"), ACCEPTED if taken else refused("unconfirmed"))
                self.assert_line()
                self.assertEqual(self.gate.transcript_identity is not None, taken)
                self.assertEqual(self.places(), 1)

    def test_a_file_that_no_wake_made_is_not_proven_until_it_is_named(self):
        # It comes between the check and the paste: from another agent, or from a person at the terminal.
        self.pane.before(panes.is_load, lambda: self.record("Hello, Kite"))
        self.assertEqual(self.gate.wake("auto"), refused("unknown"))
        self.assertEqual(self.gate.wake("auto"), refused("unavailable"))
        self.assert_nothing_typed()
        self.assertIsNone(self.gate.transcript_identity)
        # The helper of the session names the file.
        self.assertTrue(self.gate.follow(self.transcript))
        self.assertEqual(self.gate.wake("auto"), ACCEPTED)
        self.assertEqual((self.pane.pasted, self.places()), ([WAKE_LINE], 1))

    def test_a_pane_too_narrow_for_the_number_gets_no_text(self):
        self.pane.width = len(WAKE_LINE) + 10
        self.assertEqual(self.gate.wake("auto"), refused("unknown"))
        self.assert_nothing_typed()

    def test_a_turn_with_no_file_gets_no_text(self):
        self.assertEqual(wake_paste.paste_turn(self.gate, self.fail, self.fail), wake_paste.Pasted("refused", "busy"))
        self.assert_nothing_typed()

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
        self.assert_line(entered=False)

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

    def start_again(self):
        """The endpoint ends and starts again: it knows only what is on disk. What it said, and its answer."""
        said = io.StringIO()
        with contextlib.redirect_stderr(said):
            self.gate = self.make_gate()
            answer = self.gate.wake("auto")
        return answer, "save it again" in said.getvalue()

    def register_again(self):
        saved = self.root / "saved.json"
        saved.write_text("{}")
        # The kernel stamps a file with the time of its last clock tick, some milliseconds ago. The rows have the exact
        # time, so a row written just before this save could look newer than it. A person is never that fast.
        now = time.time_ns()
        os.utime(saved, ns=(now, now))
        os.replace(saved, self.root / "registration.json")

    def test_a_restart_makes_no_unproven_file_a_proven_one(self):
        # A stranger's file comes while the first wake is open, or while the endpoint is down.
        for with_a_wake in (True, False):
            with self.subTest(with_a_wake=with_a_wake), contextlib.ExitStack() as stack:
                self.fresh()
                if with_a_wake:
                    self.short(stack)
                    self.pane.records = False
                    self.pane.before(panes.is_enter, lambda: self.record(WAKE_LINE))
                    self.assertEqual(self.gate.wake("auto"), refused("unconfirmed"))
                    self.pane.status_line = "Ready"
                else:
                    self.record(WAKE_LINE)
                typed = list(self.pane.pasted)
                for _ in range(2):
                    self.assertEqual(self.start_again(), (refused("unavailable"), True))
                    self.assertIsNone(self.gate.transcript_identity)
                # No other process is taken for it either.
                with patch("parlor_room.terminal_owner.RegisteredGate.rediscover", return_value=True) as found:
                    self.assertFalse(self.gate.rediscover())
                found.assert_not_called()
                self.assertEqual(self.pane.pasted, typed)
                # The person looks and saves the registration again.
                self.register_again()
                (self.root / "wake.stamp").unlink(missing_ok=True)
                self.pane.records = True
                self.assertEqual(self.start_again(), (ACCEPTED, False))
                self.assertEqual(self.pane.pasted, [*typed, WAKE_LINE])

    def test_a_restart_knows_the_file_that_a_wake_proved_and_no_other(self):
        self.assertEqual(self.gate.wake("auto"), ACCEPTED)
        note = self.root / "wake.stamp.first"
        kept = json.loads(note.read_text())
        self.assertEqual((kept["state"], kept["session"], kept["transcript"], WAKE_LINE + kept["number"]),
                         ("proven", "view", str(self.transcript), self.pane.pasted[0]))
        self.assertEqual(note.stat().st_mode & 0o777, 0o600)
        (self.root / "wake.stamp").unlink()
        self.pane.status_line = "Ready"
        self.assertEqual(self.start_again(), (ACCEPTED, False))
        # Another file at the path, also with the same rows, is not that file.
        (self.root / "copy.jsonl").write_bytes(self.transcript.read_bytes())
        os.replace(self.root / "copy.jsonl", self.transcript)
        self.assertEqual(self.start_again(), (refused("unavailable"), True))
        # A proven file that is gone does not make the session a new one.
        self.transcript.unlink()
        self.assertEqual(self.start_again()[0], refused("unavailable"))
        self.assertEqual(len(self.pane.pasted), 2)

    def test_a_proof_that_cannot_be_kept_is_none(self):
        with patch.object(self.gate.first, "write", side_effect=OSError):
            self.assertEqual(self.gate.wake("auto"), refused("unconfirmed"))
        self.assertIsNone(self.gate.transcript_identity)
        self.assertEqual(self.start_again(), (refused("unavailable"), True))

    def test_an_endpoint_that_was_never_there_before_the_file_looks_at_its_first_row(self):
        now = datetime.now(timezone.utc)
        for name, rows, taken in (
                ("from before the registration", [{"timestamp": "2020-01-01T00:00:00Z"}], True),
                ("a row without a time first", [{"timestamp": None}, {"timestamp": "2020-01-01T00:00:00Z"}], True),
                ("from after it", [{"timestamp": (now + timedelta(seconds=60)).isoformat()}], False),
                ("of another session", [{"timestamp": "2020-01-01T00:00:00Z", "sessionId": "another"}], False),
                ("with no session", [{"timestamp": "2020-01-01T00:00:00Z", "sessionId": None}], False),
                ("with no time", [{"timestamp": None}], False), ("empty", [], False)):
            with self.subTest(name):
                self.fresh()
                (self.root / "wake.stamp.first").unlink()
                self.transcript.touch()
                for row in rows:
                    self.record("Hello, Scout", **row)
                self.assertEqual(self.start_again(), (ACCEPTED, False) if taken else (refused("unavailable"), True))

    def test_a_note_that_cannot_be_trusted_stops_the_start(self):
        note = self.root / "wake.stamp.first"
        for text, mode in (("{", 0o600), ("[]", 0o600), ('{"state": "good"}', 0o600), (note.read_text(), 0o644)):
            with self.subTest(text=text, mode=mode):
                note.write_text(text)
                note.chmod(mode)
                with self.assertRaises(ValueError):
                    self.make_gate()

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
        self.pane.record = lambda text, timestamp=None: self.record(text, sessionId="after-clear")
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


# The composer of a real pane, whose rows name the session, and which can start with a text in it.
FIXTURE = "from datetime import datetime, timezone\n" + panes.FIXTURE.replace(
    '{"type": "user", ',
    '{"type": "user", "sessionId": "view", "timestamp": datetime.now(timezone.utc).isoformat(), ').replace(
    'draft, dialog = "", False', 'draft, dialog = " ".join(sys.argv[3:]), False').replace(
    "tty.setraw(0)\ndraw()\n", "tty.setraw(0)\ndraw()\nopen(f'{transcript}.{os.getpid()}', 'w').close()\n")


@unittest.skipUnless(os.path.exists("/usr/bin/tmux") and os.geteuid(), "requires non-root tmux")
class FirstWakeTmuxTests(unittest.TestCase):
    """The same in a real tmux server, whose composer makes the file at Enter."""

    def setUp(self):
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.enterContext(patch.object(typing_panes, "FIXTURE", FIXTURE))
        self.case = typing_panes.ScratchTmuxTests()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.root = Path(self.case.root)

    def test_the_first_message_of_a_real_pane_is_the_wake_line(self):
        self.case.transcript.unlink()
        self.enterContext(patch.object(typing_panes, "ClaudeGate",
                                              lambda config: endpoint(ClaudeWakeGate, self.root, config)))
        self.case.start()
        self.assertFalse(self.case.transcript.exists())
        self.assertEqual(self.case.gate.wake("auto"), ACCEPTED)
        self.assertEqual(len(self.case.records()), 1)
        self.assertRegex(self.case.records()[0], f"^{MARKED.pattern}$")

    def replace_at(self, match, text):
        """A pane whose script starts a second agent when the first one ends: the same name, the same screen, the
        same pane process. The first one ends just before the command that `match` accepts."""
        program = [str(self.root / "claude"), str(self.root / "fixture.py"), str(self.case.transcript), "plain"]
        real, tmux = panes.shlex.join, self.case.tmux
        # A pane without a history: a new screen would push the old one into it, and tmux compares its size.
        self.case.tmux = lambda *args: tmux(
            *(("start-server", ";", "set-option", "-g", "history-limit", "0", ";") if args[0] == "new-session" else ()),
            *args)

        def two(words):
            self.assertEqual(words, program)
            return f"{real(words)}\n{real([*words, *text])}"

        with patch.object(panes.shlex, "join", two):
            self.case.start(wrapper=True)
        gate, native, done = self.case.gate, self.case.gate.call, []

        def call(command, *args, **options):
            if match(command, args) and not done:
                before = native("display-message", "-p", "-t", gate.pane, wake_paste.Wake.FORMAT)
                done.append(gate.owner_pid)
                os.kill(gate.owner_pid, signal.SIGKILL)
                for _ in range(100):
                    time.sleep(0.01)
                    after = native("display-message", "-p", "-t", gate.pane, wake_paste.Wake.FORMAT)
                    child = Path(f"/proc/{gate.pane_pid}/task/{gate.pane_pid}/children").read_text().strip()
                    if child != str(done[0]) and Path(f"{self.case.transcript}.{child}").exists() and after == before:
                        break
                # Every field that the condition of tmux compares is the one of before.
                self.assertEqual(after, before)
            return native(command, *args, **options)

        gate.call = call
        return done

    def test_another_agent_that_took_the_pane_after_the_last_look_gets_no_text(self):
        done = self.replace_at(panes.is_paste, [])
        self.assertEqual(self.case.wake(), wake_paste.Pasted("refused", "ended"))
        self.assertEqual((len(done), self.case.records()), (1, []))
        self.assertEqual((self.case.taken, self.case.given_back), ([panes.STAMP_LINE], [panes.STAMP_LINE]))
        self.case.wait_for(">", 2)

    def test_another_agent_that_took_the_pane_after_the_paste_gets_no_enter(self):
        done = self.replace_at(panes.is_enter, shlex.split(WAKE_LINE, posix=False))
        self.assertEqual(self.case.wake(), wake_paste.Pasted("unconfirmed", "enter"))
        self.assertEqual((len(done), self.case.records()), (1, []))
        self.case.wait_for("> " + WAKE_LINE, 2 + len(WAKE_LINE))


if __name__ == "__main__":
    unittest.main()
