"""The Antigravity CLI tests of test_picture_delivery.py, split so that each file stays under 1,000 lines."""

import contextlib
import json
import os
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import test_claude_terminal as terminal
import test_gemini_terminal as gemini_terminal
import test_owner_gate as scratch
import test_picture_delivery as claude_delivery
from picture_delivery_rig import PNG, DeliveryRig, batch, picture, shades, value
from test_codex_adapter import ScriptedWebSocket, THREAD
from test_picture_delivery_third import SleepClock
from test_room_images import JPEG
from parlor_room import pictures
from parlor_room.codex_adapter import CodexAdapter
from parlor_room.gemini_terminal import GeminiGate, GeminiHandler, attached_pictures
from parlor_room.messages import MessageError
from parlor_room.sessions import Session


class CodexDelivery(DeliveryRig):
    def test_picture_receipt_wait(self):
        for case, expected, seconds, sends in (
                ("third look", "delivered", 0.4, 1),
                ("no receipt", "unsure", 3, 1),
                ("read during wait", "delivered", 0.4, 1),
                ("generation changes", "unsure", 0.2, 1),
                ("read fails", "unsure", 0.2, 1),
                ("send refused", "unsent", 0, 1),
                ("picture later", "unsent", 0, 0)):
            with self.subTest(case=case):
                wire = ScriptedWebSocket(None)
                wire.status = "idle"
                wire.outcomes["turn/start"] = {"turn": {"id": "Kite"}}
                adapter = CodexAdapter(self.root / "socket", THREAD, allow_send=True)
                adapter._open = lambda: wire
                generation = adapter.snapshot()["generation"]
                records = batch()
                path = self.owner / (records[0][0]["id"] + ".png")
                elapsed = 0
                now = time.time()
                snapshots = []

                def wait(seconds):
                    nonlocal elapsed
                    elapsed += seconds
                    if case in ("read during wait", "generation changes") and not snapshots:
                        def read():
                            if case == "generation changes":
                                adapter.close()
                            snapshots.append(adapter.snapshot())

                        reader = threading.Thread(target=read, daemon=True)
                        reader.start()
                        reader.join(1)
                        self.assertEqual(len(snapshots), 1)
                        if case == "generation changes":
                            self.assertNotEqual(snapshots[0]["generation"], generation)
                        else:
                            self.assertEqual(snapshots[0]["generation"], generation)
                    if case == "read fails":
                        wire.outcomes["thread/items/list"] = "lost"
                    if case == "generation changes" or (elapsed >= 0.4 and case in ("third look", "read during wait")):
                        wire.history = [{"turnId": "Kite", "item": {
                            "type": "userMessage", "id": "Moss", "startedAtMs": int(now * 1000),
                            "content": [{"type": "localImage", "path": str(path)}]}}]

                if case == "send refused":
                    wire.outcomes["turn/start"] = "refused"
                if case == "picture later":
                    wire.status = "active"
                clock = SimpleNamespace(monotonic=lambda: elapsed, sleep=wait, time=lambda: now + elapsed)
                with patch("parlor_room.codex_adapter.time", clock):
                    answer = adapter.send_pictures("", generation, value(), records)
                self.assertEqual(answer["state"], expected)
                self.assertAlmostEqual(elapsed, seconds)
                if case in ("send refused", "picture later"):
                    self.assertEqual(answer.get("reason"), "picture_later")
                self.assertEqual(sum(row.get("method") in ("turn/start", "turn/steer", "thread/queue/add")
                                     for row in wire.writes), sends)

    def test_a_look_cut_off_by_the_limit_keeps_the_conversation(self):
        wire = ScriptedWebSocket(None)
        wire.status = "idle"
        wire.outcomes["turn/start"] = {"turn": {"id": "Kite"}}
        adapter = CodexAdapter(self.root / "socket", THREAD, allow_send=True)
        adapter._open = lambda: wire
        generation = adapter.snapshot()["generation"]
        elapsed = 0
        receive = wire.receive

        def wait(seconds):
            nonlocal elapsed
            elapsed += seconds

        def late(deadline, **options):
            if elapsed and wire.writes[-1].get("method") == "thread/items/list":
                raise TimeoutError
            return receive(deadline, **options)

        clock = SimpleNamespace(monotonic=lambda: elapsed, sleep=wait, time=time.time)
        with patch("parlor_room.codex_adapter.time", clock), patch.object(wire, "receive", late):
            answer = adapter.send_pictures("", generation, value(), batch())
        self.assertEqual(answer["state"], "unsure")
        self.assertEqual(adapter.snapshot()["generation"], generation)
        self.assertEqual(sum(row.get("method") == "turn/start" for row in wire.writes), 1)


