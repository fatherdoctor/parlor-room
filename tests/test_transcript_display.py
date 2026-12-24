"""Synthetic display records through the normal bounded JSONL parser."""

import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from parlor_room.codex_adapter import CodexAdapter
from parlor_room.masking import MASKED
from parlor_room.transcript import Receipt, TranscriptAdapter, display, display_gemini


def codex_text(body, person=False):
    row = {"type": "userMessage", "content": [{"type": "text", "text": body}]} if person else {"type": "agentMessage", "text": body}
    events = {}
    CodexAdapter("/no/socket", "thread")._remember({"id": "a", **row}, events)
    return events["a"]["text"]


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

    def test_each_agent_says_in_one_word_that_a_long_message_is_cut(self):
        for limit, show in (
                (6000, lambda body: display({"type": "assistant", "message": {"role": "assistant", "content": body}})[0].text),
                (6000, lambda body: display_gemini({"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "content": body})[0].text),
                (16384, lambda body: codex_text(body))):
            self.assertEqual(show("x" * limit), "x" * limit)
            self.assertEqual(show("x" * (limit + 1)), "x" * limit + "\n\n[shortened]")

    def test_a_long_message_of_the_person_says_that_it_is_cut(self):
        def claude(body):
            return display({"type": "user", "message": {"role": "user", "content": body}})

        def claude_mid_turn(body):
            return display({"type": "attachment", "attachment": {"type": "queued_command", "prompt": body}})

        def gemini(body):
            return display_gemini({"step_index": 1, "source": "USER_EXPLICIT", "type": "USER_INPUT", "content": body})

        for show in (claude, claude_mid_turn, gemini):
            for length, end in ((5999, ""), (6000, ""), (6001, "\n\n[shortened]")):
                with self.subTest(show=show.__name__, length=length):
                    self.assertEqual([(row.role, row.text) for row in show("x" * length)],
                                     [("user", "x" * min(length, 6000) + end)])
        for length, end in ((16383, ""), (16384, ""), (16385, "\n\n[shortened]")):
            self.assertEqual(codex_text("x" * length, person=True), "x" * min(length, 16384) + end)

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

    def test_transcript_owner_refreshes_from_authenticated_gate_after_restart(self):
        from unittest.mock import patch
        from parlor_room.transcript import process_start
        uid = os.geteuid()
        if uid == 0:
            self.skipTest("requires non-root uid")
        pid = os.getpid()
        ticks = process_start(pid)
        now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "session.jsonl"
            path.write_text(json.dumps({
                "type": "assistant", "timestamp": now,
                "message": {"role": "assistant", "content": [{"type": "text", "text": "Alive."}]},
            }) + "\n", encoding="utf-8")
            # Stale owner_process with NO input_socket must still fail closed as moved.
            ro = TranscriptAdapter(path, provider="claude", owner_process={"pid": pid, "start_ticks": ticks + 1})
            self.assertEqual(ro.snapshot()["status"], "Session moved. Ask the administrator to reconnect it.")

            # With an authenticated input_socket, a stale owner_process recovers via the gate's live same-UID owner_process.
            adapter = TranscriptAdapter(
                path,
                input_socket=str(Path(folder) / "gate.sock"),
                provider="claude",
                input_uid=uid,
                owner_process={"pid": pid, "start_ticks": ticks + 1},
            )
            calls = []
            def fake_exchange(request, timeout=0.7):
                calls.append(request)
                if request["type"] == "status":
                    return {
                        "ready": True, "reason": "ready", "phase": "idle",
                        "generation": "gen-restarted", "available": True,
                        "owner_process": {"pid": pid, "start_ticks": ticks},
                    }
                if request["type"] == "send":
                    self.assertEqual(request["owner_generation"], "gen-restarted")
                    return {"accepted": True}
                raise AssertionError(request)
            adapter.exchange = fake_exchange
            snap = adapter.snapshot()
            self.assertEqual(snap["status"], "Connected")
            self.assertTrue(snap["send"])
            self.assertEqual(adapter.owner_process, {"pid": pid, "start_ticks": ticks})
            self.assertEqual([e["text"] for e in snap["events"]], ["Alive."])
            adapter.send("Hello after restart", snap["generation"])
            self.assertEqual(calls[-1]["type"], "send")

            # A gate reporting a wrong-UID or dead owner_process must still fail closed as moved.
            adapter.owner_process = {"pid": pid, "start_ticks": ticks + 99}
            with patch("parlor_room.transcript._process_start_owned", return_value=None):
                moved = adapter.snapshot()
            self.assertEqual(moved["status"], "Session moved. Ask the administrator to reconnect it.")
            self.assertFalse(moved["send"])

    def test_claude_tool_steps_mask_token_shapes_and_keep_messages(self):
        now = datetime.now(timezone.utc)
        value = ("gh" + "p_") + "x" * 40
        records = [
            ("user", f"Person wrote {value}"),
            ("assistant", [
                {"type": "text", "text": f"Agent wrote {value}"},
                {"type": "tool_use", "id": "call-bash", "name": "Bash",
                 "input": {"command": f"curl -H 'Authorization: Bearer {value}' https://example.test"}},
                {"type": "tool_use", "id": "call-edit", "name": "Edit",
                 "input": {"path": "cfg.txt", "body": f"line1\n{value}\nline3"}},
            ]),
            ("user", [
                {"type": "tool_result", "tool_use_id": "call-bash", "is_error": False,
                 "content": [{"type": "text", "text": f"returned {value}"}]},
            ]),
        ]
        payload = "".join(json.dumps({"type": role, "timestamp": now.isoformat(),
                                      "message": {"role": role, "content": content}}) + "\n"
                          for role, content in records).encode("utf-8")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "mask.jsonl"
            path.write_bytes(payload)
            with path.open("rb") as source:
                rows, _ = TranscriptAdapter(path).history(source, os.fstat(source.fileno()), len(payload))
        by_kind = [(row["kind"], row["role"], row.get("summary", ""), row["text"]) for row in rows]
        self.assertEqual(by_kind[0], ("message", "user", "", f"Person wrote {value}"))
        self.assertEqual(by_kind[1], ("message", "assistant", "", f"Agent wrote {value}"))
        self.assertEqual(by_kind[2][0:3], ("tool", "system", "Bash"))
        self.assertIn(MASKED, by_kind[2][3])
        self.assertNotIn(value, by_kind[2][3])
        self.assertEqual(by_kind[3][0:3], ("tool", "system", "Edit"))
        self.assertIn(f"\\n{MASKED}\\n", by_kind[3][3])
        self.assertNotIn(value, by_kind[3][3])
        self.assertEqual(by_kind[4], ("tool", "system", "Tool result", f"returned {MASKED}"))


if __name__ == "__main__":
    unittest.main()
