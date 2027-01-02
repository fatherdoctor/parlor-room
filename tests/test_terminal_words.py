"""The message box's own refusals, which this card's send rules keep in force.

A second line in a provider that takes one line, and a command sign at the start of a text, are each refused with
their own sentence. Every check calls `validate_message` and asserts that exact sentence, so taking out a raise in
`parlor_room/messages.py` turns this file red. The natural home of these two checks, tests/test_messages.py, stands
outside the list of files this card may change; CONTRIBUTING.md names this file as the card's test.
"""

import unittest

from parlor_room.messages import MessageError, validate_message


class SendRuleRefusalTests(unittest.TestCase):
    def test_a_second_line_in_a_one_line_provider_is_refused_by_its_own_sentence(self):
        # The one-line refusal stands before the control-character check, so its sentence is the one a person sees.
        for text in ("one\ntwo", "one\rtwo"):
            with self.subTest(ascii(text)), self.assertRaises(MessageError) as caught:
                validate_message(text, multiline=False)
            self.assertEqual(str(caught.exception), "This provider accepts one line.")

    def test_a_command_at_the_start_is_refused_by_its_own_sentence(self):
        for text in ("  /model", "#note", "!x", "@y"):
            with self.subTest(ascii(text)), self.assertRaises(MessageError) as caught:
                validate_message(text, multiline=True)
            self.assertEqual(str(caught.exception), "The message box cannot send provider commands.")


if __name__ == "__main__":
    unittest.main()