def attached_row(count):
    """The row that Antigravity CLI 1.5.30 draws over the box when pictures are attached."""
    if count == 1:
        return "  ▸ 📎 1 media attached (file, 72 B, image/png)  (ctrl+o to expand)"
    return f"  ▸ 📎 {count} media attached  (ctrl+o to expand)"


class MediaBox(terminal.FakeTerminal):
    """Antigravity CLI: the number of attached pictures stands over the box, and each picture is copied under a new name."""

    def __init__(self, gate, mode="", draft="", count=0):
        super().__init__(gate.pane_pid, gate.probe_tag, gate.transcript)
        self.program = "agy"
        self.mode, self.draft, self.count = mode, draft, count
        self.off, self.written = False, 0
        self.cancel = mode in ("cleared", "stays")  # the first try of Enter finds a changed pane
        self.paths = []
        self.uploads = gate.transcript.parents[2] / ".user_uploaded"
        self.change = lambda folder, names: names

    def above(self):
        return ["Scout ready", *(["  1 image(s) (Kite.png)"] if self.mode == "old" else []),
                *([attached_row(self.count)] if self.count else [])]

    def values(self):
        rows = self.draft.split("\n")
        # In the mode "writes" the agent begins to write at the first picture, and no two looks are the same then.
        self.written += self.mode == "writes" and self.count > 0
        return dict(super().values(), pane_input_off=int(self.off), cursor_x=2 + len(rows[-1]),
                    cursor_y=len(self.above()) + len(rows), history_size=self.written)

    def screen(self):
        shown = self.draft.replace("\n", "\n  ") or "\x1b[90mAsk anything\x1b[0m"
        return [*self.above(), "────", *("> " + shown).split("\n"), "────",
                "esc to cancel" if self.mode == "turn" else "? for shortcuts"]

    def write_record(self, paths, text):
        names = [value() + ".png" for _ in paths]
        for path, name in zip(paths, names):
            (self.uploads / name).write_bytes(Path(path).read_bytes())
        media = [{"mime_type": "image/png", **({"uri": f"file:///elsewhere/{name}"} if name else {})}
                 for name in self.change(self.uploads, names)]
        row = {"step_index": len(self.transcript.read_text().splitlines()) + 1, "source": "USER_EXPLICIT",
               "type": "USER_INPUT", "created_at": datetime.now(timezone.utc).isoformat(), "media": media,
               "content": f"<USER_REQUEST>\n{text}\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\nKite\n</ADDITIONAL_METADATA>"}
        with self.transcript.open("a") as out:
            print(json.dumps(row), file=out)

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
            if self.cancel:
                self.cancel = False
                return b"stale"
            self.off = True
            return b"frozen"
        if "select-pane -e" in action:
            self.off = False
        if "paste-buffer" in action:
            data = self.buffer.decode()
            if data.endswith(".png"):
                self.keys.append("path")
                self.paths.append(data)
                self.count += {"never": 0, "double": 2}.get(self.mode, 1)
            else:
                self.keys.append("text")
                self.draft += data
            return b"pasted"
        if " C-u " in action:
            self.keys.append("clear")
            self.draft = ""
            if self.mode != "stays":
                self.count = 0
            return b"cleared"
        if " Enter " in action:
            self.keys.append("enter")
            self.entered.append((self.count, self.draft))
            sent = self.paths, self.draft
            self.paths, self.draft, self.count = [], "", 0
            if self.mode == "lost":
                raise TimeoutError
            if self.mode != "silent":
                self.write_record(*sent)
            return b"sent"
        raise AssertionError(action)


def saved_anew(folder, names):
    """A `change` of `MediaBox`: each PNG is stored as a smaller JPEG, as Antigravity CLI 1.5.30 does with a large one."""
    for name in names:
        (folder / name).write_bytes(JPEG)
        (folder / name).rename((folder / name).with_suffix(".jpg"))
    return [Path(name).with_suffix(".jpg").name for name in names]


