"""The Claude composer, claim, and receipt tests of test_picture_delivery.py."""

import contextlib
import json
import os
import sys
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import test_claude_terminal as terminal
from picture_delivery_rig import PNG, DeliveryRig, batch, value
from test_picture_delivery import Box, SIGNS, prompt
from parlor_room import pictures
from parlor_room.sessions import Session
from parlor_room.terminal_gate import DeliveryUnconfirmed
from parlor_room.terminal_readiness import cells, picture_box, shows
from parlor_room.transcript import picture_prompt


class SleepClock:
    """Stands in for the `time` module of the gate. Only a sleep of the gate moves it, so a slow machine uses up no wait."""
    time = staticmethod(time.time)

    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class LatePicture(Box):
    def __init__(self, gate, clock, delay):
        super().__init__(gate, mode="never")
        self.clock, self.delay = clock, delay
        self.sign_at = None

    def call(self, command, *args, **kwargs):
        paths = len(self.paths)
        result = super().call(command, *args, **kwargs)
        if len(self.paths) > paths:
            self.sent.pop()
            if self.delay is not None:
                self.sign_at = self.clock.monotonic() + self.delay
        if command == "if-shell" and result == b"cleared":
            self.sent = []
        if command == "if-shell" and result == b"sent" and self.entered[-1] == "Moss":
            self.record("Moss")
        return result

    def values(self):
        if self.sign_at is not None and self.clock.monotonic() >= self.sign_at:
            self.sign_at = None
            self.draft += f"[Image #{self.counted}]"
            self.sent.append(self.paths[-1])
        return super().values()


class RedrawingBox(Box):
    def __init__(self, gate, draft, looks, timeout, dialog, clock):
        super().__init__(gate, draft=draft)
        self.clock = clock
        self.old_cursor_reads = looks * 2
        self.dialog_on_paste = dialog
        self.redraw_duration = 0.25 if timeout else 0
        self.redraw_until = 0

    def call(self, command, *args, **kwargs):
        result = super().call(command, *args, **kwargs)
        if command == "if-shell" and "paste-buffer" in args[4]:
            self.redraw_until = self.clock.monotonic() + self.redraw_duration
        return result

    def values(self):
        values = super().values()
        if self.paths and (self.old_cursor_reads or self.clock.monotonic() < self.redraw_until):
            values["cursor_x"] = 2
        return values

    def marker(self):
        marker = super().marker()
        if self.paths and self.old_cursor_reads:
            self.old_cursor_reads -= 1
        return marker

    def screen(self):
        rows = super().screen()
        if self.paths and self.old_cursor_reads and self.dialog_on_paste:
            rows[-1] = "Do you want to proceed?"
        return rows


class LateCursor(Box):
    """After each new text the first `reads` of the cursor give the old place. An odd number ends inside a look.
    With `other` the cursor stands on another prompt for that time."""

    def __init__(self, gate, draft, reads, other):
        super().__init__(gate, draft=draft)
        self.reads, self.other = reads, other
        self.left, self.seen, self.place = 0, draft, None

    def values(self):
        values = super().values()
        if self.draft != self.seen:
            self.seen, self.left = self.draft, self.reads
        if self.left:
            self.left -= 1
            x, y = (0, len(super().screen()) - 1) if self.other else self.place
            return dict(values, cursor_x=x, cursor_y=y)
        self.place = values["cursor_x"], values["cursor_y"]
        return values

    def screen(self):
        rows = super().screen()
        if self.left and self.other:
            rows[-1] = "❯ 1. Kite"
        return rows


