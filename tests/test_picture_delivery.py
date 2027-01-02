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
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID

import test_claude_terminal as terminal
from picture_delivery_rig import PNG, DeliveryRig, batch, picture, value
from test_codex_adapter import ScriptedWebSocket, THREAD, completed
from parlor_room import files, pictures, sessions_api
from parlor_room.claude_terminal import ClaudeHandler
from parlor_room.codex_adapter import CodexAdapter
from parlor_room.codex_read_bridge import SnapshotRequest
from parlor_room.sessions import Session
from parlor_room.terminal_readiness import cells
from parlor_room.transcript import picture_record, process_start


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

    def test_direct_codex_matches_an_item_and_ignores_a_saved_path(self):
        session = Session({"id": "rivet", "provider": "codex", "label": "Rivet", "thread": THREAD,
                           "socket": str(self.root / "socket"), "send": True}, self.store)
        wire = ScriptedWebSocket(None)
        wire.status = "idle"
        session.adapter._open = lambda: wire
        # Each item comes as a live notification: no call lists the items of the thread.
        wire.next_read_events = [completed({"type": "imageGeneration", "id": "Pebble", "savedPath": "ignored"}, "Kite")]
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
                        # A notification brings the item, with a clock of its own or without one.
                        clock = {} if notice is None else {"completedAtMs": int((now + notice) * 1000)}
                        wire.next_read_events = [completed(row, "Kite", **clock)]

                    if not late:
                        arrive()
                    submission = value()
                    answer = session.send_pictures(self.store, "kite", "", generation, submission, [picture["id"]])
                    self.assertEqual(answer["state"], "unsure" if late else state)
                    if late:
                        arrive()
                    states = {entry["id"]: entry["state"] for entry in session.read()["submissions"]}
                    self.assertEqual(states[submission], state)

    def named(self, text, pasted=False):
        """One record of Claude Code of a message that only names the pictures of the helper: the words, a blank line
        and one line for each picture, with no image block and no marker of one. With two references the message
        stands between two marks for pasted text, so the closing mark goes away before the last line is read."""
        if pasted:
            text = f'\n\n<pasted_content id="fa08">\n{text}\n</pasted_content id="fa08">\n'
        row = {"type": "user", "uuid": value(), "timestamp": datetime.now(timezone.utc).isoformat(),
               "message": {"role": "user", "content": text}}
        with self.transcript.open("a") as out:
            print(json.dumps(row), file=out)

    def test_a_message_that_only_names_the_pictures(self):
        """The words and the references go as ordinary text: no image paste and no marker of one. Such a record still
        ends a send that is unsure, the page then shows the words and the pictures, and a text whose references name no
        picture of this session stays the ordinary text that it is."""
        session = self.claude()
        for count in (1, 2):
            with self.subTest(count=count):
                ids = [self.store.save("rivet", "kite", value(), picture(count), "image/png")["id"]
                       for _ in range(count)]
                paths = [str(self.owner / f"{picture_id}.png") for picture_id in ids]
                submission = value()
                self.store.begin(submission, "rivet", "kite", ids, "Which shelf?", None)
                self.store.end(submission, "unsure")
                self.named(files.references("Which shelf?", paths, "claude"), pasted=count > 1)
                session.refreshed = 0
                view = session.read()
                event = [entry for entry in view["events"] if entry["kind"] == "message"][-1]
                self.assertEqual(event["text"], "Which shelf?")
                self.assertEqual([row["id"] for row in event["pictures"]], ids)
                # The send ended with the record, and the pictures belong to that message now.
                self.assertEqual({row["id"]: row["state"] for row in view["submissions"]}[submission], "delivered")
                self.assertEqual([row["id"] for row in self.store.describe("rivet", event["message_id"])], ids)
        with self.subTest(count=0):
            stray = str(self.owner / f"{value()}.png")
            text = files.references("Which shelf?", [stray], "claude")
            self.named(text)
            session.refreshed = 0
            event = [entry for entry in session.read()["events"] if entry["kind"] == "message"][-1]
            self.assertEqual((event["text"], event.get("pictures"), event.get("message_id")), (text, None, None))

    def test_references_that_do_not_match_the_send_stay_text(self):
        """The IDs in another order, or other words, are no receipt: the send stays unsure, no picture shows, and the
        text keeps its lines."""
        for what, words, step in (("another order", "Which shelf?", -1), ("other words", "Which box?", 1)):
            with self.subTest(what):
                session = self.claude()
                ids = [self.store.save("rivet", "kite", value(), picture(number), "image/png")["id"] for number in (1, 2)]
                paths = [str(self.owner / f"{picture_id}.png") for picture_id in ids]
                submission = value()
                self.store.begin(submission, "rivet", "kite", ids, "Which shelf?", None)
                self.store.end(submission, "unsure")
                self.named(files.references(words, paths[::step], "claude"), pasted=True)
                view = session.read()
                event = [entry for entry in view["events"] if entry["kind"] == "message"][-1]
                self.assertNotIn("pictures", event)
                self.assertTrue(all(path in event["text"] for path in paths))
                self.assertEqual({row["id"]: row["state"] for row in view["submissions"]}[submission], "unsure")

    def test_the_exact_words_come_back_from_a_record(self):
        names = [f"{value()}.png", f"{value()}.webp"]
        for words in ("Which shelf?", "  Two\n\nlines  ", ""):
            for pasted in (False, True):
                with self.subTest(words=words, pasted=pasted):
                    self.named(files.references(words, [f"/owner/{name}" for name in names], "claude"), pasted)
                    record = picture_record(json.loads(self.transcript.read_text().splitlines()[-1]))
                    self.assertEqual((record.hashed, record.names), (pictures.digest(words), names))

    def test_the_page_hides_only_the_references_of_the_message(self):
        mine, other = f"{value()}.png", f"{value()}.png"
        text = files.references("Which shelf?", [f"/owner/{mine}"], "claude")
        for what, role, names, shown in (("its own", "user", [mine], "Which shelf?"), ("another", "user", [other], text),
                                         ("an agent", "assistant", [mine], text)):
            with self.subTest(what):
                event = {"role": role, "text": text}
                files.hide_references(event, names)
                self.assertEqual(event["text"], shown)

    def codex_saved(self, body, item):
        """A saved Codex file that shows one message of the person, with no picture part and no marker of one. The
        record is the newest in its thread, so the look reads it as history."""
        # The first record of a rollout names its thread as a UUID, and the app-server answers with the same one.
        thread = str(UUID(int=7))
        home = self.root / "home"
        folder = home / "sessions"
        folder.mkdir(parents=True)
        self.enterContext(patch.dict(os.environ, CODEX_HOME=str(home)))
        now = datetime.now(timezone.utc).isoformat()
        rows = [{"timestamp": now, "type": "session_meta", "payload": {"id": thread, "cli_version": "0.130.0"}},
                {"timestamp": now, "type": "event_msg",
                 "payload": {"type": "item_completed", "thread_id": thread, "turn_id": "turn-1",
                             "item": {"id": item, "type": "UserMessage",
                                      "content": [{"type": "text", "text": body}]}}}]
        path = folder / "rollout.jsonl"
        path.write_bytes(b"".join(json.dumps(row).encode() + b"\n" for row in rows))
        wire = ScriptedWebSocket(None)
        wire.return_thread = thread
        wire.status = "idle"
        wire.settings = {"path": str(path)}
        session = Session({"id": "rivet", "provider": "codex", "label": "Rivet", "thread": thread,
                           "socket": str(self.root / "socket"), "send": True}, self.store)
        session.adapter._open = lambda: wire
        return session

    def test_a_saved_codex_message_that_only_names_the_pictures(self):
        """A saved Codex record holds no picture marker either, and its message names the pictures of the helper in
        its own text. The words before the first of those lines are the text that the send hashed, the IDs are in the
        order of the attachments, and they still end a send that is unsure."""
        picture_id = self.store.save("rivet", "kite", value(), PNG, "image/png")["id"]
        submission = value()
        self.store.begin(submission, "rivet", "kite", [picture_id], "Which shelf?", None)
        self.store.end(submission, "unsure")
        text = files.references("Which shelf?", [str(self.owner / f"{picture_id}.png")], "codex")
        session = self.codex_saved(text, "Moss")
        states = {row["id"]: row["state"] for row in session.read()["submissions"]}
        self.assertEqual(states[submission], "delivered")
        self.assertEqual([row["id"] for row in self.store.describe("rivet", "Moss")], [picture_id])

    def test_a_live_codex_message_that_only_names_the_pictures(self):
        """The same words and references in a live Codex item: the record still ends a send that is unsure."""
        now = time.time()
        picture_id = self.store.save("rivet", "kite", value(), PNG, "image/png")["id"]
        submission = value()
        self.store.begin(submission, "rivet", "kite", [picture_id], "Which shelf?", None)
        self.store.end(submission, "unsure")
        text = files.references("Which shelf?", [str(self.owner / f"{picture_id}.png")], "codex")
        wire = ScriptedWebSocket(None)
        wire.status = "idle"
        session = Session({"id": "rivet", "provider": "codex", "label": "Rivet", "thread": THREAD,
                           "socket": str(self.root / "socket"), "send": True}, self.store)
        session.adapter._open = lambda: wire
        wire.next_read_events = [completed({"id": "Moss", "type": "userMessage",
                                            "startedAtMs": int(now * 1000),
                                            "content": [{"type": "text", "text": text}]}, "Kite")]
        states = {row["id"]: row["state"] for row in session.read()["submissions"]}
        self.assertEqual(states[submission], "delivered")
        self.assertEqual([row["id"] for row in self.store.describe("rivet", "Moss")], [picture_id])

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
        wire.next_read_events = [completed({"id": "Scout", "type": "imageGeneration", "result": encoded,
                                            "savedPath": "ignored"}, "Kite")]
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
        wire.next_read_events = [completed({"id": "Pebble", "type": "userMessage",
                                            "startedAtMs": int(time.time() * 1000), "content": params["input"]}, "Kite")]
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
