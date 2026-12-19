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
                {"type": "tool_use", "id": "send-example", "name": "SendMessage", "input": {"message": note}},
                {"type": "tool_use", "id": "example-tool", "name": "Bash",
                 "input": {"command": "example\nnext", "other": "kept"}},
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
            ("peer", note, "Peer message"), ("tool", 'example\nnext\n{\n  "other": "kept"\n}', "Bash"),
            ("tool", note + "\nFinal result line", "Tool failed"),
        ])
        self.assertEqual(rows[0]["direction"], "sent")
        self.assertEqual(rows[0]["call_id"], "send-example")
        self.assertNotIn("direction", rows[1])
        self.assertEqual(rows[1]["call_id"], rows[2]["call_id"])
        self.assertTrue(rows[2]["failed"])
        self.assertTrue(rows[2]["tool_result"])

    def test_claude_history_keeps_received_peers_and_native_durations(self):
        def message(role, content, **more):
            return {"type": role, "message": {"role": role, "content": content}, **more}

        def footer(value):
            return {"type": "system", "subtype": "turn_duration", "durationMs": value}

        peer_text = "First\n" + "y" * 20_000 + "\nLast"
        peer = {"origin": {"kind": "peer"}}
        inputs = {"file": "example.txt", "new_text": peer_text}
        records = [
            message("user", "First prompt"),
            message("assistant", "An earlier reply"),
            message("user", [{"type": "text", "text": peer_text}], isMeta=True, **peer),
            message("user", "No receipt", **peer),
            message("user", "Hidden", isMeta=True),
            message("user", "Hidden sidechain", isSidechain=True, **peer),
            message("assistant", [
                {"type": "tool_use", "name": "Edit", "input": inputs},
                {"type": "tool_use", "name": "PowerShell", "input": {"command": "Example command"}},
                {"type": "tool_use", "name": "SendMessage", "input": {"message": {"note": "Example"}}},
                {"type": "tool_use", "name": "SendMessage", "input": {"message": None, "content": "Fallback"}},
                {"type": "text", "text": "Final reply"},
            ]),
            message("user", [{"type": "tool_result", "content": [{"type": "image", "source": "image fixture"}]}]),
            footer(393),
            message("user", "Second prompt"),
            message("assistant", "Invalid duration"),
            footer(True),
            message("user", "Third prompt"),
            message("assistant", "No duration"),
            message("user", "Fourth prompt"),
            footer(2000),
            message("user", "Fifth prompt"),
            message("assistant", "Instant reply"),
            footer(0),
        ]
        now = datetime.now(timezone.utc)
        payload = "".join(json.dumps({**row, "timestamp": now.isoformat()}) + "\n" for row in records).encode("utf-8")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "example.jsonl"
            path.write_bytes(payload)
            with path.open("rb") as source:
                rows, _ = TranscriptAdapter(path).history(source, os.fstat(source.fileno()), len(payload))
                for note in (peer_text, "No receipt"):
                    self.assertFalse(Receipt(note, "fixture", 0, now.timestamp()).find(source, "claude"))

        received = [row for row in rows if row.get("direction") == "received"]
        self.assertEqual([(row["role"], row["text"]) for row in received], [
            ("system", peer_text), ("system", "No receipt"),
        ])
        self.assertFalse(any(row["text"].startswith("Hidden") for row in rows))
        self.assertEqual(json.loads(next(row["text"] for row in rows if row.get("summary") == "Edit")), inputs)
        self.assertIn("Example command", [row["text"] for row in rows])
        self.assertEqual([row["text"] for row in rows if row.get("direction") == "sent"],
                         [json.dumps({"note": "Example"}, indent=2), "Fallback"])
        self.assertIn("Image not shown", [row["text"] for row in rows])
        self.assertEqual({row["text"]: row.get("duration_seconds") for row in rows if row["role"] == "assistant"}, {
            "An earlier reply": None, "Final reply": 0.393, "Invalid duration": None, "No duration": None, "Instant reply": 0,
        })


if __name__ == "__main__":
    unittest.main()
