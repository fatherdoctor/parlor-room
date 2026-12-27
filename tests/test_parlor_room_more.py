"""The transcript tests moved whole from tests/test_parlor_room.py, so each of the two files stays under 1,000 lines.

The `event` helper stays in tests/test_parlor_room.py and this file imports it.
"""

import io
import json
import os
import socket
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from parlor_room.sessions import Session
from parlor_room.transcript import MAX_HISTORY_SCAN, Receipt, TranscriptAdapter, display, matches_receipt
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
        self.check_budget_cursor(b"x" * (MAX_HISTORY_SCAN * 3))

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

    def receipt_session(self, directory, replies):
        path = Path(directory) / "conversation.jsonl"
        path.write_text(event("assistant", "start"), encoding="utf-8")
        adapter = TranscriptAdapter(path, "test.sock", input_uid=1234)
        return path, adapter, patch.object(adapter, "exchange", side_effect=replies)

    @staticmethod
    def append(path, row):
        row = {**row, "timestamp": datetime.now(timezone.utc).isoformat()}
        with path.open("a", encoding="utf-8") as target:
            target.write(json.dumps(row) + "\n")

    def test_idle_send_confirms_at_once(self):
        idle = {"generation": "owner", "ready": True, "phase": "idle"}
        with tempfile.TemporaryDirectory() as directory:
            path, adapter, gate = self.receipt_session(directory, [idle, {"accepted": True}, idle])
            with gate:
                adapter.send("hello", adapter.snapshot()["generation"])
                self.assertEqual(adapter.snapshot()["delivery"], "confirmed")

    def test_registered_session_accepts_new_input_while_receipt_is_pending(self):
        busy = {"generation": "owner", "ready": True, "phase": "busy", "owner_process": {"pid": 1, "start_ticks": 2}}
        with tempfile.TemporaryDirectory() as directory:
            replies = [busy, {"reason": "unconfirmed"}, busy, {"accepted": True}, busy]
            _, adapter, gate = self.receipt_session(directory, replies)
            with gate as exchange:
                generation = adapter.snapshot()["generation"]
                adapter.send("first", generation)
                self.assertTrue(adapter.snapshot()["send"])
                adapter.send("second", generation)
                self.assertEqual(adapter.snapshot()["delivery"], "confirmed")
                requests = [call.args[0] for call in exchange.call_args_list]
                self.assertEqual([r["text"] for r in requests if r["type"] == "send"], ["first", "second"])

    def test_what_a_running_turn_took_in_belongs_to_the_one_who_wrote_it(self):
        def shown(prompt, **extra):
            row = {"type": "attachment", "attachment": {"type": "queued_command", "prompt": prompt, "commandMode": "prompt", **extra}}
            return [(entry.kind, entry.role, entry.text) for entry in display(row)]

        words, block = "Second thought", [{"type": "text", "text": "Second thought"}]
        his = [("message", "user", words)]
        # The forms of Claude Code 2.1.355: from its app, from the terminal, and from an older version that names nobody.
        self.assertEqual(shown(block, origin={"kind": "human"}, humanTurn=True), his)
        self.assertEqual(shown(words, origin={"kind": "human"}), his)
        self.assertEqual(shown(words), his)
        # A colleague's message is never the person's, also when the turn takes it in.
        peer = shown(words, origin={"kind": "peer", "from": "uds:/invented.sock", "name": "Moss"}, isMeta=True)
        self.assertEqual([entry[:2] for entry in peer], [("peer", "system")])
        for extra in ({"origin": {"kind": "task-notification"}}, {"origin": {"kind": "something new"}}, {"isMeta": True},
                      {"origin": {"kind": "human"}, "commandMode": "task-notification"}):
            with self.subTest(extra=extra):
                self.assertEqual(shown(words, **extra), [])

    def test_mid_turn_send_confirms_from_queued_command(self):
        busy = {"generation": "owner", "ready": True, "phase": "busy"}
        with tempfile.TemporaryDirectory() as directory:
            path, adapter, gate = self.receipt_session(directory, [busy, {"reason": "unconfirmed"}, busy, busy])
            with gate:
                adapter.send("mid-turn note", adapter.snapshot()["generation"])
                self.assertEqual(adapter.snapshot()["delivery"], "pending")
                self.append(path, {"type": "attachment", "attachment": {
                    "type": "queued_command", "prompt": "mid-turn note", "commandMode": "prompt"}})
                self.assertEqual(adapter.snapshot()["delivery"], "confirmed")

    def test_the_word_on_a_delivery_names_the_message_of_the_page(self):
        from parlor_room import sessions
        adapter = Mock(supports_approvals=False, multiline=False)
        with patch.dict(sessions.ADAPTERS, {"sample": lambda config: adapter}):
            session = sessions.Session({"id": "one", "label": "One", "provider": "sample", "send": True})
        session.adapter.snapshot.side_effect = lambda: {**Session.unavailable(), "delivery": "confirmed"}
        session.adapter.send.return_value = "confirmed"
        self.assertIsNone(session.read()["delivery_id"], "a message from before this server, or from a terminal")
        session.send("Hello", "g", "ab" * 16)
        self.assertEqual(session.read()["delivery_id"], "ab" * 16)
        session.adapter.send.side_effect = ValueError
        with self.assertRaises(ValueError):
            session.send("Refused", "g", "cd" * 16)
        self.assertEqual(session.read()["delivery_id"], "ab" * 16, "a refused message has no delivery")
        session.adapter.snapshot.side_effect = Session.unavailable
        self.assertNotIn("delivery_id", session.read())
        # This session shows no approvals, so its read carries no open question and no line of one that was answered.
        request = {"id": "b" * 32, "summary": "Claude Code asks to run a command.", "choices": [{"id": "deny"}]}
        session.adapter.snapshot.side_effect = lambda: {**Session.unavailable(), "pending": [request],
                                                        "answered": [request]}
        shown = session.read()
        self.assertEqual(shown["pending"], [])
        self.assertNotIn("answered", shown)

    def test_a_message_in_the_queue_of_claude_code_is_confirmed_while_the_turn_runs(self):
        # The rows of Claude Code 2.1.355: the queue at Enter, and the prompt when the turn before it ends.
        busy = {"generation": "owner", "ready": True, "phase": "busy"}
        text = "A note about the tides.  \n\nCheck it again when the turn ends."
        marked = f'<pasted_content id="d616">\n{text}\n</pasted_content id="d616">'
        with tempfile.TemporaryDirectory() as directory:
            path, adapter, gate = self.receipt_session(directory, [busy, {"reason": "unconfirmed"}] + [busy] * 5)
            with gate:
                adapter.send(text, adapter.snapshot()["generation"])
                self.append(path, {"type": "queue-operation", "operation": "enqueue", "content": "another text"})
                self.append(path, {"type": "queue-operation", "operation": "remove", "content": text})
                self.assertEqual(adapter.snapshot()["delivery"], "pending")
                self.append(path, {"type": "queue-operation", "operation": "enqueue", "content": marked})
                snapshot = adapter.snapshot()
                self.assertEqual(snapshot["delivery"], "confirmed")
                self.assertEqual([event["text"] for event in snapshot["events"]], ["start"], "the queue is no part of the conversation")
                self.append(path, {"type": "queue-operation", "operation": "dequeue"})
                self.append(path, {"type": "user", "message": {"role": "user", "content": marked}})
                self.assertEqual([event["text"] for event in adapter.snapshot()["events"]], ["start", text])

    def queue_session(self, directory, looks):
        """A busy session whose gate confirms each message, with the rows of Claude Code 2.1.355 for its queue."""
        busy = {"generation": "owner", "ready": True, "phase": "busy", "owner_process": {"pid": 1, "start_ticks": 2}}
        path, adapter, gate = self.receipt_session(directory, looks(busy, {"accepted": True}))
        self.enterContext(gate)
        return path, adapter

    def test_a_message_that_leaves_the_queue_unread_is_taken_back(self):
        with tempfile.TemporaryDirectory() as directory:
            path, adapter = self.queue_session(directory, lambda busy, yes: [busy, yes, yes, busy, busy, busy, busy, busy])
            generation = adapter.snapshot()["generation"]
            for name, message in (("a" * 32, "First"), ("b" * 32, "Second")):
                adapter.send(message, generation, name)
                self.append(path, {"type": "queue-operation", "operation": "enqueue", "content": message})
            self.assertNotIn("taken_back", adapter.snapshot())
            # A turn takes one in: the queue loses it, and the entry shows it.
            self.append(path, {"type": "queue-operation", "operation": "remove", "content": "First", "reason": "absorbed_mid_turn"})
            taken_in = {"type": "attachment", "attachment": {"type": "queued_command", "prompt": "First", "commandMode": "prompt",
                                                             "source_uuid": "9a67e2eb-2d74-46a3-bb5d-6e6f515c12e5"}}
            self.append(path, taken_in)
            self.append(path, taken_in)
            snapshot = adapter.snapshot()
            self.assertNotIn("taken_back", snapshot)
            [shown] = [event for event in snapshot["events"] if event["role"] == "user"]
            self.assertEqual((shown["kind"], shown["text"]), ("message", "First"), "once, at the place where the turn took it in")
            self.assertEqual(snapshot["sent_as"], {shown["id"]: "a" * 32})
            # The person takes the other one back into the box of the terminal, and sends it from there.
            self.append(path, {"type": "queue-operation", "operation": "popAll", "content": "Second"})
            self.assertEqual(adapter.snapshot()["taken_back"], ["b" * 32])
            self.append(path, {"type": "queue-operation", "operation": "enqueue", "content": "Second"})
            self.assertNotIn("taken_back", adapter.snapshot())
            self.append(path, {"type": "user", "message": {"role": "user", "content": "Second"}})
            snapshot = adapter.snapshot()
            self.assertEqual(sorted(snapshot["sent_as"].values()), ["a" * 32, "b" * 32])

    def test_the_rows_after_a_second_send_are_about_the_second_message(self):
        first, second = "a" * 32, "b" * 32
        with tempfile.TemporaryDirectory() as directory:
            path, adapter = self.queue_session(directory, lambda busy, yes: [busy, yes, busy, yes, busy, busy, busy])
            generation = adapter.snapshot()["generation"]
            adapter.send("Ship it", generation, first)
            self.append(path, {"type": "queue-operation", "operation": "enqueue", "content": "Ship it"})
            self.append(path, {"type": "queue-operation", "operation": "popAll", "content": "Ship it"})
            self.assertEqual(adapter.snapshot()["taken_back"], [first])
            adapter.send("Ship it", generation, second)
            self.append(path, {"type": "queue-operation", "operation": "enqueue", "content": "Ship it"})
            self.assertEqual(adapter.snapshot()["taken_back"], [first], "the queue has the second one")
            self.append(path, {"type": "queue-operation", "operation": "dequeue"})
            self.append(path, {"type": "user", "message": {"role": "user", "content": "Ship it"}})
            self.assertEqual(list(adapter.snapshot()["sent_as"].values()), [second])
            self.append(path, {"type": "queue-operation", "operation": "popAll"})
            self.assertEqual(adapter.snapshot()["taken_back"], [first], "a message that was read is not taken back")

    def test_an_emptied_queue_takes_back_what_it_held_in_each_form(self):
        a, b, c = "a" * 32, "b" * 32, "c" * 32
        for content, taken in ((None, [a, b, c]), ("First\nSecond", [a, b]), ("Second", [b]), ("First Second", []), ("Firstly", [])):
            with self.subTest(content=content), tempfile.TemporaryDirectory() as directory:
                path, adapter = self.queue_session(directory, lambda busy, yes: [busy, yes, yes, yes, busy, busy])
                generation = adapter.snapshot()["generation"]
                for name, message in ((a, "First"), (b, "Second"), (c, "Third")):
                    adapter.send(message, generation, name)
                    self.append(path, {"type": "queue-operation", "operation": "enqueue", "content": message})
                self.append(path, {"type": "queue-operation", "operation": "popAll", **({"content": content} if content else {})})
                self.assertEqual(adapter.snapshot().get("taken_back", []), taken)

    def test_a_session_that_ends_or_changes_takes_its_queue_back(self):
        for end in ("process", "conversation"):
            with self.subTest(end=end), tempfile.TemporaryDirectory() as directory:
                path, adapter = self.queue_session(directory, lambda busy, yes: [busy, yes, busy] + [busy] * 3)
                adapter.send("Waits", adapter.snapshot()["generation"], "a" * 32)
                self.append(path, {"type": "queue-operation", "operation": "enqueue", "content": "Waits"})
                self.assertNotIn("taken_back", adapter.snapshot())
                if end == "process":
                    with patch.object(adapter, "owner_current", return_value=False), patch.object(adapter, "refresh_owner"):
                        self.assertEqual(adapter.snapshot()["taken_back"], ["a" * 32])
                else:
                    path.rename(path.with_suffix(".old"))
                    path.write_text(event("assistant", "new"), encoding="utf-8")
                    self.assertEqual(adapter.snapshot()["taken_back"], ["a" * 32])

    def test_a_message_that_holds_the_marks_of_a_paste_itself_is_confirmed(self):
        now = datetime.now(timezone.utc).isoformat()
        message = 'What is <pasted_content id="x">\none\n</pasted_content id="x"> in the log?'
        row = {"type": "user", "timestamp": now, "message": {"role": "user", "content": message}}
        self.assertTrue(matches_receipt(row, "claude", message, 0))
        self.assertFalse(matches_receipt(row, "claude", message + "!", 0))
        row["message"]["content"] = "What is one in the log?"
        self.assertFalse(matches_receipt(row, "claude", message, 0))

    def test_the_marks_of_a_paste_are_no_part_of_a_message(self):
        from parlor_room.transcript import claude_typed
        self.assertEqual(claude_typed('See <pasted_content id="a1">\none\ntwo\n</pasted_content id="a1"> and '
                                      '<pasted_content id="a2">\nthree\n</pasted_content id="a2">'), "See one\ntwo and three")
        for text in ('<pasted_content id="a1">\none\n</pasted_content id="a2">', "<pasted_content> in a question", None, [1]):
            self.assertEqual(claude_typed(text), text)

    def timed_out(self, directory, clock):
        """A send whose receipt ran out while the session sat idle; returns the transcript and adapter."""
        idle = {"generation": "owner", "ready": True, "phase": "idle"}
        path, adapter, gate = self.receipt_session(directory, [idle, {"reason": "unconfirmed"}] + [idle] * 20)
        self.enterContext(gate)
        adapter.send("slow note", adapter.snapshot()["generation"])
        for _ in range(4):
            clock[0] += 2
            snapshot = adapter.snapshot()
        self.assertEqual(snapshot["delivery"], "unconfirmed")
        self.assertIsNone(adapter.receipt)
        self.assertTrue(snapshot["send"])
        return path, adapter

    def test_late_match_turns_the_warning_into_delivered(self):
        clock = [1000.0]
        with tempfile.TemporaryDirectory() as directory, \
                patch("parlor_room.transcript.time.monotonic", lambda: clock[0]):
            path, adapter = self.timed_out(directory, clock)
            clock[0] += 30
            self.assertEqual(adapter.snapshot()["delivery"], "unconfirmed", "truly absent so far: warn")
            self.append(path, {"type": "user", "message": {"role": "user", "content": "slow note"}})
            self.assertEqual(adapter.snapshot()["delivery"], "confirmed")

    def test_warning_expires_without_a_later_match(self):
        from parlor_room.transcript import LATE_RECEIPT_SECONDS
        clock = [1000.0]
        with tempfile.TemporaryDirectory() as directory, \
                patch("parlor_room.transcript.time.monotonic", lambda: clock[0]):
            path, adapter = self.timed_out(directory, clock)
            clock[0] += LATE_RECEIPT_SECONDS - 1
            self.assertEqual(adapter.snapshot()["delivery"], "unconfirmed")
            clock[0] += 2
            self.assertIsNone(adapter.snapshot()["delivery"])
            self.assertIsNone(adapter.late)
            # A match after the watch ended does not bring back a status.
            self.append(path, {"type": "user", "message": {"role": "user", "content": "slow note"}})
            self.assertIsNone(adapter.snapshot()["delivery"])

    def test_late_watch_does_not_follow_a_replacement_transcript(self):
        clock = [1000.0]
        with tempfile.TemporaryDirectory() as directory, \
                patch("parlor_room.transcript.time.monotonic", lambda: clock[0]):
            path, adapter = self.timed_out(directory, clock)
            path.rename(path.with_suffix(".old"))
            path.write_text(event("assistant", "start") + event("user", "slow note"), encoding="utf-8")
            self.assertEqual(adapter.snapshot()["delivery"], "unconfirmed")
            self.assertIsNone(adapter.late)

    def test_console_rejects_wrong_gate_peer_before_sending(self):
        with tempfile.TemporaryDirectory() as directory, socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
            endpoint = str(Path(directory) / "gate.sock")
            listener.bind(endpoint)
            listener.listen()
            adapter = TranscriptAdapter(Path(directory) / "conversation.jsonl", endpoint, input_uid=os.getuid() + 1)
            try:
                adapter.exchange({"type": "status"}, timeout=0.1)
            except (RuntimeError, OSError) as exc:
                self.assertIsInstance(exc, RuntimeError)
                self.assertIn("different user", str(exc))
            else:
                self.fail("The adapter accepted a socket owned by a different user")
            peer, _ = listener.accept()
            with peer:
                self.assertEqual(peer.recv(1), b"")

    def test_bound_transcript_hides_history_after_owner_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "conversation.jsonl"
            path.write_text(event("assistant", "Current history"), encoding="utf-8")
            adapter = TranscriptAdapter(path, owner_process={"pid": 123, "start_ticks": 456})
            with patch("parlor_room.transcript.process_start", return_value=456):
                self.assertEqual(adapter.snapshot()["events"][0]["text"], "Current history")
            for other in (None, 457):
                with patch("parlor_room.transcript.process_start", return_value=other):
                    moved = adapter.snapshot()
                self.assertEqual(moved["events"], [])
                self.assertIsNone(moved["generation"])
                self.assertFalse(moved["send"])
                self.assertIn("Session moved", moved["status"])

    def test_gemini_display_allowlist(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "transcript.jsonl"
            records = [
                {"step_index": 1, "source": "SYSTEM", "type": "SYSTEM_MESSAGE", "content": "internal"},
                {"step_index": 2, "source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "Hello"},
                {"step_index": 3, "source": "MODEL", "type": "PLANNER_RESPONSE", "content": "Hi", "thinking": "private"},
                {"step_index": 4, "source": "MODEL", "type": "GENERIC", "status": "ERROR", "content": "No such file"},
            ]
            path.write_text("".join(json.dumps(row) + "\n" for row in records), encoding="utf-8")
            result = TranscriptAdapter(path, provider="gemini").snapshot()["events"]
            self.assertEqual([row["text"] for row in result], ["Hello", "Hi", "No such file"])
            self.assertTrue(result[2]["failed"])
            self.assertEqual([row["role"] for row in result], ["user", "assistant", "system"])

    @unittest.skipUnless(hasattr(socket, "SO_PEERCRED") and os.geteuid() != 0,
                         "requires Linux peer credentials and an unprivileged owner user")
    def test_operator_gate_uses_current_generation_and_receipt(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "conversation"
            path.write_text(event("user", "Hello"), encoding="utf-8")
            endpoint = str(root / "gate")
            received = []
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
                listener.bind(endpoint)
                listener.listen(1)

                def gate():
                    for _ in range(3):
                        with listener.accept()[0] as client, client.makefile("rb") as stream:
                            request = json.loads(stream.readline())
                            if request["type"] == "status":
                                reply = {"ready": True}
                            else:
                                received.append(request)
                                reply = {"accepted": True}
                            client.sendall(json.dumps({"id": request["id"], **reply}).encode() + b"\n")

                adapter = TranscriptAdapter(path, endpoint, input_uid=os.getuid())
                worker = threading.Thread(target=gate, daemon=True)
                worker.start()
                first = adapter.snapshot()["generation"]
                adapter.send("To the owner", first)
                self.assertEqual(received[0]["transcript"], adapter.generation)
                self.assertEqual(received[0]["text"], "To the owner")
                path.rename(path.with_suffix(".old"))
                path.touch()
                self.assertNotEqual(adapter.snapshot()["generation"], first)
                worker.join(2)
                with self.assertRaises(ValueError):
                    adapter.send("Stale", first)
