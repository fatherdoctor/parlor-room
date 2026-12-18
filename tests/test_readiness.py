import unittest

from probes.readiness import classify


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

    def test_busy_needs_verified_native_queue(self):
        self.assertEqual(self.check(phase="busy"), "busy")
        self.assertEqual(self.check(phase="busy", queues_while_busy=True), "ready")
        for value in (None, "yes", 1):
            with self.subTest(value=value):
                self.assertEqual(self.check(phase="busy", queues_while_busy=value), "unknown")

    def test_busy_queue_never_overrides_a_draft(self):
        for row in ("❯ a draft", "❯ Try a suggestion!", " ❯", "❯ ", "❯ another suggestion"):
            with self.subTest(row=row):
                self.rows[3] = row
                self.assertEqual(self.check(phase="busy", queues_while_busy=True), "draft")

    def test_modal_at_either_edge_of_the_control_band(self):
        for index in (1, 5):
            with self.subTest(index=index):
                rows = self.rows.copy()
                rows[index] = "  Press ESC to cancel this request"
                self.assertEqual(self.check(rows=rows), "dialog")
                self.assertEqual(self.check(rows=rows, phase="busy", queues_while_busy=True), "dialog")

    def test_missing_or_changed_anchors_never_match(self):
        for index in (2, 4):
            with self.subTest(index=index):
                rows = self.rows.copy()
                rows[index] += "─"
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
