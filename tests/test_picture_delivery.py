"""One submission on both sides of a local socket. All providers are stand-ins."""

import base64
import contextlib
import json
import os
import subprocess
import sys
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import test_claude_terminal as terminal
from picture_delivery_rig import PNG, DeliveryRig, batch, value
from test_codex_adapter import ScriptedWebSocket, THREAD
from parlor_room import pictures, sessions_api
from parlor_room.claude_terminal import ClaudeHandler
from parlor_room.codex_adapter import CodexAdapter
from parlor_room.codex_read_bridge import SnapshotRequest
from parlor_room.sessions import Session
from parlor_room.terminal_readiness import cells, picture_box, shows
from parlor_room.transcript import picture_prompt, process_start


def end_child(child):
    """End a child started by a test: close its input, so it sees the end and ends; wait for it; and kill it
    if the machine was so slow that it still runs, so no child is left holding the run."""
    if child.stdin is not None:
        with contextlib.suppress(ValueError, OSError):
            child.stdin.close()
    try:
        child.wait(3)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError):
            child.kill()
        child.wait(3)


def prompt(paths, text, queued=False):
    value_id = value()
    stamp = datetime.now(timezone.utc).isoformat()
    body = " ".join(f"[Image #{i + 1}]" for i in range(len(paths))) + " " + text
    if queued:
        return [{"type": "attachment", "timestamp": stamp, "uuid": value_id,
                 "attachment": {"type": "queued_command", "prompt": body, "inlinedImagePaths": paths}}]
    blocks = [{"type": "image"} for _ in paths] + [{"type": "text", "text": body}]
    return [{"type": "user", "uuid": value_id, "timestamp": stamp, "promptId": value_id,
             "message": {"role": "user", "content": blocks}},
            {"type": "user", "isMeta": True, "promptId": value_id,
             "message": {"role": "user", "content": "\n".join(f"[Image: source: {path}]" for path in paths)}}]


# The signs that a mode of the box draws for the pictures it pastes: two signs for one paste, a number that the
# pictures of the session have not reached yet, and a number that the session has already shown.
SIGNS = {"double": "[Image #1][Image #2]", "wrong": "[Image #3]", "same": "[Image #1]"}


