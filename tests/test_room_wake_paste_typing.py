"""The wakes that type the line: at an idle pane, in a turn, in a Gemini session and in a real tmux server.

The panes, fakes, base class and fixtures are those of `test_room_wake_paste.py`. `ScratchTmuxTests` runs a
small composer in a real tmux server of its own, and is skipped without tmux.
"""

import fcntl
import json
import os
import secrets
import shlex
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from parlor_room.claude_terminal import ClaudeGate
from parlor_room.gemini_terminal import GeminiGate
from parlor_room.room.wake_paste import WAKE_LINE, Pasted, inspect_for_wake, paste, paste_turn
from parlor_room.room.wake_stamp import Taken
from parlor_room.terminal_gate import PANE_FORMAT
from parlor_room.transcript import gemini_user_text, process_start

try:
    from . import test_room_wake_paste as panes
except ImportError:  # `discover -s tests` loads each file as a top-level module.
    import test_room_wake_paste as panes


COMPOSER, FIXTURE, HINT, MOVES = panes.COMPOSER, panes.FIXTURE, panes.HINT, panes.MOVES
NOT_IDLE, NOT_OPEN, OPTION, STAMP_LINE = panes.NOT_IDLE, panes.NOT_OPEN, panes.OPTION, panes.STAMP_LINE
PaneCase = panes.PaneCase
is_capture, is_enter, is_load, is_paste = panes.is_capture, panes.is_enter, panes.is_load, panes.is_paste
key_is_typed, menu_opens, turn_ends = panes.key_is_typed, panes.menu_opens, panes.turn_ends
tmux_fails = panes.tmux_fails


