import unittest

from probes.readiness import classify
from parlor_room.terminal_readiness import (
    classify_terminal, on_empty_prompt, on_question, open_for_wake, plain_rows,
)

try:
    from .test_claude_terminal import MODEL_MENU, OTHER_MENU, QUESTIONS, QUOTED_QUESTION, TRUST, chosen
except ImportError:  # `discover -s tests` loads each file as a top-level module.
    from test_claude_terminal import MODEL_MENU, OTHER_MENU, QUESTIONS, QUOTED_QUESTION, TRUST, chosen


RULE = "\x1b[38;5;244m────────"
# The hint of a fresh Antigravity composer (docs/designs/stop-a-turn.md, section 6).
HINT = "Auto mode: edits & safe commands auto-approved (shift+tab to cycle)"


class OpenForWakeTests(unittest.TestCase):
    """The screens of try T3 (docs/designs/send-during-a-turn.md, section 2), redrawn with invented text."""

    def test_only_the_empty_composer_of_a_turn_is_open(self):
        box = ["────────", "❯\u00a0", "────────"]
        spinner = "✻ Brewing… (esc to interrupt)"
        # name, rows, cursor, open.
        cases = (
            ("a turn, a command runs", [spinner, "", *box, "  ? for shortcuts"], (2, 3), True),
            ("no turn", ["Done.", "", *box, "  ? for shortcuts"], (2, 3), False),
            ("a draft", [spinner, "", "────────", "❯\u00a0half a", "────────"], (8, 3), False),
            ("a line that waits in the queue", [spinner, "", "────────",
                                                "❯\u00a0Press up to edit queued messages", "────────"], (2, 3), False),
            ("the trust question of a new folder", ["⠋ Working", " Do you trust the files in this folder?",
                                                    " ❯ 1. Yes, proceed", "   2. No, exit"], (0, 3), False),
            ("a permission for a command", [spinner, "────────", " Run the command touch notes?",
                                            " Do you want to proceed?", " ❯ 1. Yes", "   2. No", "────────"],
             (0, 6), False),
            ("a permission for a file", ["⠋ Working", "────────", " Create file notes.txt", " ❯ 1. Yes", "   2. No",
                                         "────────"], (0, 5), False),
            ("the approval of a plan", [spinner, "────────", " Ready to code?", " ❯ 1. Yes, and accept edits",
                                        "   2. No, keep planning", "────────"], (0, 5), False),
            ("a question of the agent", [spinner, "────────", " Blue or green?", "❯ 1. Blue", "  2. Green",
                                         "────────", " Enter to select"], (0, 6), False),
            ("a question that still draws the box", [spinner, " Claude has a question for you", *box], (2, 3),
             False),
            ("a menu that lost its keys to the box", [spinner, " Send or clear your message to answer", *box],
             (2, 3), False),
            ("a list", [spinner, "────────", " Restore the code to the point before…", "❯ Moss asked for a list.",
                        "  Kite asked for a file.", "────────"], (0, 3), False),
            ("a menu with no known word", ["✳ Working…", "────────", "❯", "  1. Blue", "  2. Green"], (2, 2), False),
            ("the transcript viewer", ["  Moss asked for a list.", "  Showing detailed transcript", spinner],
             (0, 2), False),
            ("shell mode", [spinner, "", "────────", "!\u00a0", "────────"], (2, 3), False),
            ("compacting", ["✻ Compacting conversation… (esc to interrupt)", "", *box], (2, 3), False),
            ("compacting, with a tip under it", ["✻ Compacting conversation… (esc to interrupt)",
                                                 "  ⎿ Tip: an invented tip", "", *box], (2, 4), False),
            ("a turn, with a tip under its marker", [spinner, "  ⎿ Tip: an invented tip", "", *box], (2, 4), True),
            ("a question far above the box", [" Claude has a question for you", "", spinner, "", "", *box], (2, 6),
             False),
            ("a moved cursor", [spinner, "", *box], (5, 3), False),
            ("the cursor under the rows", [spinner, "", *box], (2, 9), False),
            ("an unreadable row", [spinner, "", *box, "\ufffd"], (2, 3), False),
        )
        for name, rows, (cursor_x, cursor_y), is_open in cases:
            with self.subTest(name):
                self.assertIs(open_for_wake(rows, cursor_x, cursor_y), is_open)
        # The word of the classifier does not tell them apart, and it did not change.
        self.assertEqual({classify_terminal(rows, x, y) for _, rows, (x, y), _ in cases[4:11]},
                         {"busy", "dialog"})
        self.assertEqual(classify_terminal(cases[0][1], 2, 3), "busy")

    def test_a_word_of_the_owner_and_a_bad_capture_close_it(self):
        rows = ["✻ Brewing… (esc to interrupt)", " Pick one to go on", "────────", "❯", "────────"]
        self.assertTrue(open_for_wake(rows, 2, 3))
        self.assertFalse(open_for_wake(rows, 2, 3, modal_markers=("pick one",)))
        # A reviewed profile can look for a word higher above the prompt.
        high = ["Do you want to proceed?", "", "", "", *rows[:1], *rows[2:]]
        self.assertTrue(open_for_wake(high, 2, 6))
        self.assertFalse(open_for_wake(high, 2, 6, band=-6))
        for bad in ((None, 2, 3), (rows, True, 3), (rows, 2, "3"), (rows, -1, 3)):
            self.assertFalse(open_for_wake(*bad))


