"""The Antigravity CLI tests of test_picture_delivery.py, split so that each file stays under 1,000 lines."""

import hashlib
import json
import os
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import test_claude_terminal as terminal
import test_gemini_terminal as gemini_terminal
import test_owner_gate as scratch
from picture_delivery_rig import PNG, DeliveryRig, batch, picture, shades, value
from test_picture_delivery_third import MovingPane, check_moving_panes
from test_room_images import JPEG
from parlor_room import pictures
from parlor_room.gemini_terminal import GeminiGate, GeminiHandler
from parlor_room.messages import MessageError
from parlor_room.sessions import Session
from parlor_room.transcript import PICTURE_LEFT, gemini_message_id


class MediaBox(terminal.FakeTerminal):
    """Antigravity CLI: the number of attached pictures stands over the box, and each picture is copied under a new name."""

    def __init__(self, gate, mode="", draft="", count=0):
        super().__init__(gate.pane_pid, gate.probe_tag, gate.transcript)
        self.program = "agy"
        self.mode, self.draft, self.count = mode, draft, count
        self.off = False
        self.cancel = mode in ("cleared", "stays")  # the first try of Enter finds a changed pane
        self.paths = []
        self.uploads = gate.transcript.parents[2] / ".user_uploaded"
        self.change = lambda folder, names: names

    def above(self):
        return ["Scout ready", *(["  1 image(s) (Kite.png)"] if self.mode == "old" else []),
                *([f"  {self.count} media attached (Kite.png)"] if self.count else [])]

    def values(self):
        rows = self.draft.split("\n")
        return dict(super().values(), pane_input_off=int(self.off), cursor_x=2 + len(rows[-1]),
                    cursor_y=len(self.above()) + len(rows))

    def screen(self):
        shown = self.draft.replace("\n", "\n  ") or "\x1b[90mAsk anything\x1b[0m"
        return [*self.above(), "────", *("> " + shown).split("\n"), "────",
                "esc to cancel" if self.mode == "turn" else "? for shortcuts"]

    def write_record(self, paths, text):
        names = [value() + ".png" for _ in paths]
        for path, name in zip(paths, names):
            (self.uploads / name).write_bytes(Path(path).read_bytes())
        media = [{"mime_type": "image/jpeg" if name and name.endswith(".jpg") else "image/png",
                  **({"uri": f"file:///elsewhere/{name}"} if name else {})}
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
                if self.mode == "stops_busy":
                    self.mode = "turn"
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


class MovingMedia(MovingPane, MediaBox):
    """The box of Antigravity CLI in a pane that moves."""


# A stand-in for Antigravity CLI in a real tmux: a path alone in its paste becomes an attached picture. It writes down
# each key that is no paste.
MEDIA_AGENT = r'''import os, sys, tty
START, END = b"\x1b[200~", b"\x1b[201~"
count, box, held = 0, "", b""
def draw():
    rows = ["Agent ready"] + ([str(count) + " media attached"] if count else [])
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
        if held in (b"\r", b"\x15"):
            count, box = 0, ""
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
    def test_gemini_box(self):
        for mode, draft, attached, count, text, keys, state, reason, left in (
                ("one", "", 0, 1, "Moss", "path text enter", "delivered", None, 0),
                ("four", "", 0, 4, "Moss\nKite", "path path path path text enter", "delivered", None, 0),
                ("only", "", 0, 1, "", "", "unsent", "no_text", 0),
                ("busy words", "", 0, 1, "What does esc to cancel do?\nMoss", "path text enter", "delivered", None, 0),
                ("rule in the text", "", 0, 1, "Moss\n---\nKite", "path text enter", "delivered", None, 0),
                ("turn", "", 0, 1, "Moss", "", "unsent", "picture_later", 0),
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
    def test_gemini_pane_that_moves(self):
        def build():
            gate, _ = self.gemini()
            box = MovingMedia(gate)
            gate.call = box.call
            return gate, box

        check_moving_panes(self, build, [(1, "Moss")])

    @unittest.skipUnless(os.getuid(), "unprivileged gate")
    def test_gemini_gate_table(self):
        # One table for idle, busy, a draft and an attached picture, with text only and with a picture,
        # plus one row for a picture send that stops in the middle while a picture is attached.
        cases = (
            ("idle", "", "", 0, "text", ["text", "enter"], "confirmed", None),
            ("idle", "", "", 0, "picture", ["path", "text", "enter"], "delivered", None),
            ("busy", "turn", "", 0, "text", ["text", "enter"], "confirmed", None),
            ("busy", "turn", "", 0, "picture", [], "unsent", "picture_later"),
            ("draft", "", "Pebble", 0, "text", ["text", "enter"], "pending", None),
            ("draft", "", "Pebble", 0, "picture", [], "unsent", "draft"),
            ("attached", "", "", 1, "text", [], "refused", PICTURE_LEFT),
            ("attached", "", "", 1, "picture", [], "unsent", "attached"),
            ("stops in middle", "stops_busy", "", 0, "picture", ["path"], "unsent", "attached"),
        )
        for label, mode, draft, attached, kind, keys, outcome, reason in cases:
            with self.subTest(label=label, kind=kind):
                gate, box = self.gemini(mode, draft, attached)
                gate.send_seconds = 0.2
                if kind == "text":
                    gate.pictures_tried = False
                self.serve(gate.endpoint, GeminiHandler, gate=gate)
                session = self.gemini_session(gate, gate.endpoint)
                snap = session.read()
                if attached:
                    self.assertEqual(snap["status"], PICTURE_LEFT)
                if kind == "text":
                    if outcome == "refused":
                        with self.assertRaises(MessageError) as caught:
                            session.send("Moss", snap["generation"])
                        self.assertEqual(str(caught.exception), reason)
                    else:
                        self.assertEqual(session.send("Moss", snap["generation"]), outcome)
                else:
                    record = self.store.save("rivet", "kite", value(), PNG, "image/png")
                    answer = session.send_pictures(self.store, "kite", "Moss", snap["generation"], value(),
                                                   [record["id"]])
                    self.assertEqual((answer["state"], answer.get("reason")), (outcome, reason))
                self.assertEqual(box.keys, keys)
                if mode == "stops_busy":
                    session.refreshed = 0
                    after = session.read()
                    self.assertEqual(after["status"], PICTURE_LEFT)
                    with self.assertRaises(MessageError) as caught:
                        session.send("Kite", after["generation"])
                    self.assertEqual(str(caught.exception), PICTURE_LEFT)
                    self.assertEqual(box.keys, keys)

        gate, box = self.gemini("", count=1)

        def failed_capture(command, *args, **kwargs):
            if command == "capture-pane":
                raise OSError("capture failed")
            return box.call(command, *args, **kwargs)

        info = gate.transcript.stat()
        request = {"type": "send", "text": "Kite", "owner_generation": gate.generation,
                   "transcript": f"{info.st_dev}:{info.st_ino}"}
        with patch.object(gate, "call", side_effect=failed_capture):
            self.assertFalse(gate.send(request, gate.caller_uid))
        self.assertEqual(box.keys, [])

        # The new attachment row moves the prompt down after tmux reports the cursor.
        box.count = 0

        def redraw(command, *args, **kwargs):
            if command == "capture-pane":
                box.count = 1
            return box.call(command, *args, **kwargs)

        with patch.object(gate, "call", side_effect=redraw):
            self.assertFalse(gate.send(request, gate.caller_uid))
        self.assertEqual(box.keys, [])
        self.assertTrue(gate.attached_refused)

    @unittest.skipUnless(os.getuid(), "unprivileged gate")
    def test_gemini_sees_a_picture_over_every_draft(self):
        # A draft with a rule line of its own, and the cursor on each of its rows.
        for draft in ("Moss\n---\nKite", "Moss\nKite\nPebble"):
            for up in range(3):
                with self.subTest(draft=draft, up=up):
                    gate, box = self.gemini("", draft, 1)
                    place = box.values()
                    place.update(cursor_x=2, cursor_y=place["cursor_y"] - up)
                    box.values = lambda place=place: place
                    self.assertIsNone(gate.verify_submission())
                    self.assertTrue(gate.attached_refused)
                    self.assertTrue(gate.status()["attached"])

    @unittest.skipUnless(os.getuid(), "unprivileged gate")
    def test_gemini_pictures_as_the_gate_comes(self):
        # The gate as it comes tells the page that it takes pictures; the switch off takes none;
        # a picture without a text is refused with its reason.
        for switch, text, state, reason in (
                (True, "Moss", "delivered", None),
                (False, "Moss", "unsent", None),
                (True, "", "unsent", "no_text")):
            with self.subTest(switch=switch, text=text):
                gate, box = self.gemini()
                if not switch:
                    gate.pictures_tried = False
                self.assertIs(gate.status()["pictures"], switch)
                answer = self.send(gate, batch(1), text)
                self.assertEqual((answer["state"], answer.get("reason")), (state, reason))
                self.assertEqual(box.keys, ["path", "text", "enter"] if state == "delivered" else [])

    @unittest.skipUnless(os.getuid(), "unprivileged gate")
    def test_gemini_takes_no_picture_before_a_person_has_tried_it(self):
        # The gate as it comes takes pictures; the state in which pictures are not tried is now the switch turned
        # off by a person: the page is told none, and a send takes none and presses no key.
        gate, box = self.gemini()
        gate.pictures_tried = False
        self.assertIs(gate.status()["pictures"], False)
        self.assertEqual((self.send(gate, batch())["state"], box.keys), ("unsent", []))

    @unittest.skipUnless(os.getuid(), "unprivileged gate")
    def test_gemini_receipt_requires_an_image_for_each_attachment(self):
        def jpeg(folder, names):
            original = folder / names[0]
            converted = original.with_suffix(".jpg")
            converted.write_bytes(JPEG)
            original.unlink()
            return [converted.name, *names[1:]]

        def non_image(folder, names):
            (folder / names[0]).write_bytes(b"Moss")
            return names

        def gone(folder, names):
            (folder / names[0]).unlink()
            return names

        def link(folder, names):
            (folder / names[0]).rename(folder.parent / names[0])
            (folder / names[0]).symlink_to(folder.parent / names[0])
            return names

        for name, change, state in (
                ("the same bytes", lambda folder, names: names, "delivered"),
                ("smaller JPEG", jpeg, "delivered"),
                ("another order", lambda folder, names: names[::-1], "delivered"),
                ("a non-image", non_image, "unsure"),
                ("a copy that is gone", gone, "unsure"),
                ("a link in the folder", link, "unsure"),
                ("no name at all", lambda folder, names: [None] * len(names), "unsure"),
                ("one fewer", lambda folder, names: names[:-1], "unsure"),
                ("one more", lambda folder, names: [*names, names[0]], "unsure"),
                ("before Enter", lambda folder, names: names, "unsure")):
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
                if name == "before Enter":
                    path = self.root / "Kite.png"
                    path.write_bytes(PNG)
                    box.write_record([path, path], "Moss")
                    box.mode = "silent"
                gate.picture_seconds = 1.5
                answer = self.send(gate, shades(1, 2))
                self.assertEqual((answer["state"], box.keys), (state, ["path", "path", "text", "enter"]))

    @unittest.skipUnless(os.getuid(), "unprivileged gate")
    def test_gemini_sends_with_the_same_text_and_picture_count(self):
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
                    # Restore the kept row as written by beta 5 before starting the next gate.
                    kept, = (self.owner / "gemini").glob("*.json")
                    rows = json.loads(kept.read_text())
                    rows[0].pop("picture_count", None)
                    rows[0]["pictures"] = [hashlib.sha256(path.read_bytes()).hexdigest()]
                    kept.write_text(json.dumps(rows))
                    box.write_record([path], text)
                # A new gate: the open send is known from the disk.
                gate, box = self.gemini()
                gate.picture_seconds = 1.5
                self.assertEqual(self.send(gate, shades(2), text, second)["state"], states[1])
                self.assertEqual(box.keys, ["path", "text", "enter"])
                answers = [self.send(gate, shades(shade), text, submission)
                           for shade, submission in ((1, first), (2, second))]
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
                latest = gate.transcript.read_text().splitlines()[-1]
                self.assertEqual(found, {first: gemini_message_id(gate.transcript, json.loads(last), info),
                                         second: gemini_message_id(gate.transcript, json.loads(latest), info)})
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

        for text in ("Moss", "Scout"):
            with self.subTest(text):
                picture_id, submission, answer = send(text)
                self.assertEqual(answer, {"state": "delivered"})
                check(picture_id, submission)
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
        self.assertIn("1 media attached", shown)