# A stand-in for Antigravity CLI in a real tmux: a path alone in its paste becomes an attached picture. It writes down
# each key that is no paste.
MEDIA_AGENT = r'''import os, sys, tty
START, END = b"\x1b[200~", b"\x1b[201~"
count, box, held = 0, "", b""
def draw():
    attached = ("  ▸ 📎 1 media attached (file, 72 B, image/png)  (ctrl+o to expand)" if count == 1
                else f"  ▸ 📎 {count} media attached  (ctrl+o to expand)")
    rows = ["Agent ready"] + ([attached] if count else [])
    rows += ["────", "> " + box, "────", "? for shortcuts"]
    place = "\x1b[%d;%dH" % (len(rows) - 2, 3 + len(box))
    os.write(1, ("\x1b[2J\x1b[H" + "\r\n".join(rows) + place).encode("utf-8"))
tty.setraw(0)
os.write(1, b"\x1b[?2004h")
draw()
while True:
    data = os.read(0, 1)
    if not data:
        break
    held += data
    if START.startswith(held) and held != START or held.startswith(START) and not held.endswith(END):
        continue
    if held.startswith(START):
        text = held[len(START):-len(END)].decode()
        if text.endswith(".png"):
            count += 1
        else:
            box += text
    else:
        with open(sys.argv[1] + ".keys", "ab") as out:
            out.write(held)
        if held == b"\r":
            count, box = 0, ""
        elif held == b"\x15":
            box = ""
        else:
            box += held.decode("latin-1")
    held = b""
    draw()
'''