class GrayHintTests(unittest.TestCase):
    """The hint in color 90 behind the prompt sign of a fresh composer. The surroundings are invented."""

    def read(self, composer, cursor_x, footer="\x1b[39mReady"):
        captured = "\n".join(["\x1b[39mScout wrote a list.", RULE, composer, RULE, footer, ""]).encode()
        rows = plain_rows(captured)
        return classify_terminal(rows, cursor_x, 2), on_empty_prompt(rows, cursor_x, 2), rows

    def test_gray_text_is_a_hint_only_with_the_cursor_right_after_the_sign(self):
        gray = f"\x1b[39m> \x1b[90m{HINT}\x1b[39m"
        cases = (
            ("the hint in gray", gray, 2, "ready"),
            ("the hint in gray and dim", f"\x1b[39m> \x1b[2;90m{HINT}\x1b[0m", 2, "ready"),
            ("the same words typed in the default color", f"\x1b[39m> {HINT}", 2, "draft"),
            ("the same words typed, the cursor at their end", f"\x1b[39m> {HINT}", 2 + len(HINT), "draft"),
            ("gray text with the cursor at its end", gray, 2 + len(HINT), "draft"),
            ("half gray and half not", f"\x1b[39m> \x1b[90mAuto mode:\x1b[39m edits", 2, "draft"),
            ("another color", f"\x1b[39m> \x1b[32m{HINT}\x1b[39m", 2, "draft"),
            ("gray that was turned off before the text", f"\x1b[39m> \x1b[90m\x1b[38;5;7m{HINT}", 2, "draft"),
        )
        for name, composer, cursor_x, word in cases:
            with self.subTest(name):
                found, empty, _ = self.read(composer, cursor_x)
                self.assertEqual(found, word)
                self.assertIs(empty, word == "ready")

    def test_the_hint_goes_from_the_rows_when_the_cursor_is_given(self):
        captured = "\n".join([RULE, f"\x1b[39m> \x1b[90m{HINT}\x1b[39m", RULE, ""]).encode()
        self.assertEqual(plain_rows(captured, (2, 1)), ["────────", ">", "────────"])
        self.assertEqual(plain_rows(captured, (9, 1))[1], "> " + HINT)
        self.assertEqual(plain_rows(captured, (2, 0))[1], "> " + HINT)

    def test_a_turn_over_the_hint_is_open_and_stays_busy(self):
        found, empty, rows = self.read(f"\x1b[39m> \x1b[90m{HINT}\x1b[39m", 2, footer="\x1b[39mesc to interrupt")
        self.assertEqual((found, empty), ("busy", True))
        self.assertTrue(open_for_wake(rows, 2, 2))
        self.assertFalse(open_for_wake(rows, 2 + len(HINT), 2))