class PasteTests(PaneCase):
    # The wake that goes

    def test_an_idle_pane_takes_the_line_and_then_enter(self):
        self.assertEqual(self.wake(), Pasted("accepted"))
        self.assertEqual(self.pane.pasted, [WAKE_LINE])
        # The composer held the line as written when Enter came.
        self.assertEqual(self.pane.entered, [WAKE_LINE])
        self.assertEqual((self.stamp.taken, self.stamp.given_back), (1, []))
        self.assertEqual(self.pane.buffers, {})
        self.assertEqual(self.audits, [])

    def test_a_pane_that_shows_a_suggestion_takes_the_line_and_then_enter(self):
        for prompt in ("❯\u00a0", "> "):
            for delay in (0, 2):
                with self.subTest(prompt=prompt, delay=delay):
                    self.start()
                    self.pane.prompt, self.pane.redraw_delay = prompt, delay
                    self.pane.suggestion = 'Try "fix typecheck errors"'
                    self.assertEqual(self.wake(), Pasted("accepted"))
                    self.assertEqual((self.pane.pasted, self.pane.entered), ([WAKE_LINE], [WAKE_LINE]))

    def test_a_suggestion_that_changes_between_the_two_looks_does_not_stop_the_wake(self):
        for later in ("Try another thing", ""):
            with self.subTest(later=later):
                self.start()
                self.pane.prompt, self.pane.suggestion = "❯\u00a0", 'Try "fix typecheck errors"'
                self.pane.before(is_load, lambda later=later: setattr(self.pane, "suggestion", later))
                self.assertEqual(self.wake(), Pasted("accepted"))
                self.assertEqual(self.pane.entered, [WAKE_LINE])

    def test_a_draft_is_busy_wherever_its_cursor_stands(self):
        for shift in (0, -len("half a line")):
            with self.subTest(shift=shift):
                self.start()
                self.pane.prompt, self.pane.suggestion = "❯\u00a0", "Try this"
                self.pane.draft, self.pane.cursor_shift = "half a line", shift
                self.assertEqual(self.wake(), Pasted("refused", "busy"))
                self.assert_nothing_typed()

    def test_the_five_steps_in_their_order(self):
        self.wake()
        look = ["show-options", "display-message", "capture-pane", "display-message"]
        self.assertEqual(self.commands(), [
            *look,                                                # 1: the state
            "load-buffer", *look,                                 # 2: look again
            "take_stamp", "if-shell",                             # 3: the stamp, then the paste
            "display-message", "capture-pane", "display-message",  # 4: the composer
            "if-shell",                                           # 5: Enter
            "delete-buffer"])

    def test_the_paste_and_the_enter_are_two_guarded_commands(self):
        self.wake()
        first, second = [args for command, args in self.pane.log if command == "if-shell"]
        for args in (first, second):
            self.assertEqual(args[:3], ("-F", "-t", "%1"))
            self.assertIn(PANE_FORMAT, args[3])
            self.assertIn(f"#{{{OPTION}}},{self.pane.tag}", args[3])
            self.assertEqual(args[5], "display-message -p stale")
        self.assert_proven(first, r"paste-buffer -p -b \S+ -t %1 ; display-message -p pasted")
        self.assert_proven(second, "send-keys -t %1 Enter ; display-message -p entered")
        # Step 5 compares the pane of step 4, whose cursor stands after the line.
        self.assertNotEqual(first[3], second[3])

    def test_a_process_that_changes_after_the_last_look_gets_no_text_and_no_enter(self):
        self.pane.before(is_paste, lambda: setattr(self.pane, "in_front", False))
        self.assertEqual(self.wake(), Pasted("refused", "stale"))
        self.assert_nothing_typed(stamps=1)
        self.assertEqual(self.stamp.given_back, [STAMP_LINE])
        self.start()
        self.pane.before(is_enter, lambda: setattr(self.pane, "in_front", False))
        self.assertEqual(self.wake(), Pasted("unconfirmed", "enter"))
        self.assertEqual((self.pane.pasted, self.pane.entered), ([WAKE_LINE], []))

    def test_the_buffer_holds_the_fixed_line_and_nothing_else(self):
        self.wake()
        self.assertEqual(self.pane.loaded, [WAKE_LINE.encode()])
        self.assertEqual(self.pane.pasted, [WAKE_LINE])

    def test_the_lock_is_free_again_after_the_wake(self):
        self.wake()
        self.hold_lock()

    # A clean refusal: nothing is typed

    def test_a_pane_that_is_not_idle_gets_no_text_and_a_clean_refusal(self):
        for name, change, word in NOT_IDLE:
            with self.subTest(pane=name):
                self.start()
                change(self)
                draft = self.pane.draft
                self.assertEqual(self.wake(), Pasted("refused", word))
                self.assert_nothing_typed()
                self.assertEqual(self.pane.draft, draft)
                self.assertNotIn("if-shell", self.commands())
                self.assertNotIn("load-buffer", self.commands())

    def test_a_send_of_the_merged_gate_would_paste_into_the_same_busy_pane(self):
        self.pane.status_line = "Working"
        self.assertEqual(self.wake(), Pasted("refused", "busy"))
        self.assert_nothing_typed()
        info = self.transcript.stat()
        request = {"type": "send", "text": "an invented message", "transcript": f"{info.st_dev}:{info.st_ino}",
                   "owner_generation": self.gate.generation}
        self.assertTrue(self.gate.send(request, os.geteuid()))
        self.assertEqual(self.pane.pasted, ["an invented message"])

    def test_a_held_input_lock_refuses_before_any_tmux_command(self):
        self.hold_lock()
        self.assertEqual(self.wake(), Pasted("refused", "busy"))
        self.assertEqual(self.pane.log, [])
        self.assert_nothing_typed()

    def test_a_lock_that_cannot_be_opened_is_unavailable(self):
        self.gate.lock_path = self.root / "missing" / "input.lock"
        self.assertEqual(self.wake(), Pasted("refused", "unavailable"))
        self.assertEqual(self.pane.log, [])

    def test_a_dialog_drawn_after_the_check_and_before_the_paste_gets_no_text(self):
        self.pane.before(is_load, lambda: setattr(self.pane, "dialog", "Do you want to proceed?"))
        self.assertEqual(self.wake(), Pasted("refused", "busy"))
        self.assert_nothing_typed()
        self.assertNotIn("if-shell", self.commands())

    def test_a_screen_that_changed_between_the_two_looks_gets_no_text(self):
        # Still an idle composer, but not the screen of step 1.
        self.pane.before(is_load, lambda: setattr(self.pane, "status_line", "Ready · 1 task(s)"))
        self.assertEqual(self.wake(), Pasted("refused", "busy"))
        self.assert_nothing_typed()
        for name, change in MOVES:
            with self.subTest(change=name):
                self.start()
                self.pane.before(is_load, lambda change=change: change(self.pane))
                self.assertEqual(self.wake(), Pasted("refused", "busy"))
                self.assert_nothing_typed()

    def test_a_stamp_that_says_no_is_asked_last_and_nothing_is_typed(self):
        self.stamp.answer = Taken(False, "floor", 120.0)
        self.assertEqual(self.wake(), Pasted("refused", "floor"))
        self.assert_nothing_typed(stamps=1)
        self.assertEqual(self.stamp.given_back, [])
        self.assertNotIn("if-shell", self.commands())
        # Both idle checks ran before the stamp was asked.
        self.assertEqual(self.commands().index("take_stamp"), 9)

    def test_a_stamp_that_fails_is_unavailable(self):
        for error, answer in ((OSError("invented"), None), (None, None), (None, Taken(False))):
            with self.subTest(error=error, answer=answer):
                self.start()
                self.stamp.error, self.stamp.answer = error, answer
                self.assertEqual(self.wake(), Pasted("refused", "unavailable"))
                self.assert_nothing_typed(stamps=1)

    def test_a_tmux_failure_before_the_paste_is_a_clean_refusal(self):
        self.pane.before(is_load, tmux_fails)
        self.assertEqual(self.wake(), Pasted("refused", "unknown"))
        self.assert_nothing_typed()

    def test_a_wake_that_ran_out_of_time_before_the_paste_types_nothing(self):
        self.short(0.3)
        self.pane.before(is_load, lambda: time.sleep(0.4))
        self.assertEqual(self.wake().result, "refused")
        self.assert_nothing_typed()

    # Step 3: stale

    def test_a_pane_that_changed_just_before_the_paste_is_stale_and_gets_the_stamp_line_back(self):
        changes = MOVES + (
            ("a dialog that moves the cursor", lambda pane: (setattr(pane, "dialog", "Do you want to proceed?"),
                                                           setattr(pane, "cursor_shift", 20))),
            ("another server tag", lambda pane: setattr(pane, "tag", "0" * 32)),
            ("another pane process", lambda pane: setattr(pane, "pid", pane.pid + 1)),
            ("copy mode", lambda pane: setattr(pane, "in_mode", True)),
        )
        for name, change in changes:
            with self.subTest(change=name):
                self.start()
                self.pane.before(is_paste, lambda change=change: change(self.pane))
                self.assertEqual(self.wake(), Pasted("refused", "stale"))
                self.assert_nothing_typed(stamps=1)
                self.assertEqual(self.stamp.given_back, [STAMP_LINE])
                # After `stale` one more read asks which program is in front.
                self.assertEqual(self.commands()[-3:], ["if-shell", "display-message", "delete-buffer"])

    def test_a_program_that_ends_before_the_paste_gets_no_text(self):
        for name, match, stamps in (("during the first look", is_capture, 0), ("before the second look", is_load, 0),
                                    ("just before the paste", is_paste, 1)):
            with self.subTest(ended=name):
                self.start()
                self.pane.before(match, lambda: setattr(self.pane, "program", "bash"))
                self.assertEqual(self.wake(), Pasted("refused", "ended"))
                self.assert_nothing_typed(stamps=stamps)
                self.assertEqual(self.stamp.given_back, [STAMP_LINE] * stamps)

    def test_a_program_that_ends_after_the_paste_gets_no_enter(self):
        def end():
            self.pane.program = "bash"

        self.pane.after_paste = end
        self.assertEqual(self.wake().result, "unconfirmed")
        self.assert_no_enter()
        self.start()
        self.pane.before(is_enter, end)
        self.assertEqual(self.wake(), Pasted("unconfirmed", "enter"))
        self.assert_no_enter()

    def test_the_interpreter_of_the_provider_takes_the_line(self):
        self.pane.program = "node"
        for command, result in ((("node", ["node", "/opt/bin/claude"]), Pasted("accepted")),
                                (("node", ["node", "/opt/server.js"]), Pasted("refused", "ended"))):
            with self.subTest(command=command), patch("parlor_room.terminal_owner.process_command",
                                                      return_value=command):
                self.pane.status_line = "Ready"
                self.assertEqual(self.wake(), result)
        self.assertEqual(self.pane.pasted, [WAKE_LINE])

    def test_stale_is_a_clean_refusal_even_when_the_stamp_line_cannot_go_back(self):
        self.pane.before(is_paste, lambda: setattr(self.pane, "history", 1))
        self.stamp.give_back_error = OSError("invented")
        self.assertEqual(self.wake(), Pasted("refused", "stale"))
        self.assertEqual(self.stamp.given_back, [STAMP_LINE])
        self.assertEqual(self.audits, [("wake_stamp", "give_back_failed")])
        self.assertEqual((self.pane.pasted, self.pane.entered), ([], []))

    # After the paste: unconfirmed, and no Enter

    def test_a_dialog_drawn_after_the_paste_gets_no_enter(self):
        self.pane.after_paste = lambda: setattr(self.pane, "dialog", "Do you want to proceed?")
        self.assertEqual(self.wake().result, "unconfirmed")
        self.assert_no_enter()
        self.assertEqual(len([1 for command in self.commands() if command == "if-shell"]), 1)

    def test_a_dialog_on_a_screen_that_cannot_be_read_gets_no_enter(self):
        for icon in ("\ufffd", "\ue0b0"):
            with self.subTest(icon=icon):
                self.start()
                self.short()

                def draw(icon=icon):
                    self.pane.dialog, self.pane.status_line = "Do you want to proceed?", icon

                self.pane.after_paste = draw
                self.assertEqual(self.wake().result, "unconfirmed")
                self.assert_no_enter()

    def test_a_dialog_high_in_the_band_of_a_reviewed_profile_gets_no_enter(self):
        profiles = {"Ready": {"phase": "idle", "composer": {**COMPOSER, "band": [-6, 2]}}}
        for shown, result in (("an earlier row", "accepted"), ("Do you want to proceed?", "unconfirmed")):
            with self.subTest(shown=shown):
                self.start(profiles=profiles)
                self.pane.top = [""] * 5
                self.pane.after_paste = lambda shown=shown: self.pane.top.__setitem__(0, shown)
                self.assertEqual(self.wake().result, result)
                if result == "unconfirmed":
                    self.assert_no_enter()

    def test_a_turn_that_started_after_the_paste_gets_no_enter(self):
        for status in ("esc to interrupt", "Working"):
            with self.subTest(status=status):
                self.start()
                self.pane.after_paste = lambda status=status: setattr(self.pane, "status_line", status)
                self.assertEqual(self.wake().result, "unconfirmed")
                self.assert_no_enter()

    def test_a_redraw_delay_inside_the_deadline_succeeds(self):
        self.pane.redraw_delay = 3
        self.assertEqual(self.wake(), Pasted("accepted"))
        self.assertEqual(self.pane.entered, [WAKE_LINE])
        self.assertGreaterEqual(self.commands().count("capture-pane"), 6)

    def test_a_line_that_never_shows_gets_no_enter(self):
        self.short()
        self.pane.redraw_delay = 10 ** 6
        self.assertEqual(self.wake().result, "unconfirmed")
        self.assert_no_enter()

    def test_a_composer_that_does_not_show_the_line_as_written_gets_no_enter(self):
        shown = (("a placeholder", lambda text: "[Pasted text #1]"),
                 ("a cut line", lambda text: text[:-1]),
                 ("a doubled line", lambda text: text + text),
                 ("other words", lambda text: text.replace("read", "post")))
        for name, render in shown:
            with self.subTest(shown=name):
                self.start()
                self.short(0.4)
                self.pane.render = render
                self.assertEqual(self.wake().result, "unconfirmed")
                self.assert_no_enter()

    def test_a_cursor_that_is_not_at_the_end_of_the_line_gets_no_enter(self):
        self.short()
        self.pane.after_paste = lambda: setattr(self.pane, "cursor_shift", -1)
        self.assertEqual(self.wake().result, "unconfirmed")
        self.assert_no_enter()

    def test_a_pane_that_changed_after_the_paste_gets_no_enter(self):
        changes = (("an attached client", lambda pane: setattr(pane, "attached", 2)),
                   ("a detached client", lambda pane: setattr(pane, "attached", 0)),
                   ("copy mode", lambda pane: setattr(pane, "in_mode", True)),
                   ("input off", lambda pane: setattr(pane, "input_off", True)),
                   ("a dead pane", lambda pane: setattr(pane, "dead", True)),
                   ("another pane process", lambda pane: setattr(pane, "pid", pane.pid + 1)))
        for name, change in changes:
            with self.subTest(change=name):
                self.start()
                self.pane.after_paste = lambda change=change: change(self.pane)
                self.assertEqual(self.wake().result, "unconfirmed")
                self.assert_no_enter()

    def test_a_provider_that_ended_after_the_paste_gets_no_enter(self):
        self.pane.after_paste = lambda: setattr(self.gate, "owner_ticks", self.gate.owner_ticks + 1)
        self.assertEqual(self.wake().result, "unconfirmed")
        self.assert_no_enter()

    def test_a_pane_that_changed_just_before_enter_is_unconfirmed(self):
        changes = MOVES + (("another server tag", lambda pane: setattr(pane, "tag", "0" * 32)),)
        for name, change in changes:
            with self.subTest(change=name):
                self.start()
                self.pane.before(is_enter, lambda change=change: change(self.pane))
                self.assertEqual(self.wake().result, "unconfirmed")
                self.assert_no_enter()
                self.assertEqual(self.commands()[-2:], ["if-shell", "delete-buffer"])

    def test_a_tmux_failure_at_the_paste_or_after_it_is_unconfirmed_and_keeps_the_stamp(self):
        def after_paste(command, args):
            return command == "capture-pane" and bool(self.pane.pasted)

        for name, match in (("the paste", is_paste), ("the composer", after_paste), ("enter", is_enter)):
            with self.subTest(failed=name):
                self.start()
                self.pane.before(match, tmux_fails)
                self.assertEqual(self.wake().result, "unconfirmed")
                self.assertEqual(self.pane.entered, [])
                self.assertEqual((self.stamp.taken, self.stamp.given_back), (1, []))
                self.assertEqual(self.pane.buffers, {})

    def test_an_answer_of_tmux_that_is_neither_word_is_unconfirmed(self):
        native = self.pane.call

        def call(command, *args, **options):
            answer = native(command, *args, **options)
            return b"" if is_paste(command, args) else answer

        self.gate.call = call
        self.assertEqual(self.wake().result, "unconfirmed")
        self.assertEqual(self.pane.entered, [])
        self.assertEqual((self.stamp.taken, self.stamp.given_back), (1, []))

    def test_a_buffer_that_cannot_be_deleted_changes_no_answer(self):
        self.pane.before(lambda command, args: command == "delete-buffer", tmux_fails)
        self.assertEqual(self.wake(), Pasted("accepted"))
        self.assertEqual(self.audits, [("gate_buffer_cleanup", "failed")])

    # The receipt

    def test_no_record_in_the_transcript_is_unconfirmed(self):
        self.short()
        self.pane.records = False
        self.assertEqual(self.wake(), Pasted("unconfirmed", "receipt"))
        self.assertEqual(self.pane.entered, [WAKE_LINE])
        self.assertEqual(self.stamp.given_back, [])

    def test_an_earlier_wake_line_in_the_transcript_does_not_confirm_a_later_wake(self):
        self.short()
        self.pane.record(WAKE_LINE)
        self.pane.records = False
        self.assertEqual(self.wake(), Pasted("unconfirmed", "receipt"))
        self.assertEqual(self.pane.entered, [WAKE_LINE])

    def test_a_record_with_the_time_of_an_earlier_wake_does_not_confirm(self):
        self.short()
        self.pane.record_time = "2000-01-01T00:00:00+00:00"
        self.assertEqual(self.wake(), Pasted("unconfirmed", "receipt"))

    def test_the_same_line_twice_needs_one_record_each(self):
        self.assertEqual(self.wake(), Pasted("accepted"))
        self.short()
        self.pane.status_line = "Ready"
        self.pane.records = False
        self.assertEqual(self.wake(), Pasted("unconfirmed", "receipt"))
        self.pane.status_line = "Ready"
        self.pane.records = True
        self.assertEqual(self.wake(), Pasted("accepted"))
        self.assertEqual(len(self.transcript.read_text().splitlines()), 2)

    def test_a_record_of_other_text_does_not_confirm(self):
        self.short()
        self.pane.records = False
        self.pane.before(is_enter, lambda: self.pane.record("an invented message"))
        self.assertEqual(self.wake(), Pasted("unconfirmed", "receipt"))

    def test_a_transcript_that_is_a_link_is_unavailable(self):
        real = self.root / "elsewhere.jsonl"
        real.touch()
        self.transcript.unlink()
        self.transcript.symlink_to(real)
        self.assertEqual(self.wake(), Pasted("refused", "unavailable"))
        self.assertEqual((self.pane.pasted, self.pane.entered, self.stamp.taken), ([], [], 0))
        self.assertNotIn("load-buffer", self.commands())

    def test_the_pinned_transcript_of_the_endpoint_is_the_one_that_is_read(self):
        self.gate.open_pinned = lambda: None
        self.assertEqual(self.wake(), Pasted("refused", "unavailable"))
        self.assertEqual((self.pane.pasted, self.stamp.taken), ([], 0))
        opened = []

        def pinned():
            opened.append(os.open(self.transcript, os.O_RDONLY))
            return opened[-1]

        self.gate.open_pinned = pinned
        self.assertEqual(self.wake(), Pasted("accepted"))
        self.assertEqual(len(opened), 1)
        with self.assertRaises(OSError):  # The paste closed what it was given.
            os.fstat(opened[0])


