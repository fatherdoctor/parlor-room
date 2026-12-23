"""Stop for Claude Code: one Escape for the turn that the page showed (docs/designs/stop-a-turn.md).

The pane is the synthetic one of tests/test_claude_terminal.py. Its screens are redrawn from the trial of the
design, section 6, with invented text. The real tmux is in tests/test_owner_gate.py.
"""

import contextlib
import http.client
import io
import json
import os
import socket
import socketserver
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room import audit, sessions
from parlor_room.claude_terminal import ClaudeGate, ClaudeHandler
from parlor_room.messages import MessageError
from parlor_room.room import members, wake_owner
from parlor_room.room.pipeline import Refusal
from parlor_room.server import Server
from parlor_room.sessions import Settings
from parlor_room.transcript import STOP_ENDED, STOP_REFUSALS, STOP_SECONDS, STOP_TEXT_LEFT, TranscriptAdapter

try:
    from . import test_claude_terminal
except ImportError:  # `discover -s tests` loads each file as a top-level module.
    import test_claude_terminal


ORIGIN = "http://parlor-room.test"
PROMPT = "the current prompt"
PRESSED = {"accepted": True, "result": "pressed", "text_left": False}
TEXT_LEFT = {**PRESSED, "text_left": True}

QUESTIONS, chosen = test_claude_terminal.QUESTIONS, test_claude_terminal.chosen
MODEL_MENU, OTHER_MENU, TRUST = (test_claude_terminal.MODEL_MENU, test_claude_terminal.OTHER_MENU,
                                 test_claude_terminal.TRUST)
# What the page reads to name an open question (`hasPermissionPrompt` in web/composer/ui-composer.js).
QUESTION_OPEN = "A question is open in the terminal."
TOOL_INTERRUPT = "[Request interrupted by user for tool use]"

# Screens of the trial where the word is `busy` and the cursor is on no empty prompt: `(rows, cursor)`.
PAGER = (["  Rivet asked for a list of colors.",
          "  Showing detailed transcript · ctrl+o to toggle",
          "✶ Pondering… (esc to interrupt)"], (0, 2))
# A pager of another program, with no word that the classifier knows.
PAGER_END = (["  Rivet asked for a list of colors.", "  One row of the list", "(END)"], (5, 2))
# Two questions as an older version drew them, without the last row of the known questions: they still refuse.
QUESTION = (["✶ Pondering… (esc to interrupt)", "────", " Blue or green?", "❯ 1. Blue", "  2. Green", "────",
             " Enter to select"], (0, 6))
FILE_MENU = (["⠋ Working", "────", " Create file notes.txt", " ❯ 1. Yes", "   2. No", "────"], (0, 5))
# A row that reads as an empty prompt, with a choice under it and no rule line.
BARE_MENU = (["✳ Working…", "❯", "  1. Yes"], (2, 1))


def refusal(word):
    return {"accepted": False, "reason": word}


@unittest.skipIf(os.geteuid() == 0, "the owner gate must run without root")
class StopCase(unittest.TestCase):
    """One Claude gate over the synthetic pane, with a turn at work."""

    def setUp(self):
        self.enterContext(patch.object(audit, "_STRICT_FIELDS", True))
        # The audit records go to standard error.
        self.log = self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.fresh()

    def fresh(self):
        """A new pane, transcript and gate, with the turn `self.turn` at work."""
        self.case = test_claude_terminal.ClaudeGateTests()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.terminal, self.gate = self.case.terminal, self.case.gate
        self.started(self.gate)
        self.turn = self.case.start_turn()
        self.terminal.record(PROMPT, "turn-0002-bbbb")
        self.turn = "turn-0002-bbbb"
        self.log.seek(0)
        self.log.truncate()

    @staticmethod
    def started(gate):
        """The pause after the start of the gate is over, and the look for a returned message does not wait."""
        gate.last_escape -= 5
        gate.clear_wait = 0

    def later(self):
        """The pause between two Escapes is over."""
        self.gate.last_escape -= 5

    def stop(self, gate=None, uid=None, **changes):
        gate = gate or self.gate
        request = {"type": "stop", "turn": self.turn, "transcript": self.case.identity(),
                   "owner_generation": gate.generation, **changes}
        return gate.stop(request, os.geteuid() if uid is None else uid)

    def records(self):
        rows = [json.loads(line) for line in self.log.getvalue().splitlines()]
        return [{key: value for key, value in row.items() if key != "time"}
                for row in rows if row["action"] == "gate_stop"]

    def record(self, result, code, turn=True):
        row = {"action": "gate_stop", "result": result, "code": code}
        if turn:
            row["correlation_id"] = self.turn
        return row

    def show(self, screen):
        self.terminal.rows, self.terminal.cursor = screen

    def message_returns(self, text=PROMPT, footer="Ready"):
        """Escape ends the turn and puts a text into the box, as in the first seconds of a turn."""
        def returned():
            self.terminal.status_line = footer
            self.terminal.draft = text

        self.terminal.on_escape = returned

    def closes(self):
        """What Claude Code does when a question gets its answer: the empty box is back, and the turn is over."""
        def closed():
            self.terminal.rows = self.terminal.cursor = None
            self.terminal.finish_turn()
            self.terminal.record(TOOL_INTERRUPT)

        return closed


