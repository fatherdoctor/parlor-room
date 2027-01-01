"""The pictures of a Gemini message when the gate and the server read one transcript by two paths. All names are invented."""

import json
import os
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from parlor_room import pictures
from parlor_room.sessions import Session
from parlor_room.transcript import gemini_message_id

from picture_delivery_rig import PNG, value

NOTICE = "Image not shown"
TEXT = "Which shelf fits the plan?"
HOUR = 3600


def prompt(step, stamp):
    return {"step_index": step, "source": "USER_EXPLICIT", "type": "USER_INPUT", "content": TEXT,
            "created_at": datetime.fromtimestamp(stamp, timezone.utc).isoformat(),
            "media": [{"mime_type": "image/png", "uri": "file:///elsewhere/Kite.png"}]}


def answer(step, stamp):
    return {"step_index": step, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE", "content": f"Answer {step}",
            "created_at": datetime.fromtimestamp(stamp, timezone.utc).isoformat()}


class GeminiPicturePath(unittest.TestCase):
    def chat(self, *, linked=True, step=14, recorded_step=14, other_file=False, apart=0, answers=1):
        """A delivered submission, `apart` seconds before its entry, and the session of the server. Returns the session,
        the ID of the picture and the recorded ID."""
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        gate_path, server_path = root / "gate" / "transcript.jsonl", root / "server" / "transcript.jsonl"
        gate_path.parent.mkdir()
        server_path.parent.mkdir()
        # Older than two hours, so that a long chat puts the message on an older page.
        stamp = time.time() - 3 * HOUR
        rows = [prompt(step, stamp), *(answer(step + n, stamp + n) for n in range(1, answers + 1))]
        gate_path.write_text("".join(json.dumps(row) + "\n" for row in rows))
        os.link(gate_path, server_path)
        info = gate_path.stat()
        recorded = gemini_message_id(gate_path, prompt(recorded_step, stamp), SimpleNamespace(
            st_dev=info.st_dev, st_ino=info.st_ino + int(other_file)))

        store = pictures.Pictures(root, clock=lambda: stamp - apart)
        picture = store.save("rivet", "kite", value(), PNG, "image/png")["id"]
        submission = store.begin(value(), "rivet", "kite", [picture], TEXT)
        store.end(submission.id, "delivered", recorded)
        session = Session({"id": "rivet", "label": "Rivet", "provider": "gemini",
                           "transcript": str(server_path if linked else gate_path)}, pictures.Pictures(root))
        return session, picture, recorded

    def check(self, events, picture, recorded):
        """The one message of the person has the picture and the recorded ID, and no line stands under it."""
        sent = [event for event in events if event["role"] == "user"]
        self.assertEqual([(event["text"], event.get("message_id"), [row["id"] for row in event.get("pictures", [])])
                          for event in sent], [(TEXT, recorded, [picture])])
        self.assertNotIn(NOTICE, [event["text"] for event in events])

    def test_the_entry_has_the_pictures_of_its_submission(self):
        for name, fields, found in (
                ("two paths", {}, True),
                ("two paths, some minutes apart", {"apart": 540}, True),
                ("one path", {"linked": False}, True),
                ("one path, an hour apart", {"linked": False, "apart": HOUR}, True),
                ("a longer step is recorded", {"recorded_step": 1460}, False),
                ("a shorter step is recorded", {"step": 1460}, False),
                ("another inode", {"other_file": True}, False),
                ("two paths, an hour before", {"apart": HOUR}, False),
                ("two paths, an hour after", {"apart": -HOUR}, False)):
            with self.subTest(name):
                session, picture, recorded = self.chat(**fields)
                view = session.read()
                self.assertEqual([row["message_id"] for row in view["submissions"]], [recorded])
                if found:
                    self.check(view["events"], picture, recorded)
                else:
                    self.assertFalse(any("pictures" in event or "message_id" in event for event in view["events"]))
                    self.assertIn(NOTICE, [event["text"] for event in view["events"]])

    def test_an_older_page_has_them_too(self):
        session, picture, recorded = self.chat(answers=100)
        view = session.read()
        self.assertNotIn(TEXT, [event["text"] for event in view["events"]])
        page = session.adapter.earlier_page(view["generation"], str(view["earlier"]))
        session.decorate(page, history=True)
        self.check(page["events"], picture, recorded)


if __name__ == "__main__":
    unittest.main()