class TurnPasteTests(PaneCase):
    """The second way: the fixed line for a session at work (room design "rooms from the page", section 6)."""

    def start(self, profiles=None):
        super().start(profiles)
        self.pane.status_line = "esc to interrupt"

    def wake_turn(self):
        return paste_turn(self.gate, self.stamp.take, self.stamp.give_back)

    def queue_row(self, text, timestamp=None, operation="enqueue"):
        """What Claude Code writes at once when it queues a line in a turn."""
        row = {"type": "queue-operation", "operation": operation, "content": text,
               "timestamp": timestamp or datetime.now(timezone.utc).isoformat()}
        with self.transcript.open("a", encoding="utf-8") as out:
            out.write(json.dumps(row) + "\n")

    def test_the_idle_way_types_nothing_and_notes_only_an_open_composer(self):
        self.assertEqual(self.wake(), Pasted("refused", "busy"))
        self.assertIs(self.gate.turn_open, True)
        self.assert_nothing_typed()
        for name, change, _ in NOT_OPEN:
            with self.subTest(pane=name):
                self.start()
                change(self)
                self.assertEqual(self.wake().result, "refused")
                self.assertIs(self.gate.turn_open, False)
                self.assert_nothing_typed()
        # The note is of the last wake only, and the way for a turn leaves none.
        self.start()
        self.wake()
        self.pane.status_line = "Ready"
        self.assertEqual(self.wake(), Pasted("accepted"))
        self.assertIs(self.gate.turn_open, False)
        self.start()
        self.pane.before(is_load, lambda: key_is_typed(self.pane))
        self.assertEqual(self.wake_turn(), Pasted("refused", "busy"))
        self.assertIs(self.gate.turn_open, False)

    def test_an_open_composer_takes_the_line_and_then_enter(self):
        for receipt in ("the queue row", "the operator record"):
            with self.subTest(receipt=receipt):
                self.start()
                if receipt == "the queue row":
                    self.pane.record = self.queue_row
                self.assertEqual(self.wake_turn(), Pasted("accepted"))
                self.assertEqual((self.pane.loaded, self.pane.pasted, self.pane.entered),
                                 ([WAKE_LINE.encode()], [WAKE_LINE], [WAKE_LINE]))
                self.assertEqual((self.stamp.taken, self.stamp.given_back, self.pane.buffers), (1, [], {}))
        look = ["show-options", "display-message", "capture-pane", "display-message"]
        self.assertEqual(self.commands(), [
            *look, "load-buffer", *look, "take_stamp", "if-shell",
            "display-message", "capture-pane", "display-message", "if-shell", "delete-buffer"])
        first, second = [args for command, args in self.pane.log if command == "if-shell"]
        for args in (first, second):
            # What tmux can compare of a busy pane: the cursor, and not the history.
            self.assertIn("#{cursor_x}:#{cursor_y}", args[3])
            self.assertNotIn("history_size", args[3])
            self.assertIn(f"#{{{OPTION}}},{self.pane.tag}", args[3])
            self.assertEqual(args[5], "display-message -p stale")
        self.assert_proven(first, r"paste-buffer -p -b \S+ -t %1 ; display-message -p pasted")
        self.assert_proven(second, "send-keys -t %1 Enter ; display-message -p entered")
        self.assertNotEqual(first[3], second[3])

    def test_a_screen_that_is_not_open_gets_no_text_and_a_clean_refusal(self):
        for name, change, word in NOT_OPEN:
            with self.subTest(pane=name):
                self.start()
                change(self)
                self.assertEqual(self.wake_turn(), Pasted("refused", word))
                self.assert_nothing_typed()
                self.assertNotIn("if-shell", self.commands())
                self.assertNotIn("load-buffer", self.commands())

    def test_a_session_that_is_idle_by_then_gets_the_idle_wake(self):
        self.pane.status_line = "Ready"
        self.assertEqual(self.wake_turn(), Pasted("accepted"))
        self.assertEqual((self.pane.pasted, self.pane.entered, self.stamp.taken), ([WAKE_LINE], [WAKE_LINE], 1))
        conditions = [args[3] for command, args in self.pane.log if command == "if-shell"]
        self.assertTrue(all(PANE_FORMAT in condition for condition in conditions))

    def test_what_happens_between_the_steps(self):
        between, before_paste, before_enter = is_load, is_paste, is_enter
        # when, what, the answer, whether the line was pasted, whether Enter followed.
        cases = (
            (between, turn_ends, Pasted("refused", "busy"), False, False),
            (between, menu_opens, Pasted("refused", "busy"), False, False),
            (between, key_is_typed, Pasted("refused", "busy"), False, False),
            # tmux sees the cursor: a key moves it, and nothing is pasted.
            (before_paste, key_is_typed, Pasted("refused", "stale"), False, False),
            # tmux cannot see a menu that leaves the cursor: the line is there, and the read stops before Enter.
            (before_paste, menu_opens, "unconfirmed", True, False),
            ("after the paste", menu_opens, "unconfirmed", True, False),
            ("after the paste", lambda pane: setattr(pane, "status_line", "Send or clear your message to answer"),
             "unconfirmed", True, False),
            ("after the paste", lambda pane: setattr(pane, "top", ["Claude has a question for you"] + [""] * 9),
             "unconfirmed", True, False),
            ("after the paste", lambda pane: setattr(pane, "dialog", "  2. Green"), "unconfirmed", True, False),
            ("after the paste", lambda pane: setattr(pane, "status_line", "Compacting… (esc to interrupt)"),
             "unconfirmed", True, False),
            ("after the paste", key_is_typed, "unconfirmed", True, False),
            (before_enter, key_is_typed, Pasted("unconfirmed", "enter"), True, False),
            # A turn that ends leaves the composer as it is: the row holds the line alone, as after an idle wake.
            (before_paste, turn_ends, Pasted("accepted"), True, True),
            ("after the paste", turn_ends, Pasted("accepted"), True, True),
        )
        for when, change, answer, pasted, entered in cases:
            with self.subTest(when=getattr(when, "__name__", when), change=getattr(change, "__name__", "a screen")):
                self.start()
                self.short()
                if isinstance(when, str):
                    self.pane.after_paste = lambda change=change: change(self.pane)
                else:
                    self.pane.before(when, lambda change=change: change(self.pane))
                found = self.wake_turn()
                self.assertEqual(found if isinstance(answer, Pasted) else found.result, answer)
                self.assertEqual(self.pane.pasted, [WAKE_LINE] * pasted)
                self.assertEqual(self.pane.entered, [WAKE_LINE] * entered)
                # No key but Enter, and no second line.
                keys = [args[4] for command, args in self.pane.log if command == "if-shell" and "send-keys" in args[4]]
                self.assertLessEqual(len(keys), 1)
                self.assertEqual(self.pane.buffers, {})
                # The stamp is taken only before a paste, and it comes back only when nothing was pasted.
                stale = found == Pasted("refused", "stale")
                self.assertEqual((self.stamp.taken, self.stamp.given_back),
                                 (int(pasted or stale), [STAMP_LINE] * stale))

    def test_only_a_row_of_this_line_is_the_receipt(self):
        cases = (("no row", lambda text, stamp=None: None),
                 ("a queue row of another text", lambda text, stamp=None: self.queue_row("an invented message")),
                 ("a row that takes a line out of the queue",
                  lambda text, stamp=None: self.queue_row(text, operation="dequeue")),
                 ("a queue row of an earlier time",
                  lambda text, stamp=None: self.queue_row(text, "2000-01-01T00:00:00+00:00")))
        for name, record in cases:
            with self.subTest(row=name):
                self.start()
                self.short()
                self.pane.record = record
                self.assertEqual(self.wake_turn(), Pasted("unconfirmed", "receipt"))
                self.assertEqual((self.pane.pasted, self.pane.entered), ([WAKE_LINE], [WAKE_LINE]))

    def test_a_gemini_session_has_no_receipt_in_a_turn(self):
        # The queue row is a form of Claude Code. The endpoint of another provider never calls this way.
        self.gate.provider = "gemini"
        self.short()
        self.pane.record = self.queue_row
        self.assertEqual(self.wake_turn(), Pasted("unconfirmed", "receipt"))