class RefusalTests(StopCase):
    def test_each_refusal_sends_no_key_and_leaves_its_record(self):
        def ended(self):
            self.terminal.finish_turn()

        def interrupted(self):
            self.terminal.record(test_claude_terminal.INTERRUPT)

        def another_turn(self):
            self.terminal.record("a newer prompt", "turn-0003-cccc")

        def shell(self):
            self.terminal.program = "bash"

        def off(self):
            self.case.switch.write_text("disabled\n")

        def effort(self):
            self.terminal.above_line, self.terminal.status_line = "◐ medium · /effort", "? for shortcuts"

        def locked(self):
            self.enterContext(self.gate.lock())

        screen = lambda rows: lambda self: self.show(rows)  # noqa: E731
        box = lambda **values: lambda self: [setattr(self.terminal, *item) for item in values.items()]  # noqa: E731
        both = lambda *steps: lambda self: [step(self) for step in steps]  # noqa: E731
        known = screen(QUESTIONS["a new file"][1])
        # name, what happens before the request, the request's changes, the word, whether the page was offered Stop.
        cases = (
            ("the turn ended before the look", ended, {}, "ended", False),
            ("the turn was interrupted in the terminal", interrupted, {}, "ended", False),
            ("another turn is the latest", another_turn, {}, "ended", True),
            ("another transcript", None, {"transcript": "0:0"}, "ended", True),
            ("the agent ended, and a shell is in front", shell, {}, "ended", True),
            ("the idle screen with the effort sign", effort, {}, "ended", False),
            # A known question does not refuse (QuestionTests). These are its words on other screens.
            ("the word of a question beside the empty box", box(dialog=True), {}, "dialog", False),
            ("the transcript viewer", screen(PAGER), {}, "dialog", False),
            ("a pager", screen(PAGER_END), {}, "unknown", False),
            ("a question of the agent without the known last row", screen(QUESTION), {}, "dialog", False),
            ("a permission for a file without the known last row", screen(FILE_MENU), {}, "dialog", False),
            ("a menu row without a rule line", screen(BARE_MENU), {}, "dialog", False),
            ("the /model menu", screen(MODEL_MENU), {}, "dialog", False),
            ("another menu that a person opened", screen(OTHER_MENU), {}, "dialog", False),
            ("the trust question of a new folder", screen(TRUST), {}, "dialog", False),
            # A known question is open, and the request still names the wrong turn or file.
            ("a question, and another turn is the latest", both(known, another_turn), {}, "ended", True),
            ("a question, and another transcript", known, {"transcript": "0:0"}, "ended", True),
            ("a question, and the turn was interrupted", both(known, interrupted), {}, "ended", False),
            ("a question, and an old generation", known, {"owner_generation": "0" * 32}, "unknown", True),
            ("a question, and the owner's switch is off", both(known, off), {}, "off", False),
            ("text in the box", box(draft="half a"), {}, "draft", False),
            ("the stopped message, typed before", box(draft=PROMPT), {}, "draft", False),
            ("vim, INSERT", box(status_line="-- INSERT -- · esc to interrupt"), {}, "unknown", False),
            ("vim, VISUAL", box(status_line="-- VISUAL -- · esc to interrupt"), {}, "unknown", False),
            ("compacting", box(status_line="Compacting conversation"), {}, "unknown", False),
            ("an old generation", None, {"owner_generation": "0" * 32}, "unknown", True),
            ("another caller", None, {"uid": os.geteuid() + 1}, "unknown", True),
            ("a send or a wake holds the lock", locked, {}, "busy", False),
            ("the owner's switch is off", off, {}, "off", False),
        )
        for name, arrange, changes, word, offered in cases:
            with self.subTest(name):
                self.fresh()
                if arrange is not None:
                    arrange(self)
                before = self.terminal.draft
                status = self.gate.status()
                self.assertIs(status["controls"]["stop"], offered)
                self.assertEqual(self.stop(**changes), refusal(word))
                self.assertEqual((self.terminal.keys, self.terminal.pasted, self.terminal.draft), ([], [], before))
                self.assertEqual(self.records(), [self.record("refused", word)])

    def test_a_request_that_is_not_well_formed_has_no_id_in_its_record(self):
        for turn in ("x", "turn 0002 bbbb", None, ["turn-0002-bbbb"], "t" * 65):
            with self.subTest(turn=turn):
                self.fresh()
                self.assertEqual(self.stop(turn=turn), refusal("unknown"))
                self.assertEqual((self.terminal.keys, self.records()),
                                 ([], [self.record("refused", "unknown", turn=False)]))

    def test_the_owner_turns_stop_off_alone_and_a_registration_of_today_needs_no_edit(self):
        config = self.case.config(stop=False)
        plain = ClaudeGate(config)
        config = self.case.config(stop=False)
        config["automatic"]["stop"] = False
        quiet = ClaudeGate(config)
        for gate in (plain, quiet):
            gate.call = self.terminal.call
            self.started(gate)
        self.assertFalse(quiet.status()["controls"]["stop"])
        self.assertEqual(self.stop(quiet), refusal("off"))
        self.assertEqual(self.terminal.keys, [])
        # Without `interrupt_prefixes` the records of Claude Code count.
        self.assertTrue(plain.status()["controls"]["stop"])
        self.terminal.record("[Request interrupted by user for tool use]")
        self.assertEqual((plain.status()["turn"], self.stop(plain)), (None, refusal("ended")))
        self.terminal.record(PROMPT, "turn-0004-dddd")
        self.turn = "turn-0004-dddd"
        self.assertEqual((self.stop(plain), self.terminal.keys), (PRESSED, ["Escape"]))


