"""The Gemini half of tests/test_picture_delivery.py, moved whole, so that each of the two files stays under
1,000 lines. The stand-ins and the setup come from tests/picture_delivery_rig.py."""

import os
import unittest
from unittest.mock import patch

import test_gemini_terminal as gemini_terminal
import test_owner_gate as scratch
from picture_delivery_rig import (MEDIA_AGENT, DeliveryRig, MediaBox, PNG, batch, picture, shades,
                                  value)
from parlor_room import pictures
from parlor_room.gemini_terminal import GeminiGate, GeminiHandler
from parlor_room.sessions import Session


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
        gate.pictures_tried = True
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
                ("only", "", 0, 1, "", "path enter", "delivered", None, 0),
                ("turn", "", 0, 1, "Moss", "path text enter", "delivered", None, 0),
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
    def test_gemini_takes_no_picture_before_a_person_has_tried_it(self):
        gate, box = self.gemini()
        del gate.pictures_tried
        self.assertIs(gate.status()["pictures"], False)
        self.assertEqual((self.send(gate, batch())["state"], box.keys), ("unsent", []))

    @unittest.skipUnless(os.getuid(), "unprivileged gate")
    def test_gemini_receipt_needs_the_same_bytes_in_their_order(self):
        def other(folder, names):
            (folder / names[0]).write_bytes(picture(9))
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
                ("other bytes", other, "unsure"),
                ("another order", lambda folder, names: names[::-1], "unsure"),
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

        for text in ("Moss", ""):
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
            answer = session.send_pictures(self.store, "kite", "", snap["generation"], submission, [record["id"]])
            self.assertEqual(answer["state"], "unsure")
        answer = self.send(server.gate, [(record, PNG)], "", submission)
        self.assertEqual((answer["state"], box.keys, other.keys), ("unsure", ["path", "enter"], []))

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
        gate.pictures_tried = True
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
