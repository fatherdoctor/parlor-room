"""Gemini pictures stay with their message when the server reads the transcript by another path than the gate."""

import json
import os
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from picture_delivery_rig import PNG, value
from parlor_room.pictures import Pictures
from parlor_room.sessions import Session
from parlor_room.transcript_parts import PICTURE_NOTICE, gemini_message_id

HOUR = 3600


def prompt(step, at, text="Moss", pictures=True):
    row = {"step_index": step, "source": "USER_EXPLICIT", "type": "USER_INPUT", "content": text,
           "created_at": datetime.fromtimestamp(at, timezone.utc).isoformat()}
    if pictures:
        row["media"] = [{"mime_type": "image/png", "uri": "file:///elsewhere/Kite.png"}]
    return row


class Chat:
    """One Gemini chat with a real list of pictures. The gate has the transcript under one path, the server under two."""

    def __init__(self, root, asked):
        self.gate_path = root / "gate.jsonl"
        self.gate_path.touch()
        self.server_path = root / "server.jsonl"
        os.link(self.gate_path, self.server_path)
        self.now = asked
        self.store = Pictures(root, clock=lambda: self.now)

    def write(self, *rows):
        with self.gate_path.open("a") as out:
            out.writelines(json.dumps(row) + "\n" for row in rows)

    def recorded(self, step, inode=0):
        """The ID that the gate makes; `inode` is added to the real one."""
        info = self.gate_path.stat()
        info = SimpleNamespace(st_dev=info.st_dev, st_ino=info.st_ino + inode)
        return gemini_message_id(self.gate_path, prompt(step, self.now), info)

    def submit(self, session="rivet"):
        """One send with a picture: the ID of the submission and that of the picture."""
        picture = self.store.save(session, "kite", value(), PNG, "image/png")["id"]
        submission = value()
        self.store.begin(submission, session, "kite", [picture], "Moss")
        return submission, picture

    def session(self, path=None):
        return Session({"id": "rivet", "label": "Rivet", "provider": "gemini",
                        "transcript": str(path or self.server_path)}, self.store)


class GeminiPicturePath(unittest.TestCase):
    def chat(self, asked):
        return Chat(Path(self.enterContext(tempfile.TemporaryDirectory())), asked)

    def assert_shown(self, events, picture, message):
        self.assertEqual([(event["text"], event.get("message_id"), [row["id"] for row in event.get("pictures", [])])
                          for event in events], [("Moss", message, [picture])])

    def assert_not_shown(self, events):
        self.assertEqual([event["text"] for event in events], ["Moss", PICTURE_NOTICE])
        self.assertFalse([event for event in events if "pictures" in event or "message_id" in event])

    def test_which_entry_gets_the_pictures(self):
        for name, step, recorded, inode, apart, one_path, session, shown in (
                ("another path", 14, 14, 0, 5, False, "rivet", True),
                ("another path, just inside the limit", 14, 14, 0, 599.8, False, "rivet", True),
                ("another path, just inside the limit before", 14, 14, 0, -599.8, False, "rivet", True),
                ("another path, just over the limit", 14, 14, 0, 600.3, False, "rivet", False),
                ("another path, just over the limit before", 14, 14, 0, -600.3, False, "rivet", False),
                ("one path", 14, 14, 0, 5, True, "rivet", True),
                ("one path, an hour", 14, 14, 0, HOUR, True, "rivet", True),
                ("another path, an hour later", 14, 14, 0, HOUR, False, "rivet", False),
                ("another path, an hour before", 14, 14, 0, -HOUR, False, "rivet", False),
                ("a longer step", 1460, 14, 0, 5, False, "rivet", False),
                ("a shorter step", 14, 1460, 0, 5, False, "rivet", False),
                ("another inode", 14, 14, 1, 5, False, "rivet", False),
                ("another session", 14, 14, 0, 5, False, "scout", False)):
            with self.subTest(name):
                # In the middle of a second: a time cut to whole seconds would be on the wrong side of the limit.
                asked = int(time.time()) - 2 * HOUR + 0.5
                chat = self.chat(asked)
                chat.write(prompt(step, asked + apart))
                submission, picture = chat.submit(session)
                message = chat.recorded(recorded, inode)
                chat.store.end(submission, "delivered", message)
                view = chat.session(chat.gate_path if one_path else None).read()
                if shown:
                    self.assert_shown(view["events"], picture, message)
                    self.assertEqual({row["id"]: row["message_id"] for row in view["submissions"]}, {submission: message})
                else:
                    self.assert_not_shown(view["events"])

    def test_an_older_page(self):
        now = int(time.time()) - 0.5
        for name, apart, shown in (("near", 5, True), ("just inside the limit before", -599.8, True),
                                   ("just over the limit", 600.3, False), ("an hour away", HOUR, False)):
            with self.subTest(name):
                chat = self.chat(now - 4 * HOUR)
                chat.write(prompt(14, chat.now + apart),
                           *(prompt(step, now - 60, "Pebble", pictures=False) for step in range(100, 200)))
                submission, picture = chat.submit()
                message = chat.recorded(14)
                chat.store.end(submission, "delivered", message)
                session = chat.session()
                view = session.read()
                self.assertEqual({event["text"] for event in view["events"]}, {"Pebble"})
                page = session.adapter.earlier_page(view["generation"], view["earlier"])
                session.decorate(page, history=True)
                if shown:
                    self.assert_shown(page["events"], picture, message)
                else:
                    self.assert_not_shown(page["events"])

    def test_a_late_receipt_of_the_gate_counts_in_the_same_read(self):
        chat = self.chat(time.time() - 60)
        chat.write(prompt(14, chat.now + 5))
        submission, picture = chat.submit()
        chat.store.end(submission, "unsure")
        message = chat.recorded(14)
        session = chat.session()
        with patch.object(session.adapter, "late_receipts", return_value={submission: message}):
            self.assert_shown(session.read()["events"], picture, message)


if __name__ == "__main__":
    unittest.main()
