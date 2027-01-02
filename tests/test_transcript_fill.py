"""A view keeps at least five messages while the transcript grows by records that are no message.

All records are invented. The records that are no message are as long as the snapshots of files that Claude Code writes.
"""

import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from parlor_room.transcript import MAX_EVENTS, MAX_HISTORY_SCAN, MIN_MESSAGES, ReadBefore, TranscriptAdapter


PROVIDERS = ("claude", "gemini")
KIB = 1024
NOISE = 1536 * KIB


def names(start, stop):
    return [f"message {number:03}" for number in range(start, stop)]


class FillTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.files = self.step = 0
        read, self.fresh = ReadBefore.read, []

        def counted(blocks, source, start, end):
            self.fresh.append(0 if (start, end) in blocks.blocks else end - start)
            return read(blocks, source, start, end)

        patcher = patch.object(ReadBefore, "read", counted)
        patcher.start()
        self.addCleanup(patcher.stop)

    def record(self, provider, kind, body):
        """One line: a message, a step, or a record that has no row."""
        self.step += 1
        stamp = (datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat()
        if provider == "gemini":
            row = {"step_index": self.step, "created_at": stamp, "source": "MODEL", "type": "PLANNER_RESPONSE", "content": body}
            if kind == "step":
                row.update(type="GENERIC", status="DONE", content="ran", padding=body)
            elif kind == "none":
                row.update(source="SYSTEM", type="OTHER")
        else:
            row = {"type": "assistant", "timestamp": stamp, "message": {"role": "assistant", "content": body}}
            if kind == "step":
                call = {"type": "tool_use", "id": f"call-{self.step}", "name": "Read", "input": {}}
                row.update(message={"role": "assistant", "content": [call]}, padding=body)
            elif kind == "none":
                row = {"type": "file-history-snapshot", "snapshot": body}
        return json.dumps(row).encode() + b"\n"

    def messages(self, provider, bodies):
        return b"".join(self.record(provider, "message", body) for body in bodies)

    def noise(self, provider, size):
        return b"".join(self.record(provider, "none", "x" * (10 * KIB)) for _ in range(size // (10 * KIB) + 1))

    def adapter(self, provider, data):
        self.files += 1
        path = self.folder / f"conversation-{self.files}.jsonl"
        path.write_bytes(data)
        return TranscriptAdapter(path, provider=provider)

    def append(self, adapter, data):
        with adapter.path.open("ab") as target:
            target.write(data)

    def look(self, adapter):
        """One snapshot: the texts of its messages, and the snapshot. What the reader of a snapshot writes into its
        rows must not come back with the next one."""
        self.fresh.clear()
        view = adapter.snapshot()
        self.assertLessEqual(sum(self.fresh), MAX_HISTORY_SCAN)
        self.assertEqual(len({row["id"] for row in view["events"]}), len(view["events"]))
        view["rows"] = len(view["events"])
        texts = [row["text"] for row in view["events"] if row["kind"] == "message"]
        self.assertEqual(texts, sorted(texts))
        for row in view["events"]:
            row["text"] = "changed by the reader"
        return texts, view

    def whole(self, adapter, snapshot=None):
        """All messages, read as the page does with "Load earlier"."""
        texts, view = snapshot if snapshot is not None else self.look(adapter)
        cursor = view["earlier"]
        for _ in range(20):
            if cursor is None:
                return texts
            page = adapter.earlier_page(view["generation"], cursor)
            texts = [row["text"] for row in page["events"] if row["kind"] == "message"] + texts
            cursor = page["earlier"]
        self.fail("Load earlier did not reach the start")

    def test_records_that_are_no_message_never_empty_the_view(self):
        old = names(0, 20)
        # (name, what comes between two looks, all messages in the end, looks until the view is full)
        cases = (("one step", lambda provider: [self.noise(provider, NOISE)], old, 0),
                 ("steps of 100 KiB", lambda provider: [self.noise(provider, 100 * KIB) for _ in range(16)], old, 0),
                 ("messages in the part that no look had room for",
                  lambda provider: [self.messages(provider, names(20, 23)) + self.noise(provider, NOISE)
                                    + self.messages(provider, names(23, 24))], names(0, 24), 0),
                 ("cold start", None, old, 2))
        for provider in PROVIDERS:
            for name, steps, every, waits in cases:
                with self.subTest(provider=provider, case=name):
                    data = self.messages(provider, old)
                    if steps is None:
                        adapter = self.adapter(provider, data + self.noise(provider, NOISE))
                    else:
                        adapter = self.adapter(provider, data)
                        self.assertEqual(self.look(adapter)[0], old)
                        for added in steps(provider):
                            self.append(adapter, added)
                            first = self.look(adapter)
                            self.assertGreaterEqual(len(first[0]), MIN_MESSAGES)
                        # Paging before the next live look must include every message through the newest shown.
                        self.assertEqual(self.whole(adapter, first), every[:every.index(first[0][-1]) + 1])
                    for _ in range(waits):
                        self.look(adapter)
                    for _ in range(3):
                        self.assertGreaterEqual(len(self.look(adapter)[0]), MIN_MESSAGES)
                    self.assertEqual(self.whole(adapter), every)
                    self.append(adapter, self.messages(provider, ["message 900"]))
                    self.assertEqual(self.look(adapter)[0][-1], "message 900")
                    self.assertEqual(self.whole(adapter), [*every, "message 900"])

    def test_one_very_long_last_entry_does_not_empty_the_first_view(self):
        old, long = names(0, 20), 13 * KIB * KIB
        for provider in PROVIDERS:
            entry = self.record(provider, "message", "x" * long)
            # (name, what stands after the messages, what comes before the next message)
            cases = (("over the limit of one record", entry, b""),
                     ("under that limit and over one pass", self.record(provider, "message", "x" * NOISE), b""),
                     ("with a record that is no message after it", entry + self.record(provider, "none", "x"), b""),
                     ("with no line end yet", entry[:-1], b"\n"))
            for name, last, ending in cases:
                with self.subTest(provider=provider, case=name):
                    adapter = self.adapter(provider, self.messages(provider, old) + last)
                    view = adapter.snapshot()
                    self.assertEqual([row["text"] for row in view["events"]], old)
                    # `look` holds the next looks to the bytes of one pass: they do not read the long entry again.
                    self.assertEqual(self.look(adapter)[0], old)
                    self.append(adapter, ending + self.messages(provider, ["message 900"]))
                    self.assertEqual(self.look(adapter)[0][-1], "message 900")
                    self.assertEqual(self.whole(adapter), [*old, "message 900"])

    def test_load_earlier_skips_nothing_after_a_view_with_no_row(self):
        # (name, messages before the first look, its other records, messages added at the end, all messages)
        cases = (("messages far above", names(0, 20), 2 * NOISE, names(23, 24), names(0, 24)),
                 ("no message before", [], 100 * KIB, [], names(20, 23)))
        for provider in PROVIDERS:
            for name, old, size, last, every in cases:
                with self.subTest(provider=provider, case=name):
                    adapter = self.adapter(provider, self.messages(provider, old) + self.noise(provider, size))
                    self.assertEqual(self.look(adapter)[0], [])
                    self.append(adapter, self.messages(provider, names(20, 23)) + self.noise(provider, NOISE)
                                + self.messages(provider, last))
                    first = self.look(adapter)
                    self.assertEqual(first[0], last)
                    self.assertEqual(self.whole(adapter, first), every)
                    for _ in range(3):
                        self.assertEqual(self.whole(adapter), every)

    def test_another_file_shows_no_row_of_the_old_one(self):
        def replaced(path, data):
            other = path.with_suffix(".new")
            other.write_bytes(data)
            other.replace(path)

        for provider in PROVIDERS:
            for name, change in (("replaced", replaced), ("written again", Path.write_bytes),
                                 ("cut", lambda path, data: os.truncate(path, 0))):
                with self.subTest(provider=provider, case=name):
                    adapter = self.adapter(provider, self.messages(provider, names(0, 20)))
                    self.look(adapter)
                    self.append(adapter, self.noise(provider, NOISE))
                    old, previous = self.look(adapter)
                    self.assertTrue(old)
                    change(adapter.path, self.messages(provider, names(50, 52)) + self.noise(provider, NOISE))
                    new = [] if name == "cut" else names(50, 52)
                    for _ in range(4):
                        texts, view = self.look(adapter)
                        self.assertLessEqual(set(texts), set(new))
                        self.assertNotEqual(view["generation"], previous["generation"])
                    self.assertEqual((texts, view["earlier"]), (new, None))

    def test_a_long_run_of_steps_keeps_the_messages_and_a_short_view(self):
        for provider in PROVIDERS:
            with self.subTest(provider=provider):
                adapter = self.adapter(provider, self.messages(provider, names(0, 5)))
                self.look(adapter)
                for _ in range(12):
                    self.append(adapter, b"".join(self.record(provider, "step", "x" * (40 * KIB)) for _ in range(20)))
                    texts, view = self.look(adapter)
                    self.assertEqual(texts, names(0, 5))
                    self.assertLessEqual(view["rows"], MAX_EVENTS)


if __name__ == "__main__":
    unittest.main()