class PressTests(StopCase):
    def test_one_escape_for_the_turn_and_only_the_stopped_message_is_cleared(self):
        def two_rows():
            self.terminal.rows = ["────", "> the current", "  prompt", "────", "Ready"]
            self.terminal.cursor = (8, 2)

        def typed_after_the_look():
            self.terminal.draft += "x"

        # name, what Escape does, what happens between the second look and Ctrl+U, the answer, the keys, the box.
        cases = (
            ("the turn goes on", None, None, PRESSED, ["Escape"], ""),
            ("the turn ends", lambda: self.terminal.finish_turn(), None, PRESSED, ["Escape"], ""),
            ("the message comes back", "returns", None, PRESSED, ["Escape", "C-u"], ""),
            ("another text is there", ("another text",), None, TEXT_LEFT, ["Escape"], "another text"),
            ("the message and more", (PROMPT + " and more",), None, TEXT_LEFT, ["Escape"], PROMPT + " and more"),
            ("the message, and the turn still shows", (PROMPT, "Working"), None, TEXT_LEFT, ["Escape"], PROMPT),
            ("the message over two rows", two_rows, None, TEXT_LEFT, ["Escape"], ""),
            ("a key between the look and Ctrl+U", "returns", typed_after_the_look, TEXT_LEFT, ["Escape"],
             PROMPT + "x"),
        )
        for name, escape, between, answer, keys, box in cases:
            with self.subTest(name):
                self.fresh()
                if escape == "returns":
                    self.message_returns()
                elif isinstance(escape, tuple):
                    self.message_returns(*escape)
                else:
                    self.terminal.on_escape = escape
                self.terminal.before_clear = between
                self.assertTrue(self.gate.status()["controls"]["stop"])
                self.assertEqual(self.stop(), answer)
                self.assertEqual((self.terminal.keys, self.terminal.draft, self.terminal.pasted), (keys, box, []))
                self.assertEqual(self.records(), [self.record("pressed", "pressed")])
                # The record holds nothing of the screen.
                self.assertNotIn("prompt", self.log.getvalue())

    def test_a_returned_message_with_the_words_of_a_question_is_cleared(self):
        text = "which ports does the firewall allow?"
        self.terminal.record(text, "turn-0003-cccc")
        self.turn = "turn-0003-cccc"
        self.message_returns(text)
        self.assertEqual((self.stop(), self.terminal.keys, self.terminal.draft), (PRESSED, ["Escape", "C-u"], ""))

    def test_twice_for_one_turn(self):
        self.assertEqual(self.stop(), PRESSED)
        self.assertFalse(self.gate.status()["controls"]["stop"])
        self.assertEqual(self.stop(), refusal("again"))
        self.later()
        self.assertEqual(self.stop(), refusal("again"))
        self.assertEqual(self.terminal.keys, ["Escape"])
        self.assertEqual(self.records(), [self.record("pressed", "pressed"), self.record("refused", "again"),
                                          self.record("refused", "again")])

    def test_two_turns_within_the_pause(self):
        self.assertEqual(self.stop(), PRESSED)
        self.terminal.record("a newer prompt", "turn-0003-cccc")
        self.turn = "turn-0003-cccc"
        self.assertTrue(self.gate.status()["controls"]["stop"])
        self.assertEqual((self.stop(), self.terminal.keys), (refusal("again"), ["Escape"]))
        self.later()
        self.assertEqual((self.stop(), self.terminal.keys), (PRESSED, ["Escape", "Escape"]))

    def test_a_gate_that_was_killed_and_started(self):
        self.assertEqual(self.stop(), PRESSED)
        old = self.gate.generation
        self.gate = self.case.make_gate()
        # The first 5 seconds; then a token of the gate before; then a new press for the same turn.
        self.assertEqual(self.stop(), refusal("again"))
        self.started(self.gate)
        self.assertEqual(self.stop(owner_generation=old), refusal("unknown"))
        self.assertEqual(self.terminal.keys, ["Escape"])
        self.assertTrue(self.gate.status()["controls"]["stop"])
        self.assertEqual((self.stop(), self.terminal.keys), (PRESSED, ["Escape", "Escape"]))

    def test_a_tmux_error_at_the_key_is_unconfirmed_and_counts_as_pressed(self):
        self.terminal.before_escape = lambda: setattr(self.terminal, "silent", True)
        self.assertEqual(self.stop(), refusal("unconfirmed"))
        self.terminal.silent, self.terminal.before_escape = False, None
        self.later()
        self.assertFalse(self.gate.status()["controls"]["stop"])
        self.assertEqual(self.stop(), refusal("again"))
        self.assertEqual(self.terminal.keys, [])
        self.assertEqual(self.records(), [self.record("unconfirmed", "unconfirmed"),
                                          self.record("refused", "again")])

    def test_a_change_between_the_look_and_the_key_gets_no_key(self):
        def shell():
            self.terminal.program = "bash"

        def other_tag():
            self.terminal.tag = "0" * 32

        def scrolled():
            self.terminal.stale = True

        for name, change, word in (("a shell in front", shell, "ended"), ("another owner tag", other_tag, "unknown"),
                                   ("another pane state", scrolled, "unknown")):
            with self.subTest(name):
                self.fresh()
                self.terminal.before_escape = change
                self.assertEqual((self.stop(), self.terminal.keys), (refusal(word), []))
                self.assertEqual(self.records(), [self.record("refused", word)])

    def test_a_send_right_after_a_stop(self):
        self.terminal.on_escape = self.terminal.finish_turn
        self.assertEqual(self.stop(), PRESSED)
        self.assertTrue(self.case.send("after the stop"))
        self.assertEqual((self.terminal.keys, self.terminal.pasted, self.terminal.entered),
                         (["Escape"], ["after the stop"], ["after the stop"]))


