"""Claude menus captured with invented text from Claude Code 2.1.358."""

import os
import secrets
import unittest

from unittest.mock import patch

import test_file_delivery as file_delivery
from parlor_room.files import OwnFiles, reference
from parlor_room.messages import MessageError
from parlor_room.pictures import FOLDER_VARIABLE
from parlor_room.room.wake_paste import paste_turn
from parlor_room.terminal_gate import DeliveryUnconfirmed
from picture_delivery_rig import batch
from test_room_wake_paste import PaneCase

from test_claude_terminal import ClaudeGateFixture


WIDE = "─" * 100
TOOL_INTERRUPT = "[Request interrupted by user for tool use]"


def menu_screen(cursor_x, *rows):
    rows = list(rows)
    cursor_y = next(at for at, row in enumerate(rows) if row[cursor_x:cursor_x + 1] == "❯")
    return rows, (cursor_x, cursor_y)


# All four menus seen in Claude Code 2.1.358: name, kind ("question" | "plan"), screen as `(rows, cursor)`.
MENUS = (
    ("one question", "question", menu_screen(
        2,
        "  Rivet asked which note should come first.",
        "",
        "  Ask · Note",
        "  Which note should come first?",
        "  ❯ 1. Shed",
        "       About the shed",
        "    2. Gate",
        "       About the gate",
        "    3. Type something else",
        "  ↑/↓ to navigate · enter to select · esc to cancel",
    )),
    ("multi-select option", "question", menu_screen(
        2,
        WIDE,
        "  Ask · Topics",
        "  Which notes should stay?",
        "  ❯ 1. [ ] Shed",
        "       About the shed",
        "    2. [x] Gate",
        "       About the gate",
        "    3. Type something else",
        "",
        "    4. Submit",
        "  ↑/↓ to navigate · space to toggle · esc to cancel",
    )),
    ("multi-select submit row", "question", menu_screen(
        2,
        WIDE,
        "  Ask · Topics",
        "  Which notes should stay?",
        "    1. [x] Shed",
        "    2. [ ] Gate",
        "    3. Type something else",
        "",
        "  ❯ 4. Submit",
        "  ↑/↓ to navigate · enter to confirm · esc to cancel",
    )),
    ("multi-select unnumbered checkboxes", "question", menu_screen(
        2,
        "  Ask · Topics",
        "  Which notes should stay?",
        "  ❯ [ ] Shed",
        "    [x] Gate",
        "    Type something else",
        "",
        "    Submit",
        "  ↑/↓ to navigate · space to toggle · esc to cancel",
    )),
    ("two questions first page", "question", menu_screen(
        2,
        "  Ask  Note   Cover   Submit",
        "  Which note should come first?",
        "  ❯ 1. Shed",
        "       About the shed",
        "    2. Gate",
        "       About the gate",
        "    3. Type something else",
        "  ↑/↓ to navigate · enter to select · esc to cancel",
    )),
    ("two questions submit page", "question", menu_screen(
        2,
        "  Ask  Note   Cover   Submit",
        "",
        "  Review your answers",
        "  • Which note should come first? → Shed",
        "  • Which cover should come first? → Moss",
        "",
        "  Ready to submit your answers?",
        "  ❯ 1. Submit answers",
        "    2. Cancel",
        "  enter to select · esc to cancel",
    )),
    ("plan approval", "plan", menu_screen(
        0,
        "Would you like to proceed?",
        "❯ 1. Yes, and use auto mode",
        "  2. Yes, manually approve edits",
        "  3. Tell Claude what to change",
        "     shift+tab to approve with this feedback",
        "ctrl+g to edit in Vim · ~/.claude/plans/note.md · esc to cancel",
    )),
)


