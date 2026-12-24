"""The stop half of test_gemini_terminal.py, split so that each file stays under 1,000 lines."""
import json
import os
import unittest
from contextlib import redirect_stderr
from io import StringIO
from unittest.mock import patch

from parlor_room.gemini_terminal import GeminiGate
from parlor_room.transcript import TranscriptAdapter
from parlor_room import sessions
# The first file keeps the helpers and `GeminiGateTests`; the module is named, not its class, so that
# discovery does not collect `GeminiGateTests` a second time from this module.
import test_gemini_terminal
from test_gemini_terminal import BUSY_FOOTER, COMPOSER, IDLE_FOOTER, INTERRUPT, WIDTH, footer

# Screens of the trial with Antigravity CLI 1.5.30 (docs/designs/stop-a-turn.md, section 6), redrawn with invented
# text: `(rows, cursor)`.
RULE = "─" * WIDTH
CANCEL_FOOTER = footer("esc to cancel", "Gemini Neon · low")
PRESSED = {"accepted": True, "result": "pressed", "text_left": False}
IN_A_TURN = {
    "a command runs": (["> Run the tide table", "● Running (sleep 60)", RULE, ">", RULE, BUSY_FOOTER], (2, 3)),
    "before the first token": (["> Tell a long story", "", RULE, ">", RULE, BUSY_FOOTER, ""], (2, 3)),
    "a hint of the mode in the empty box": (
        ["  1", "  2", RULE, "> \x1b[2mAuto mode: works alone (shift+tab to cycle)\x1b[0m", RULE, BUSY_FOOTER], (2, 3)),
}
PERMISSIONS = {
    "a command": (["● touch chosen", "Run this command?", "> 1. Yes", "  2. No", CANCEL_FOOTER, ""], (0, 4)),
    "a file": (["● Running (ls -la notes) (ctrl+o to expand)", "", "Allow access to this file?", "> 1. Yes",
                "  2. No", CANCEL_FOOTER], (2, 0)),
}
LOADING = (["⣷  Loading the conversation", RULE, ">", RULE, IDLE_FOOTER], (2, 2))
# What Escape does while a message waits was not tried, so this turn refuses too.
MESSAGE_WAITS = (["> An earlier prompt", "⣷  Reading the tide table... 6s",
                  "▸ Then say green (alt+m to send immediately)", RULE, ">", RULE,
                  footer("  Press up to edit queued messages", "auto · Gemini Neon · high")], (2, 4))


def refusal(word):
    return {"accepted": False, "reason": word}


