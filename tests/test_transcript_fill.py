"""Keep messages visible across a burst of transcript records without messages."""

import tempfile
import unittest
from pathlib import Path

from parlor_room.transcript import TranscriptAdapter
from test_history_paging import claude_row, encode, timestamp


class TranscriptFillTests(unittest.TestCase):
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
                    hidden = encode({"type": "OTHER"}, 100 * 1024 - 1) + b"\n"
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
