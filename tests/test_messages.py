"""Direct checks of the shared text rules: display, approval fields and operator input."""

import unittest

from parlor_room.messages import (
    COMMAND_PREFIXES, MAX_MESSAGE, MAX_TEXT, MessageError, approval_field, display_text, line_form, needs_paste,
    typed_text, validate_message,
)

FAMILY = "\U0001f468\u200d\U0001f469\u200d\U0001f467"
JOINERS = ("\u200c", "\u200d")


class DisplayTextTests(unittest.TestCase):
    def test_unicode_spaces_become_plain_spaces(self):
        self.assertEqual(display_text("10\u00a0km"), "10 km")
        self.assertEqual(display_text("a\u2009b"), "a b")
        for space in "\u1680\u2000\u202f\u205f\u3000":
            with self.subTest(space=ascii(space)):
                self.assertEqual(display_text(f"a{space}b"), "a b")

    def test_joiners_inside_emoji_and_words_stay(self):
        heart = "\u2764\ufe0f\u200d\U0001f525"
        persian = "\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645"
        hindi = "\u0915\u094d\u200d\u0937"
        for value in (FAMILY, heart, persian, hindi):
            with self.subTest(value=ascii(value)):
                self.assertEqual(display_text(value), value)

    def test_plain_text_newline_and_tab_are_unchanged(self):
        self.assertEqual(display_text("one two\n\tthree"), "one two\n\tthree")
        self.assertEqual(display_text(""), "")

    def test_misleading_and_control_characters_are_dropped(self):
        for char in "\u202e\u2066\u200b\ufeff\x00\x1b\u2028":
            with self.subTest(char=ascii(char)):
                self.assertEqual(display_text(f"a{char}b"), "ab")

    def test_joiner_without_two_kept_neighbors_is_dropped(self):
        for joiner in JOINERS:
            for value, expected in (
                (joiner, ""),
                (f"{joiner}a", "a"),
                (f"a{joiner}", "a"),
                (f"a{joiner}{joiner}b", "ab"),
                (f"a{joiner} b", "a b"),
                (f"a {joiner}b", "a b"),
                (f"a{joiner}\u00a0b", "a b"),
                (f"a{joiner}\nb", "a\nb"),
                (f"a\t{joiner}b", "a\tb"),
                (f"a{joiner}\u200bb", "ab"),
                (f"a\u202e{joiner}b", "ab"),
                (f"a{joiner}\u200b{joiner}b", "ab"),
            ):
                with self.subTest(value=ascii(value)):
                    self.assertEqual(display_text(value), expected)
        self.assertEqual(display_text("a\u200c\u200db"), "ab")

    def test_limit_counts_input_characters(self):
        self.assertEqual(display_text("\u200b\u200babc", 3), "a")
        self.assertEqual(display_text("a\u00a0bc", 3), "a b")
        self.assertEqual(len(display_text("x" * (MAX_TEXT + 1))), MAX_TEXT)

    def test_joiner_at_the_limit_is_dropped(self):
        self.assertEqual(display_text(FAMILY, 2), "\U0001f468")
        self.assertEqual(display_text(FAMILY, 3), "\U0001f468\u200d\U0001f469")
        self.assertEqual(display_text("x" * (MAX_TEXT - 1) + "\u200dy"), "x" * (MAX_TEXT - 1))


class ApprovalFieldTests(unittest.TestCase):
    def test_hidden_characters_stay_visible(self):
        self.assertEqual(approval_field("a\u00a0b", 20), "a[U+00A0]b")
        self.assertEqual(approval_field("a\u200db", 20), "a[U+200D]b")

    def test_one_character_over_the_limit_gives_none(self):
        self.assertEqual(approval_field("x" * 20, 20), "x" * 20)
        self.assertIsNone(approval_field("x" * 21, 20))


class ValidateMessageTests(unittest.TestCase):
    def assert_refused(self, message, *, multiline):
        with self.subTest(message=ascii(message[:20]), multiline=multiline):
            with self.assertRaises(MessageError):
                validate_message(message, multiline=multiline)

    def test_refused_in_both_modes(self):
        messages = ["a\u00a0b", "a\u200db", "a\x1bb", "", " \n ", "x" * (MAX_MESSAGE + 1)]
        messages += [f"  {prefix}example" for prefix in COMMAND_PREFIXES]
        self.assertEqual(COMMAND_PREFIXES, ("/", "!", "#", "@"))
        for message in messages:
            for multiline in (False, True):
                self.assert_refused(message, multiline=multiline)

    def test_text_at_the_limit_passes(self):
        for multiline in (False, True):
            validate_message("x" * MAX_MESSAGE, multiline=multiline)

    def test_newline_needs_multiline(self):
        validate_message("one\ntwo", multiline=True)
        self.assert_refused("one\ntwo", multiline=False)

    def test_several_lines_take_a_line_feed_and_a_tab_and_no_other_control(self):
        # A command sign counts only at the start of the whole text, as in the programs themselves.
        for message in ("one\n\ntwo", "one  \ntwo", "one\ttwo", "one\n/two", "one\n!two", "one\n#two",
                        "\n".join(f"line {number}" for number in range(40))):
            with self.subTest(message=ascii(message[:20])):
                validate_message(message, multiline=True)
        end_mark = "[201~"
        for message in ("one\rtwo", f"one\n\x1b{end_mark}two", f"one\n\u009b{end_mark[1:]}two", "one\n\x07two",
                        "one\x0btwo", "one\u2028two", "\n/one\ntwo", "\n!one"):
            self.assert_refused(message, multiline=True)

    def test_the_typed_text_has_one_line_feed_for_cr_lf_and_none_around_it(self):
        for message, typed in (("one\r\ntwo", "one\ntwo"), ("\none\n\ntwo\r\n\n", "one\n\ntwo"), ("one", "one"),
                               ("one  \ntwo ", "one  \ntwo "), ("one\rtwo", "one\rtwo"), (None, None), (7, 7)):
            with self.subTest(message=ascii(message)):
                self.assertEqual(typed_text(message), typed)
        self.assertEqual([needs_paste(text) for text in ("one", "one\ntwo", "one\ttwo", "one two")],
                         [False, True, True, False])

    def test_the_lines_of_a_recorded_paste(self):
        sent = "one  \n\n\ttwo three\nfour"
        for recorded in (sent, "one\n\n    two three\nfour", "one\r\r two three\rfour",
                         "one\r\n\r\n two three\r\nfour\n"):
            with self.subTest(recorded=ascii(recorded)):
                self.assertEqual(line_form(recorded), line_form(sent))
        for other in ("one\n two three\nfour", "one\n\n two three", "one\n\n two\nthree\nfour", "one\n\n twothree\nfour",
                      "four\n\n two three\none"):
            with self.subTest(other=ascii(other)):
                self.assertNotEqual(line_form(other), line_form(sent))


if __name__ == "__main__":
    unittest.main()