@unittest.skipIf(os.geteuid() == 0, "the owner gate must run without root")
class GeminiStopTests(unittest.TestCase):
    """The table of tests/test_stop_turn.py for Antigravity CLI: one Escape for the turn that the page showed."""

    def setUp(self):
        self.enterContext(patch("parlor_room.audit._STRICT_FIELDS", True))
        self.log = self.enterContext(redirect_stderr(StringIO()))
        self.fresh()

    def fresh(self, **options):
        """A new pane, transcript and gate, with the turn `self.turn` at work."""
        self.case = test_gemini_terminal.GeminiGateTests()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.terminal = self.case.terminal
        self.start_gate(**options)
        self.turn = self.case.start_turn()
        self.log.seek(0)
        self.log.truncate()

    def start_gate(self, **options):
        self.gate = self.case.gate = self.case.make_gate(**options)
        self.gate.clear_wait = 0
        self.later()

    def later(self):
        """The pause between two Escapes, or after the start of the gate, is over."""
        self.gate.last_escape -= 5

    def show(self, screen):
        self.terminal.rows, self.terminal.cursor = screen

    def ends(self, draft=""):
        """What the program does at Escape: the empty box is back, and the step has its record."""
        def ended():
            self.terminal.rows = self.terminal.cursor = None
            self.terminal.finish_turn()
            self.terminal.draft = draft
            self.canceled()

        return ended

    def canceled(self, **fields):
        self.terminal.record_raw({"step_index": 6, "source": "MODEL", "type": "GENERIC", "status": "CANCELED",
                                  "content": INTERRUPT, **fields})

    def offered(self):
        return self.gate.status()["controls"]["stop"]

    def stop(self, uid=None, **changes):
        request = {"type": "stop", "turn": self.turn, "transcript": self.case.identity(),
                   "owner_generation": self.gate.generation, **changes}
        return self.gate.stop(request, os.geteuid() if uid is None else uid)

    def records(self):
        rows = [json.loads(line) for line in self.log.getvalue().splitlines()]
        return [(row["result"], row["code"], row.get("correlation_id")) for row in rows
                if row["action"] == "gate_stop"]

    def test_each_refusal_sends_no_key_and_leaves_its_record(self):
        show = lambda screen: lambda: self.show(screen)  # noqa: E731
        box = lambda name, value: lambda: setattr(self.terminal, name, value)  # noqa: E731
        # name, what happens before the request, the request's changes, the word, whether the page was offered Stop.
        cases = (
            ("the turn ended before the look", lambda: self.terminal.finish_turn(), {}, "ended", False),
            ("the step was canceled", lambda: self.canceled(), {}, "ended", False),
            ("the notice without the status", lambda: self.canceled(status="DONE"), {}, "ended", False),
            ("another turn is the latest", lambda: self.terminal.record("a newer prompt", step=9), {}, "ended", True),
            ("another transcript", None, {"transcript": "0:0"}, "ended", True),
            ("a shell is in front", box("program", "bash"), {}, "ended", False),
            ("the program that was not tried", box("program", "gemini"), {}, "unknown", False),
            ("a permission for a command", show(PERMISSIONS["a command"]), {}, "dialog", False),
            ("a permission for a file", show(PERMISSIONS["a file"]), {}, "dialog", False),
            ("the upgrade question", box("dialog", True), {}, "dialog", False),
            ("a loading screen", show(LOADING), {}, "unknown", False),
            ("a message waits in the queue", show(MESSAGE_WAITS), {}, "unknown", False),
            ("text in the box", box("draft", "half a"), {}, "draft", False),
            ("vim, INSERT", box("status_line", "esc to cancel · -- INSERT --"), {}, "unknown", False),
            ("compacting", box("status_line", "esc to cancel · Compacting"), {}, "unknown", False),
            ("an old generation", None, {"owner_generation": "0" * 32}, "unknown", True),
            ("another caller", None, {"uid": os.geteuid() + 1}, "unknown", True),
            ("a send or a wake holds the lock", lambda: self.enterContext(self.gate.lock()), {}, "busy", True),
            ("the owner's switch is off", lambda: self.case.switch.write_text("disabled\n"), {}, "off", False),
        )
        for name, arrange, changes, word, offered in cases:
            with self.subTest(name):
                self.fresh()
                if arrange is not None:
                    arrange()
                self.assertIs(self.offered(), offered)
                self.assertEqual(self.stop(**changes), refusal(word))
                self.assertEqual((self.terminal.keys, self.terminal.pasted), ([], []))
                self.assertEqual(self.records(), [("refused", word, self.turn)])
        for turn in ("step-", "step-x", "turn-0002-bbbb", None, ["step-5"], "step-5\n"):
            with self.subTest(turn=turn):
                self.fresh()
                self.assertEqual(self.stop(turn=turn), refusal("unknown"))
                self.assertEqual((self.terminal.keys, self.records()), ([], [("refused", "unknown", None)]))

    def test_one_escape_for_the_turn_and_no_other_key(self):
        profiles = {"esc to cancel": {"phase": "busy", "composer": {**COMPOSER, "empty_rows": ["> Ask anything"]}}}
        words = (["> An earlier prompt", RULE, "> Ask anything", RULE, BUSY_FOOTER], (2, 2))
        # name, the screen, the options of the gate, the text in the box after Escape.
        cases = [(name, screen, {}, "") for name, screen in IN_A_TURN.items()]
        cases += [("words of the program that the profile names", words, {"profiles": profiles}, ""),
                  ("a registration with no words on Stop", IN_A_TURN["a command runs"], {"stop": False}, ""),
                  ("another text is there after it", IN_A_TURN["a command runs"], {}, "half a"),
                  # Ctrl+U was not tried with this program, so even the message itself stays.
                  ("the message is there after it", IN_A_TURN["a command runs"], {}, "the current prompt")]
        for name, screen, options, left in cases:
            with self.subTest(name):
                self.fresh(**options)
                self.show(screen)
                self.terminal.on_escape = self.ends(left)
                self.assertTrue(self.offered())
                self.assertEqual(self.stop(), {**PRESSED, "text_left": bool(left)})
                self.assertEqual((self.terminal.keys, self.terminal.pasted, self.terminal.draft),
                                 (["Escape"], [], left))
                self.assertEqual(self.records(), [("pressed", "pressed", self.turn)])
                self.assertFalse(self.offered())

    def test_an_interpreter_counts_only_with_the_tried_program_in_it(self):
        for program in ("node", "bash"):
            for command, offered in (("agy", True), ("gemini", False)):
                with self.subTest(program, command=command), patch(
                        "parlor_room.terminal_owner.process_command",
                        return_value=("node", ["node", f"/opt/bin/{command}"])):
                    self.fresh()
                    self.terminal.program = program
                    self.assertIs(self.offered(), offered)
                    self.assertEqual(self.stop(), PRESSED if offered else refusal("unknown"))
                    self.assertEqual(self.terminal.keys, ["Escape"] if offered else [])

    def test_the_owner_turns_stop_off_alone(self):
        config = self.case.config()
        config["automatic"]["stop"] = False
        self.gate = GeminiGate(config)
        self.gate.call = self.terminal.call
        self.later()
        self.assertFalse(self.offered())
        self.assertEqual((self.stop(), self.terminal.keys), (refusal("off"), []))
        self.case.gate = self.gate
        self.assertTrue(self.case.send("a message still goes out"))

    def test_a_turn_gets_one_escape_and_two_are_five_seconds_apart(self):
        self.assertEqual(self.stop(), PRESSED)
        self.assertFalse(self.offered())
        self.later()
        self.assertEqual(self.stop(), refusal("again"))
        # Another turn, inside the pause and after it.
        self.gate.last_escape += 5
        self.turn = self.terminal.record("a newer prompt", step=9)
        self.assertEqual((self.stop(), self.terminal.keys), (refusal("again"), ["Escape"]))
        self.later()
        self.assertEqual((self.stop(), self.terminal.keys), (PRESSED, ["Escape"] * 2))
        # A gate that was started again: its pause, and the token of the gate before.
        old = self.gate.generation
        self.start_gate()
        self.gate.last_escape += 5
        self.assertEqual(self.stop(), refusal("again"))
        self.later()
        self.assertEqual(self.stop(owner_generation=old), refusal("unknown"))
        self.assertEqual(self.terminal.keys, ["Escape"] * 2)

    def test_a_change_at_the_key_gets_no_key_and_a_tmux_error_counts_as_pressed(self):
        def lost():
            raise OSError("no answer")

        # name, what happens between the look and the key, the word, the word after the pause.
        for name, change, word, then in (
                ("a shell in front", lambda: setattr(self.terminal, "program", "bash"), "ended", PRESSED),
                ("another owner tag", lambda: setattr(self.terminal, "tag", "0" * 32), "unknown", PRESSED),
                ("a tmux error", lost, "unconfirmed", refusal("again"))):
            with self.subTest(name):
                self.fresh()
                tag = self.terminal.tag
                self.terminal.before_escape = change
                self.assertEqual((self.stop(), self.terminal.keys), (refusal(word), []))
                self.terminal.before_escape, self.terminal.program, self.terminal.tag = None, "agy", tag
                self.later()
                self.assertEqual(self.stop(), then)

    def test_the_page_stops_the_turn_that_it_shows(self):
        adapter = TranscriptAdapter(self.case.transcript, "synthetic", provider="gemini", input_uid=os.geteuid())
        adapter.exchange = lambda request, **kwargs: (
            self.gate.status() if request["type"] == "status" else self.gate.stop(request, os.geteuid()))
        with patch.dict(sessions.ADAPTERS, {"gemini": lambda config: adapter}):
            session = sessions.Session({"id": "demo", "provider": "gemini", "label": "Demo", "send": True})

        def snapshot():
            session.refreshed = 0
            return json.loads(session.snapshot())

        self.terminal.program = "gemini"
        self.assertNotIn("controls", snapshot())
        self.terminal.program, self.terminal.on_escape = "agy", self.ends()
        shown = snapshot()
        session.control("stop", shown["controls"]["stop"], shown["generation"])
        self.assertEqual(self.terminal.keys, ["Escape"])
        self.assertNotIn("controls", snapshot())


if __name__ == "__main__":
    unittest.main()
