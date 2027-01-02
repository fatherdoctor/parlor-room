"""Synthetic agy screens through the gate, the relay and the transcript adapter."""

import json
import os
import select
import signal
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import test_gemini_menu_answer as menus
from parlor_room.messages import MessageError
from parlor_room.snapshot import DecisionRefused
from parlor_room.transcript import TranscriptAdapter


def screen(rows, columns=80):
    return SimpleNamespace(rows=rows, cursor=(0, len(rows) - 1), size=(columns, 24 if columns == 80 else 35))


def question(columns=80, tasks=False):
    right = "auto · Gemini Neon · low" + (" · 1 task(s) · /tasks" if tasks else "")
    return screen(["? Pick a color?", "Question", "─" * columns, "Question 1/1: Pick a color?",
                   "> 1. (Recommended) Red", "  2. Blue", "  3. Green", "  4. Write-in...",
                   "  ↑/↓ Navigate · enter Select · esc Skip", "esc to cancel".ljust(columns - len(right)) + right],
                  columns)


def overlay(columns, artifact=False):
    rows = ["─" * columns, ">", "─" * columns]
    if artifact:
        rows.extend(["Action required (2 left)", "› □ new plan.md   open  approve reject", "  □ new draft.md",
                     "Keyboard: ↑/↓ Navigate  y/n Approve/reject  shift+a Approve all  p Preview",
                     "  ctrl+g open in editor  esc Done"])
    else:
        rows.extend(["Switch Model", "  Search:", "> Gemini Neon       (current)",
                     "Keyboard: ↑/↓ Navigate  ←/→ Effort  enter Select  esc Go Back"])
    return screen([*rows, "auto · Gemini Neon · low".rjust(columns)], columns)


