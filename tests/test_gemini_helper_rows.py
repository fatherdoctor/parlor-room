"""The box of Antigravity CLI while its background helpers run.

The rows from right above the box to the footer are those of screens captured from agy 1.5.30 in a practice session, at
120 and 200 columns. The rows further up are left out. The hint of the empty box is drawn in gray, as in the terminal.
"""

import os
import unittest

from parlor_room.terminal_readiness import (
    classify, classify_terminal, has_dialog_word, open_for_wake, plain_rows, queued_messages, screen_busy,
)

try:
    from . import test_gemini_terminal as base
except ImportError:  # `discover -s tests` loads each file as a top-level module.
    import test_gemini_terminal as base


WIDTHS = (120, 200)
HINT = "> \x1b[90mAuto mode: edits & safe commands auto-approved (shift+tab to cycle)\x1b[39m"
IDLE, WORKING = "? for shortcuts", "esc to cancel"
CONTEXT = "auto · Gemini Carbon · low"


def helper(state, name="Counter One"):
    return f"  ● Agent(self: {name}) · Gemini 3.5 Flash Lite  {state}"


ONE = "All done. Let's output a short message to conclude. · "
THREE = {120: "The message has been sent. Now let's conclude our response ... · 12s",
         200: "The message has been sent. Now let's conclude our response concisely. · 13s"}
OTHERS = {120: "Messaged Parent Agent · 12s", 200: "Messaged Parent Agent · 13s"}
FINISHED = ["  Counter One (44b7d711) finished and replied done. Nothing for you.", ""]
SPINNERS = {120: "⣻  Running command...", 200: "⢿  Running command..."}


def footer(width, left, count):
    right = CONTEXT + (f" · {count} subagent(s)" if count else "")
    return left + " " * (width - len(left) - len(right)) + right


def draw(width, helpers=(), above=("",), prompt=">", left=IDLE):
    """The rows of one screen, and the row of the prompt."""
    rule = "─" * width
    rows = [*above, rule, prompt, rule, *helpers, *([rule] if helpers else []), footer(width, left, len(helpers)), "", ""]
    return plain_rows("\n".join(rows).encode()), len(above) + 1


def captured(width):
    """name, the screen, the column of the cursor, the word."""
    first, later, last = ("20s", "23s", "29s") if width == 120 else ("22s", "24s", "30s")
    three = [helper(THREE[width], "Counter C"), helper(OTHERS[width], "Counter B"), helper(OTHERS[width], "Counter A")]
    return (
        ("no helper", draw(width, prompt=HINT), 2, "ready"),
        ("one helper", draw(width, [helper(ONE + first)], FINISHED), 2, "ready"),
        ("three helpers", draw(width, three, ["  All three subagents replied done.", ""]), 2, "ready"),
        ("a helper on a timer", draw(width, [helper("2m timer · 4s", "Timer Waiter")], prompt=HINT), 2, "ready"),
        ("a draft", draw(width, [helper(ONE + later)], FINISHED, "> draft text here", ""), 17, "draft"),
        ("the main turn works", draw(width, [helper(ONE + last)], ["", SPINNERS[width]], left=WORKING), 2, "busy"),
    )


def profile(width):
    """A reviewed profile that names the footer as it is drawn with no helper."""
    return {"cursor_x": 2, "empty_rows": [">"], "above": ["────"], "below": ["────", footer(width, IDLE, 0)],
            "band": [-1, 2], "modal_markers": ["Allow once?"]}


# States that read as something else: each is free text of a model.
STATES = ("Generating · 1h35m42s", "Do you want to proceed? · 12s", "Allow once? · 3s", "esc to cancel · 1m02s",
          "⠋ Working… · 5s", "❯ 1. Yes · 5s", "> a draft · 5s", "waits · 2 subagent(s) · 5s")