class ClaudeMenuBlockTests(ClaudeGateFixture, unittest.TestCase):
    def test_menu_blocks_send_until_closed(self):
        self.enterContext(patch.dict(os.environ, {FOLDER_VARIABLE: str(self.root / "owner")}))
        path = OwnFiles().keep(secrets.token_hex(16), "note.md", b"# Moss\n")
        with_file = "Keep the note\n\n" + reference(path, "claude")
        for name, kind, screen in MENUS:
            with self.subTest(name):
                self.start_turn()
                self.terminal.rows, self.terminal.cursor = screen
                status = self.gate.status()
                self.assertFalse(status["ready"])
                self.assertEqual(status.get("menu"), kind)
                for message in ("Keep the note", with_file):
                    self.assertFalse(self.send(message))
                reply = self.gate.send_pictures(
                    {"type": "send_pictures", "text": "See the sketch", "transcript": self.identity(),
                     "owner_generation": self.gate.generation, "submission": secrets.token_hex(16)},
                    os.geteuid(), batch(1),
                )
                self.assertEqual(reply, {"state": "unsent", "reason": kind})
                self.assertEqual((self.terminal.pasted, self.terminal.entered), ([], []))
                self.assertTrue(status["controls"]["stop"])
                self.terminal.rows = self.terminal.cursor = None
                self.terminal.above_line = ("Allowed by PermissionRequest hook" if kind == "question"
                                            else "Denied by PermissionRequest hook")
                self.assertTrue(self.send(with_file))
                self.assertEqual(self.terminal.entered, [with_file])
                self.terminal.pasted.clear()
                self.terminal.entered.clear()

    def test_menu_opening_between_look_and_key(self):
        for name, _, screen in MENUS:
            for key in ("before_paste", "before_enter"):
                with self.subTest(menu=name, key=key):
                    def open_menu():
                        self.terminal.rows, self.terminal.cursor = screen

                    setattr(self.terminal, key, open_menu)
                    if key == "before_paste":
                        self.assertFalse(self.send("Keep the note"))
                        self.assertEqual(self.terminal.pasted, [])
                    else:
                        with self.assertRaises(DeliveryUnconfirmed):
                            self.send("Keep the note")
                        self.assertEqual(self.terminal.pasted, ["Keep the note"])
                    self.assertEqual(self.terminal.entered, [])
                    self.terminal.pasted.clear()
                    self.terminal.rows = self.terminal.cursor = None
                    setattr(self.terminal, key, None)

    def test_long_reply_quoting_a_menu_does_not_block_busy_send(self):
        for name, _, (menu_rows, _) in MENUS:
            with self.subTest(name):
                rows = ["Rivet quoted a menu." for _ in range(30)]
                rows += [*menu_rows, "", "✶ Pondering… (esc to interrupt)", WIDE, "❯ ", WIDE, "? for shortcuts"]
                self.terminal.rows, self.terminal.cursor = rows, (2, len(rows) - 3)
                self.assertTrue(self.send(name))
                self.assertEqual(self.terminal.entered[-1], name)


class ClaudeMenuFileTests(file_delivery.Case):
    def test_a_file_that_meets_a_menu_can_go_after_it_closes(self):
        fixture, _ = self.gate()
        session, pane = self.session(fixture), fixture.terminal
        for name, screen in ((name, screen) for name, _, screen in (MENUS[0], MENUS[-1])):
            with self.subTest(name):
                def open_menu():
                    pane.rows, pane.cursor = screen

                record, generation = self.save(), session.read()["generation"]
                # The menu opens after the snapshot and the last look.
                pane.before_paste = open_menu
                self.assertEqual(self.send(session, record, generation=generation),
                                 {"state": "unsent", "reason": "picture_later"})
                self.assertEqual((pane.pasted, pane.entered), ([], []))
                pane.before_paste = pane.rows = pane.cursor = None
                # The same upload, with a new submission.
                self.assertEqual(self.send(session, record, generation=generation), {"state": "sent"})
                self.assertEqual(len(pane.entered), 1)
                pane.pasted.clear()
                pane.entered.clear()
        # Another refusal is no reason to wait.
        with patch.object(session.adapter, "send", side_effect=MessageError("The terminal has a draft.")):
            self.assertEqual(self.send(session, self.save()), {"state": "unsent"})


class ClaudeMenuWakeTests(PaneCase):
    def test_wake_waits_for_each_menu_to_close(self):
        original = self.pane.screen
        for name, _, (rows, cursor) in MENUS:
            with self.subTest(name):
                def values():
                    return {**original_values(), "cursor_x": cursor[0], "cursor_y": cursor[1]}

                original_values = self.pane.values
                self.pane.screen = lambda: rows
                self.pane.values = values
                self.assertEqual(self.wake().result, "refused")
                self.assertEqual(paste_turn(self.gate, self.stamp.take, self.stamp.give_back).result, "refused")
                self.assert_nothing_typed()
                self.pane.values = original_values
        self.pane.screen = original
        self.assertEqual(self.wake().result, "accepted")