class QuestionTests(StopCase):
    """Stop while a question of Claude Code is open: one Escape says no to it, and the turn ends."""

    def test_one_escape_says_no_to_each_known_question(self):
        for name, (word, screen) in QUESTIONS.items():
            for number in (1, 3):
                with self.subTest(name, chosen=number):
                    self.fresh()
                    self.show(chosen(screen, number))
                    self.terminal.on_escape = self.closes()
                    status = self.gate.status()
                    self.assertEqual((status["reason"], status["question"], status["turn"]), (word, True, self.turn))
                    self.assertIs(status["controls"]["stop"], True)
                    self.assertEqual(self.stop(), PRESSED)
                    # One key and no text: nothing here can say yes.
                    self.assertEqual((self.terminal.keys, self.terminal.pasted, self.terminal.entered),
                                     (["Escape"], [], []))
                    self.assertEqual(self.records(), [self.record("pressed", "pressed")])
                    status = self.gate.status()
                    self.assertEqual((status["question"], status["controls"]["stop"]), (False, False))

    def test_a_question_gets_one_escape_for_its_turn_and_the_pause_holds(self):
        self.show(QUESTIONS["a new file"][1])
        self.assertEqual(self.stop(), PRESSED)
        # The question stays on the screen: the turn is not offered again, and no wait opens a second try.
        self.assertFalse(self.gate.status()["controls"]["stop"])
        self.assertEqual(self.stop(), refusal("again"))
        self.later()
        self.assertEqual((self.stop(), self.terminal.keys), (refusal("again"), ["Escape"]))
        # The question of another turn, inside the pause and after it.
        self.fresh()
        self.assertEqual(self.stop(), PRESSED)
        self.terminal.record("a newer prompt", "turn-0003-cccc")
        self.turn = "turn-0003-cccc"
        self.show(QUESTIONS["a command"][1])
        self.assertTrue(self.gate.status()["controls"]["stop"])
        self.assertEqual((self.stop(), self.terminal.keys), (refusal("again"), ["Escape"]))
        self.later()
        self.assertEqual((self.stop(), self.terminal.keys), (PRESSED, ["Escape", "Escape"]))

    def test_a_question_that_changed_between_the_look_and_the_key_gets_no_key(self):
        screen = QUESTIONS["a web page"][1]
        for name, change in (("it was answered in the terminal", self.closes()),
                             ("another choice was chosen", lambda: self.show(chosen(screen, 2))),
                             ("another pane state", lambda: setattr(self.terminal, "stale", True))):
            with self.subTest(name):
                self.fresh()
                self.show(screen)
                self.terminal.before_escape = change
                self.assertEqual((self.stop(), self.terminal.keys), (refusal("unknown"), []))
                self.assertEqual(self.records(), [self.record("refused", "unknown")])
        # No key left, so the turn is free again after the pause.
        self.terminal.before_escape, self.terminal.stale = None, False
        self.later()
        self.assertEqual((self.stop(), self.terminal.keys), (PRESSED, ["Escape"]))

    def test_nothing_is_cleared_after_a_question(self):
        # A text in the box after the Escape is not the message of a stopped prompt: no second key.
        self.show(QUESTIONS["a question of the agent"][1])

        def closed():
            self.terminal.rows = self.terminal.cursor = None
            self.terminal.status_line, self.terminal.draft = "Ready", PROMPT

        self.terminal.on_escape = closed
        self.assertEqual(self.stop(), PRESSED)
        self.assertEqual((self.terminal.keys, self.terminal.draft), (["Escape"], PROMPT))

    def test_the_words_of_a_question_in_a_reply_are_no_question(self):
        self.show(test_claude_terminal.QUOTED_QUESTION)

        def returned():
            self.terminal.rows = self.terminal.cursor = None
            self.terminal.status_line, self.terminal.draft = "Ready", PROMPT

        self.terminal.on_escape = returned
        status = self.gate.status()
        self.assertEqual((status["question"], status["controls"]["stop"]), (False, True))
        # It is the Stop of a turn at work, with its look for the message that came back.
        self.assertEqual((self.stop(), self.terminal.keys, self.terminal.draft), (PRESSED, ["Escape", "C-u"], ""))


