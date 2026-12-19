import unittest

from probes.readiness import classify
from parlor_room.terminal_readiness import classify_terminal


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
