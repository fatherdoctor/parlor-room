"""The Claude composer, claim, and receipt tests of test_picture_delivery.py."""

import contextlib
import json
import os
import sys
import threading
import time
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

import test_claude_terminal as terminal
from picture_delivery_rig import PNG, DeliveryRig, batch, value
from test_picture_delivery import Box, prompt
from parlor_room import files, pictures
from parlor_room.sessions import Session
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


class MovingPane:
    """Goes before a box of a provider. From the `nth` tmux command with the words `event` on, `calm` looks find the pane
    still, and in the next `looks` looks the history grows between the two reads of the pane. The text is right all the
    time, but for `foreign`, which somebody types at that command."""
    event, nth, calm, looks, foreign = "", 1, 0, 0, ""
    history, started = 0, False

    def call(self, command, *args, **kwargs):
        result = super().call(command, *args, **kwargs)
        if not self.started and self.event in " ".join((command, *args)):
            self.nth -= 1
            if not self.nth:
                self.started = True
                self.draft += self.foreign
        return result

    def values(self):
        return dict(super().values(), history_size=self.history)

    def screen(self):
        if self.started and self.calm:
            self.calm -= 1
        elif self.started and self.looks:
            self.looks -= 1
            self.history += 1
        return super().screen()


def check_moving_panes(test, build, entered):
    """The same table for each provider. `build` gives a gate and its `MovingPane`; `entered` is what Enter sends."""
    always = 10 ** 6
    for name, event, nth, calm, looks, foreign, keys, state, reason, waits in (
            ("after the picture", "paste-buffer", 1, 0, 2, "", "path text enter", "delivered", "", False),
            ("after the text", "paste-buffer", 2, 0, 2, "", "path text enter", "delivered", "", False),
            ("never still after the picture", "paste-buffer", 1, 0, always, "", "path", "unsent", "attached", True),
            ("never still after the text", "paste-buffer", 2, 0, always, "", "path text", "unsent", "attached", True),
            ("a text that is not ours", "paste-buffer", 2, 0, 2, " Kite", "path text", "unsent", "attached", False),
            # The looks before a key stay strict: one that moves is enough to send nothing.
            ("before the paste", "load-buffer", 1, 0, 1, "", "", "unsent", "", False),
            ("before Enter", "paste-buffer", 2, 1, 1, "", "path text clear", "unsent", "", False),
            ("before Enter, input off", "select-pane -d", 1, 0, 1, "", "path text clear", "unsent", "", False)):
        with test.subTest(name), contextlib.ExitStack() as stack:
            gate, box = build()
            box.event, box.nth, box.calm, box.looks, box.foreign = event, nth, calm, looks, foreign
            clock = SleepClock()
            for module in ("claude_terminal_parts", "claude_terminal", "gemini_terminal_parts", "terminal_gate"):
                stack.enter_context(patch(f"parlor_room.{module}.time", clock))
            answer = test.send(gate, batch(), "Moss")
            test.assertEqual((box.keys, answer["state"], answer.get("reason") or "", box.entered, box.off),
                             (keys.split(), state, reason, entered if state == "delivered" else [], False))
            test.assertTrue(box.started)
            # The time limit of one wait is 1.5 seconds.
            test.assertTrue(1.4 < clock.now < 2 if waits else clock.now < 1, clock.now)


class MovingBox(MovingPane, Box):
    """The box of Claude Code in a pane that moves."""


