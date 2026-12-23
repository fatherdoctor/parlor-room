"""One submission on both sides of a local socket. All providers are stand-ins."""

import base64
import contextlib
import io
import json
import os
import secrets
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zlib
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import test_claude_terminal as terminal
from test_codex_adapter import ScriptedWebSocket, THREAD
from test_room_images import chunk
from parlor_room import pictures, sessions_api
from parlor_room.claude_terminal import ClaudeHandler
from parlor_room.codex_adapter import CodexAdapter
from parlor_room.codex_read_bridge import SnapshotRequest
from parlor_room.local_socket import unix_server
from parlor_room.sessions import Session
from parlor_room.terminal_readiness import picture_box, shows
from parlor_room.transcript import process_start


def value():
    return secrets.token_hex(16)


PNG = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 2, 8, 0, 0, 0, 0))
       + chunk(b"IDAT", zlib.compress(bytes(6))) + chunk(b"IEND"))


def batch(count=1):
    return [({"id": value(), "type": "image/png", "size": len(PNG)}, PNG) for _ in range(count)]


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


class Box(terminal.FakeTerminal):
    def __init__(self, gate, mode="", draft=""):
        super().__init__(gate.pane_pid, gate.probe_tag, gate.transcript)
        self.mode, self.draft = mode, draft
        self.gate = gate
        self.aside = "Kite" if mode == "aside" else ""
        self.off = False
        self.paths = []
        self.text = ""
        self.wait = None

    def values(self):
        if self.wait and time.monotonic() >= self.wait:
            self.wait = None
            self.draft = "[Image #1]"
        rows = self.draft.split("\n")
        return dict(super().values(), pane_input_off=int(self.off), cursor_x=2 + len(rows[-1]), cursor_y=len(rows))

    def screen(self):
        return ["----", *("> " + self.draft.replace("\n", "\n  ")).split("\n"), "----",
                "Prompt stashed" if self.aside else "Ready"]

    def call(self, command, *args, **kwargs):
        if command == "select-pane":
            self.off = False
            return b""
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
                if self.mode == "delay":
                    self.wait = time.monotonic() + 0.3
                elif self.mode != "never":
                    self.draft += {"double": "[Image #1][Image #2]", "wrong": "[Image #3]"}.get(
                        self.mode, f"[Image #{len(self.paths)}]")
            else:
                self.keys.append("text")
                self.text = data
                self.draft += data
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
            self.draft = ""
            return b"cleared"
        if " Enter " in action:
            self.keys.append("enter")
            self.entered.append(self.draft)
            self.draft, self.aside = self.aside, ""
            if self.mode == "lost":
                raise TimeoutError
            if self.mode in ("ended after", "off after"):
                if self.mode == "off after":
                    self.gate.enable_path.unlink()
                else:
                    self.gate.owner_ticks += 1
            else:
                with self.transcript.open("a") as out:
                    for row in prompt(self.paths, self.text):
                        print(json.dumps(row), file=out)
            return b"sent"
        raise AssertionError(command)


class Delivery(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.owner = self.root / "owner"
        self.enterContext(patch.dict(os.environ, {pictures.FOLDER_VARIABLE: str(self.owner)}))
        self.store = pictures.Pictures(self.root)
        self.transcript = self.root / "view"
        self.transcript.touch()
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))

    def serve(self, path, handler, **fields):
        server = self.enterContext(unix_server(path, handler))
        vars(server).update(fields)
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        return server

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

    def send(self, gate, records, text="Moss", submission=None):
        info = gate.transcript.stat()
        request = {"text": text, "submission": submission or value(), "owner_generation": gate.generation,
                   "transcript": f"{info.st_dev}:{info.st_ino}"}
        return gate.send_pictures(request, gate.caller_uid, records)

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
                ("wrong", "", 1, "", "path", "unsent", "[Image #3]"),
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
                    self.assertEqual(box.entered, ["".join(f"[Image #{n + 1}]" for n in range(count)) + text])
                self.assertEqual([Path(path).stem for path in box.paths], [r["id"] for r, _ in records[:len(box.paths)]])
                if mode == "edit":
                    self.assertTrue(answer["aside"])
                    self.assertEqual(box.aside, draft)

    def test_box_as_claude_draws_it(self):
        rule = "─" * 12
        for rows, x, wanted in ((["❯\u00a0[Image #1] Moss and", "  Kite"], 6, "[Image #1] Moss and Kite"),
                                (["❯\u00a0Moss", "", "  Kite"], 6, "Moss\n\nKite"),
                                (["❯\u00a0Moss 👍"], 9, "Moss 👍")):
            self.assertTrue(shows(picture_box([rule, *rows, rule], x, len(rows)), wanted))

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

        with patch.object(gate, "call", side_effect=pause_paste):
            worker = threading.Thread(target=send)
            worker.start()
            try:
                self.assertTrue(paused.wait(2))
                status = adapter.exchange({"type": "status"}, timeout=1)
                self.assertEqual((status["ready"], status["pictures"], status["controls"]["stop"]),
                                 (False, True, False))
                result = adapter.exchange({**identity, "type": "stop", "turn": value()}, timeout=1)
                self.assertEqual((result["accepted"], result["reason"], box.keys), (False, "busy", []))
            finally:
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

        worker = threading.Thread(target=submit)
        worker.start()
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
        self.addCleanup(sibling.wait, 3)
        self.addCleanup(sibling.stdin.close)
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