@unittest.skipUnless(os.path.isdir("/proc/self") and os.geteuid(), "needs an unprivileged Linux owner")
class GeminiQuestions(unittest.TestCase):
    setUp = menus.AnswerTests.setUp
    fresh = menus.AnswerTests.fresh
    ask = menus.AnswerTests.ask
    look = menus.AnswerTests.look
    shows = menus.AnswerTests.shows

    def view(self, panel, *, installed=False):
        self.fresh()
        if installed:
            self.gate.menu_answers.screens = self.root / "absent"
        self.look(menus.BOX)
        self.look(panel)
        adapter = TranscriptAdapter(self.transcript, "synthetic", "gemini", os.geteuid())

        def exchange(request, **kwargs):
            fields = dict(request)
            return self.ask(fields.pop("type"), **fields)

        adapter.exchange = exchange
        return adapter, adapter.snapshot()

    def test_complete_question(self):
        for width, tasks, installed, digit in ((80, False, True, "2"), (120, False, False, "3"), (80, True, True, "1")):
            with self.subTest(width=width, tasks=tasks):
                # An earlier turn stays above the question, with a rule that equals the one of the menu.
                panel = screen(["─" * width, "> Ask me", *question(width, tasks).rows], width)
                adapter, view = self.view(panel, installed=installed)
                card, = view["pending"]
                field, = card["fields"]
                self.assertEqual(card["parts"][0]["text"], "Pick a color?")
                self.assertEqual([o["label"] for o in field["options"]], ["(Recommended) Red", "Blue", "Green"])
                with self.assertRaises(MessageError):
                    adapter.decide(card["id"], "answer", {field["name"]: "4"})
                self.terminal.at_press[digit] = self.shows(menus.AFTER)
                adapter.decide(card["id"], "answer", {field["name"]: digit})
                with self.assertRaises(DecisionRefused):
                    adapter.decide(card["id"], "answer", {field["name"]: digit})
                self.assertEqual(self.terminal.keys, [digit])

    def test_permission_beside_a_background_task(self):
        for width in ("80", "120"):
            with self.subTest(width=width):
                panel = menus.capture("01-four-menus-widths", "menus", "command", width)
                footer = next(row for row in reversed(panel.rows) if row.strip())
                hint = "esc to cancel"
                right = footer.removeprefix(hint).strip() + " · 1 task(s) · /tasks"
                adapter, view = self.view(menus.changed(panel, footer, hint + right.rjust(int(width) - len(hint))))
                card, = view["pending"]
                self.terminal.at_press["1"] = self.shows(menus.AFTER)
                adapter.decide(card["id"], "allow")
                self.assertEqual(self.terminal.keys, ["1"])

    def test_without_a_relay_nothing_is_answered(self):
        # Shared accounts have no relay. With Stop off too, a known menu is still not called unknown.
        for panel, word in ((question(), None), (overlay(80), "unknown")):
            with self.subTest(word=word):
                self.fresh()
                self.gate.permissions = self.gate.menu_answers = None
                self.gate.stop_enabled = False
                self.assertEqual(self.look(panel), [])
                status = self.ask("status")
                self.assertEqual(status.get("menu"), word)
                self.assertFalse(status["ready"])
                self.assertFalse(status["controls"]["stop"])
                reply = self.ask("permission_answer", permission="0" * 32, choice="answer", values={"choice": "2"},
                                 owner_generation=self.gate.generation)
                self.assertFalse(reply["accepted"])
                self.assertEqual(self.terminal.keys, [])

    def test_decline_skips_once(self):
        adapter, view = self.view(question())
        call = self.terminal.call

        def terminal(command, *args, **kwargs):
            if command == "if-shell" and " Escape " in args[-2]:
                if self.terminal.expand(args[-3]) == "1":
                    self.terminal.keys.append("Escape")
                    self.terminal.show(menus.AFTER)
                    return b"pressed"
                return b"stale"
            return call(command, *args, **kwargs)

        self.gate.call = terminal
        adapter.decide(view["pending"][0]["id"], "deny")
        self.assertEqual(self.terminal.keys, ["Escape"])

    def test_local_answer_or_lost_permission(self):
        for case in ("another choice", "local", "off", "process"):
            with self.subTest(case):
                adapter, view = self.view(question())
                card, = view["pending"]
                if case == "another choice":
                    self.terminal.before_press = self.shows(menus.changed(question(), "  3. Green", "  3. Gray"))
                elif case == "local":
                    self.terminal.show(menus.AFTER)
                elif case == "off":
                    self.gate.permissions.wanted = lambda: False
                else:
                    self.terminal.program = "sh"
                with self.assertRaises(DecisionRefused):
                    adapter.decide(card["id"], "answer", {"choice": "2"})
                self.assertEqual(self.terminal.keys, [])

    def test_no_answer_for_unsupported_screens(self):
        rows = question().rows
        value = "ghp_" + "x" * 40
        cases = {
            "ticks": screen([*rows[:4], "> 1. [ ] Red", *rows[5:8],
                             "  ↑/↓ Navigate · space Toggle · enter Submit · esc Skip", rows[-1]]),
            "write in": screen([*rows[:7], "> 4. Write-in...", "  Your answer:", "  enter Submit · esc Back", rows[-1]]),
            "clipped": screen(rows[2:]),
            "clipped hint and header": screen([*rows[3:-2], "  ↑/↓ Navi", rows[-1]]),
            "edge": menus.changed(question(), rows[5], "  2. " + "x" * 75),
            "masked": menus.changed(question(), rows[5], "  2. " + value),
            "two digits": menus.changed(question(), rows[6], "  10. Green"),
            "cut sign": menus.changed(question(), rows[5], "  2. Blue…"),
            "unknown": menus.changed(question(), rows[8], "  Press enter"),
            "model": overlay(120),
            "artifact": overlay(80, True),
        }
        for name, panel in cases.items():
            with self.subTest(name):
                _, view = self.view(panel)
                self.assertFalse(view["pending"])
                self.assertFalse(view["send"])
                if name == "clipped hint and header":
                    self.assertTrue(view["status"].startswith("Gemini waits"))
                self.assertFalse(self.terminal.keys)
        self.version.return_value = "1.5.31"
        self.assertFalse(self.view(question())[1]["pending"])
        for width in (80, 120):
            idle = screen(["  Do you approve proceeding with this plan?", "1 artifact · /artifact to review",
                           "─" * width, ">", "─" * width, "? for shortcuts".ljust(width - 24) + "plan · Gemini Neon · low"], width)
            idle.cursor = (2, 3)
            _, view = self.view(idle)
            self.assertFalse(view["pending"])
            self.assertNotIn("controls", view)
            self.assertTrue(view["send"])

    @unittest.skipUnless(hasattr(os, "pidfd_open"), "needs process handles")
    def test_no_end_offer_without_a_transcript_record(self):
        self.enterContext(patch("parlor_room.terminal_owner.process_command", return_value=("agy", ["agy"])))
        self.enterContext(patch("parlor_room.gemini_terminal.os.readlink", return_value="agy"))
        self.transcript.write_text("")
        _, view = self.view(overlay(80))
        self.assertTrue(view["status"].startswith("Gemini waits"))
        self.assertNotIn("controls", view)

    @unittest.skipUnless(hasattr(os, "pidfd_open"), "needs process handles")
    def test_confirmed_end_checks_the_live_offer_and_waits_for_exit(self):
        # No signal leaves this stand-in. The registered process in this fixture is the test runner.
        send = self.enterContext(patch.object(signal, "pidfd_send_signal"))
        opened = self.enterContext(patch.object(os, "pidfd_open", side_effect=lambda pid: os.open(os.devnull, os.O_RDONLY)))
        poll = self.enterContext(patch.object(select, "poll")).return_value
        command = self.enterContext(patch("parlor_room.terminal_owner.process_command"))
        self.enterContext(patch("parlor_room.gemini_terminal.os.readlink", return_value="agy"))
        record = {"type": "USER_INPUT", "step_index": 1, "status": "DONE",
                  "content": "<USER_REQUEST>Pick a color?</USER_REQUEST>"}
        for case in ("exit", "clipped", "timeout", "screen", "process", "off", "disabled", "transcript", "generation", "lock"):
            with self.subTest(case):
                self.transcript.write_text(json.dumps(record) + "\n")
                send.reset_mock()
                exited = case in ("exit", "clipped")
                poll.poll.side_effect = [[], [(1, select.POLLIN)] if exited else []]
                command.return_value = ("agy", ["agy"])
                panel = overlay(80)
                if case == "timeout":
                    panel = menus.changed(question(), "  3. Green", "  3. Green…")
                elif case == "clipped":
                    rows = question().rows
                    panel = screen([*rows[3:-2], "  ↑/↓ Navi", rows[-1]])
                adapter, view = self.view(panel)
                self.gate.last_escape = 0
                value = view["controls"]["stop"]
                with self.assertRaises(ValueError):
                    adapter.control("stop", value, view["generation"])
                self.assertFalse(send.called)
                if case == "screen":
                    self.terminal.show(overlay(80, True))
                elif case == "process":
                    command.return_value = ("sh", ["sh", "agy"])
                elif case == "off":
                    self.switch.unlink()
                elif case == "disabled":
                    self.gate.stop_enabled = False
                elif case == "transcript":
                    self.transcript.write_text("{}\n")
                elif case == "lock":
                    self.enterContext(self.gate.lock())
                elif case == "generation":
                    self.gate.generation = "changed"
                args = ("stop", "!" + value[1:], view["generation"])
                if exited:
                    adapter.control(*args)
                    self.assertEqual(opened.call_args.args, (self.gate.owner_pid,))
                    with self.assertRaises(ValueError):
                        adapter.control(*args)
                else:
                    with self.assertRaises(MessageError):
                        adapter.control(*args)
                if exited or case == "timeout":
                    send.assert_called_once_with(poll.register.call_args.args[0], signal.SIGTERM)
                else:
                    self.assertFalse(send.called)
                self.assertFalse(self.terminal.keys)