class BoxAndReceiptDelivery(DeliveryRig):
    @unittest.skipUnless(os.getuid(), "unprivileged gate")
    def test_a_pane_that_moves(self):
        always = 10 ** 6
        for name, event, nth, calm, looks, foreign, keys, state, reason, waits in (
                ("after the paste", "paste-buffer", 1, 0, 2, "", "text enter", "delivered", "", False),
                ("never still after the paste", "paste-buffer", 1, 0, always, "", "text", "unsent", "attached", True),
                ("a text that is not ours", "paste-buffer", 1, 0, 2, " Kite", "text", "unsent", "attached", False),
                ("before the paste", "load-buffer", 1, 0, 1, "", "", "unsent", "", False),
                ("before Enter", "paste-buffer", 1, 1, 1, "", "text clear", "unsent", "", False),
                ("before Enter, input off", "select-pane -d", 1, 0, 1, "", "text clear", "unsent", "", False)):
            with self.subTest(name), contextlib.ExitStack() as stack:
                gate, _ = self.gate()
                box = MovingBox(gate)
                gate.call = box.call
                box.event, box.nth, box.calm, box.looks, box.foreign = event, nth, calm, looks, foreign
                clock = SleepClock()
                for module in ("claude_terminal_parts", "claude_terminal", "terminal_gate"):
                    stack.enter_context(patch(f"parlor_room.{module}.time", clock))
                records = batch()
                expected = [files.references("Moss", [str(self.owner / f"{records[0][0]['id']}.png")], "claude")]
                answer = self.send(gate, records, "Moss")
                self.assertEqual((box.keys, answer["state"], answer.get("reason") or "", box.entered, box.off),
                                 (keys.split(), state, reason, expected if state == "delivered" else [], False))
                self.assertTrue(box.started)
                self.assertTrue(1.4 < clock.now < 2 if waits else clock.now < 1, clock.now)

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
        for mode, initial, count, text, keys, state, end in (
                ("one", "", 1, "Moss", "text enter", "delivered", ""),
                ("four", draft, 4, "Moss", "save text enter", "delivered", draft),
                ("only", "", 1, "", "text enter", "delivered", ""),
                ("aside", "", 1, "", "", "unsent", ""),
                ("stuck", draft, 1, "", "save", "unsent", draft),
                ("delay", "", 1, "", "text enter", "delivered", ""),
                ("never", draft, 1, "", "save text save", "unsent", draft),
                ("wrong", "", 1, "", "text enter", "delivered", ""),
                ("edit", draft, 1, "", "save text", "unsent", None),
                ("cancel", draft, 1, "", "save text clear save", "unsent", draft),
                ("ended", "", 1, "", "text", "unsent", None),
                ("off", "", 1, "", "text", "unsent", None),
                ("ended after", draft, 1, "", "save text enter", "unsure", draft),
                ("off after", "", 1, "", "text enter", "unsure", "")):
            with self.subTest(mode):
                gate, box = self.gate(mode, initial)
                records = batch(count)
                paths = [str(self.owner / f"{row['id']}.png") for row, _ in records]
                body = files.references(text, paths, "claude")
                expected_end = body + "Kite" if mode == "edit" else body if mode in ("ended", "off") else end
                answer = self.send(gate, records, text)
                self.assertEqual((box.keys, answer["state"], box.draft, box.off),
                                 (keys.split(), state, expected_end, False))
                if "enter" in keys:
                    shown = "[Pasted text #3]" if mode == "wrong" else body
                    self.assertEqual(box.entered, [shown])
                if box.paths:
                    self.assertEqual(box.paths, [f"{row['id']}.png" for row, _ in records])
                if mode == "edit":
                    self.assertTrue(answer["aside"])
                    self.assertEqual(box.aside, draft)
                if mode in ("edit", "off", "ended"):
                    self.assertEqual(answer.get("reason", ""), "" if mode == "ended" else "attached")

    @unittest.skipUnless(os.getuid(), "unprivileged gate")
    def test_text_after_pictures(self):
        for mode, count, text, folded in (
                ("one", 1, "What color?", None),
                ("one", 2, "Colors? Two words.", None),
                ("one", 1, "One\nTwo\nThree", None),
                ("one", 1, "What color? ", None),
                ("folded", 1, "", "[Pasted text #1]"),
                ("folded", 2, "", "[Pasted text #1 +2 lines]"),
                ("folded", 2, "Which shelf?", "[Pasted text #1 +4 lines]"),
                ("folded", 1, "One\nTwo\nThree\nFour\nFive", "[Pasted text #1 +6 lines]"),
                ("folded", 1, "Moss" * 250, "[Pasted text #1 +2 lines]"),
                ("folded", 1, "Moss" * 250 + "\nKite", "[Pasted text #1 +3 lines]")):
            with self.subTest(mode=mode, count=count, text=text[:20]):
                gate, box = self.gate(mode)
                records = batch(count)
                paths = [str(self.owner / f"{row['id']}.png") for row, _ in records]
                expected = folded or files.references(text, paths, "claude")
                self.assertEqual(self.send(gate, records, text)["state"], "delivered")
                self.assertEqual(box.entered, [expected])

    @unittest.skipUnless(os.getuid(), "unprivileged gate")
    def test_failed_text_after_pictures(self):
        for mode, initial, text, clears, end, reason in (
                ("white space", "", "One two", 1, "", ""),
                ("white space", "Draft", "One two", 1, "Draft", ""),
                ("foreign", "", "One two", 0, None, "attached"),
                ("rows", "", "One two\nThree", 6, "", ""),
                ("cannot clear", "", "One two", 1, None, "attached")):
            with self.subTest(mode=mode, initial=initial):
                gate, box = self.gate(mode, initial)
                records = batch()
                body = files.references(text, [str(self.owner / f"{records[0][0]['id']}.png")], "claude")
                expected_end = (body + " Kite" if mode == "foreign"
                                else body.replace("One two", "One  two", 1) if mode == "cannot clear" else end)
                answer = self.send(gate, records, text)
                self.assertEqual(answer["state"], "unsent")
                self.assertEqual(answer.get("reason", ""), reason)
                self.assertEqual((box.entered, box.keys.count("clear"), box.draft), ([], clears, expected_end))
                self.assertEqual(box.aside, "")

    @unittest.skipUnless(os.getuid(), "unprivileged gate")
    def test_a_picture_after_another_picture_of_the_session(self):
        """Claude Code counts folded pastes across the whole session, so each folded paste takes a number larger than
        any sign the box showed before it."""
        for name, before, mode, count, counted, draft, text, keys, entered, state, reason, end in (
                ("a second folded message", True, "folded", 2, 0, "", "Kite", "text enter text enter",
                 ["[Pasted text #1 +2 lines]", "[Pasted text #2 +4 lines]"], "delivered", "", ""),
                ("a folded paste before", False, "folded", 2, 1, "[Pasted text #1]", "Kite", "save text enter",
                 ["[Pasted text #2 +4 lines]"], "delivered", "", "[Pasted text #1]"),
                ("two pictures after two counted", False, "folded", 2, 2, "", "Kite", "text enter",
                 ["[Pasted text #3 +4 lines]"], "delivered", "", ""),
                ("a number that the session showed", False, "same", 1, 1, "[Pasted text #1]", "Kite",
                 "save text", [], "unsent", "attached", "[Pasted text #1 +2 lines]"),
                ("a send cancelled before Enter", True, "cancel", 1, 0, "", "Kite", "text enter text clear",
                 ["[Pasted text #1 +2 lines]"], "unsent", "", "")):
            with self.subTest(name):
                gate, box = self.gate()
                box.counted, box.draft = counted, draft
                if before:
                    box.mode = "folded"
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
    def test_a_sign_that_appears_after_the_wait_is_removed(self):
        gate, box = self.gate(draft="Kite")
        with patch("parlor_room.claude_terminal_parts.SIGN_WAIT", 0):
            self.assertEqual(self.send(gate, batch())["state"], "unsent")
        self.assertEqual((box.entered, box.draft, box.aside), ([], "Kite", ""))

    @unittest.skipUnless(os.getuid(), "unprivileged gate")
    def test_picture_composer_redraw(self):
        for looks, timeout, dialog, state, keys in (
                (1, False, False, "delivered", "save text enter"),
                (4, False, False, "delivered", "save text enter"),
                (0, True, False, "unsent", "save text clear save"),
                (4, False, True, "unsent", "save text")):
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
    def test_readable_composer_with_a_history_that_changes_once_is_sent(self):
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
        records = batch()
        expected = files.references("", [str(self.owner / f"{records[0][0]['id']}.png")], "claude")
        answer = self.send(gate, records, "")
        self.assertEqual((answer["state"], box.entered, box.draft, box.off), ("delivered", [expected], "", False))

    @unittest.skipUnless(os.getuid(), "unprivileged gate")
    def test_a_cursor_on_an_old_row_or_moving_inside_a_look(self):
        for name, draft, text, reads, other, ok in (
                ("text of three rows", "", "One\ncompacting\nThree", 2, False, True),
                ("draft of two rows goes away", "Kite\nPebble", "", 2, False, True),
                ("moves inside the first look", "", "Moss", 1, False, True),
                ("moves inside the second look", "", "Moss", 3, False, True),
                ("another prompt", "", "", 2, True, False)):
            with self.subTest(name):
                gate, _ = self.gate()
                box = LateCursor(gate, draft, reads, other)
                gate.call = box.call
                records = batch()
                expected = [files.references(text, [str(self.owner / f"{records[0][0]['id']}.png")], "claude")] if ok else []
                answer = self.send(gate, records, text)
                self.assertEqual((answer["state"], box.entered, box.draft, box.off),
                                 ("delivered" if ok else "unsent", expected, draft, False))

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
            ("Moss", ""),
            ("Moss", "Kite"),
            ("Moss who sorts the notes for a long while", ""),
            ("Moss compacting notes", ""),
            ("Moss stashed notes", ""),
        )
        for title, text in cases:
            with self.subTest(title=title):
                gate, box = self.gate()
                box.title = title
                records = batch()
                expected = files.references(text, [str(self.owner / f"{records[0][0]['id']}.png")], "claude")
                answer = self.send(gate, records, text)
                self.assertEqual((answer["state"], box.keys, box.entered), ("delivered", ["text", "enter"], [expected]))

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