class EmptyPromptTests(unittest.TestCase):
    """The screens of the Stop trial (docs/designs/stop-a-turn.md, section 6), redrawn with invented text."""

    def test_busy_alone_does_not_prove_an_empty_prompt(self):
        box = ["────────", "❯\u00a0", "────────"]
        spinner = "✻ Brewing… (esc to interrupt)"
        # name, rows, cursor, the classifier's word, whether the cursor is on an empty prompt.
        cases = (
            ("a command runs", [spinner, "", *box, "  ? for shortcuts"], (2, 3), "busy", True),
            ("a notice row above the box", ["  An invented notice", *box, "  esc to interrupt"], (2, 2), "busy", True),
            ("idle", ["Done.", "", *box, "  ? for shortcuts"], (2, 3), "ready", True),
            ("the effort sign of an idle start", ["◐ medium · /effort", "", *box, "  ? for shortcuts"], (2, 3),
             "ready", True),
            ("the effort sign beside a notice", ["  An invented notice   ◐ high · /effort", *box], (2, 2),
             "ready", True),
            ("a spinner of the same shape", ["◐ Working…", "", *box], (2, 3), "busy", True),
            ("text in the box", [spinner, "", "────────", "❯\u00a0half a", "────────"], (8, 3), "draft", False),
            ("a permission for a file", ["⠋ Working", "────────", " Create file notes.txt", " ❯ 1. Yes", "   2. No",
                                         "────────"], (0, 5), "busy", False),
            ("a question of the agent", [spinner, "────────", " Blue or green?", "❯ 1. Blue", "  2. Green",
                                         "────────", " Enter to select"], (0, 6), "busy", False),
            ("the transcript viewer", ["  Moss asked for a list.", "  Showing detailed transcript", spinner],
             (0, 2), "busy", False),
            ("a prompt row with no rule line under it", ["✳ Working…", "❯", "  1. Yes"], (2, 1), "busy", False),
            ("the cursor under the rows", [spinner, *box], (2, 9), "busy", False),
            ("the cursor behind the prompt", [spinner, *box], (5, 2), "draft", False),
        )
        for name, rows, (cursor_x, cursor_y), word, empty in cases:
            with self.subTest(name):
                self.assertEqual(classify_terminal(rows, cursor_x, cursor_y), word)
                self.assertIs(on_empty_prompt(rows, cursor_x, cursor_y), empty)

    def test_a_reviewed_empty_row_counts_with_its_cursor(self):
        rows = ["────", "> Type your message", "────"]
        hints = {"empty_rows": ("> Type your message",), "prompt_cursor_x": 2}
        self.assertTrue(on_empty_prompt(rows, 2, 1, **hints))
        self.assertFalse(on_empty_prompt(rows, 3, 1, **hints))
        self.assertFalse(on_empty_prompt(rows, 2, 1))
        for bad in ((None, 2, 1), (rows, True, 1), (rows, 2, "1"), (rows, -1, 1), (rows, 2, -1)):
            self.assertFalse(on_empty_prompt(*bad))


