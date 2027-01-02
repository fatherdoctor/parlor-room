"""Tests for typing a wake line while a turn is in progress."""

import json
import unittest
from datetime import datetime, timezone

from parlor_room.room import wake_paste, wake_paste_parts
from parlor_room.room.wake_paste import WAKE_LINE, Pasted, paste_turn
from parlor_room.terminal_gate import PANE_FORMAT

try:
    from . import test_room_wake_paste as panes
except ImportError:  # `discover -s tests` loads each file as a top-level module.
    import test_room_wake_paste as panes


NOT_OPEN, OPTION, STAMP_LINE = panes.NOT_OPEN, panes.OPTION, panes.STAMP_LINE
is_enter, is_load, is_paste = panes.is_enter, panes.is_load, panes.is_paste
key_is_typed, menu_opens, turn_ends = panes.key_is_typed, panes.menu_opens, panes.turn_ends


class SplitTests(unittest.TestCase):
    def test_the_paste_module_still_gives_each_name_that_moved_to_its_parts(self):
        for name in ("FIRST_MARK", "WAKE_LINE", "FirstFile", "Look", "Pasted", "Stop", "TurnLook", "queued_line"):
            with self.subTest(name):
                self.assertIs(getattr(wake_paste, name), getattr(wake_paste_parts, name))


class TurnPasteTests(panes.PaneCase):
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


if __name__ == "__main__":
    unittest.main()
