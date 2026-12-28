"""The page says when a question of the agent is open in the terminal, and whether a message still sends."""

import json
import os
import unittest
from unittest.mock import patch

from parlor_room import sessions
from parlor_room.transcript import TranscriptAdapter

try:
    from . import test_claude_terminal, test_gemini_terminal
except ImportError:  # `discover -s tests` loads each file as a top-level module.
    import test_claude_terminal
    import test_gemini_terminal


QUESTION = "A question is open in the terminal."


class QuestionCase:
    """One gate of a provider over the synthetic pane of its own tests."""

    # True when the gate types the message while the screen shows a dialog. A gate of a provider that has no
    # trial for a paste into its menus refuses the send there, and the text stays in the box of the page.
    sends_at_a_dialog = True

    def setUp(self):
        self.case = self.tests()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.terminal, gate = self.case.terminal, self.case.gate
        adapter = TranscriptAdapter(self.case.transcript, "synthetic", provider=self.provider,
                                    input_uid=os.geteuid())
        adapter.exchange = lambda request, **options: (
            gate.status() if request["type"] == "status" else {"accepted": gate.send(request, os.geteuid())})
        with patch.dict(sessions.ADAPTERS, {self.provider: lambda config: adapter}):
            self.session = sessions.Session({"id": "demo", "provider": self.provider, "label": "Demo", "send": True})

    def snapshot(self):
        self.session.refreshed = 0
        return json.loads(self.session.snapshot())

    def test_an_open_question_is_named_and_a_message_sends(self):
        self.assertEqual(self.snapshot()["status"], "Connected")
        self.terminal.dialog = True
        shown = self.snapshot()
        self.assertEqual((shown["status"], shown["send"]), (QUESTION, True))
        if self.sends_at_a_dialog:
            self.session.send("an invented message", shown["generation"])
            self.assertEqual(self.terminal.pasted, ["an invented message"])
        else:
            # The gate takes no text while the screen says `dialog`, so the refusal reaches the page.
            with self.assertRaisesRegex(ValueError, "did not accept the message"):
                self.session.send("an invented message", shown["generation"])
            self.assertEqual(self.terminal.pasted, [])
        # The question stays open after the message.
        self.assertEqual(self.snapshot()["status"], QUESTION)
        self.terminal.dialog = False
        self.terminal.finish_turn()
        shown = self.snapshot()
        self.assertEqual((shown["status"], shown["send"]), ("Connected", True))


@unittest.skipIf(os.geteuid() == 0, "the owner gate must run without root")
class ClaudeQuestionTests(QuestionCase, unittest.TestCase):
    provider = "claude"
    tests = test_claude_terminal.ClaudeGateTests


@unittest.skipIf(os.geteuid() == 0, "the owner gate must run without root")
class GeminiQuestionTests(QuestionCase, unittest.TestCase):
    provider = "gemini"
    tests = test_gemini_terminal.GeminiGateTests
    # No person has tried a paste into the menus of `agy`, so the gate refuses a send there.
    sends_at_a_dialog = False


if __name__ == "__main__":
    unittest.main()