class GeminiDelivery(DeliveryRig):
    def gemini(self, mode="", draft="", count=0):
        fixture = gemini_terminal.GeminiGateTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        gate = fixture.gate
        gate.transcript = self.root / "kite" / ".system_generated" / "logs" / "transcript.jsonl"
        gate.transcript.parent.mkdir(parents=True, exist_ok=True)
        gate.transcript.touch()
        (self.root / "kite" / ".user_uploaded").mkdir(exist_ok=True)
        box = MediaBox(gate, mode, draft, count)
        gate.call = box.call
        return gate, box

    def gemini_session(self, gate, endpoint):
        return Session({"id": "rivet", "label": "Rivet", "provider": "gemini", "transcript": str(gate.transcript),
                        "send": True, "input_uid": os.geteuid(), "input_socket": str(endpoint)}, self.store)

    @unittest.skipUnless(os.getuid(), "unprivileged gate")
    def test_picture_send_during_redraw(self):
        for provider, make_gate, entered in (
                ("claude", lambda: claude_delivery.Delivery.gate(self), ["[Image #1]Moss"]),
                ("gemini", self.gemini, [(1, "Moss")])):
            for phase, keys, sent in (
                    ("after picture", "path text enter", True),
                    ("after text", "path text enter", True),
                    ("keeps moving", "path text", False),
                    ("foreign text", "path text", False),
                    ("before paste", "", False),
                    ("before Enter", "path text", False)):
                with self.subTest(provider=provider, phase=phase):
                    gate, box = make_gate()
                    clock = SleepClock()
                    history = 0
                    text_looks = 0
                    loading = False
                    values = box.values
                    box.values = lambda: dict(values(), history_size=history)

                    def call(command, *args, **kwargs):
                        nonlocal history, text_looks, loading
                        result = box.call(command, *args, **kwargs)
                        if command == "load-buffer":
                            loading = True
                        if command == "capture-pane":
                            if box.keys == ["path", "text"]:
                                text_looks += 1
                            if ((phase == "before paste" and loading)
                                    or (phase == "after picture" and box.keys == ["path"] and clock.now < 0.037)
                                    or (phase == "after text" and text_looks and clock.now < 0.037)
                                    or (phase == "before Enter" and text_looks >= 2)
                                    or (phase == "keeps moving" and text_looks)):
                                history += 1
                            loading = False
                        if phase == "foreign text" and command == "if-shell" and result == b"pasted":
                            if box.keys == ["path", "text"]:
                                box.draft += "Pebble"
                        return result

                    gate.call = call
                    with contextlib.ExitStack() as stack:
                        for module in ("claude_terminal_parts", "claude_terminal", "gemini_terminal_parts",
                                       "terminal_gate"):
                            stack.enter_context(patch(f"parlor_room.{module}.time", clock))
                        answer = self.send(gate, batch())
                    self.assertEqual((answer["state"], box.keys, box.entered),
                                     ("delivered" if sent else "unsent", keys.split(), entered if sent else []))
                    if phase == "keeps moving":
                        self.assertAlmostEqual(clock.now, 1.5 if provider == "claude" else 3)
                    if phase == "before Enter":
                        self.assertAlmostEqual(clock.now, 0 if provider == "claude" else 1.5)
                    if phase == "foreign text":
                        self.assertEqual(clock.now, 0)
                        self.assertTrue(box.draft.endswith("Pebble"))

    def test_attached_row_recognizes_real_and_old_forms_and_rejects_text(self):
        for name, row, expected in (
                ("real one picture", attached_row(1), 1),
                ("real two pictures", attached_row(2), 2),
                ("old form with name", "  1 media attached (Kite.png)", 1),
                ("old form bare", "2 media attached", 2),
                ("person text before sign", "Moss wrote: 1 media attached", None),
                ("person text quoting real row", f"Rivet saw {attached_row(1).strip()}", None),
                ("person text after sign", "  1 media attached in the box", None),
                ("person text after real row", f"{attached_row(2)} and more", None),
                ("comment after hint", f"{attached_row(2)} (I checked twice)", None),
                ("comment after count", "2 media attached (I checked twice)", None),
                ("sent image row", "  1 image(s) (Kite.png)", 0)):
            with self.subTest(name):
                self.assertEqual(attached_pictures([row, "────", "> ", "────", "? for shortcuts"], 2), expected)

    @unittest.skipUnless(os.getuid(), "unprivileged gate")
    def test_gemini_refuses_pictures_without_text_before_attaching(self):
        for label, text in (("empty", ""), ("spaces only", "   \n\t  ")):
            with self.subTest(label):
                gate, box = self.gemini()
                answer = self.send(gate, batch(), text)
                self.assertEqual((answer, box.keys, box.count, box.entered),
                                 ({"state": "unsent", "reason": "text_needed"}, [], 0, []))

    @unittest.skipUnless(os.getuid(), "unprivileged gate")
    def test_gemini_box(self):
        for mode, draft, attached, count, text, keys, state, reason, left in (
                ("one", "", 0, 1, "Moss", "path text enter", "delivered", None, 0),
                ("four", "", 0, 4, "Moss\nKite", "path path path path text enter", "delivered", None, 0),
                ("turn", "", 0, 1, "Moss", "", "unsent", "picture_later", 0),
                ("writes", "", 0, 1, "Moss", "path", "unsent", "attached", 1),
                ("old", "", 0, 1, "Moss", "path text enter", "delivered", None, 0),
                ("one line", "Pebble", 0, 1, "Moss", "", "unsent", "draft", 0),
                ("two lines", "Pebble\nJuniper", 0, 1, "Moss", "", "unsent", "draft", 0),
                ("attached before", "", 1, 1, "Moss", "", "unsent", "attached", 1),
                ("never", "", 0, 1, "Moss", "path", "unsent", None, 0),
                ("double", "", 0, 1, "Moss", "path", "unsent", "attached", 2),
                ("cleared", "", 0, 2, "Moss", "path path text clear", "unsent", None, 0),
                ("stays", "", 0, 1, "Moss", "path text clear", "unsent", "attached", 1),
                ("lost", "", 0, 1, "Moss", "path text enter", "unsure", None, 0)):
            with self.subTest(mode):
                gate, box = self.gemini(mode, draft, attached)
                answer = self.send(gate, batch(count), text)
                self.assertEqual((box.keys, answer["state"], answer.get("reason"), box.count, box.draft, box.off),
                                 (keys.split(), state, reason, left, draft, False))
                self.assertEqual(box.entered, [(count, text)] if "enter" in keys else [])
                self.assertEqual("message_id" in answer, state == "delivered")
                if mode == "stays":
                    self.assertEqual(self.send(gate, batch(), text)["reason"], "attached")
                    self.assertEqual(box.keys, keys.split())
                    adapter = self.gemini_session(gate, gate.endpoint).adapter
                    with patch.object(adapter, "exchange", side_effect=lambda *args, **kwargs: gate.status()):
                        self.assertIn("Remove it there", adapter.snapshot()["status"])

    @unittest.skipUnless(os.getuid(), "unprivileged gate")
    def test_gemini_what_is_pasted_and_what_waits(self):
        left = "Remove it there"
        for name, mode, draft, count, with_picture, keys, why in (
                ("idle", "", "", 0, False, "text enter", None),
                ("idle", "", "", 0, True, "path text enter", None),
                ("busy", "turn", "", 0, False, "text enter", None),
                ("busy", "turn", "", 0, True, "", "picture_later"),
                ("a draft", "", "Pebble", 0, False, "text enter", None),
                ("a draft", "", "Pebble", 0, True, "", "draft"),
                ("an attached picture", "", "", 1, False, "", left),
                ("an attached picture", "", "", 1, True, "", "attached"),
                ("an attached picture, busy", "turn", "", 1, False, "", left),
                ("an attached picture, busy", "turn", "", 1, True, "", "attached"),
                ("an attached picture and a draft", "", "Pebble", 1, False, "", left)):
            with self.subTest(name, with_picture=with_picture):
                gate, box = self.gemini(mode, draft, count)
                # A text looks at the box also while the pictures are off.
                if not with_picture:
                    gate.pictures_tried = False
                gate.send_seconds = 0.5
                self.serve(gate.endpoint, GeminiHandler, gate=gate)
                session = self.gemini_session(gate, gate.endpoint)

                def send():
                    """Why the page keeps the message, or None when it went out."""
                    if with_picture:
                        return self.send(gate, batch()).get("reason")
                    try:
                        session.send("Moss", session.read()["generation"])
                    except MessageError as error:
                        return str(error)

                status = session.read()
                self.assertEqual(left in status["status"], count > 0 and mode != "turn")
                self.assertEqual(status["phase"] == "idle", name == "idle", "a wake needs an idle box")
                reason = send()
                self.assertEqual((box.keys, box.draft, box.count) if why else box.keys,
                                 ([], draft, count) if why else keys.split())
                if why is None:
                    self.assertIsNone(reason)
                    self.assertEqual(box.entered, [(int(with_picture), draft + "Moss")])
                    continue
                self.assertIn(why, reason)
                box.mode, box.draft, box.count = "", "", 0
                self.assertIsNone(send(), "the message goes when the box is empty and the chat is idle")
                self.assertEqual(box.entered, [(int(with_picture), "Moss")])

    @unittest.skipUnless(os.getuid(), "unprivileged gate")
    def test_gemini_picture_capability(self):
        for enabled in (True, False):
            with self.subTest(enabled=enabled):
                gate, box = self.gemini()
                if not enabled:
                    gate.pictures_tried = False
                self.serve(gate.endpoint, GeminiHandler, gate=gate)
                session = self.gemini_session(gate, gate.endpoint)
                self.assertEqual(bool(session.read().get("pictures")), enabled)
                if not enabled:
                    self.assertEqual((self.send(gate, batch())["state"], box.keys), ("unsent", []))

    @unittest.skipUnless(os.getuid(), "unprivileged gate")
    def test_gemini_receipt_needs_the_same_number_of_images(self):
        def first_holds(data):
            def change(folder, names):
                (folder / names[0]).write_bytes(data)
                return names
            return change

        def gone(folder, names):
            (folder / names[0]).unlink()
            return names

        def link(folder, names):
            (folder / names[0]).rename(folder.parent / names[0])
            (folder / names[0]).symlink_to(folder.parent / names[0])
            return names

        for name, change, state in (
                ("the same bytes", lambda folder, names: names, "delivered"),
                ("PNGs that come back as smaller JPEGs", saved_anew, "delivered"),
                ("another order", lambda folder, names: names[::-1], "delivered"),
                ("no image", first_holds(b"Pebble"), "unsure"),
                ("an image that is cut", first_holds(PNG[:-1]), "unsure"),
                ("one fewer", lambda folder, names: names[:1], "unsure"),
                ("a copy that is gone", gone, "unsure"),
                ("a link in the folder", link, "unsure"),
                ("no name at all", lambda folder, names: [None] * len(names), "unsure"),
                ("one more", lambda folder, names: [*names, names[0]], "unsure")):
            with self.subTest(name):
                gate, box = self.gemini()
                # A send of an earlier row that stayed open must not decide this one.
                gate.transcript = self.root / value() / ".system_generated" / "logs" / "transcript.jsonl"
                gate.transcript.parent.mkdir(parents=True)
                gate.transcript.touch()
                box.transcript = gate.transcript
                box.uploads = gate.transcript.parents[2] / ".user_uploaded"
                box.uploads.mkdir()
                box.change = change
                gate.picture_seconds = 1.5
                answer = self.send(gate, shades(1, 2))
                self.assertEqual((answer["state"], box.keys), (state, ["path", "path", "text", "enter"]))

    @unittest.skipUnless(os.getuid(), "unprivileged gate")
    def test_gemini_second_send_of_the_same_pictures(self):
        for early, states in ((True, ("delivered", "delivered")), (False, ("unsure", "unsure"))):
            with self.subTest(early=early):
                text = "early" if early else "late"
                first, second = value(), value()
                gate, box = self.gemini("silent")
                gate.picture_seconds = 1.5
                self.assertEqual(self.send(gate, shades(1), text, first)["state"], "unsure")
                path = self.root / "Pebble.png"
                path.write_bytes(picture(1))
                if early:
                    box.write_record([path], text)
                # A new gate: the open send is known from the disk.
                gate, box = self.gemini()
                gate.picture_seconds = 1.5
                self.assertEqual(self.send(gate, shades(1), text, second)["state"], states[1])
                self.assertEqual(box.keys, ["path", "text", "enter"])
                answers = [self.send(gate, shades(1), text, submission) for submission in (first, second)]
                self.assertEqual(tuple(answer["state"] for answer in answers), states)
                self.assertEqual(box.keys, ["path", "text", "enter"])
                if early:
                    self.assertNotEqual(answers[0]["message_id"], answers[1]["message_id"])
                    continue
                info = gate.transcript.stat()
                request = {"transcript": f"{info.st_dev}:{info.st_ino}", "submissions": [first, second]}
                last = gate.transcript.read_text().splitlines()[-1]
                with gate.transcript.open("a") as out:
                    print(last, file=out)
                self.assertEqual(gate.picture_receipts(request), {}, "one step written twice is one message")
                box.write_record([path], text)
                found = gate.picture_receipts(request)
                self.assertEqual((set(found), len(set(found.values()))), ({first, second}, 2))
                self.assertEqual(box.keys, ["path", "text", "enter"])

    @unittest.skipUnless(os.getuid(), "unprivileged gate")
    def test_gemini_receipts_require_an_unused_step_in_the_same_transcript(self):
        for replaced in (False, True):
            with self.subTest(replaced=replaced):
                gate, box = self.gemini("silent")
                gate.picture_seconds = 1.5
                first, second = value(), value()
                self.assertEqual(self.send(gate, shades(1), "Moss", first)["state"], "unsure")
                path = self.root / "Pebble.png"
                path.write_bytes(picture(1))
                if replaced:
                    gate.transcript.rename(self.root / "Pebble.jsonl")
                    gate.transcript.touch()
                    box.write_record([path], "Moss")
                else:
                    box.write_record([path], "Moss")
                    self.assertEqual(self.send(gate, shades(1), "Moss", second)["state"], "unsure")
                    row = gate.transcript.read_text()
                    with gate.transcript.open("a") as out:
                        out.write(row)
                info = gate.transcript.stat()
                request = {"transcript": f"{info.st_dev}:{info.st_ino}", "submissions": [first, second]}
                found = gate.picture_receipts(request)
                self.assertEqual(set(found), set() if replaced else {first})

    @unittest.skipUnless(os.getuid(), "unprivileged gate")
    def test_gemini_answer_reaches_the_page(self):
        gate, box = self.gemini()
        self.serve(gate.endpoint, GeminiHandler, gate=gate)
        session = self.gemini_session(gate, gate.endpoint)

        def send(text):
            view = session.read()["generation"]
            record = self.store.save("rivet", "kite", value(), PNG, "image/png")
            submission = value()
            return record["id"], submission, session.send_pictures(self.store, "kite", text, view, submission, [record["id"]])

        def check(picture_id, submission):
            """The bubble of this submission shows its picture, and no other bubble does."""
            snap = session.read()
            row = next(row for row in snap["submissions"] if row["id"] == submission)
            bubbles = [event["message_id"] for event in snap["events"]
                       if [item["id"] for item in event.get("pictures", [])] == [picture_id]]
            self.assertEqual((row["state"], bubbles), ("delivered", [row["message_id"]]))

        picture_id, submission, answer = send("Moss")
        self.assertEqual(answer, {"state": "delivered"})
        check(picture_id, submission)
        keys = list(box.keys)
        self.assertEqual(send("")[2], {"state": "unsent", "reason": "text_needed"})
        self.assertEqual(box.keys, keys)
        box.mode, gate.picture_seconds = "silent", 1.5
        picture_id, submission, answer = send("Pebble")
        self.assertEqual(answer, {"state": "unsure"})
        self.assertEqual({row["id"]: row["state"] for row in session.read()["submissions"]}[submission], "unsure")
        keys = list(box.keys)
        box.write_record([self.owner / f"{picture_id}.png"], "Pebble")
        check(picture_id, submission)
        self.assertEqual(box.keys, keys)
        box.mode, box.cancel = "stays", True
        self.assertEqual(send("Juniper")[2], {"state": "unsent", "reason": "attached"})

    @unittest.skipUnless(os.getuid(), "unprivileged gate")
    def test_gemini_send_and_a_restart_of_both_sides(self):
        gate, box = self.gemini("silent")
        gate.picture_seconds = 1.5
        server = self.serve(gate.endpoint, GeminiHandler, gate=gate)
        session = self.gemini_session(gate, gate.endpoint)
        snap = session.read()
        self.assertTrue(snap["pictures"])
        record = self.store.save("rivet", "kite", value(), PNG, "image/png")
        submission = value()
        for restart in (False, True):
            if restart:
                self.store = pictures.Pictures(self.root)
                server.gate, other = self.gemini()
                session = self.gemini_session(gate, gate.endpoint)
                session.read()
            answer = session.send_pictures(self.store, "kite", "Moss", snap["generation"], submission, [record["id"]])
            self.assertEqual(answer["state"], "unsure")
        answer = self.send(server.gate, [(record, PNG)], "Moss", submission)
        self.assertEqual((answer["state"], box.keys, other.keys), ("unsure", ["path", "text", "enter"], []))

    @unittest.skipUnless(os.path.exists("/usr/bin/tmux") and os.getuid(), "requires non-root tmux")
    def test_gemini_edit_in_the_terminal_before_enter(self):
        pane = scratch.ShellPaneTests()
        self.addCleanup(pane.doCleanups)
        pane.setUp()
        pane.transcript = pane.root / "kite" / ".system_generated" / "logs" / "transcript.jsonl"
        pane.transcript.parent.mkdir(parents=True)
        pane.transcript.touch()
        pane.start(program="agy", source_text=MEDIA_AGENT)
        started = pane.gate
        gate = GeminiGate({
            "provider": "gemini", "owner_tag": started.probe_tag,
            "owner_process": {"pid": started.owner_pid, "start_ticks": started.owner_ticks},
            "tmux_socket": str(pane.socket), "gate_socket": str(started.endpoint), "transcript": str(pane.transcript),
            "input_lock": str(started.lock_path), "caller_uid": os.geteuid(), "pane": pane.pane,
            "automatic": started.automatic})
        native_call = gate.call

        def call(command, *args, **kwargs):
            if command == "if-shell" and "select-pane -d" in args[4] and not pane.bytes_received():
                pane.tmux("send-keys", "-l", "-t", pane.pane, "K")
                pane.until(lambda: "> MossK" in pane.tmux("capture-pane", "-p", "-t", pane.pane), "the typed key")
            return native_call(command, *args, **kwargs)

        gate.call = call
        answer = self.send(gate, batch())
        self.assertEqual((answer["state"], answer["reason"]), ("unsent", "attached"))
        self.assertEqual(pane.bytes_received(), b"K")
        shown = pane.tmux("capture-pane", "-p", "-t", pane.pane).splitlines()
        self.assertIn("> MossK", shown)
        self.assertIn(attached_row(1), shown)
