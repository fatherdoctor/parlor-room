"""One submission on both sides of a local socket. All providers are stand-ins."""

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
from parlor_room import pictures, sessions_api
from parlor_room.claude_terminal import ClaudeHandler
from parlor_room.sessions import Session
from parlor_room.terminal_readiness import cells
from parlor_room.transcript import process_start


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