class QuestionTests(unittest.TestCase):
    """The questions of the Stop trial with Claude Code 2.1.356 (docs/designs/stop-a-turn.md, section 6)."""

    def test_each_known_question_passes_with_any_row_chosen(self):
        for name, (word, screen) in QUESTIONS.items():
            for number in (1, 2, 3):
                with self.subTest(name, chosen=number):
                    rows, (cursor_x, cursor_y) = chosen(screen, number)
                    self.assertIs(on_question(rows, cursor_x, cursor_y), True)
            # The word of the classifier is the one of today, and it does not tell a question from a menu.
            rows, (cursor_x, cursor_y) = screen
            self.assertEqual(classify_terminal(rows, cursor_x, cursor_y), word, name)

    def test_every_other_screen_does_not_pass(self):
        rows, (x, y) = QUESTIONS["a new file"][1]
        own, (own_x, own_y) = QUESTIONS["a question of the agent"][1]
        end = len(rows) - 1

        def with_row(at, row, source=rows):
            return [*source[:at], row, *source[at + 1:]]

        def changed(old, new, source=rows):
            self.assertTrue(any(old in row for row in source))
            return [row.replace(old, new) for row in source]

        quoted, quoted_cursor = QUOTED_QUESTION
        # name, rows, cursor.
        cases = (
            ("the /model menu", *MODEL_MENU),
            ("another menu, with enter to select", *OTHER_MENU),
            ("the trust question of a new folder", *TRUST),
            ("a reply that quotes a question, the cursor in the box", quoted, quoted_cursor),
            ("a reply that quotes a question, the cursor on the quoted row", quoted, (1, 1)),
            ("the cursor beside the sign", rows, (x + 1, y)),
            ("the cursor on a choice without the sign", rows, (x, y + 1)),
            ("the cursor on the last row", rows, (x, end)),
            ("the cursor under the rows", rows, (x, end + 5)),
            ("no last row", rows[:end], (x, y)),
            ("another last row", changed("esc to cancel", "esc to exit"), (x, y)),
            ("a last row without a key that is known", changed("tab to amend", "tab to change"), (x, y)),
            ("a row under the last row", [*rows, "  ? for shortcuts"], (x, y)),
            ("a text between the list and the last row", with_row(end - 1, " Kite waits for an answer"), (x, y)),
            ("a gap in the numbers", changed("3. No", "4. No"), (x, y)),
            ("the numbers start at 2", changed("3. No", "2. No", changed("1. Yes", "2. Yes")), (x, y)),
            ("one choice", rows[:y + 1] + rows[end - 1:], (x, y)),
            ("a second sign", changed("   3. No", " ❯ 3. No"), (x, y)),
            ("a row with the sign and no number", changed("❯ 1. Yes", "❯ Yes"), (x, y)),
            ("another question above the list", changed("Do you want to", "Would you like to"), (x, y)),
            ("a blank row between the question and the list", with_row(y - 1, "", with_row(
                y - 2, rows[y - 1])), (x, y)),
            ("no rule line above", with_row(2, ""), (x, y)),
            ("a row that cannot be read", changed("chosen.txt?", "chosen.txt\ufffd"), (x, y)),
            ("the agent's question with another key", changed("enter to select", "enter to confirm", own),
             (own_x, own_y)),
            ("the agent's question without its head row", [*changed(" · ", " ", own[:-1]), own[-1]],
             (own_x, own_y)),
            ("the agent's question with a rule line under its head", with_row(own_y - 2, "────", own),
             (own_x, own_y)),
            ("rows that are no list", None, (x, y)),
            ("a cursor that is no number", rows, (True, y)),
            ("a cursor row that is no number", rows, (x, str(y))),
            ("a cursor left of the screen", rows, (-1, y)),
        )
        for name, shown, (cursor_x, cursor_y) in cases:
            with self.subTest(name):
                self.assertIs(on_question(shown, cursor_x, cursor_y), False)


