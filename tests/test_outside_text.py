"""Text to and from another site: known token shapes are refused on the way out and masked on the way in.

Every value that looks like a token is made at run time.
"""

import json
import unittest
import uuid

from parlor_room.masking import MASKED
from parlor_room.messages import MAX_MESSAGE, MessageError
from parlor_room.outside_text import check_outgoing, mask_incoming
from test_masking import _sample_shapes


def escaped(text):
    """The text as a JSON string in which every character is an escape."""
    return '"' + "".join(f"\\u{ord(char):04x}" for char in text) + '"'


class OutsideTextTests(unittest.TestCase):
    def assert_refused(self, call, text, *hidden):
        """The call refuses the text, and no part of the error holds a value of `hidden`."""
        with self.assertRaises(MessageError) as caught:
            call(text)
        error = caught.exception
        self.assertIsNone(error.__cause__)
        self.assertIsNone(error.__context__)
        for value in hidden:
            self.assertNotIn(value, str(error))
            self.assertNotIn(value, repr(error))

    def test_each_known_shape_is_refused_going_out_and_masked_coming_in(self):
        for name, value in _sample_shapes():
            room = MAX_MESSAGE - len(value) - 1
            cases = {
                "alone": (value, MASKED),
                "in a sentence": (f"Rivet wrote {value} here", f"Rivet wrote {MASKED} here"),
                "on a line of its own": (f"one\n\t{value}\ntwo", f"one\n\t{MASKED}\ntwo"),
                "twice": (f"{value} {value}", f"{MASKED} {MASKED}"),
                "after an escape that stayed in the text": (rf"one\n{value}", rf"one\n{MASKED}"),
                "escaped in the JSON": (json.loads(escaped(f"see {value}")), f"see {MASKED}"),
                "at the end of the longest text": ("." * room + " " + value, "." * room + " " + MASKED),
            }
            for case, (text, masked) in cases.items():
                with self.subTest(shape=name, case=case):
                    self.assert_refused(check_outgoing, text, value)
                    self.assertEqual(mask_incoming(text), masked)

    def test_a_token_that_follows_a_letter_or_an_underscore_is_still_found(self):
        value = "gh" + "p_" + "x1" * 20
        for case, prefix in {"directly after a letter": "z", "directly after _": "my_"}.items():
            with self.subTest(case=case):
                self.assert_refused(check_outgoing, prefix + value, value)
                self.assertEqual(mask_incoming(prefix + value), prefix + MASKED)

    def test_harmless_text_passes_unchanged_in_both_directions(self):
        cases = {
            "plain words": "Moss asks Kite which access token is meant.",
            "several lines": "# Title\n\tone\n\ntwo",
            "other letters": "Gr\u00fc\u00dfe \U0001f600",
            "the mask itself": f"see {MASKED}",
            "emoji with invisible parts": "\u2764\ufe0f 1\ufe0f\u20e3",
            "a commit": "a" * 40,
            "a UUID": str(uuid.uuid4()),
            "a word with the same end": "risk-" + "x" * 40,
            "a prefix that is too short": "gh" + "p_" + "x" * 10,
            "two parts of three": "ey" + "J" + "a" * 10 + "." + "ey" + "J" + "b" * 10,
            "an address": "https://example.test/docs?page=2",
            "the longest text": "x" * MAX_MESSAGE,
            "the longest text in wide characters": "\U0001f600" * MAX_MESSAGE,
        }
        for case, text in cases.items():
            for call in (check_outgoing, mask_incoming):
                with self.subTest(case=case, call=call.__name__):
                    self.assertEqual(call(text), text)

    def test_a_text_that_cannot_be_checked_whole_is_refused_in_both_directions(self):
        value = "gh" + "p_" + "x" * 40
        cases = {
            "one character over the limit": "x" * (MAX_MESSAGE + 1),
            "a token across the limit": "." * (MAX_MESSAGE - 10) + " " + value,
            "bytes": value.encode(),
            "raw JSON bytes": escaped(value).encode(),
            "a list": [value],
            "nothing": None,
            "empty": "",
            "blank": " \n\t",
            "a hidden character in a token": value[:2] + "\u200b" + value[2:],
            "an escaped hidden character in a token": json.loads(escaped(value[:2] + "\u200d" + value[2:])),
            "a printable invisible mark in a token": value[:2] + "\u034f" + value[2:],
            "a printable invisible letter in a token": value[:2] + "\u3164" + value[2:],
            "a variation selector in a token": value[:2] + "\ufe0f" + value[2:],
            **{f"the invisible letter U+{ord(char):04X} before a token": f"see {char}{value}"
               for char in "\u115f\u1160\u3164\uffa0"},
            "a control character": f"one\x00{value}",
            "half of a character pair": f"\ud800 {value}",
        }
        for case, text in cases.items():
            for call in (check_outgoing, mask_incoming):
                with self.subTest(case=case, call=call.__name__):
                    self.assert_refused(call, text, value, "x" * 40)


if __name__ == "__main__":
    unittest.main()
