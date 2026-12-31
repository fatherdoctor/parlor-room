"""Keep messages visible across a burst of transcript records without messages."""

import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from parlor_room.transcript import MAX_HISTORY_SCAN, TranscriptAdapter
from test_history_paging import claude_row, encode, timestamp


HIDDEN = encode({"type": "OTHER"}, 100 * 1024 - 1) + b"\n"


class TranscriptFillTests(unittest.TestCase):
    def test_a_burst_after_an_empty_look_leaves_no_hole(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "chat.jsonl"
            path.write_bytes(HIDDEN * 15)
            adapter = TranscriptAdapter(path)
            self.assertEqual(adapter.snapshot()["events"], [])
            with path.open("ab") as target:
                target.write(encode(claude_row(["Between"], 1)) + b"\n" + HIDDEN * 12)
            adapter.snapshot()
            snapshot = adapter.snapshot()
            rows, cursor = [event["text"] for event in snapshot["events"]], snapshot["earlier"]
            while cursor is not None:
                page = adapter.earlier_page(snapshot["generation"], cursor)
                rows, cursor = [event["text"] for event in page["events"]] + rows, page["earlier"]
            self.assertEqual(rows, ["Between"])

    def test_new_messages_after_a_burst_keep_the_previous_view(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "chat.jsonl"
            old = [f"Old message {number}" for number in range(20)]
            new = [f"New message {number}" for number in range(5)]
            path.write_bytes(b"".join(encode(claude_row([body], 1)) + b"\n" for body in old))
            adapter = TranscriptAdapter(path)
            adapter.snapshot()
            with path.open("ab") as target:
                target.write(HIDDEN * 15)
                target.write(b"".join(encode(claude_row([body], 1)) + b"\n" for body in new))
            first = adapter.snapshot()
            self.assertEqual([event["text"] for event in first["events"]], old)
            for _ in range(4):
                snapshot = adapter.snapshot()
            self.assertEqual([event["text"] for event in snapshot["events"]], old + new)

    def test_session_fields_come_back_after_the_owner_was_away(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "chat.jsonl"
            path.write_bytes(encode({**claude_row(["Hello"], 1), "gitBranch": "main"}) + b"\n")
            adapter = TranscriptAdapter(path)
            self.assertEqual(adapter.snapshot()["context"], {"branch": "main"})
            with patch.object(adapter, "owner_current", return_value=False):
                self.assertIsNone(adapter.snapshot()["generation"])
            self.assertEqual(adapter.snapshot()["context"], {"branch": "main"})

    def test_each_look_stays_within_the_read_limit(self):
        class CountedSource(io.BytesIO):
            read_bytes = 0

            def read(self, size=-1):
                data = super().read(size)
                self.read_bytes += len(data)
                return data

        chat = b"".join(encode(claude_row([f"Message {number}"], 1)) + b"\n" for number in range(20))
        payload = chat + HIDDEN * 25
        for sizes in ([len(payload)] * 4, [len(chat)] + [len(payload)] * 4):
            with self.subTest(looks=len(sizes)):
                adapter = TranscriptAdapter("unused")
                for size in sizes:
                    source = CountedSource(payload[:size])
                    info = os.stat_result((0, 123, 0, 0, 0, 0, size, 0, 0, 0))
                    events, _ = adapter.history(source, info, size)
                    self.assertLessEqual(source.read_bytes, MAX_HISTORY_SCAN)
                self.assertGreaterEqual(len(events), 5)

    def test_history_across_hidden_records(self):
        for provider in ("claude", "gemini"):
            for batch, with_message in ((1, False), (15, False), (15, True)):
                with (self.subTest(provider=provider, batch=batch, with_message=with_message),
                      tempfile.TemporaryDirectory() as folder):
                    path = Path(folder) / "chat.jsonl"
                    expected = [f"Message {number}" for number in range(20)]

                    def message(number, body):
                        if provider == "claude":
                            return claude_row([body], 1)
                        return {"step_index": number, "created_at": timestamp(1), "source": "USER_EXPLICIT",
                                "type": "USER_INPUT", "content": body}

                    def messages(events):
                        return [event["text"] for event in events if event["kind"] == "message"]

                    path.write_bytes(b"".join(encode(message(index, body)) + b"\n"
                                              for index, body in enumerate(expected)))
                    adapter = TranscriptAdapter(path, provider=provider)
                    first = adapter.snapshot()
                    first["events"][0]["text"] = "changed"
                    self.assertEqual(messages(adapter.snapshot()["events"]), expected)
                    hidden = HIDDEN
                    inside_burst = "Message inside the burst"
                    appended = [hidden] * 15
                    if with_message:
                        appended[3] += encode(message(20, inside_burst)) + b"\n"
                    with path.open("ab") as target:
                        for start in range(0, len(appended), batch):
                            target.writelines(appended[start:start + batch])
                            target.flush()
                            self.assertGreaterEqual(len(messages(adapter.snapshot()["events"])), 5)
                    if with_message:
                        expected.append(inside_burst)
                    self.assertEqual(messages(adapter.snapshot()["events"]), expected)

                    cold = TranscriptAdapter(path, provider=provider)
                    cold.snapshot()
                    snapshot = cold.snapshot()
                    self.assertGreaterEqual(len(messages(snapshot["events"])), 5)
                    rows = messages(snapshot["events"])
                    cursor = snapshot.get("earlier")
                    while cursor is not None:
                        page = cold.earlier_page(snapshot["generation"], cursor)
                        rows = messages(page["events"]) + rows
                        self.assertNotEqual(cursor, page["earlier"])
                        cursor = page["earlier"]
                    self.assertEqual(rows, expected)

                    with path.open("ab") as target:
                        target.write(encode(message(21, "Newest message")) + b"\n")
                    self.assertEqual(messages(cold.snapshot()["events"])[-1], "Newest message")

                    for replace in (False, True):
                        with self.subTest(replace=replace):
                            if replace:
                                replacement = path.with_suffix(".new")
                                replacement.write_bytes(hidden * 15)
                                replacement.replace(path)
                            else:
                                path.write_bytes(hidden * 15)
                            self.assertEqual(cold.snapshot()["events"], [])
                            with path.open("ab") as target:
                                target.write(encode(message(22, "New conversation")) + b"\n")
                            self.assertEqual(messages(cold.snapshot()["events"]), ["New conversation"])