class PlainRowsTests(unittest.TestCase):
    """The bytes of `capture-pane -e -p`, read as plain rows."""

    def one(self, row):
        rows = plain_rows((row + "\n").encode())
        self.assertEqual(len(rows), 1)
        return rows[0]

    def word(self, composer, cursor_x=2, below=RULE, footer="\x1b[39mReady", **options):
        rows = plain_rows("\n".join([RULE, composer, below, footer, ""]).encode())
        return classify_terminal(rows, cursor_x, 1, **options)

    def test_the_three_real_rows(self):
        for row, cursor_x, plain, word in (
            ('\x1b[39m❯\u00a0\x1b[2mTry "fix typecheck errors"\x1b[0m', 2, "❯\u00a0", "ready"),
            ("\x1b[39m❯\u00a0half a line", 13, "❯\u00a0half a line", "draft"),
            ("\x1b[39m❯\u00a0half a line", 2, "❯\u00a0half a line", "draft"),
        ):
            with self.subTest(row=row, cursor_x=cursor_x):
                self.assertEqual(self.one(row), plain)
                self.assertEqual(self.word(row, cursor_x), word)

    def test_a_typed_start_with_a_dim_completion_is_a_draft(self):
        row = "❯ fix\x1b[2m typecheck errors\x1b[0m"
        self.assertEqual(self.one(row), "❯ fix")
        for cursor_x in (2, 5):
            self.assertEqual(self.word(row, cursor_x), "draft")

    def test_which_numbers_turn_dim_on_and_off(self):
        for numbers, dim in (("2", True), ("02", True), ("1;2", True), ("0;2", True), ("38;5;244;2", True),
                             ("38;2;1;2;3;2", True), ("2;39", True), ("2;38;5;0", True),
                             ("", False), ("0", False), ("2;0", False), ("2;", False), ("2;22", False),
                             ("38;5;2", False), ("48;5;2", False), ("58;5;2", False), ("38;2;2;2;2", False),
                             ("48;2;0;2;0", False), ("38;5;2;48;5;2", False), ("38;5", False), ("38", False),
                             ("4:2", False), ("38:5:2", False), ("12", False), ("32", False)):
            with self.subTest(numbers=numbers):
                row = f"> \x1b[{numbers}mtext"
                self.assertEqual(self.one(row), ">" if dim else "> text")
                self.assertEqual(self.word(row), "ready" if dim else "draft")
        for off in ("", "0", "22", "0;1"):
            with self.subTest(off=off):
                self.assertEqual(self.one(f"> \x1b[2mdim \x1b[{off}mtyped"), "> typed")

    def test_dim_goes_on_into_the_next_row_until_it_is_turned_off(self):
        self.assertEqual(plain_rows("\x1b[2m────\n❯ a suggestion\n────".encode()), ["────", "❯", "────"])
        self.assertEqual(plain_rows("\x1b[2m────\n\x1b[0m❯ a draft".encode()), ["────", "❯ a draft"])

    def test_the_prompt_stays_when_it_is_dim(self):
        self.assertEqual(self.one("\x1b[2m❯\u00a0Try this\x1b[0m"), "❯\u00a0")
        self.assertEqual(self.one("\x1b[2m>Try this\x1b[0m"), ">")

    def test_other_sequences_are_removed_and_other_rows_keep_dim_text(self):
        for row, plain in (
            ("\x1b]8;;https://example.invalid\x1b\\link\x1b]8;;\x1b\\ end", "link end"),
            ("\x1b]8;;https://example.invalid\x07link\x1b]8;;\x07", "link"),
            ("\x1b[?25l\x1b[2Ktext\x1b(B", "text"),
            ("\x0eqqq\x0f text", "qqq text"),
            ("  \x1b[2mdim help\x1b[0m  ", "  dim help"),
            ("text  \x1b[0m", "text"),
            ("", ""),
        ):
            with self.subTest(row=row):
                self.assertEqual(self.one(row), plain)
        self.assertEqual(plain_rows(b""), [])
        self.assertEqual(plain_rows(b"\xff\n"), ["\ufffd"])

    def test_a_cut_sequence_stays_and_reads_as_unknown(self):
        for cut in ("\x1b", "\x1b[", "\x1b[2", "\x1b[38;5", "\x1b]8;;https://example.invalid", "\x1b("):
            with self.subTest(cut=cut):
                row = "❯\u00a0\x1b[2mTry this" + cut
                self.assertEqual(self.one(row), row)
                self.assertEqual(self.word(row), "unknown")
                self.assertEqual(self.word("❯\u00a0", footer="Ready" + cut), "unknown")

    def test_dim_busy_lines_and_menus_still_count(self):
        suggestion = "❯\u00a0\x1b[2mTry this\x1b[0m"
        self.assertEqual(self.word(suggestion, footer="\x1b[2mWorking…\x1b[0m"), "busy")
        self.assertEqual(self.word(suggestion, footer="\x1b[2mesc to interrupt\x1b[0m"), "busy")
        self.assertEqual(self.word("❯ 1. Yes", below="  2. No", footer="\x1b[2mEnter to confirm\x1b[0m",
                                   modal_markers=("enter to confirm",)), "dialog")
        self.assertEqual(self.word(suggestion, below="\x1b[2mDo you want to proceed?\x1b[0m"), "dialog")