class AdapterTests(StopCase):
    """The page's side: the token in the snapshot and `control`, with the gate behind `exchange`."""

    def setUp(self):
        super().setUp()
        self.wire()

    def wire(self, send=True):
        self.requests, self.forced = [], None
        self.adapter = TranscriptAdapter(self.case.transcript, "synthetic", provider="claude",
                                         input_uid=os.geteuid())
        self.adapter.exchange = self.exchange
        with patch.dict(sessions.ADAPTERS, {"claude": lambda config: self.adapter}):
            self.session = sessions.Session({"id": "demo", "provider": "claude", "label": "Demo", "send": send})

    def exchange(self, request, *, timeout):
        if request["type"] == "status":
            return self.gate.status()
        if request["type"] != "stop":
            return {"accepted": self.gate.send(request, os.geteuid())}
        self.requests.append((request, timeout))
        if isinstance(self.forced, Exception):
            raise self.forced
        return self.forced if self.forced is not None else self.gate.stop(request, os.geteuid())

    def snapshot(self):
        self.session.refreshed = 0
        text = self.session.snapshot().decode()
        # The turn's ID never leaves the server.
        self.assertNotIn(self.turn, text)
        return json.loads(text)

    def press(self, shown):
        self.session.control("stop", shown["controls"]["stop"], shown["generation"])

    def test_the_token_is_one_for_a_turn_and_changes_with_it(self):
        first = self.snapshot()
        self.assertEqual(set(first["controls"]), {"active", "stop"})
        self.assertIs(first["controls"]["active"], True)
        self.assertRegex(first["controls"]["stop"], r"^[a-f0-9]{32}$")
        self.assertEqual(self.snapshot()["controls"], first["controls"])
        self.terminal.record("a newer prompt", "turn-0003-cccc")
        self.turn = "turn-0003-cccc"
        second = self.snapshot()
        self.assertNotEqual(second["controls"]["stop"], first["controls"]["stop"])
        # An old token, and a view that is not the one shown: no request to the gate.
        for token, generation in ((first["controls"]["stop"], second["generation"]),
                                  (second["controls"]["stop"], "0" * 32)):
            with self.assertRaises(ValueError) as refused:
                self.session.control("stop", token, generation)
            self.assertNotIsInstance(refused.exception, MessageError)
        self.assertEqual((self.requests, self.terminal.keys), ([], []))
        self.press(second)
        self.assertEqual(self.terminal.keys, ["Escape"])
        (request, timeout), = self.requests
        self.assertEqual((request["turn"], request["transcript"], request["owner_generation"]),
                         (self.turn, self.case.identity(), self.gate.generation))
        self.assertLessEqual(timeout, STOP_SECONDS)
        # The turn got its Escape, so it is not offered again, and the same token is used up.
        self.assertNotIn("controls", self.snapshot())
        with self.assertRaises(ValueError):
            self.press(second)
        self.assertEqual(len(self.requests), 1)

    def test_a_known_question_keeps_the_token_and_the_turn_counts_as_at_work(self):
        # The word of the first screen is `dialog`, which has no phase; that of the second is `busy`.
        for name in ("a command", "a new file"):
            with self.subTest(name):
                self.fresh()
                self.wire()
                before = self.snapshot()
                self.show(QUESTIONS[name][1])
                self.terminal.on_escape = self.closes()
                shown = self.snapshot()
                self.assertEqual(shown["controls"], {"active": True, "stop": before["controls"]["stop"]})
                self.assertEqual((shown["status"], shown["send"]), (QUESTION_OPEN, True))
                self.assertTrue(sessions.Session.is_working(shown))
                self.press(shown)
                self.assertEqual((self.terminal.keys, self.terminal.pasted), (["Escape"], []))
                after = self.snapshot()
                self.assertNotIn("controls", after)
                self.assertFalse(sessions.Session.is_working(after))

    def test_no_stop_to_offer_means_no_controls(self):
        for name, change in (("idle", lambda: self.terminal.finish_turn()),
                             ("a question that is not a known one", lambda: self.show(QUESTION)),
                             ("the /model menu", lambda: self.show(MODEL_MENU)),
                             ("the trust question of a new folder", lambda: self.show(TRUST)),
                             ("a draft", lambda: setattr(self.terminal, "draft", "half a")),
                             ("the switch is off", lambda: self.case.switch.write_text("disabled\n"))):
            with self.subTest(name):
                self.fresh()
                self.wire()
                shown = self.snapshot()
                self.assertIn("controls", shown)
                change()
                self.assertNotIn("controls", self.snapshot())
                with self.assertRaises(ValueError):
                    self.press(shown)
                self.assertEqual((self.requests, self.terminal.keys), ([], []))

    def test_a_session_whose_send_is_off_offers_and_takes_no_stop(self):
        self.wire(send=False)
        self.assertNotIn("controls", self.snapshot())
        with self.assertRaises(ValueError):
            self.session.control("stop", "a" * 32, "b" * 32)
        self.assertEqual((self.requests, self.terminal.keys), ([], []))

    def test_each_answer_of_the_gate_is_a_sentence_and_nothing_is_sent_again(self):
        self.assertEqual(set(STOP_REFUSALS), {"ended", "dialog", "draft", "busy", "again", "off", "unknown",
                                              "unconfirmed"})
        self.assertEqual(len(set(STOP_REFUSALS.values())), len(STOP_REFUSALS))
        answers = [(refusal(word), sentence) for word, sentence in STOP_REFUSALS.items()]
        answers += [(TEXT_LEFT, STOP_TEXT_LEFT), (refusal("a new word"), None), ({"accepted": True}, None)]
        for answer, sentence in answers:
            with self.subTest(answer=answer):
                self.requests.clear()
                self.forced = answer
                with self.assertRaises(MessageError) as shown:
                    self.press(self.snapshot())
                said = str(shown.exception)
                if sentence is not None:
                    self.assertEqual(said, sentence)
                self.assertTrue(said == STOP_ENDED or said == STOP_TEXT_LEFT or said.startswith("Could not stop: "))
                self.assertTrue(said.endswith("."))
                self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.terminal.keys, [])

    def test_an_answer_that_did_not_come(self):
        shown = self.snapshot()
        for error in (TimeoutError("no answer"), RuntimeError("another id"), ConnectionResetError()):
            with self.subTest(error=error):
                self.requests.clear()
                self.forced = error
                with self.assertRaises(RuntimeError) as raised:
                    self.press(self.snapshot())
                self.assertNotIsInstance(raised.exception, MessageError)
                # The key may be out: the same token goes to the gate no second time.
                with self.assertRaises(ValueError):
                    self.press(shown)
                self.assertEqual(len(self.requests), 1)

    def test_a_refusal_of_the_real_gate_reaches_the_page_as_its_sentence(self):
        shown = self.snapshot()
        self.terminal.draft = "half a"
        with self.assertRaises(MessageError) as said:
            self.press(shown)
        self.assertEqual((str(said.exception), self.terminal.keys), (STOP_REFUSALS["draft"], []))
        self.terminal.draft = ""
        self.message_returns("another text")
        with self.assertRaises(MessageError) as said:
            self.press(shown)
        self.assertEqual((str(said.exception), self.terminal.keys), (STOP_TEXT_LEFT, ["Escape"]))