class HelperRowTests(unittest.TestCase):
    def test_the_captured_screens(self):
        for width in WIDTHS:
            for name, (rows, y), x, word in captured(width):
                with self.subTest(name, width=width):
                    self.assertEqual(classify_terminal(rows, x, y), word)
                    self.assertEqual(classify(rows, x, y, profile(width)) == "ready", word == "ready")
                    self.assertIs(open_for_wake(rows, x, y), word == "busy")

    def test_the_state_of_a_helper_is_no_sign_of_anything(self):
        for width in WIDTHS:
            for state in STATES:
                with self.subTest(state, width=width):
                    helpers = [helper(state, "Kite"), helper("Reads a list · 7s", "Moss")]
                    rows, y = draw(width, helpers)
                    self.assertEqual(classify_terminal(rows, 2, y), "ready")
                    self.assertEqual(classify(rows, 2, y, profile(width)), "ready")
                    self.assertFalse(screen_busy(rows, y) or screen_busy(rows) or has_dialog_word(rows))
                    rows, y = draw(width, helpers, prompt="> a draft")
                    self.assertEqual(classify_terminal(rows, 9, y), "draft")
                    rows, y = draw(width, helpers, left=WORKING)
                    self.assertEqual(classify_terminal(rows, 2, y), "busy")
                    self.assertTrue(open_for_wake(rows, 2, y))

    def test_any_other_shape_stays_unknown(self):
        good = helper("Reads a list · 7s", "Kite")
        rule = "─" * 120
        foot = footer(120, IDLE, 1)
        # name, the rows under the box.
        cases = (
            ("a row with no time", [good[:-5], rule, foot]),
            ("a row with no state", ["  ● Agent(self: Kite) · Gemini 3.5 Flash Lite · 7s", rule, foot]),
            ("another indent", [good[1:], rule, foot]),
            ("another kind of row", ["  ● Kite reads a list · 7s", rule, foot]),
            ("a row of a menu", [good, "  1. Yes", rule, foot]),
            ("a blank row", [good, "", rule, foot]),
            ("a row that cannot be read", [good.replace("list", "\ufffd"), rule, foot]),
            ("another number of helpers", [good, good, rule, foot]),
            ("no rule under the helpers", [good, foot]),
            ("a short rule", [good, rule[:-1], foot]),
            ("one more section", ["  An invented row", rule, good, rule, foot]),
            ("no helper row", [foot]),
            ("no number in the footer", [good, rule, footer(120, IDLE, 0)]),
            ("a row under the footer", [good, rule, foot, "  An invented row"]),
        )
        for name, below in cases:
            with self.subTest(name):
                rows = ["", rule, ">", rule, *below, "", ""]
                self.assertEqual(classify_terminal(rows, 2, 2), "unknown")
                self.assertEqual(classify(rows, 2, 2, profile(120)), "unknown")
                self.assertEqual(classify(rows, 2, 2, {**profile(120), "below": ["────"]}), "unknown")

    def test_a_look_alike_above_the_prompt_changes_nothing(self):
        rule = "─" * 120
        for state, word in (("Reads a list · 7s", "ready"), ("⠋ Working… · 7s", "busy"),
                            ("Allow once? · 7s", "dialog")):
            with self.subTest(state):
                rows, y = draw(120, above=[rule, helper(state, "Kite")])
                self.assertEqual(classify_terminal(rows, 2, y), word)

    def test_a_queued_message_is_seen_over_the_helpers(self):
        rows, _ = draw(120, [helper("Reads a list · 7s", "Kite")], ["▸ Say blue (alt+m to send immediately)"],
                       left="Press up to edit queued messages")
        self.assertEqual(queued_messages(rows), ["Say blue"])


@unittest.skipIf(os.geteuid() == 0, "the owner gate must run without root")
class HelperGateTests(base.GeminiGateCase, unittest.TestCase):
    def test_a_message_goes_in_while_a_helper_works(self):
        rule = "─" * 120
        self.terminal.rows = ["", rule, HINT, rule, helper("Allow once? · 7s", "Kite"), rule, footer(120, IDLE, 1), ""]
        self.terminal.cursor = (2, 2)
        status = self.gate.status()
        self.assertEqual((status["reason"], status["phase"]), ("ready", "idle"))
        self.assertEqual(status["context"], {"permission_mode": "auto", "model": "Gemini Carbon", "effort": "low"})
        self.assertTrue(self.send("Say blue"))
        self.assertEqual(self.terminal.pasted, ["Say blue"])


if __name__ == "__main__":
    unittest.main()
