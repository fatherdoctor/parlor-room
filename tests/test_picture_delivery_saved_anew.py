"""Which send of a Gemini chat gets which record, when Antigravity CLI saves the pictures anew."""

import json
import os
import time
import unittest
from datetime import datetime, timezone

import test_picture_delivery_more as more
from picture_delivery_rig import DeliveryRig, picture, shades, value
from parlor_room import pictures


@unittest.skipUnless(os.getuid(), "unprivileged gate")
class SavedAnew(DeliveryRig):
    def chat(self):
        """A gate and a box that write no record by themselves; each record names JPEG copies."""
        gate, box = more.GeminiDelivery.gemini(self, "silent")
        gate.picture_seconds = 1.5
        box.change = more.saved_anew
        return gate, box

    def record(self, box, shade=1):
        path = self.root / "Pebble.png"
        path.write_bytes(picture(shade))
        box.write_record([path], "Moss")

    def receipts(self, gate, *submissions):
        info = gate.transcript.stat()
        found = gate.picture_receipts({"transcript": f"{info.st_dev}:{info.st_ino}", "submissions": list(submissions)})
        return {submission: message.rsplit(":", 1)[-1] for submission, message in found.items()}

    def test_sends_with_one_text_and_different_pictures_get_their_records_in_order(self):
        gate, box = self.chat()
        first, second = value(), value()
        for submission, shade in ((first, 1), (second, 2)):
            self.assertEqual(self.send(gate, shades(shade), "Moss", submission)["state"], "unsure")
        for shade, expected in (
                (1, {}),
                (2, {first: "step-1", second: "step-2"}),
                (3, {first: "step-1", second: "step-2"})):
            self.record(box, shade)
            self.assertEqual(self.receipts(gate, first, second), expected)

    def test_a_surplus_record_does_not_hold_up_the_oldest_send(self):
        gate, box = self.chat()
        submission = value()
        self.assertEqual(self.send(gate, shades(1), "Moss", submission)["state"], "unsure")
        self.record(box)
        self.record(box)
        self.assertEqual(self.receipts(gate, submission), {submission: "step-1"})

    def test_record_during_the_final_box_check_is_too_early(self):
        gate, box = self.chat()
        submission = value()

        def call(*args, **kwargs):
            result = box.call(*args, **kwargs)
            if result == b"frozen":
                self.assertEqual(box.entered, [])
                self.record(box, 2)
            return result

        gate.call = call
        self.assertEqual(self.send(gate, shades(1), "Moss", submission)["state"], "unsure")
        self.assertEqual(box.entered, [(1, "Moss")])
        self.assertEqual(self.receipts(gate, submission), {})
        self.record(box)
        self.assertEqual(self.receipts(gate, submission), {submission: "step-2"})

    def test_a_record_from_before_the_enter_proves_nothing(self):
        gate, box = self.chat()
        submission = value()
        self.record(box)
        self.assertEqual(self.send(gate, shades(1), "Moss", submission)["state"], "unsure")
        self.record(box)
        early, late = map(json.loads, gate.transcript.read_text().splitlines())
        # This record was appended after Enter, but its timestamp predates even the kept send row.
        [kept] = (self.owner / "gemini").iterdir()
        [pending] = json.loads(kept.read_text())
        written = late["created_at"]
        before_send = datetime.fromtimestamp(pending["time"] - 0.5, timezone.utc).isoformat()
        for stamp in ("2020-01-01T00:00:00+00:00", before_send):
            late["created_at"] = stamp
            gate.transcript.write_text(f"{json.dumps(early)}\n{json.dumps(late)}\n")
            self.assertEqual(self.receipts(gate, submission), {})
        late["created_at"] = written
        gate.transcript.write_text(f"{json.dumps(early)}\n{json.dumps(late)}\n")
        self.assertEqual(self.receipts(gate, submission), {submission: "step-2"})

    def test_a_record_time_in_whole_seconds_covers_the_second_of_the_enter(self):
        gate, box = self.chat()
        submission = value()
        self.assertEqual(self.send(gate, shades(1), "Moss", submission)["state"], "unsure")
        self.record(box)
        [kept] = (self.owner / "gemini").iterdir()
        [pending] = json.loads(kept.read_text())
        second = int(pending["time"])
        # An Enter late in its second: the program cuts the fraction off, so its record seems to be earlier.
        kept.write_text(json.dumps([{**pending, "time": second + 0.75}]))
        row = json.loads(gate.transcript.read_text())
        for at, expected in ((second - 1, {}), (second, {submission: "step-1"})):
            row["created_at"] = datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            gate.transcript.write_text(json.dumps(row) + "\n")
            self.assertEqual(self.receipts(gate, submission), expected)

    def test_a_kept_row_of_beta_5_loads(self):
        gate, box = self.chat()
        submission = value()
        self.assertEqual(self.send(gate, shades(1), "Moss", submission)["state"], "unsure")
        info = gate.transcript.stat()
        [kept] = (self.owner / "gemini").iterdir()
        kept.write_text(json.dumps([{
            "id": submission, "start": 0, "time": time.time(), "generation": f"{info.st_dev}:{info.st_ino}",
            "text": pictures.digest("Moss"), "pictures": [pictures.hashlib.sha256(picture(1)).hexdigest()]}]))
        self.record(box)
        self.assertEqual(self.receipts(gate, submission), {submission: "step-1"})