class GeminiPasteTests(PaneCase):
    provider = "gemini"
    gate_class = GeminiGate

    def test_a_fresh_session_with_its_gray_hint_takes_the_line(self):
        self.pane.prompt, self.pane.suggestion, self.pane.hint_code = "> ", HINT, "90"
        self.assertIn(HINT.encode(), self.pane.call("capture-pane", "-p", "-t", "%1"))
        self.assertIsInstance(inspect_for_wake(self.gate), tuple)
        self.assertEqual(self.wake(), Pasted("accepted"))
        self.assertEqual((self.pane.pasted, self.pane.entered), ([WAKE_LINE], [WAKE_LINE]))
        # The same words typed by the owner are a draft.
        self.start()
        self.pane.prompt, self.pane.draft, self.pane.cursor_shift = "> ", HINT, -len(HINT)
        self.assertEqual(self.wake(), Pasted("refused", "busy"))
        self.assert_nothing_typed()

    def test_an_idle_pane_takes_the_line_and_then_enter(self):
        self.assertEqual(self.wake(), Pasted("accepted"))
        self.assertEqual((self.pane.pasted, self.pane.entered), ([WAKE_LINE], [WAKE_LINE]))
        row = json.loads(self.transcript.read_text())
        self.assertEqual(gemini_user_text(row), WAKE_LINE)

    def test_the_upgrade_dialog_and_a_turn_get_no_text(self):
        for name, change in (("dialog", lambda pane: setattr(pane, "dialog", "Upgrade to Antigravity CLI")),
                             ("turn", lambda pane: setattr(pane, "status_line", "esc to cancel"))):
            with self.subTest(pane=name):
                self.start()
                change(self.pane)
                self.assertEqual(inspect_for_wake(self.gate), "busy")
                self.assertEqual(self.wake(), Pasted("refused", "busy"))
                self.assert_nothing_typed()

    def test_a_dialog_drawn_after_the_paste_gets_no_enter(self):
        self.pane.after_paste = lambda: setattr(self.pane, "dialog", "Allow once?")
        self.assertEqual(self.wake().result, "unconfirmed")
        self.assert_no_enter()