class BoxAndReceiptDelivery(DeliveryRig):
    def claude(self, endpoint=None, name="rivet"):
        return Session({"id": name, "label": "Rivet", "provider": "claude", "transcript": str(self.transcript),
                        "send": bool(endpoint), "input_uid": os.geteuid(), "input_socket": str(endpoint)}, self.store)

    def gate(self, mode="", draft=""):
        fixture = terminal.ClaudeGateTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        gate = fixture.gate
        gate.transcript = self.transcript
        box = Box(gate, mode, draft)
        gate.call = box.call
        return gate, box

    @unittest.skipUnless(os.getuid(), "unprivileged gate")
    def test_box(self):
        draft = "Kite\nPebble"
        sign = "[Image #1]"
        for mode, initial, count, text, keys, state, end in (
                ("one", "", 1, "Moss", "path text enter", "delivered", ""),
                ("four", draft, 4, "Moss", "save path path path path text enter", "delivered", draft),
                ("only", "", 1, "", "path enter", "delivered", ""),
                ("aside", "", 1, "", "", "unsent", ""),
                ("stuck", draft, 1, "", "save", "unsent", draft),
                ("delay", "", 1, "", "path enter", "delivered", ""),
                ("double", "", 1, "", "path", "unsent", sign + "[Image #2]"),
                # Claude Code numbers the pictures of its whole session, so a number that this message did not reach
                # is still the sign of its picture, and the box holds nothing else.
                ("wrong", "", 1, "", "path enter", "delivered", ""),
                ("edit", draft, 1, "", "save path", "unsent", sign + "Kite"),
                ("cancel", draft, 1, "", "save path clear save", "unsent", draft),
                ("ended", "", 1, "", "path", "unsent", sign),
                ("off", "", 1, "", "path", "unsent", sign),
                ("ended after", draft, 1, "", "save path enter", "unsure", draft),
                ("off after", "", 1, "", "path enter", "unsure", "")):
            with self.subTest(mode):
                gate, box = self.gate(mode, initial)
                records = batch(count)
                answer = self.send(gate, records, text)
                self.assertEqual((box.keys, answer["state"], box.draft, box.off), (keys.split(), state, end, False))
                if "enter" in keys:
                    shown = SIGNS.get(mode) or "".join(f"[Image #{n + 1}]" for n in range(count))
                    self.assertEqual(box.entered, [shown + text])
                self.assertEqual([Path(path).stem for path in box.paths], [r["id"] for r, _ in records[:len(box.paths)]])
                if mode == "edit":
                    self.assertTrue(answer["aside"])
                    self.assertEqual(box.aside, draft)
                if mode in ("double", "edit", "off", "ended"):
                    self.assertEqual(answer.get("reason", ""), "" if mode == "ended" else "attached")

    @unittest.skipUnless(os.getuid(), "unprivileged gate")
    def test_text_after_pictures(self):
        for mode, count, text, entered in (
                ("one", 1, "What color?", "[Image #1]What color?"),
                ("gap", 1, "What color?", "[Image #1] What color?"),
                ("gap", 2, "Colors? Two words.", "[Image #1] [Image #2] Colors? Two words."),
                ("gap", 1, "One\nTwo\nThree", "[Image #1] One\nTwo\nThree"),
                ("folded", 1, "One\nTwo\nThree\nFour\nFive", "[Image #1] [Pasted text #2 +4 lines]"),
                ("folded", 1, "Moss" * 250, "[Image #1] [Pasted text #2]"),
                ("folded", 1, "Moss" * 250 + "\nKite", "[Image #1] [Pasted text #2 +1 line]"),
                ("gap", 1, "What color? ", "[Image #1] What color? ")):
            with self.subTest(mode=mode, count=count, entered=entered):
                gate, box = self.gate(mode)
                self.assertEqual(self.send(gate, batch(count), text)["state"], "delivered")
                self.assertEqual(box.entered, [entered])

    @unittest.skipUnless(os.getuid(), "unprivileged gate")
    def test_failed_text_after_pictures(self):
        for mode, initial, text, clears, end, reason in (
                ("white space", "", "One two", 1, "", ""),
                ("white space", "Draft", "One two", 1, "Draft", ""),
                ("foreign", "", "One two", 0, "[Image #1]One two Kite", "attached"),
                ("rows", "", "One two\nThree\nFour", 5, "", ""),
                ("cannot clear", "", "One two", 1, "[Image #1]One  two", "attached")):
            with self.subTest(mode=mode, initial=initial):
                gate, box = self.gate(mode, initial)
                answer = self.send(gate, batch(), text)
                self.assertEqual(answer["state"], "unsent")
                self.assertEqual(answer.get("reason", ""), reason)
                self.assertEqual((box.entered, box.keys.count("clear"), box.draft), ([], clears, end))
                self.assertEqual(box.aside, "")

    @unittest.skipUnless(os.getuid(), "unprivileged gate")
    def test_a_picture_after_another_picture_of_the_session(self):
        """Claude Code counts the pictures of its whole session, so the sign of a picture takes the number that comes
        after the number the box shows before it, in every message and every picture of one message. The gate takes that
        number, and the box still holds what we typed and nothing else."""
        for name, before, mode, count, counted, draft, text, keys, entered, state, reason, end in (
                # `before` sends one picture with the text "Moss" first, so that the session counts it. A folded
                # paste in the box shares the counter of the pictures, so its number stands before the next one.
                ("a second message", True, "", 1, 0, "", "Kite", "path text enter path text enter",
                 ["[Image #1]Moss", "[Image #2]Kite"], "delivered", "", ""),
                ("a folded paste before", False, "", 1, 1, "[Pasted text #1]", "Kite", "save path text enter",
                 ["[Image #2]Kite"], "delivered", "", "[Pasted text #1]"),
                # One message names two pictures, and the session has already counted two: every picture of the
                # message is pasted, in order, and each takes the number after the one before it.
                ("two pictures of one message", False, "", 2, 2, "", "Kite", "path path text enter",
                 ["[Image #3][Image #4]Kite"], "delivered", "", ""),
                # The second paste shows the number that the first paste already showed, so the box holds one sign
                # twice and is not what two pictures look like: the send does not go out, and the signs are cleared.
                ("a sign that the terminal shows twice", False, "repeat", 2, 1, "", "Kite", "path path clear",
                 [], "unsent", "", ""),
                ("a number that the session showed", False, "same", 1, 1, "[Pasted text #1]", "Kite",
                 "save path clear save", [], "unsent", "", "[Pasted text #1]"),
                ("a sign that a later step leaves", True, "cancel", 1, 0, "", "Kite", "path text enter path text clear",
                 ["[Image #1]Moss"], "unsent", "", "")):
            with self.subTest(name):
                gate, box = self.gate()
                box.counted, box.draft = counted, draft
                if before:
                    self.assertEqual(self.send(gate, batch(), "Moss")["state"], "delivered")
                box.mode = mode
                answer = self.send(gate, batch(count), text)
                self.assertEqual((answer["state"], answer.get("reason", ""), box.keys, box.entered, box.draft, box.off),
                                 (state, reason, keys.split(), entered, end, False))

    @unittest.skipUnless(os.getuid(), "unprivileged gate")
    def test_a_picture_the_send_cannot_read_back_is_not_pasted(self):
        """The send reads every picture it names back from the owner's place before it pastes it, so a file that is
        gone, or that is no longer the picture the request took, stops the send and leaves nothing in the box."""
        for what, change in (("gone", lambda path: path.unlink()),
                             ("altered", lambda path: path.write_bytes(b"not the picture"))):
            with self.subTest(what):
                gate, box = self.gate()
                records = batch()
                name = f"{records[0][0]['id']}.png"
                box.once = lambda: change(next(iter(self.root.rglob(name))))
                self.assertEqual((self.send(gate, records, "Kite"), box.keys, box.draft),
                                 ({"state": "unsent"}, [], ""))

    @unittest.skipUnless(os.getuid(), "unprivileged gate")
    def test_a_slow_picture(self):
        folded = "[Pasted text #47]"
        cases = (
            (3, "", None, "", "delivered", "", ["[Image #48]"], ""),
            (6, "", None, "", "unsent", "", [], ""),
            (9, "", "text", "", "unsent", "attached", ["Moss"], ""),
            (9, folded, "picture", "", "unsent", "attached", ["[Image #49]"], folded),
            (9, "", "text", "[Image #48]x", "unsent", "attached", [], "[Image #48]x"),
            (9, "", "text", "[Image\n #48]", "unsent", "attached", [], "[Image\n #48]"),
            (9, "", "picture", "[Image #48][Image #49]", "unsent", "attached", [], "[Image #48][Image #49]"),
            (9, folded, "picture", "[Image #46]", "unsent", "attached", [], "[Image #46]"),
            (None, folded, None, "", "unsent", "attached", [], ""),
        )
        for delay, initial, next_send, draft, state, reason, entered, end in cases:
            with self.subTest(delay=delay, next_send=next_send, draft=draft):
                gate, _ = self.gate()
                clock = SleepClock()
                box = LatePicture(gate, clock, delay)
                box.counted, box.draft = 47, initial
                gate.call = box.call
                with (patch("parlor_room.claude_terminal_parts.time", clock),
                      patch("parlor_room.claude_terminal.time", clock),
                      patch("parlor_room.terminal_gate.time", clock)):
                    answer = self.send(gate, batch(), "")
                    self.assertEqual((answer["state"], answer.get("reason", "")), (state, reason))
                    if next_send:
                        self.assertEqual((box.draft, box.entered), ("", []))
                        clock.sleep(1.1)
                        box.values()
                        self.assertEqual(box.draft, "[Image #48]")
                        if draft:
                            box.draft = draft
                        box.delay = 0
                        before = list(box.keys)
                        if next_send == "picture":
                            arrived = self.send(gate, batch(), "")["state"] == "delivered"
                        else:
                            info = gate.transcript.stat()
                            arrived = gate.send({"type": "send", "text": "Moss",
                                                 "owner_generation": gate.generation,
                                                 "transcript": f"{info.st_dev}:{info.st_ino}"}, gate.caller_uid)
                        self.assertEqual(arrived, not draft)
                        if draft:
                            self.assertEqual(box.keys, before)
                    if delay is None:
                        self.assertEqual(box.aside, initial)
                    self.assertEqual((box.entered, box.draft, box.off), (entered, end, False))

    @unittest.skipUnless(os.getuid(), "unprivileged gate")
    def test_text_paste_without_a_reply_is_unconfirmed(self):
        gate, _ = self.gate()
        clock = SleepClock()
        box = LatePicture(gate, clock, 9)

        def call(command, *args, **kwargs):
            result = box.call(command, *args, **kwargs)
            if result == b"pasted" and box.text == "Moss":
                raise TimeoutError
            return result

        gate.call = call
        with (patch("parlor_room.claude_terminal_parts.time", clock),
              patch("parlor_room.claude_terminal.time", clock), patch("parlor_room.terminal_gate.time", clock)):
            self.assertEqual(self.send(gate, batch(), "").get("reason"), "attached")
            clock.sleep(1.1)
            info = gate.transcript.stat()
            with self.assertRaises(DeliveryUnconfirmed):
                gate.send({"type": "send", "text": "Moss", "owner_generation": gate.generation,
                           "transcript": f"{info.st_dev}:{info.st_ino}"}, gate.caller_uid)
            self.assertEqual((box.draft, box.keys), ("Moss", ["path", "clear", "text"]))

    @unittest.skipUnless(os.getuid(), "unprivileged gate")
    def test_a_slow_picture_after_another_or_in_a_moving_pane(self):
        for count, delay, moves, keys, reason in (
                (2, None, [], "path path clear", "attached"), (2, 6, [], "path path clear clear", ""),
                (1, 5.1, [5.01, 5.02], "path clear", ""),
                (1, 7.9, [], "path", "attached"), (1, 9, [1, 2], "path", "attached")):
            with self.subTest(count=count, delay=delay):
                gate, _ = self.gate()
                clock, moves = SleepClock(), list(moves)
                box = LatePicture(gate, clock, 0 if count == 2 else delay)
                values = box.values
                box.values = lambda: dict(values(), history_size=len(moves))

                def call(command, *args, **kwargs):
                    if box.paths:
                        box.delay = delay
                    if command == "capture-pane" and moves and clock.now >= moves[0]:
                        moves.pop(0)
                        if delay == 5.1 and not moves:
                            clock.sleep(0.1)
                    if delay == 7.9 and command == "if-shell" and "select-pane -d" in args[4]:
                        clock.sleep(0.2)  # The terminal answers after the deadline.
                    return box.call(command, *args, **kwargs)

                gate.call = call
                with (patch("parlor_room.claude_terminal_parts.time", clock),
                      patch("parlor_room.claude_terminal.time", clock), patch("parlor_room.terminal_gate.time", clock)):
                    answer = self.send(gate, batch(count), "")
                    self.assertEqual((answer.get("reason", ""), box.keys), (reason, keys.split()))
                    clock.sleep(1.1)
                    delay = 0
                    self.assertEqual(self.send(gate, batch(), "")["state"], "delivered")

    @unittest.skipUnless(os.getuid(), "unprivileged gate")
    def test_a_later_picture_is_left_as_a_draft(self):
        for delay in (0, 11):
            with self.subTest(delay=delay):
                gate, _ = self.gate()
                clock = SleepClock()
                box = LatePicture(gate, clock, None)
                gate.call = box.call
                with (patch("parlor_room.claude_terminal_parts.time", clock),
                      patch("parlor_room.claude_terminal.time", clock),
                      patch("parlor_room.terminal_gate.time", clock)):
                    self.assertEqual(self.send(gate, batch(), "").get("reason"), "attached")
                    clock.sleep(delay)
                    if delay:
                        # The composer is empty, and the next message is cancelled before Enter.
                        box.mode = "cancel"
                        box.delay = 0
                        self.assertEqual(self.send(gate, batch(), "")["state"], "unsent")
                    else:
                        box.delay = 0
                        self.assertEqual(self.send(gate, batch(), "")["state"], "delivered")
                    box.draft = f"[Image #{box.counted + 1}]"
                    before = box.draft, list(box.keys)
                    self.assertEqual(self.send(gate, batch(), "")["state"], "unsent")
                    self.assertEqual((box.draft, box.keys), before)

    @unittest.skipUnless(os.getuid(), "unprivileged gate")
    def test_picture_composer_redraw(self):
        for looks, timeout, dialog, state, keys in (
                (1, False, False, "delivered", "save path enter"),
                (4, False, False, "delivered", "save path enter"),
                (0, True, False, "unsent", "save path clear save"),
                (4, False, True, "unsent", "save path")):
            with self.subTest(looks=looks, timeout=timeout, dialog=dialog):
                gate, _ = self.gate()
                clock = SleepClock()
                box = RedrawingBox(gate, "Kite", looks, timeout, dialog, clock)
                gate.call = box.call
                with (patch("parlor_room.claude_terminal_parts.SIGN_WAIT", 0.15),
                      patch("parlor_room.claude_terminal_parts.time", clock),
                      patch("parlor_room.claude_terminal.time", clock), patch("parlor_room.terminal_gate.time", clock)):
                    answer = self.send(gate, batch(), "")
                self.assertEqual((answer["state"], box.keys, box.off), (state, keys.split(), False))
                if not dialog:
                    self.assertEqual((box.draft, box.aside), ("Kite", ""))

    @unittest.skipUnless(os.getuid(), "unprivileged gate")
    def test_picture_without_text_is_sent_after_history_settles(self):
        class ChangingHistory(Box):
            history = 0

            def screen(self):
                if self.paths:
                    self.history = 1
                return super().screen()

            def values(self):
                return dict(super().values(), history_size=self.history)

        gate, _ = self.gate()
        box = ChangingHistory(gate)
        gate.call = box.call
        answer = self.send(gate, batch(), "")
        self.assertEqual((answer["state"], box.entered, box.draft, box.off), ("delivered", ["[Image #1]"], "", False))

    @unittest.skipUnless(os.getuid(), "unprivileged gate")
    def test_a_cursor_on_an_old_row_or_moving_inside_a_look(self):
        for name, draft, text, reads, other, entered in (
                ("text of three rows", "", "One\ncompacting\nThree", 2, False, ["[Image #1]One\ncompacting\nThree"]),
                ("draft of two rows goes away", "Kite\nPebble", "", 2, False, ["[Image #1]"]),
                ("moves inside the first look", "", "Moss", 1, False, ["[Image #1]Moss"]),
                ("moves inside the second look", "", "Moss", 3, False, ["[Image #1]Moss"]),
                ("another prompt", "", "", 2, True, [])):
            with self.subTest(name):
                gate, _ = self.gate()
                box = LateCursor(gate, draft, reads, other)
                gate.call = box.call
                answer = self.send(gate, batch(), text)
                self.assertEqual((answer["state"], box.entered, box.draft, box.off),
                                 ("delivered" if entered else "unsent", entered, draft, False))

    def test_box_as_claude_draws_it(self):
        rule = "─" * 12
        for rows, x, wanted in ((["❯\u00a0[Image #1] Moss and", "  Kite"], 6, "[Image #1] Moss and Kite"),
                                (["❯\u00a0Moss", "", "  Kite"], 6, "Moss\n\nKite"),
                                (["❯\u00a0Moss", ""], 2, "Moss\n"),
                                (["❯\u00a0Moss", ""], 3, "Moss\n "),
                                (["❯\u00a0Moss"], 7, "Moss "),
                                (["❯\u00a0Moss", "  Kite"], 7, "Moss\nKite "),
                                (["❯\u00a0Moss 👍"], 9, "Moss 👍")):
            box = picture_box([rule, *rows, rule], x, len(rows))
            self.assertTrue(shows(box, wanted))
            if wanted.endswith(("\n", " ")):
                self.assertTrue(box.endswith(wanted[-1]))

    def test_the_top_line_with_a_name(self):
        """Claude Code 2.1.358 draws one rule character after the session name."""
        rule = "─" * 12
        named = "───── Moss ─"
        long_top = "─── Moss who sorts the notes for a long while ─"
        long_rule = "─" * cells(long_top)
        dash = "  ──────────"
        cases = (
            ("no name", rule, ["❯\u00a0Moss"], rule, 6, "Moss"),
            ("one trailing rule character", named, ["❯\u00a0Moss"], rule, 6, "Moss"),
            ("long name", long_top, ["❯\u00a0Moss"], long_rule, 6, "Moss"),
            ("multiline draft", named, ["❯\u00a0Moss", "  Kite", "  Pebble"], rule, 8,
             "Moss\nKite\nPebble"),
            ("draft with dashes", named, ["❯\u00a0Moss", dash, "  Kite"], rule, 6,
             "Moss\n──────────\nKite"),
            ("cursor on dashes", named, ["❯\u00a0Moss", dash], rule, 12, "Moss\n──────────"),
            ("narrow divider", "──── Moss ─", ["❯\u00a0Moss"], rule, 6, None),
            ("indented divider", " ───────────", ["❯\u00a0Moss"], rule, 6, None),
        )
        for name, top, draft, bottom, x, wanted in cases:
            with self.subTest(name):
                self.assertEqual(picture_box([top, *draft, bottom, "Ready"], x, len(draft)), wanted)

    @unittest.skipUnless(os.getuid(), "unprivileged gate")
    def test_a_picture_reaches_a_session_with_a_name(self):
        cases = (
            ("Moss", "", ["path", "enter"], "[Image #1]"),
            ("Moss", "Kite", ["path", "text", "enter"], "[Image #1]Kite"),
            ("Moss who sorts the notes for a long while", "", ["path", "enter"], "[Image #1]"),
            ("Moss compacting notes", "", ["path", "enter"], "[Image #1]"),
            ("Moss stashed notes", "", ["path", "enter"], "[Image #1]"),
        )
        for title, text, keys, entered in cases:
            with self.subTest(title=title):
                gate, box = self.gate()
                box.title = title
                answer = self.send(gate, batch(), text)
                self.assertEqual((answer["state"], box.keys, box.entered), ("delivered", keys, [entered]))

    @unittest.skipUnless(os.getuid(), "unprivileged gate")
    def test_a_composer_with_no_top_line(self):
        fixture = terminal.ClaudeGateTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        gate = fixture.gate
        gate.transcript = self.transcript

        class NoTop(Box):
            def screen(self):
                return ["> ", "────", "Ready"]

            def values(self):
                return {**Box.values(self), "cursor_x": 2, "cursor_y": 0}

        box = NoTop(gate)
        gate.call = box.call
        answer = self.send(gate, batch())
        self.assertEqual((answer["state"], box.keys), ("unsent", []))

    def test_picture_prompt_with_folded_text(self):
        wrapper = '<pasted_content id="fa08">\nOne\nTwo\n</pasted_content id="fa08">'
        self.assertEqual(picture_prompt(prompt(["path"], "\n\n" + wrapper + "\n")[0])[0], "One\nTwo")
        self.assertEqual(picture_prompt(prompt(["path"], wrapper + "\n\n")[0])[0], "One\nTwo\n\n")

    def test_claim_before_first_input_and_concurrent_repeat(self):
        calls = []
        submission, records = value(), batch()
        barrier = threading.Barrier(2)

        def submit():
            barrier.wait(timeout=2)
            pictures.attempt(submission, records, lambda a: calls.append(a))

        def submit_in_worker():
            with contextlib.suppress(threading.BrokenBarrierError):
                submit()

        worker = threading.Thread(target=submit_in_worker, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 2)
        self.addCleanup(barrier.abort)
        submit()
        worker.join(2)
        self.assertEqual(len(calls), 1)

        # A crash after both claims but before the first key leaves both records uncertain.
        submission = value()
        picture = self.store.save("rivet", "kite", value(), PNG, "image/png")
        ids = [picture["id"]]
        self.store.begin(submission, "rivet", "kite", ids, "")
        with self.assertRaises(SystemExit):
            pictures.attempt(submission, [(picture, PNG)], lambda a: sys.exit())
        after = pictures.Pictures(self.root).begin(submission, "rivet", "kite", ids, "")
        self.assertEqual((after.started, after.state), (False, "unsure"))
        self.assertEqual(pictures.attempt(submission, [(picture, PNG)], lambda a: self.fail())["state"], "unsure")

    def test_unwritable_claim(self):
        self.owner.touch()
        answer = pictures.attempt(value(), batch(), lambda a: self.fail())
        self.assertEqual(answer["state"], "unsent")

    def test_terminal_paste_foreign_name_and_old_time_do_not_bind(self):
        session = self.claude()
        rows = []
        for name in ("moss", "rivet"):
            picture = self.store.save(name, "kite", value(), PNG, "image/png")
            submission = self.store.begin(value(), name, "kite", [picture["id"]], "")
            self.store.end(submission.id, "unsure")
            data = prompt([picture["id"] + ".png"], "")
            if name == "rivet":
                data[0]["timestamp"] = datetime.fromtimestamp(1, timezone.utc).isoformat()
            rows.extend(data)
        rows.extend(prompt(["Pebble.png"], ""))
        self.transcript.write_text("".join(json.dumps(row) + "\n" for row in rows))
        snap = session.read()
        self.assertEqual([event["kind"] for event in snap["events"]], ["notice"] * 3)
        self.assertFalse(any("pictures" in event for event in snap["events"]))
        self.assertEqual([row["state"] for row in snap["submissions"]], ["unsure"])

    def test_late_receipts(self):
        for order in ((0, 1), (1, 0)):
            with self.subTest(order):
                session = self.claude()
                ids = [self.store.save("rivet", "kite", value(), PNG, "image/png")["id"] for _ in range(2)]
                first = self.store.begin(value(), "rivet", "kite", ids, "Moss")
                self.store.end(first.id, "unsure")
                second = self.store.begin(value(), "rivet", "kite", ids, "Moss", first.id)
                self.store.end(second.id, "unsure")
                pairs = (first, second)
                self.transcript.write_text("")
                for n, group in enumerate((ids[::-1], [value()], pairs[order[0]].pictures, pairs[order[1]].pictures)):
                    with self.transcript.open("a") as out:
                        for row in prompt([f"{item}.png" for item in group], "Moss", queued=n == 2):
                            print(json.dumps(row), file=out)
                    snap = session.read()
                    statuses = {row["id"]: row for row in snap["submissions"]}
                    arrived = order[:max(n - 1, 0)]
                    sent = {i for i, pair in enumerate(pairs) if statuses[pair.id]["state"] == "delivered"}
                    self.assertEqual(sent, set(arrived))
                    attached = {e["message_id"]: [r["id"] for r in e["pictures"]]
                                for e in snap["events"] if "pictures" in e}
                    self.assertEqual(attached, {statuses[pairs[i].id]["message_id"]: list(pairs[i].pictures)
                                                for i in arrived})
                    for i in set(order) - sent:
                        self.assertEqual(statuses[pairs[i].id]["picture_ids"], pairs[i].pictures)
                    self.assertNotIn(".png", json.dumps(snap))

    def test_a_text_with_a_space_at_its_ends_is_still_confirmed(self):
        """The provider can keep the text of a message without the space or the line end around it. A receipt that holds
        that text confirms the send, also when a user sent the text with those ends."""
        for name, text, kept, own, state in (
                ("no space at all", "Moss", "Moss", True, "delivered"),
                ("a space at the front", " Moss", "Moss", True, "delivered"),
                ("a space at the end", "Moss ", "Moss", True, "delivered"),
                ("a space at both ends", " Moss ", "Moss", True, "delivered"),
                ("a line end at both ends", "\nMoss\n", "Moss", True, "delivered"),
                ("the provider kept the ends", " Moss ", " Moss ", True, "delivered"),
                ("another text", " Moss ", "Kite", True, "unsure"),
                ("the names of another send", " Moss ", "Moss", False, "unsure")):
            with self.subTest(name):
                picture = self.store.save("rivet", "kite", value(), PNG, "image/png")["id"]
                submission = value()
                self.store.begin(submission, "rivet", "kite", [picture], text)
                self.store.end(submission, "unsure")
                message = value()
                proof = {"names": [f"{picture}.png"] if own else [f"{value()}.png"],
                         "hash": pictures.digest(kept), "time": time.time()}
                self.store.reconcile("rivet", {message: proof})
                row = {entry["id"]: entry for entry in self.store.visible("rivet", [])[0]}[submission]
                self.assertEqual((row["state"], row["message_id"]),
                                 (state, message if state == "delivered" else None))

    def test_a_row_of_an_earlier_release_is_still_confirmed(self):
        """A file that an earlier release wrote has one hash of the text only, and its rows keep no second one. The
        first transaction of a new server adds the column, so such a row is still confirmed by the text as it was sent,
        a repeat of that send is still the same send, and a receipt with no hash at all confirms nothing."""
        picture = self.store.save("rivet", "kite", value(), PNG, "image/png")["id"]
        submission = value()
        self.store.begin(submission, "rivet", "kite", [picture], " Moss ")
        self.store.end(submission, "unsure")
        with contextlib.closing(self.store.database.connect()) as connection:
            connection.execute("ALTER TABLE submissions DROP COLUMN strip_hash")
        again = pictures.Pictures(self.root)  # a second server on the same file
        # The row has no second hash, and still the same press is the one send: no conflict.
        repeat = again.begin(submission, "rivet", "kite", [picture], " Moss ")
        self.assertEqual((repeat.started, repeat.state, repeat.pictures), (False, "unsure", (picture,)))
        names = [f"{picture}.png"]
        again.reconcile("rivet", {value(): {"names": names, "time": time.time()}})
        states = {entry["id"]: entry["state"] for entry in again.visible("rivet", [])[0]}
        self.assertEqual(states[submission], "unsure")
        message = value()
        again.reconcile("rivet", {message: {"names": names, "hash": pictures.digest(" Moss "), "time": time.time()}})
        row = {entry["id"]: entry for entry in again.visible("rivet", [])[0]}[submission]
        self.assertEqual((row["state"], row["message_id"]), ("delivered", message))