class Box(terminal.FakeTerminal):
    def __init__(self, gate, mode="", draft=""):
        super().__init__(gate.pane_pid, gate.probe_tag, gate.transcript)
        self.mode, self.draft = mode, draft
        self.gate = gate
        self.title = ""  # The session name appears in the top divider.
        self.aside = "Kite" if mode == "aside" else ""
        self.off = False
        self.paths = []     # every picture that was pasted in this session
        self.counted = 0    # the number that Claude Code shows for them
        self.sent = []      # the pictures of the message that stands in the box now
        self.text = ""
        self.wait = None
        self.clear_at = None
        self.once = None     # a thing a test does once, at the first look of a send

    def values(self):
        if self.wait and time.monotonic() >= self.wait:
            self.wait = None
            self.draft += f"[Image #{self.counted}]"
        if self.clear_at and time.monotonic() >= self.clear_at:
            self.clear_at = None
            head, _, tail = self.draft.rpartition("\n")
            self.draft = head + ("\n" if head and tail else "")
        rows = self.draft.split("\n")
        return dict(super().values(), pane_input_off=int(self.off), cursor_x=2 + len(rows[-1]), cursor_y=len(rows))

    def screen(self):
        rows = ("> " + self.draft.replace("\n", "\n  ")).split("\n")
        top = f"───── {self.title} ─" if self.title else "----"
        bottom = "─" * cells(top) if self.title else "----"
        return [top, *(row.rstrip() if self.draft else row for row in rows), bottom,
                "Prompt stashed" if self.aside else "Ready"]

    def call(self, command, *args, **kwargs):
        if command == "select-pane":
            self.off = False
            return b""
        if self.once is not None and command == "capture-pane":
            do, self.once = self.once, None
            do()
        if command != "if-shell":
            return super().call(command, *args, **kwargs)
        action = args[4]
        if not self.condition_holds(args[3]):
            return b"stale"
        if "select-pane -d" in action:
            if self.mode == "cancel":
                self.mode = ""
                return b"stale"
            self.off = True
            if self.mode == "edit":
                self.draft += "Kite"
            return b"frozen"
        if "select-pane -e" in action:
            self.off = False
        if "paste-buffer" in action:
            data = self.buffer.decode()
            if data.endswith(".png"):
                self.keys.append("path")
                self.paths.append(data)
                self.sent.append(data)
                # `repeat` is a terminal that shows the number of the picture before it again.
                if self.mode != "repeat":
                    self.counted += 1
                if self.mode == "delay":
                    self.wait = time.monotonic() + 0.3
                elif self.mode == "gap":
                    self.draft += (" " if self.counted > 1 else "") + f"[Image #{self.counted}]"
                elif self.mode != "never":
                    self.draft += SIGNS.get(self.mode, f"[Image #{self.counted}]")
            else:
                self.keys.append("text")
                self.text = data
                if self.mode == "folded":
                    breaks = data.count("\n")
                    # A folded text takes the next number of the counter that the pictures share.
                    self.counted += 1
                    lines = f" +{breaks} line{'s' if breaks > 1 else ''}" if breaks else ""
                    self.draft += f" [Pasted text #{self.counted}{lines}]"
                    self.text = f'\n\n<pasted_content id="fa08">\n{data}\n</pasted_content id="fa08">\n'
                elif self.mode in ("white space", "rows", "cannot clear"):
                    self.draft += data.replace(" ", "  ")
                else:
                    self.draft += (" " if self.mode == "gap" else "") + data
                    if self.mode == "foreign":
                        self.draft += " Kite"
            if self.mode == "ended":
                self.program = "sh"
            if self.mode == "off":
                self.gate.enable_path.unlink()
            return b"pasted"
        if " C-s " in action:
            self.keys.append("save")
            if self.mode != "stuck":
                self.aside, self.draft = self.draft, self.aside
            return b"swapped"
        if " C-u " in action:
            self.keys.append("clear")
            if self.mode == "rows":
                self.clear_at = time.monotonic() + 0.05
            elif self.mode != "cannot clear":
                self.draft = ""
            return b"cleared"
        if " Enter " in action:
            self.keys.append("enter")
            self.entered.append(self.draft)
            self.draft, self.aside = self.aside, ""
            sent, body = self.sent, self.text.strip() if self.mode == "gap" else self.text
            # The message is gone from the box, and the pictures of the session stay counted.
            self.sent, self.text = [], ""
            if self.mode == "lost":
                raise TimeoutError
            if self.mode in ("ended after", "off after"):
                if self.mode == "off after":
                    self.gate.enable_path.unlink()
                else:
                    self.gate.owner_ticks += 1
            else:
                with self.transcript.open("a") as out:
                    for row in prompt(sent, body):
                        print(json.dumps(row), file=out)
            return b"sent"
        raise AssertionError(command)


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


