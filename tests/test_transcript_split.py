"""Patches applied to `parlor_room.transcript` take effect across its split modules; a receipt survives a wall
clock that steps back a little."""

import json
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from parlor_room import transcript
from parlor_room.transcript import TranscriptAdapter


class TranscriptPatchTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "conversation.jsonl"

    def write_claude(self, texts, hours_ago=5):
        stamp = (datetime.now(timezone.utc) - timedelta(hours=hours_ago)).isoformat()
        rows = [
            {"type": "assistant", "timestamp": stamp,
             "message": {"role": "assistant", "content": [{"type": "text", "text": body}]}}
            for body in texts
        ]
        self.path.write_bytes(b"".join(json.dumps(row).encode() + b"\n" for row in rows))

    def test_patches_on_transcript_take_effect_in_moved_code(self):
        now = time.time()
        stamp = datetime.fromtimestamp(now - 1, timezone.utc).isoformat()
        receipt_row = {"type": "user", "timestamp": stamp, "message": {"role": "user", "content": "Rivet"}}

        def check_max_text():
            return transcript.text("abcdefgh")

        def check_clock_margin():
            return transcript.matches_receipt(receipt_row, "claude", "Rivet", now)

        def check_max_events():
            self.write_claude(["one", "two", "three", "four"])
            snapshot = TranscriptAdapter(self.path).snapshot()
            return len(snapshot["events"]), snapshot["earlier"] is not None

        def check_answered_lines():
            adapter = TranscriptAdapter(self.path)
            for number in ("1", "2"):
                card = {"id": number * 32, "summary": "Claude wants to run a command",
                        "parts": [{"name": "Command", "text": "echo Rivet"}]}
                adapter.keep_answer(card, "echo Rivet", "allowed", "allow", at=now)
            return len(adapter.answered)

        def check_unsure_seconds():
            adapter = TranscriptAdapter(self.path, input_socket="synthetic", provider="claude", input_uid=1000)
            adapter.registered_input = True
            adapter.answered["1" * 32] = ({"id": "1" * 32, "word": "unsure", "at": int(now) - 5}, "allow")
            adapter.exchange = Mock(side_effect=AssertionError("exchange should not run"))
            return adapter.permission_requests({"permissions": False})

        def check_open_transcript():
            self.write_claude(["one", "two", "three", "four"])
            adapter = TranscriptAdapter(self.path)
            view = adapter.snapshot()["generation"]
            end = self.path.stat().st_size
            with self.assertRaises(RuntimeError):
                adapter.earlier_page(view, end)
            return True

        cases = (
            ("MAX_TEXT", 4, check_max_text, "abcd"),
            ("RECEIPT_CLOCK_MARGIN", 0, check_clock_margin, False),
            ("MAX_EVENTS", 2, check_max_events, (2, True)),
            ("MAX_ANSWERED_LINES", 1, check_answered_lines, 1),
            ("UNSURE_SECONDS", 0, check_unsure_seconds, []),
            ("open_transcript", Mock(side_effect=RuntimeError("patched")), check_open_transcript, True),
        )
        for name, value, run, expected in cases:
            with self.subTest(name=name), patch.object(transcript, name, value):
                self.assertEqual(run(), expected)


class ClockStepBackReceiptTests(unittest.TestCase):
    def test_a_clock_that_steps_back_still_proves_the_send(self):
        base = 5_000_000.0

        def row_at(seconds):
            """A Claude user row for "Kite" with its timestamp `seconds` from the clock now."""
            stamp = datetime.fromtimestamp(base + seconds, timezone.utc).isoformat()
            return {"type": "user", "timestamp": stamp, "message": {"role": "user", "content": "Kite"}}

        # (sent_at from the clock now, recorded from the clock now, proves the send)
        cases = (
            (0.0, 0.0, True),      # no jump: the record of the send proves it
            (10.0, 0.0, True),     # the clock stepped back 10 s between the send and the record
            (4.0, 4.0, True),      # the clock stepped back 4 s between the record and the match
            (10.0, -5.0, True),    # the record lands 5 s before this look, 15 s below the send: the look comes more
            #                     # than the margin after the record, and the jump the record shows opens the floor
            (0.0, -10.0, False),   # no jump to see: a record from well before the send stays refused
            (100.0, -50.0, False),  # a record more than RECEIPT_CLOCK_STEP below the send proves nothing, even so
            (300.0, 300.0, False), # a matching row cannot excuse a five-minute rollback
        )
        for sent, recorded, proves in cases:
            with self.subTest(sent=sent, recorded=recorded), patch.object(time, "time", return_value=base):
                self.assertIs(transcript.matches_receipt(row_at(recorded), "claude", "Kite", base + sent), proves)
        # A row with no readable timestamp proves the send by its text alone, as the old reading did.
        plain = {"type": "user", "message": {"role": "user", "content": "Kite"}}
        self.assertIs(transcript.matches_receipt(plain, "claude", "Kite", base), True)


if __name__ == "__main__":
    unittest.main()