@unittest.skipUnless(os.path.exists("/usr/bin/tmux") and os.geteuid(), "requires non-root tmux")
class ScratchTmuxTests(unittest.TestCase):
    """The same calls against a tmux server of the test's own, with a composer that a real pane draws."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="parlor-room-wake-tmux-test-")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.socket = self.root / "tmux.sock"
        self.transcript = self.root / "view.jsonl"
        self.transcript.touch()
        self.switch = self.root / "wake.enabled"
        self.switch.write_text("enabled\n")
        self.switch.chmod(0o600)
        self.fixture = self.root / "fixture.py"
        self.fixture.write_text(FIXTURE, encoding="utf-8")
        self.taken, self.given_back, self.screens = [], [], []

    def tmux_try(self, *args):
        return subprocess.run(["/usr/bin/tmux", "-S", str(self.socket), "-f", "/dev/null", *args],
                              capture_output=True, text=True, timeout=2)

    def tmux(self, *args):
        result = self.tmux_try(*args)
        result.check_returncode()
        return result.stdout

    def wait_for(self, shown, cursor_x):
        """Wait until the pane shows a row and its cursor stands in a column."""
        for _ in range(100):
            rows = [row.rstrip() for row in self.tmux("capture-pane", "-p", "-t", self.pane).splitlines()]
            column = self.tmux("display-message", "-p", "-t", self.pane, "#{cursor_x}:#{cursor_y}").strip()
            if shown in rows and column == f"{cursor_x}:1":
                return
            time.sleep(0.02)
        self.fail(f"the scratch pane never showed {shown!r}")

    def start(self, mode="plain", width=100, wrapper=False):
        # The link gives the interpreter the name of the provider's command in tmux.
        command = self.root / "claude"
        command.symlink_to(os.path.realpath(sys.executable))
        program = [str(command), str(self.fixture), str(self.transcript), mode]
        if wrapper:
            script = self.root / "keep-running"
            script.write_text(f"#!/bin/bash\n{shlex.join(program)}\nsleep 30\n")
            script.chmod(0o700)
            program = [str(script), "run"]  # With one word alone, tmux would put a shell of its own in front.
        self.tmux("new-session", "-d", "-s", "scratch", "-x", str(width), "-y", "12", *program)
        self.addCleanup(self.tmux_try, "kill-server")
        tag = secrets.token_hex(16)
        self.tmux("set-option", "-s", OPTION, tag)
        self.pane = self.tmux("list-panes", "-t", "scratch", "-F", "#{pane_id}").strip()
        pid = int(self.tmux("display-message", "-p", "-t", self.pane, "#{pane_pid}"))
        ticks = process_start(pid)
        self.wait_for("Ready", 2)
        owner = pid if not wrapper else int(Path(f"/proc/{pid}/task/{pid}/children").read_text().split()[0])
        self.gate = ClaudeGate({
            "provider": "claude", "owner_tag": tag,
            "owner_process": {"pid": owner, "start_ticks": process_start(owner)},
            "tmux_socket": str(self.socket), "gate_socket": str(self.root / "send.sock"),
            "transcript": str(self.transcript), "input_lock": str(self.root / "input.lock"),
            "caller_uid": os.geteuid(), "pane": self.pane,
            "automatic": {"pane_pid": pid, "pane_start_ticks": ticks, "enable_file": str(self.switch)}})
        self.native = self.gate.call
        self.gate.call = self.call

    def call(self, command, *args, **options):
        answer = self.native(command, *args, **options)
        if command == "capture-pane":
            self.screens.append([row.rstrip() for row in answer.decode().splitlines()])
        return answer

    def take(self):
        self.taken.append(STAMP_LINE)
        return Taken(True, line=STAMP_LINE)

    def wake(self):
        return paste(self.gate, self.take, self.given_back.append)

    def records(self):
        return [json.loads(line)["message"]["content"] for line in self.transcript.read_text().splitlines()]

    def test_an_idle_pane_shows_the_line_as_written_and_takes_enter(self):
        self.start()
        self.assertIsInstance(inspect_for_wake(self.gate), tuple)
        self.assertEqual(self.wake(), Pasted("accepted"))
        self.assertEqual(self.records(), [WAKE_LINE])
        self.assertTrue(any("> " + WAKE_LINE in rows for rows in self.screens))
        self.assertEqual((self.taken, self.given_back), ([STAMP_LINE], []))
        self.assertEqual(self.tmux_try("list-buffers").stdout, "")

    def test_a_provider_in_a_wrapper_script_takes_the_line_until_it_ends(self):
        self.start(wrapper=True)
        self.assertEqual(self.gate.program(), "bash")
        self.assertEqual(self.wake(), Pasted("accepted"))
        self.assertEqual(self.records(), [WAKE_LINE])
        os.kill(self.gate.owner_pid, signal.SIGKILL)
        while self.gate.owner_current():
            time.sleep(0.02)
        self.assertEqual(self.gate.program(), "bash")
        self.assertEqual(self.wake().result, "refused")
        self.assertEqual(self.records(), [WAKE_LINE])

    def test_a_pane_that_shows_a_dim_suggestion_takes_the_line(self):
        self.start(mode="suggestion")
        self.wait_for("> Try this", 2)
        self.assertEqual(self.wake(), Pasted("accepted"))
        self.assertEqual(self.records(), [WAKE_LINE])

    def test_a_redraw_delay_inside_the_deadline_succeeds(self):
        self.start(mode="slow")
        self.assertEqual(self.wake(), Pasted("accepted"))
        self.assertEqual(self.records(), [WAKE_LINE])

    def test_a_narrow_pane_gets_no_text(self):
        self.start(width=40)
        self.assertEqual(inspect_for_wake(self.gate), "unknown")
        self.assertEqual(self.wake(), Pasted("refused", "unknown"))
        self.assertEqual((self.records(), self.taken), ([], []))
        self.wait_for(">", 2)

    def test_a_dialog_and_a_draft_get_no_text(self):
        self.start()
        self.tmux("send-keys", "-t", self.pane, "C-d")
        self.wait_for("Do you want to proceed?", 2)
        self.assertEqual(self.wake(), Pasted("refused", "busy"))
        self.tmux("send-keys", "-t", self.pane, "C-d")
        self.tmux("send-keys", "-l", "-t", self.pane, "note")
        self.wait_for("> note", 6)
        self.assertEqual(self.wake(), Pasted("refused", "busy"))
        self.assertEqual((self.records(), self.taken), ([], []))
        self.wait_for("> note", 6)

    def test_a_dialog_drawn_after_the_paste_gets_no_enter(self):
        self.start(mode="dialog")
        self.assertEqual(self.wake().result, "unconfirmed")
        self.assertEqual(self.records(), [])
        self.assertEqual((self.taken, self.given_back), ([STAMP_LINE], []))
        self.wait_for("> " + WAKE_LINE, 2 + len(WAKE_LINE))

    def test_a_key_typed_just_before_the_paste_is_stale_and_the_line_is_not_pasted(self):
        self.start()
        native = self.gate.call

        def call(command, *args, **options):
            if is_paste(command, args):
                self.tmux("send-keys", "-l", "-t", self.pane, "x")
                self.wait_for("> x", 3)
            return native(command, *args, **options)

        self.gate.call = call
        self.assertEqual(self.wake(), Pasted("refused", "stale"))
        self.assertEqual((self.taken, self.given_back), ([STAMP_LINE], [STAMP_LINE]))
        self.assertEqual(self.records(), [])
        self.wait_for("> x", 3)

    def test_a_held_input_lock_gets_no_text(self):
        self.start()
        held = os.open(self.gate.lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        self.addCleanup(os.close, held)
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.assertEqual(self.wake(), Pasted("refused", "busy"))
        self.assertEqual((self.records(), self.taken, self.screens), ([], [], []))


if __name__ == "__main__":
    unittest.main()