class Delivery(DeliveryRig):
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
                ("never", draft, 1, "", "save path save", "unsent", draft),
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
    def test_a_sign_that_appears_after_the_wait_is_removed(self):
        gate, box = self.gate(draft="Kite")
        with patch("parlor_room.claude_terminal_parts.SIGN_WAIT", 0):
            self.assertEqual(self.send(gate, batch())["state"], "unsent")
        self.assertEqual((box.entered, box.draft, box.aside), ([], "Kite", ""))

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
    def test_readable_composer_with_changing_history_is_refused(self):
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
        self.assertEqual((answer["state"], box.entered, box.draft, box.off), ("unsent", [], "", False))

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

    @unittest.skipUnless(os.getuid(), "unprivileged gate")
    def test_send_route_and_two_restarts(self):
        gate, box = self.gate("lost")
        server = self.serve(gate.endpoint, ClaudeHandler, gate=gate)
        session = self.claude(gate.endpoint)
        snap = session.read()
        self.assertTrue(snap["pictures"])
        record = self.store.save("rivet", "kite", value(), PNG, "image/png")
        submission = value()
        body = dict(session="rivet", text="", pictures=[record["id"]], submission=submission, generation=snap["generation"])
        access = SimpleNamespace(locked=contextlib.nullcontext)
        settings = SimpleNamespace(access=access, sessions={"rivet": session})
        request = SimpleNamespace(body=body, settings=settings, device=SimpleNamespace(id="kite", allowed=lambda: True))
        for restart in (False, True):
            if restart:
                self.store = pictures.Pictures(self.root)
                server.gate, other = self.gate()
                settings.sessions["rivet"] = self.claude(gate.endpoint)
            with patch.object(pictures, "of", return_value=self.store):
                response = sessions_api.send(request)
                self.assertEqual(response.data["state"], "unsure")
        answer = self.send(server.gate, [(record, PNG)], "", submission)
        self.assertEqual((answer["state"], box.keys, other.keys), ("unsure", ["path", "enter"], []))

    @unittest.skipUnless(os.getuid(), "unprivileged gate")
    def test_stop_replies_while_picture_send_holds_input(self):
        gate, box = self.gate()
        self.serve(gate.endpoint, ClaudeHandler, gate=gate)
        adapter = self.claude(gate.endpoint).adapter
        headers, body = pictures.packet(batch())
        info = self.transcript.stat()
        identity = {"transcript": f"{info.st_dev}:{info.st_ino}", "owner_generation": gate.generation}
        paused, resume = threading.Event(), threading.Event()
        replies = []
        call = gate.call

        def pause_paste(command, *args, **kwargs):
            if command == "if-shell" and "paste-buffer" in args[4]:
                paused.set()
                if not resume.wait(3):
                    raise TimeoutError
            return call(command, *args, **kwargs)

        def send():
            request = {**identity, "type": "send_pictures", "submission": value(), "text": "", "pictures": headers}
            replies.append(adapter.exchange(request, timeout=5, body=body))

        self.enterContext(patch.object(gate, "call", side_effect=pause_paste))
        worker = threading.Thread(target=send, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 5)
        self.addCleanup(resume.set)

        self.assertTrue(paused.wait(2))
        status = adapter.exchange({"type": "status"}, timeout=1)
        self.assertEqual((status["ready"], status["pictures"], status["controls"]["stop"]), (False, True, False))
        result = adapter.exchange({**identity, "type": "stop", "turn": value()}, timeout=1)
        self.assertEqual((result["accepted"], result["reason"], box.keys), (False, "busy", []))
        resume.set()
        worker.join(5)
        self.assertEqual(([reply["state"] for reply in replies], box.keys), (["delivered"], ["path", "enter"]))

    @unittest.skipUnless(os.getuid(), "unprivileged gate")
    def test_a_failure_before_and_during_a_request(self):
        gate, box = self.gate()
        session = self.claude(gate.endpoint)
        adapter = session.adapter
        with patch.object(adapter, "exchange", return_value={"ready": True, "generation": gate.generation,
                                                             "pictures": True}):
            view = session.read()["generation"]
        for failure, expected in (("connect", "unsent"), ("write", "unsure")):
            with self.subTest(failure):
                picture = self.store.save("rivet", "kite", value(), PNG, "image/png")
                submission = value()
                with contextlib.ExitStack() as stack:
                    if failure == "write":
                        stack.enter_context(patch.object(adapter, "exchange", side_effect=BrokenPipeError))
                    answer = session.send_pictures(self.store, "kite", "", view, submission, [picture["id"]])
                    self.assertEqual(answer["state"], expected)
                with patch.object(adapter, "send_pictures") as again:
                    self.assertEqual(session.send_pictures(self.store, "kite", "", view, submission,
                                                           [picture["id"]])["state"], expected)
                    again.assert_not_called()
        self.assertFalse(box.keys)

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

    @unittest.skipUnless(os.getuid(), "unprivileged gate")
    def test_wire(self):
        gate, box = self.gate()
        self.serve(gate.endpoint, ClaudeHandler, gate=gate)
        session = self.claude(gate.endpoint)
        view = session.read()["generation"]
        for data, kind in ((PNG[:-1], "image/png"), (PNG + b"x", "image/png"), (PNG, "image/jpeg")):
            records = batch()
            records[0][0]["type"] = kind
            reply = session.adapter.send_pictures("", view, value(), [(records[0][0], data)])
            self.assertEqual(reply.get("state"), "unsent")
        with patch.object(gate, "caller_uid", os.getuid() + 1):
            session.adapter.send_pictures("", view, value(), batch())
        self.assertEqual(box.keys, [])
        with gate.lock():
            request = {"type": "stop", "turn": value(), "owner_generation": gate.generation}
            self.assertEqual(gate.stop(request, os.getuid())["reason"], "busy")
        with patch.object(session.adapter, "exchange", return_value={"ready": True, "generation": value()}):
            view = session.read()["generation"]
        picture = self.store.save("rivet", "kite", value(), PNG, "image/png")
        with patch.object(session.adapter, "exchange") as exchange:
            result = session.send_pictures(self.store, "kite", "", view, value(), [picture["id"]])
            self.assertEqual(result["state"], "unsent")
            exchange.assert_not_called()

    def test_direct_codex_matches_an_item_and_ignores_a_saved_path(self):
        session = Session({"id": "rivet", "provider": "codex", "label": "Rivet", "thread": THREAD,
                           "socket": str(self.root / "socket"), "send": True}, self.store)
        wire = ScriptedWebSocket(None)
        wire.status = "idle"
        session.adapter._open = lambda: wire
        wire.history = [{"turnId": "Kite", "item": {"type": "imageGeneration", "id": "Pebble",
                                                    "savedPath": "ignored"}}]
        view = session.read()
        self.assertNotIn("pictures", view["events"][0])
        self.assertNotIn("ignored", json.dumps(view))
        picture = self.store.save("rivet", "kite", value(), PNG, "image/png")
        path = self.owner / (picture["id"] + ".png")
        item = {"type": "userMessage", "id": "Moss", "startedAtMs": int(time.time() * 1000),
                "content": [{"type": "localImage", "path": str(path)}]}
        wire.outcomes["turn/start"] = {"turn": {"id": "Kite", "items": [item]}}
        answer = session.send_pictures(self.store, "kite", "", view["generation"], value(), [picture["id"]])
        self.assertEqual(answer["state"], "delivered")
        self.assertEqual(self.store.describe("rivet", "Moss")[0]["id"], picture["id"])
        other = CodexAdapter(self.root / "socket", THREAD, allow_send=True, owner_uid=os.getuid() + 1)
        other._open = lambda: wire
        self.assertNotIn("pictures", other.snapshot())

    def test_codex_receipt_uses_the_time_of_the_message_and_not_of_the_look(self):
        old, new = -600, 0  # seconds from the send
        for name, turn, item, notice, state in (
                ("an old item", old, old, None, "unsure"),
                ("a future item", old, 600, None, "unsure"),
                ("a new item in a turn that runs for long", old, new, None, "delivered"),
                ("no clock, an older turn", old, None, None, "unsure"),
                ("no clock, a turn of this send", new, None, None, "delivered"),
                ("no clock at all", None, None, None, "unsure"),
                ("an old notification that is read late", old, None, old, "unsure"),
                ("a notification of now", old, None, new, "delivered")):
            # The item is seen for the first time in the send itself, or in a later look.
            for late in (False, True):
                with self.subTest(name, late=late):
                    now = time.time()
                    session = Session({"id": "rivet", "provider": "codex", "label": "Rivet", "thread": THREAD,
                                       "socket": str(self.root / "socket"), "send": True}, self.store)
                    wire = ScriptedWebSocket(None)
                    wire.turns = [{"id": "Kite", "status": "inProgress",
                                   "startedAt": None if turn is None else int(now + turn)}]
                    session.adapter._open = lambda: wire
                    generation = session.read()["generation"]
                    picture = self.store.save("rivet", "kite", value(), PNG, "image/png")
                    row = {"id": value(), "type": "userMessage",
                           "content": [{"type": "localImage", "path": f"/{picture['id']}.png"}]}
                    if item is not None:
                        row["startedAtMs"] = int((now + item) * 1000)

                    def arrive():
                        if notice is None:
                            wire.history = [{"turnId": "Kite", "item": row}]
                        else:
                            wire.next_read_events = [{"method": "item/completed", "params": {
                                "threadId": THREAD, "turnId": "Kite", "item": row,
                                "completedAtMs": int((now + notice) * 1000)}}]

                    if not late:
                        arrive()
                    submission = value()
                    answer = session.send_pictures(self.store, "kite", "", generation, submission, [picture["id"]])
                    self.assertEqual(answer["state"], "unsure" if late else state)
                    if late:
                        arrive()
                    states = {entry["id"]: entry["state"] for entry in session.read()["submissions"]}
                    self.assertEqual(states[submission], state)

    def test_codex(self):
        for active, outcome, state in ((False, {"turn": {"id": "Kite"}}, "unsure"), (True, "refused", "unsent"),
                                       (True, "lost", "unsure"), (True, {"turnId": "Moss"}, "unsure"),
                                       (True, {"turnId": "Kite"}, "unsure"), (False, "missing", "unsent")):
            with self.subTest(outcome):
                adapter = CodexAdapter(self.root / "socket", THREAD, allow_send=True)
                wire = ScriptedWebSocket(None)
                wire.status = "active" if active else "idle"
                wire.turns = [{"id": "Kite", "status": "inProgress"}]
                adapter._open = lambda: wire
                view = adapter.snapshot()["generation"]
                method = "turn/steer" if active else "turn/start"
                records = batch()
                wire.outcomes[method] = outcome
                if outcome == "missing":
                    adapter._status = lambda: (self.owner / (records[0][0]["id"] + ".png")).unlink() or "idle"
                submission = value()
                answer = adapter.send_pictures("", view, submission, records)
                self.assertEqual(answer["state"], state)
                if outcome == "refused":
                    self.assertEqual(answer["reason"], "picture_later")
                self.assertEqual(adapter.send_pictures("", view, submission, records), answer)
                writes = [row for row in wire.writes if row["method"] in ("turn/start", "turn/steer", "thread/queue/add")]
                self.assertEqual([row["method"] for row in writes], [] if outcome == "missing" else [method])
                for row in writes:
                    path = self.owner / (records[0][0]["id"] + ".png")
                    self.assertEqual(row["params"]["input"], [{"type": "localImage", "path": str(path)}])
                    self.assertEqual(path.read_bytes(), PNG)

    @unittest.skipUnless(os.getuid(), "unprivileged bridge")
    def test_codex_bridge(self):
        path = self.root / "read"
        adapter = CodexAdapter(self.root / "socket", THREAD, allow_send=True)
        wire = ScriptedWebSocket(None)
        wire.status = "idle"
        wire.outcomes["turn/start"] = {"turn": {"id": "Kite"}}
        encoded = base64.b64encode(PNG).decode()
        wire.history = [{"turnId": "Kite", "item": {"id": "Scout", "type": "imageGeneration",
                                                    "result": encoded, "savedPath": "ignored"}}]
        adapter._open = lambda: wire
        self.serve(path, SnapshotRequest, adapter=adapter, caller_uid=os.getuid(), send_switch=lambda: True)
        session = Session({"id": "rivet", "provider": "codex", "label": "Rivet", "read_socket": str(path),
                           "owner_uid": os.getuid(), "send": True}, self.store)
        snap = session.read()
        self.assertTrue(snap["pictures"])
        self.assertEqual(snap["events"][0]["kind"], "picture")
        self.assertNotIn(encoded, json.dumps(snap))
        picture = self.store.save("rivet", "kite", value(), PNG, "image/png")
        session.send_pictures(self.store, "kite", "Moss", snap["generation"], value(), [picture["id"]])
        params = next(row["params"] for row in wire.writes if row["method"] == "turn/start")
        wire.history.insert(0, {"turnId": "Kite", "item": {"id": "Pebble", "type": "userMessage",
                                                          "startedAtMs": int(time.time() * 1000),
                                                          "content": params["input"]}})
        snap = session.read()
        self.assertEqual(snap["events"][-1]["pictures"][0]["id"], picture["id"])
        self.assertNotIn(str(self.owner), json.dumps(snap))

    @unittest.skipUnless(os.getuid(), "unprivileged gate")
    def test_show_is_bound_before_anyone_asks(self):
        first, _ = self.gate()
        other, _ = self.gate()
        # The caller runs in a child of this test. A second process of the same account is its sibling.
        sibling = subprocess.Popen([sys.executable, "-B", "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE)
        self.addCleanup(end_child, sibling)
        other.owner_pid, other.owner_ticks = sibling.pid, process_start(sibling.pid)
        other.owner_current = lambda: True
        for gate in (first, other):
            self.serve(gate.endpoint, ClaudeHandler, gate=gate)
        first.announce()
        call = {"type": "tool_use", "id": "Scout", "name": "Bash", "input": {"command": "parlor-room show Kite.png"}}

        def write(role, block):
            with self.transcript.open("a") as out:
                print(json.dumps({"type": role, "message": {"role": role, "content": [block]}}), file=out)

        write("assistant", call)
        code = """import json, sys
from parlor_room import show
try:
    print(json.dumps(show.ask(sys.argv[1] or show.find_gate(), sys.stdin.buffer.read(), "Moss")))
except show.Failed:
    print("{}")
"""

        def ask(path=""):
            answer = subprocess.run([sys.executable, "-B", "-c", code, str(path)], input=PNG,
                                    capture_output=True, timeout=5, check=True)
            return json.loads(answer.stdout)

        self.assertFalse(ask(other.endpoint))
        receipt = ask()["picture"]
        write("assistant", dict(call, id="Juniper"))
        self.assertFalse(ask())
        line = f"Shown in the chat: {receipt} Moss"
        for name in ("Juniper", "Scout", "Pebble"):
            write("user", {"type": "tool_result", "tool_use_id": name, "content": line})
        wrong = self.claude(other.endpoint, "moss")
        right = self.claude(first.endpoint)
        self.assertFalse(any("pictures" in event for event in wrong.read()["events"]))
        for _ in range(2):
            shown = [event for event in right.read()["events"] if event["kind"] == "picture"]
            self.assertEqual([event["call_id"] for event in shown], ["Scout"])
        self.assertEqual(self.store.open("rivet", shown[0]["pictures"][0]["id"], "kite")[1], PNG)

    @unittest.skipUnless(os.getuid(), "unprivileged gate")
    def test_a_failed_picture_delivery_step_exits_promptly(self):
        program = """\
import sys
import unittest
from unittest.mock import patch

from test_picture_delivery import Delivery

method, assertion = sys.argv[1:]
case = Delivery(method)
with patch.object(case, assertion, side_effect=case.failureException) as fail_step:
    result = unittest.TextTestRunner(failfast=True).run(case)
sys.exit(1 if fail_step.called and len(result.failures) == 1 and not result.errors else 2)
"""
        env = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}
        for method, assertion in (
            ("test_stop_replies_while_picture_send_holds_input", "assertEqual"),
            ("test_show_is_bound_before_anyone_asks", "assertFalse"),
        ):
            with self.subTest(method=method):
                answer = subprocess.run([sys.executable, "-B", "-c", program, method, assertion],
                                        env=env, capture_output=True, text=True, timeout=8)
                self.assertEqual(answer.returncode, 1, answer.stderr)

    def test_end_child_kills_a_child_that_ignores_its_closed_input(self):
        """A child that still runs after its input is closed and the wait expired is killed, so it cannot hold
        the run. Without the kill, this test errors on the wait's timeout, and the child outlives it."""
        child = subprocess.Popen([sys.executable, "-B", "-c", "import time; time.sleep(30)"], stdin=subprocess.PIPE)
        self.addCleanup(end_child, child)
        end_child(child)
        self.assertIsNotNone(child.poll())