class WhoMayTests(StopCase):
    """Only `POST /api/control` of a signed-in browser, through the gate's socket from the server's account."""

    def serve_page(self):
        adapter = TranscriptAdapter(self.case.transcript, "synthetic", provider="claude", input_uid=os.geteuid())
        adapter.exchange = lambda request, **options: (
            self.gate.status() if request["type"] == "status" else self.gate.stop(request, os.geteuid()))
        row = {"provider": "claude", "label": "Demo"}
        with patch.dict(sessions.ADAPTERS, {"claude": lambda config: adapter}):
            self.settings = Settings({"bind": "127.0.0.1", "port": 0, "hosts": ["parlor-room.test"],
                                      "clients": ["127.0.0.1/32"],
                                      "access_file": str(Path(self.case.root) / "access.json"),
                                      "sessions": [{**row, "id": "demo", "send": True},
                                                   {**row, "id": "quiet", "send": False}]})
        access = self.settings.access
        self.cookie = f"parlor_room_operator={access.redeem(access.issue())}"
        self.server = Server(self.settings)
        self.addCleanup(self.server.server_close)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(self.server.shutdown)

    def post(self, data, cookie=None, origin=ORIGIN):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        headers = {"Host": "parlor-room.test", "Origin": origin, "Content-Type": "application/json"}
        if cookie:
            headers["Cookie"] = cookie
        try:
            connection.request("POST", "/api/control", json.dumps(data), headers)
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def test_the_route_asks_for_the_cookie_the_origin_and_the_send_switch(self):
        self.serve_page()
        shown = json.loads(self.settings.sessions["demo"].snapshot())
        stop = {"session": "demo", "action": "stop", "token": shown["controls"]["stop"],
                "generation": shown["generation"]}
        self.assertEqual(self.post(stop)[0], 401)
        self.assertEqual(self.post(stop, self.cookie, "http://unrelated.test")[0], 403)
        self.assertEqual(self.post({**stop, "session": "quiet"}, self.cookie)[0], 409)
        self.assertEqual(self.post({**stop, "token": "0" * 32}, self.cookie)[0], 409)
        self.assertEqual(self.terminal.keys, [])
        # A refusal of the gate is its sentence, with 422.
        self.terminal.draft = "half a"
        self.assertEqual(self.post(stop, self.cookie), (422, {"error": STOP_REFUSALS["draft"]}))
        self.terminal.draft = ""
        self.assertEqual(self.terminal.keys, [])
        # A caller that names a turn and a key of its own still gets the shown turn and Escape.
        chosen = {**stop, "turn": "turn-0000-aaaa", "key": "Enter", "text": "an invented line"}
        self.assertEqual(self.post(chosen, self.cookie), (200, {"ok": True}))
        self.assertEqual((self.terminal.keys, self.terminal.pasted), (["Escape"], []))
        self.assertEqual(self.records()[-1], self.record("pressed", "pressed"))
        self.assertEqual(self.post(stop, self.cookie)[0], 409)
        self.assertEqual(self.terminal.keys, ["Escape"])

    def test_the_gates_socket_takes_a_stop_only_from_the_servers_account(self):
        server = socketserver.UnixStreamServer(str(self.gate.endpoint), ClaudeHandler)
        server.gate = self.gate
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(server.shutdown)

        def ask():
            request = {"id": "ab" * 16, "type": "stop", "turn": self.turn, "transcript": self.case.identity(),
                       "owner_generation": self.gate.generation}
            with socket.socket(socket.AF_UNIX) as client:
                client.settimeout(5)
                client.connect(str(self.gate.endpoint))
                try:
                    client.sendall(json.dumps(request).encode() + b"\n")
                    return client.makefile("rb").readline()
                except ConnectionError:
                    # The gate closes the socket of another account without reading its request, so the caller
                    # can see a reset in place of the end of the stream. Both are no answer.
                    return b""

        with patch("parlor_room.claude_terminal.peer_identity", return_value=(os.getpid(), os.geteuid() + 1)):
            self.assertEqual(ask(), b"")
        self.assertEqual((self.terminal.keys, self.records()), ([], []))
        self.assertIn('"result":"peer_refused"', self.log.getvalue())
        self.assertEqual(json.loads(ask()), {"id": "ab" * 16, **PRESSED})
        self.assertEqual((self.terminal.keys, self.records()), (["Escape"], [self.record("pressed", "pressed")]))

    def test_no_member_and_no_wake_can_ask_for_a_stop(self):
        room = SimpleNamespace(id="desk", links=())
        fields = {"id": "ab" * 16, "verb": "stop", "room": "desk", "token": "a1" * 32}
        members.Request.check({**fields, "verb": "idle"}, room)
        for extra in ({}, {"turn": self.turn}, {"trigger": "cd" * 16}):
            with self.subTest(extra=extra), self.assertRaises(Refusal):
                members.Request.check({**fields, **extra}, room)
        # The wake endpoint reads a request with its own handler, which knows the wake request only.
        for request in ({"type": "stop", "id": "ab" * 16, "cause": "operator"},
                        {"type": "stop", "id": "ab" * 16, "turn": self.turn, "transcript": self.case.identity(),
                         "owner_generation": self.gate.generation}):
            with self.subTest(request=request):
                near, far = socket.socketpair()
                with near, far:
                    near.sendall(json.dumps(request).encode() + b"\n")
                    handler = SimpleNamespace(request=far, KEYS=wake_owner.WakeHandler.KEYS)
                    self.assertIsNone(wake_owner.WakeHandler.read(handler))
        self.assertEqual(self.terminal.keys, [])


if __name__ == "__main__":
    unittest.main()
