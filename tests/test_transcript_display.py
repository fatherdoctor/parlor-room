"""Synthetic display records through the normal bounded JSONL parser."""

import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from parlor_room.transcript import Receipt, TranscriptAdapter


class TranscriptDisplayTests(unittest.TestCase):
    def test_claude_shows_full_tool_and_peer_text_without_matching_a_receipt(self):
        now = datetime.now(timezone.utc)
        note = "First line\n" + "x" * 20_000 + "\nLast line"
        records = [
            ("assistant", [
                {"type": "tool_use", "name": "SendMessage", "input": {"message": note}},
                {"type": "tool_use", "id": "example-tool", "name": "Bash",
                 "input": {"command": "example\nnext", "other": "hidden"}},
                {"type": "thinking", "thinking": "private"},
            ]),
            ("user", [
                {"type": "tool_result", "tool_use_id": "example-tool", "is_error": True, "content": [
                    {"type": "text", "text": note}, {"type": "image", "source": "private"},
                    {"type": "text", "text": "Final result line"},
                ]},
            ]),
        ]
        payload = "".join(json.dumps({"type": role, "timestamp": now.isoformat(),
                                      "message": {"role": role, "content": content}}) + "\n"
                          for role, content in records).encode("utf-8")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "example.jsonl"
            path.write_bytes(payload)
            with path.open("rb") as source:
                rows, _ = TranscriptAdapter(path).history(source, os.fstat(source.fileno()), len(payload))
                self.assertFalse(Receipt(note, "fixture", 0, now.timestamp()).find(source, "claude"))
        self.assertEqual([(row["kind"], row["text"], row["summary"]) for row in rows], [
            ("peer", note, "Peer message"), ("tool", "example\nnext", "Bash"),
            ("tool", note + "\nFinal result line", "Tool failed"),
        ])
        self.assertEqual(rows[0]["direction"], "sent")
        self.assertNotIn("direction", rows[1])
        self.assertEqual(rows[1]["call_id"], rows[2]["call_id"])
        self.assertTrue(rows[2]["failed"])


if __name__ == "__main__":
    unittest.main()