class ReadinessTests(unittest.TestCase):
    def setUp(self):
        self.profile = {
            "cursor_x": 2,
            "empty_rows": ["❯", "❯ Try a suggestion"],
            "above": ["────────"],
            "below": ["────────"],
            "band": [-2, 2],
            "modal_markers": ["Allow?", "Esc to cancel"],
        }
        self.rows = ["Earlier text: Allow?", "", "────────", "❯", "────────", "Help"]

    def check(self, **overrides):
        args = dict(rows=self.rows, cursor_x=2, cursor_y=3, profile=self.profile,
                    phase="idle", queues_while_busy=False)
        return classify(**{**args, **overrides})

    def test_idle_and_reviewed_suggestion(self):
        self.assertEqual(self.check(), "ready")
        self.rows[3] = "❯ Try a suggestion"
        self.assertEqual(self.check(), "ready")
        self.assertEqual(self.check(cursor_x=18), "draft")

    def test_busy_and_spinners_never_permit_input(self):
        self.assertEqual(self.check(phase="busy"), "busy")
        self.assertEqual(self.check(phase="busy", queues_while_busy=True), "busy")
        for line in ("⠋ Working...", "✳ Thinking…", "Working", "Compacting conversation", "esc to interrupt"):
            with self.subTest(line=line):
                rows = self.rows.copy()
                rows[5] = line
                self.assertEqual(self.check(rows=rows), "busy")
        for value in (None, "yes", 1):
            with self.subTest(value=value):
                self.assertEqual(self.check(phase="busy", queues_while_busy=value), "unknown")

    def test_busy_never_overrides_a_draft(self):
        for row in ("❯ a draft", "❯ Try a suggestion!", " ❯", "❯ another suggestion"):
            with self.subTest(row=row):
                self.rows[3] = row
                self.assertEqual(self.check(phase="busy", queues_while_busy=True), "draft")
        self.rows[3] = "❯ "
        self.assertEqual(self.check(cursor_x=3), "draft")

    def test_modal_at_either_edge_of_the_control_band(self):
        for index in (1, 5):
            with self.subTest(index=index):
                rows = self.rows.copy()
                rows[index] = "  Press ESC to cancel this request"
                self.assertEqual(self.check(rows=rows), "dialog")
                self.assertEqual(self.check(rows=rows, phase="busy", queues_while_busy=True), "dialog")

    def test_changed_width_rules_still_match_and_missing_anchors_fail(self):
        for width in (4, 16, 120):
            with self.subTest(width=width):
                rows = self.rows.copy()
                rows[2] = "─" * width
                rows[4] = "─" * width
                self.assertEqual(self.check(rows=rows), "ready")
        for index in (2, 4):
            with self.subTest(non_rule=index):
                rows = self.rows.copy()
                rows[index] = "unexpected text"
                self.assertEqual(self.check(rows=rows), "unknown")
        self.assertEqual(self.check(rows=self.rows[:-1]), "unknown")
        self.assertEqual(self.check(rows=self.rows[2:], cursor_y=1), "unknown")

    def test_a_divider_with_a_title_matches_an_anchor_that_is_a_rule_line(self):
        for row, word in (("──────── Juniper sorts the notes ────────", "ready"),
                          ("───Pebble───", "ready"),
                          ("  ━━━ a title - with a dash ━━━━━━━━━━", "ready"),
                          ("────────────────", "ready"),
                          # A session with a name draws the name in the line, with one rule character after it.
                          ("──────── Moss sorts the notes ─", "ready"),
                          ("───── Moss ─", "ready"),
                          ("Juniper sorts the notes", "unknown"),
                          ("─ Juniper sorts the notes ─", "unknown"),
                          ("── Juniper sorts the notes ────────", "unknown"),
                          ("──────── Juniper sorts the notes", "unknown")):
            with self.subTest(row=row):
                rows = self.rows.copy()
                rows[2] = row
                self.assertEqual(self.check(rows=rows), word)
        # Only an anchor that the profile names as a rule line: a row of words must be those words.
        self.profile["above"] = ["Help"]
        self.rows[2] = "──────── Help ────────"
        self.assertEqual(self.check(), "unknown")

    def test_multirow_anchors_follow_the_native_cursor(self):
        self.profile.update(above=["", "────────"], below=["────────", "Help"])
        self.assertEqual(self.check(rows=["More output", *self.rows], cursor_y=4), "ready")
        self.rows[4], self.rows[5] = self.rows[5], self.rows[4]
        self.assertEqual(self.check(), "unknown")

    def test_unknown_phase_coordinates_and_bad_capture(self):
        for args in ({"phase": "unknown"}, {"phase": None}, {"phase": "active"},
                     {"cursor_y": -3}, {"cursor_y": 30}, {"cursor_x": True},
                     {"cursor_y": "3"}, {"rows": None}, {"profile": None}):
            with self.subTest(args=args):
                self.assertEqual(self.check(**args, queues_while_busy=True), "unknown")
        for malformed in ("\ufffd", "\x1b[0m", "\r", None):
            self.rows[5] = malformed
            self.assertEqual(self.check(), "unknown")

    def test_incomplete_or_malformed_profile_fails_closed(self):
        for field in self.profile:
            profile = self.profile.copy()
            del profile[field]
            with self.subTest(missing=field):
                self.assertEqual(self.check(profile=profile), "unknown")
        for patch in ({"empty_rows": "❯"}, {"empty_rows": []}, {"above": [""]},
                      {"below": []}, {"modal_markers": ["  "]}, {"cursor_x": False},
                      {"band": [0, 1]}, {"band": [-2, 0]}, {"band": [-1, 2, 4]}):
            with self.subTest(patch=patch):
                self.assertEqual(self.check(profile={**self.profile, **patch}), "unknown")

    def test_busy_text_above_and_multiline_draft_never_send(self):
        for prompt in ("❯ ", "> "):
            for marker in ("Working…", "Thinking...", "Running"):
                with self.subTest(prompt=prompt, marker=marker):
                    self.assertEqual(classify_terminal([marker, "────", prompt, "────"], 2, 2), "busy")
            self.assertNotEqual(classify_terminal(["────", prompt, "draft", "────"], 2, 1), "ready")

    def test_completed_claude_summary_above_idle_prompt(self):
        for footer in ("", "2 background tasks", "? for shortcuts", "1 background task · ? for shortcuts"):
            for summary in ("✻ Cooked for 1m 23s", "✳ Worked for 42s"):
                rows = [summary, "────", "❯ ", "────", footer]
                self.assertEqual(classify_terminal(rows, 2, 2), "ready")
                rows[0] = "✳ Thinking for 42s"
                self.assertEqual(classify_terminal(rows, 2, 2), "busy")

    def test_classify_terminal_handles_changed_width_background_counts_and_spinners(self):
        for width in (40, 80, 140):
            rows = [
                "Working on that earlier.",
                "─" * width,
                "❯ ",
                "─" * width,
                "  ● [10:41:07] python3 -c 'import time; time.sleep(90)' running",
                "─" * width,
                "? for shortcuts   auto · Gemini 4 Neon · high · 3 task(s) · /tasks",
            ]
            self.assertEqual(classify_terminal(rows, 2, 2), "ready")
        busy_above = ["✳ Thinking…", "────", "❯ ", "────", "? for shortcuts"]
        self.assertEqual(classify_terminal(busy_above, 2, 2), "busy")
        busy_footer = ["────", "❯ ", "────", "esc to cancel   auto · 2 task(s)"]
        self.assertEqual(classify_terminal(busy_footer, 2, 1), "busy")
        hidden_busy = ["Command output", "⠋ Running tests", "esc to cancel"]
        self.assertEqual(classify_terminal(hidden_busy, 0, 0), "busy")
        hidden_unknown = ["Command output", "plain line"]
        self.assertEqual(classify_terminal(hidden_unknown, 0, 0), "unknown")

    def test_classify_terminal_covers_claude_and_gemini_live_footers_and_busy_markers(self):
        claude_idle = [
            "Done.",
            "────────",
            "❯ ",
            "────────",
            "  ⏵⏵ bypass permissions on · 5 background tasks · ↓ to manage",
        ]
        self.assertEqual(classify_terminal(claude_idle, 2, 2), "ready")
        claude_busy_tip = [
            "✳ Thinking…",
            "  ⎿ Tip: Run /compact to free context.",
            "────────",
            "❯ ",
            "────────",
            "esc to interrupt",
        ]
        self.assertEqual(classify_terminal(claude_busy_tip, 2, 3), "busy")
        gemini_idle = [
            "└ Tip: Press ? to see keyboard shortcuts.",
            "────────",
            ">",
            "────────",
            "? for shortcuts   auto · Gemini Neon · high",
        ]
        self.assertEqual(
            classify_terminal(gemini_idle, 2, 2, modal_markers=("esc to cancel", "enter to confirm"),
                              empty_rows=("> ",), prompt_cursor_x=2),
            "ready",
        )
        # Legacy profiles include "esc to cancel" in modal_markers; busy footer must still classify as busy, not dialog.
        gemini_busy = [
            "⢿  Running command...",
            "└ Tip: Press ? to see keyboard shortcuts.",
            "────────",
            ">",
            "────────",
            "esc to cancel   auto · Gemini Neon · high",
        ]
        self.assertEqual(
            classify_terminal(gemini_busy, 2, 3, modal_markers=("esc to cancel", "enter to confirm"),
                              empty_rows=("> ",), prompt_cursor_x=2),
            "busy",
        )
        gemini_modal = ["────────", ">", "────────", "Do you want to proceed? (enter to confirm)"]
        self.assertEqual(
            classify_terminal(gemini_modal, 2, 1, modal_markers=("esc to cancel", "enter to confirm")),
            "dialog",
        )
