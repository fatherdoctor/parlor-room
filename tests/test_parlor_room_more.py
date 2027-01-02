"""The transcript tests moved whole from tests/test_parlor_room.py, and the delivery, queue and gate tests on to
tests/test_parlor_room_more_2.py, so the two files of this split stay at 600 working lines or fewer each.

The `event` helper stays in tests/test_parlor_room.py and each of these two files imports it.
"""

import io
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from parlor_room.transcript import MAX_HISTORY_SCAN, MAX_PICTURE_SCAN, Receipt, TranscriptAdapter, matches_receipt
from test_parlor_room import event


class TranscriptTests(unittest.TestCase):
    def test_history_caps_one_row_and_resumes_without_loss(self):
        now = datetime.now(timezone.utc)
        for age in (timedelta(minutes=5), timedelta(hours=3)):
            with self.subTest(age=age), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "conversation.jsonl"
                row = json.loads(event("assistant", [
                    {"type": "text", "text": str(index)} for index in range(200)]))
                row["timestamp"] = (now - age).isoformat()
                path.write_text(json.dumps(row) + "\n")
                adapter = TranscriptAdapter(path)
                live = adapter.snapshot()
                # A byte cursor also exercises a first history page within a recent row.
                cursor = path.stat().st_size
                pages = []
                while cursor is not None:
                    page = adapter.earlier_page(live["generation"], str(cursor))
                    self.assertLessEqual(len(page["events"]), 80)
                    self.assertNotEqual(page["earlier"], cursor)
                    pages.insert(0, page["events"])
                    cursor = page["earlier"]
                self.assertEqual([len(page) for page in pages], [40, 80, 80])
                events = [item for page in pages for item in page]
                self.assertEqual([item["text"] for item in events], list(map(str, range(200))))
                self.assertEqual(len({item["id"] for item in events}), 200)
                if age > timedelta(hours=2):
                    self.assertEqual(len(live["events"]), 80)
                    self.assertIsNotNone(live["earlier"])

    def test_history_block_cursor_crosses_rows_and_checks_positions(self):
        now = datetime.now(timezone.utc) - timedelta(hours=3)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "conversation.jsonl"
            records = []
            for start, stop in ((0, 175), (175, 205)):
                blocks = [{"type": "text", "text": str(i)} for i in range(start, stop)]
                blocks.insert(1, {"type": "thinking", "thinking": "hidden"})
                blocks.insert(3, {"type": "text", "text": ""})
                row = json.loads(event("assistant", blocks))
                row["timestamp"] = now.isoformat()
                records.append(json.dumps(row) + "\n")
            path.write_text("".join(records))
            adapter = TranscriptAdapter(path)
            live = adapter.snapshot()
            events = live["events"]
            self.assertEqual(len(events), 80)
            cursor = live["earlier"]
            while cursor is not None:
                page = adapter.earlier_page(live["generation"], cursor)
                self.assertLessEqual(len(page["events"]), 80)
                events = page["events"] + events
                cursor = page["earlier"]
            self.assertEqual([item["text"] for item in events], list(map(str, range(205))))
            self.assertEqual(len({item["id"] for item in events}), 205)
            for cursor in ("row:1:2", "row:0:2", "row:999999:2", "row:1:0", "row:1:-1", "row:bad:2"):
                with self.subTest(cursor=cursor), self.assertRaises(ValueError):
                    adapter.earlier_page(live["generation"], cursor)
            with self.assertRaises(ValueError):
                adapter.earlier_page("stale", live["earlier"])

    def test_history_request_budget_counts_all_skipped_rows(self):
        now = datetime.now(timezone.utc).isoformat()
        skipped = (b"not json\n", b"null\n", event("user", "undated").encode(),
                   (json.dumps({"type": "progress", "timestamp": now}) + "\n").encode())
        payload = b"".join(skipped) * (MAX_HISTORY_SCAN // sum(map(len, skipped)) * 3)

        class CountedSource(io.BytesIO):
            read_bytes = 0

            def read(self, size=-1):
                data = super().read(size)
                self.read_bytes += len(data)
                return data

        adapter = TranscriptAdapter("unused")
        source = CountedSource(payload)
        info = os.stat_result((0, 123, 0, 0, 0, 0, len(payload), 0, 0, 0))
        end = len(payload)
        pages = 0
        while end:
            source.read_bytes = 0
            rows, cursor = adapter.history(source, info, end, paging=True)
            self.assertEqual(rows, [])
            self.assertLessEqual(source.read_bytes + 1, MAX_HISTORY_SCAN)
            next_end = int(str(cursor).removeprefix("scan:")) if cursor else 0
            self.assertLess(next_end, end)
            end = next_end
            pages += 1
        self.assertGreater(pages, 1)

    def test_budget_cursor_preserves_rows_across_partial_record(self):
        self.check_budget_cursor((event("progress", "hidden") * 30000).encode())

    def test_budget_cursor_progresses_through_oversized_and_unfinished_records(self):
        self.check_budget_cursor(b"x" * (MAX_HISTORY_SCAN * 3) + b"\n")
        # With no message after it, one look passes a record of up to MAX_PICTURE_SCAN. This one needs a cursor.
        self.check_budget_cursor(b"x" * (MAX_PICTURE_SCAN + MAX_HISTORY_SCAN))

    def check_budget_cursor(self, skipped):
        now = datetime.now(timezone.utc).isoformat()
        def dated(body):
            return (json.dumps({"type": "assistant", "timestamp": now,
                                "message": {"role": "assistant", "content": body}}) + "\n").encode()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "conversation.jsonl"
            path.write_bytes(dated("oldest") + skipped)
            if skipped.endswith(b"\n"):
                with path.open("ab") as target:
                    target.write(dated("newest"))
            adapter = TranscriptAdapter(path)
            snapshot = adapter.snapshot()
            texts = [row["text"] for row in snapshot["events"]]
            cursor = snapshot["earlier"]
            self.assertIsNotNone(cursor)
            for _ in range(10):
                page = adapter.earlier_page(snapshot["generation"], cursor)
                texts = [row["text"] for row in page["events"]] + texts
                if page["earlier"] is None:
                    break
                self.assertNotEqual(page["earlier"], cursor)
                cursor = page["earlier"]
            else:
                self.fail("History cursor did not reach the start")
            self.assertEqual(texts, ["oldest", "newest"] if skipped.endswith(b"\n") else ["oldest"])

    def test_recent_claude_history_survives_the_row_and_byte_floors(self):
        now = datetime.now(timezone.utc)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "conversation.jsonl"
            with path.open("w", encoding="utf-8") as stream:
                for minute in range(121, -1, -1):
                    row = json.loads(event("user", f"{minute} " + "x" * 3000))
                    row["timestamp"] = (now - timedelta(minutes=minute)).isoformat()
                    stream.write(json.dumps(row) + "\n")
            with patch("parlor_room.transcript.time.time", return_value=now.timestamp()):
                events = TranscriptAdapter(path).snapshot()["events"]
            self.assertEqual([int(item["text"].split()[0]) for item in events], list(range(120, -1, -1)))

    def test_earlier_pages_stop_at_one_week_and_reject_a_replaced_file(self):
        now = datetime.now(timezone.utc)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "conversation.jsonl"
            with path.open("w") as stream:
                for hour in reversed(range(200)):
                    row = json.loads(event("assistant", str(hour)))
                    row["timestamp"] = (now - timedelta(hours=hour)).isoformat()
                    stream.write(json.dumps(row) + "\n")
            adapter = TranscriptAdapter(path)
            with patch("parlor_room.transcript.time.time", return_value=now.timestamp()):
                live = adapter.snapshot()
                first = adapter.earlier_page(live["generation"], live["earlier"])
                last = adapter.earlier_page(live["generation"], first["earlier"])
                self.assertIsNone(last["earlier"])
                rows = last["events"] + first["events"] + live["events"]
                self.assertEqual([int(row["text"]) for row in rows], list(reversed(range(169))))
                path.rename(path.with_suffix(".old"))
                path.write_text(event("assistant", "replacement"))
                with self.assertRaises(ValueError):
                    adapter.earlier_page(live["generation"], live["earlier"])

    def test_gemini_preserves_older_row_floor(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "conversation.jsonl"
            with path.open("w", encoding="utf-8") as stream:
                for step in range(85):
                    row = {"step_index": step, "source": "MODEL", "type": "PLANNER_RESPONSE",
                           "content": str(step), "created_at": "2000-01-01T00:00:00Z"}
                    stream.write(json.dumps(row) + "\n")
            events = TranscriptAdapter(path, provider="gemini").snapshot()["events"]
            self.assertEqual([int(item["text"]) for item in events], list(range(5, 85)))

    def test_duplicate_gemini_steps_keep_latest_and_do_not_use_the_row_floor(self):
        now = datetime.now(timezone.utc)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "conversation.jsonl"
            records = []
            for step, body in ((0, "older"), (1, "old text"), (1, "new text")):
                records.append({"step_index": step, "source": "MODEL", "type": "PLANNER_RESPONSE",
                                "content": body, "created_at": (now - timedelta(hours=3)).isoformat()})
            path.write_text("".join(json.dumps(row) + "\n" for row in records))
            with patch("parlor_room.transcript.MAX_EVENTS", 2):
                snapshot = TranscriptAdapter(path, provider="gemini").snapshot()
            self.assertEqual([row["text"] for row in snapshot["events"]], ["older", "new text"])
            self.assertIsNone(snapshot["earlier"])

    def test_claude_retries_keep_one_row_but_distinct_turns_can_repeat_text(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "conversation.jsonl"
            row = json.loads(event("assistant", "same words"))
            first = {**row, "uuid": "00000000-0000-4000-8000-000000000001"}
            other = {**row, "uuid": "00000000-0000-4000-8000-000000000002"}
            path.write_text("".join(json.dumps(record) + "\n" for record in (first, first, other)))
            rows = TranscriptAdapter(path).snapshot()["events"]
            self.assertEqual([row["text"] for row in rows], ["same words", "same words"])
            self.assertEqual(len({row["id"] for row in rows}), 2)

    def test_max_size_partial_record_is_displayed_and_confirmed_once_after_append(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "conversation.jsonl"
            line = event("user", "boundary").encode()
            split_at = len(line) // 2
            path.write_bytes(line[:split_at])
            adapter = TranscriptAdapter(path)
            receipt = Receipt("boundary", "fixture", 0, 0)
            with patch("parlor_room.transcript.MAX_TAIL", len(line) - 1):
                for chunk in (line[split_at:-1], line[-1:]):
                    self.assertEqual(adapter.snapshot()["events"], [])
                    with path.open("rb") as source:
                        self.assertFalse(receipt.find(source, "claude"))
                        self.assertEqual(receipt.offset, 0)
                    with path.open("ab") as target:
                        target.write(chunk)
                rows = adapter.snapshot()["events"]
                self.assertEqual([row["text"] for row in rows], ["boundary"])
                self.assertEqual(adapter.snapshot()["events"], rows)
                with path.open("rb") as source:
                    self.assertTrue(receipt.find(source, "claude"))
                    self.assertFalse(receipt.find(source, "claude"))

    def test_complete_records_and_rotation(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "conversation.jsonl"
            attachment = json.dumps({"type": "api-request-blob", "message": {"role": "user", "content": "private"}}) + "\n"
            path.write_text(attachment + event("user", "Hello") + event("assistant", [
                {"type": "thinking", "text": "Hidden"}, {"type": "text", "text": "Hi"},
            ]) + '{"partial":', encoding="utf-8")
            adapter = TranscriptAdapter(path)
            self.assertEqual([row["text"] for row in adapter.snapshot()["events"]], ["Hello", "Hi"])
            old = adapter.generation
            path.rename(path.with_suffix(".old"))
            path.write_text(event("assistant", "Recovered"), encoding="utf-8")
            self.assertEqual(adapter.snapshot()["events"][0]["text"], "Recovered")
            self.assertNotEqual(old, adapter.generation)

    def test_claude_hides_injected_rows_in_view_and_receipts(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "conversation.jsonl"
            row = {"type": "user", "message": {"role": "user", "content": "real prompt"}}
            hidden = [
                {**row, "isMeta": True},
                {**row, "isCompactSummary": True},
                {**row, "isSidechain": True},
                {**row, "message": {"role": "user", "content": "<system-reminder>synthetic</system-reminder>"}},
                {**row, "message": {"role": "user", "content": [
                    {"type": "text", "text": "<local-command-stdout>synthetic</local-command-stdout>"},
                ]}},
            ]
            for item in hidden:
                payload = item["message"]["content"]
                injected = payload if isinstance(payload, str) else payload[0]["text"]
                self.assertFalse(matches_receipt(item, "claude", injected, 0))
            path.write_text("".join(json.dumps(item) + "\n" for item in [*hidden, row]), encoding="utf-8")
            events = TranscriptAdapter(path).snapshot()["events"]
            self.assertEqual([(event["role"], event["text"]) for event in events], [("user", "real prompt")])

    def test_claude_shell_and_interruption_rows_are_plain_notices(self):
        notices = [
            "<bash-input>printf example</bash-input>",
            "<bash-stdout>example</bash-stdout><bash-stderr></bash-stderr>",
            "  <bash-stderr>example failure</bash-stderr>",
            "[Request interrupted by user]",
            "[Request interrupted by user for tool use]",
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "conversation.jsonl"
            for as_blocks in (False, True):
                with self.subTest(as_blocks=as_blocks):
                    def content(body):
                        return [{"type": "text", "text": body}] if as_blocks else body
                    path.write_text(event("user", "real prompt") + "".join(
                        event("user", content(body)) for body in notices
                    ) + event("assistant", "reply"), encoding="utf-8")
                    rows = TranscriptAdapter(path).snapshot()["events"]
                    expected = [("message", "user", "real prompt")]
                    expected += [("notice", "system", body) for body in notices]
                    expected += [("message", "assistant", "reply")]
                    self.assertEqual([(row["kind"], row["role"], row["text"]) for row in rows], expected)
                    for body in notices:
                        with path.open("rb") as source:
                            self.assertFalse(Receipt(body, "fixture", 0, 0).find(source, "claude"))

    def test_claude_notice_detection_preserves_turns_and_mixed_blocks(self):
        prompt = "Explain [Request interrupted by user] and <bash-stdout>"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "conversation.jsonl"
            path.write_text(event("user", [
                {"type": "text", "text": "[Request interrupted by user]"},
                {"type": "text", "text": prompt},
                {"type": "tool_result", "content": "recorded tool output"},
            ]) + event("assistant", "[Request interrupted by user]") + event("user", prompt),
                            encoding="utf-8")
            rows = TranscriptAdapter(path).snapshot()["events"]
            self.assertEqual([(row["kind"], row["role"]) for row in rows], [
                ("notice", "system"), ("message", "user"), ("tool", "system"),
                ("message", "assistant"), ("message", "user"),
            ])
            self.assertEqual(rows[2]["text"], "recorded tool output")
            with path.open("rb") as source:
                self.assertTrue(Receipt(prompt, "fixture", 0, 0).find(source, "claude"))

    def test_valid_json_without_newline_waits_for_complete_record(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "conversation.jsonl"
            path.write_text(event("user", "pending").rstrip("\n"), encoding="utf-8")
            adapter = TranscriptAdapter(path)
            receipt = Receipt("pending", "fixture", 0, 0)
            self.assertEqual(adapter.snapshot()["events"], [])
            with path.open("rb") as source:
                self.assertFalse(receipt.find(source, "claude"))
            self.assertEqual(receipt.offset, 0)
            with path.open("a", encoding="utf-8") as target:
                target.write("\n")
            self.assertEqual(adapter.snapshot()["events"][0]["text"], "pending")
            with path.open("rb") as source:
                self.assertTrue(receipt.find(source, "claude"))

    def test_slow_status_preserves_generation_and_receipt_until_owner_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "conversation.jsonl"
            path.write_text(event("assistant", "start"), encoding="utf-8")
            adapter = TranscriptAdapter(path, "test.sock", input_uid=1234)
            ready = {"generation": "first", "ready": True}
            replies = [ready, {"reason": "unconfirmed"}, TimeoutError(), ready,
                       {**ready, "generation": "second"}]
            with patch.object(adapter, "exchange", side_effect=replies):
                generation = adapter.snapshot()["generation"]
                adapter.send("first message", generation)
                receipt = adapter.receipt
                slow = adapter.snapshot()
                self.assertEqual(slow["generation"], generation)
                self.assertEqual(slow["delivery"], "pending")
                self.assertIs(adapter.receipt, receipt)
                self.assertFalse(slow["send"])
                self.assertIn("slow", slow["status"])
                resumed = adapter.snapshot()
                self.assertEqual(resumed["generation"], generation)
                self.assertEqual(resumed["delivery"], "pending")
                changed = adapter.snapshot()
                self.assertNotEqual(changed["generation"], generation)
                self.assertEqual(changed["delivery"], "unconfirmed")
                with self.assertRaisesRegex(ValueError, "transcript changed"):
                    adapter.send("next draft", generation)

    def test_pending_receipt_cannot_move_to_a_replacement_transcript(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "conversation.jsonl"
            path.write_text(event("assistant", "start"), encoding="utf-8")
            adapter = TranscriptAdapter(path)
            adapter.snapshot()
            adapter.receipt = Receipt("pending", adapter.generation, path.stat().st_size, 0)
            adapter.delivery = "pending"
            path.rename(path.with_suffix(".old"))
            path.write_text(event("assistant", "start") + event("user", "pending"), encoding="utf-8")
            self.assertEqual(adapter.snapshot()["delivery"], "unconfirmed")

    def test_claude_mid_turn_input_is_a_receipt_only_in_its_own_form(self):
        now = datetime.now(timezone.utc).isoformat()

        def queued(prompt, **extra):
            return {"type": "attachment", "timestamp": now,
                    "attachment": {"type": "queued_command", "prompt": prompt, **extra}}

        for row in (queued("mid-turn"), queued("mid-turn", commandMode="prompt"),
                    queued([{"type": "text", "text": "mid-turn"}])):
            self.assertTrue(matches_receipt(row, "claude", "mid-turn", 0))
        for row in (queued("mid-turn", origin={"kind": "peer", "from": "uds:/invented.sock"}, isMeta=True),
                    queued("mid-turn", commandMode="bash"), {**queued("mid-turn"), "isSidechain": True},
                    {**queued("mid-turn"), "isMeta": True}, queued(["mid-turn"]),
                    queued([{"type": "text", "text": "mid-turn"}, {"type": "text", "text": "more"}]),
                    {"type": "attachment", "attachment": {"type": "silent_turn_reminder", "text": "mid-turn"}},
                    {"type": "attachment", "attachment": "mid-turn"},
                    {"type": "user", "attachment": {"type": "queued_command", "prompt": "mid-turn"}}):
            self.assertFalse(matches_receipt(row, "claude", "mid-turn", 0))
        injected = "<system-reminder>synthetic</system-reminder>"
        self.assertFalse(matches_receipt(queued(injected), "claude", injected, 0))
        old = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        self.assertFalse(matches_receipt({**queued("mid-turn"), "timestamp": old}, "claude", "mid-turn",
                                         datetime.now(timezone.utc).timestamp()))
        # Gemini receipts are unchanged.
        self.assertFalse(matches_receipt(queued("mid-turn"), "gemini", "mid-turn", 0))
