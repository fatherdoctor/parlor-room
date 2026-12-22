"""Paging a transcript back to its start shows every message exactly once.

The transcripts are random but seeded, and all text is invented. A failure names its seed.
"""

import json
import random
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID

from parlor_room.transcript import MAX_EVENTS, MAX_TAIL, TranscriptAdapter


MAX_PAGES = 100
# All ages stay hours away from the 2-hour and 7-day limits, so a slow run gives the same result.
AGES = (48, 5, 1)
NOT_JSON = (b"not json", b"", b'{"cut": ', b"\xff broken")
GEMINI_LABELS = {"DONE": "Tool step completed", "ERROR": "Tool step failed", "RUNNING": "Tool step in progress"}


def timestamp(hours):
    return (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()


def claude_row(texts, hours, role="assistant"):
    return {"type": role, "timestamp": timestamp(hours),
            "message": {"role": role, "content": [{"type": "text", "text": body} for body in texts]}}


def encode(row, size=None):
    """Encode one record. With a size, pad it with a field that the page does not show."""
    if size is not None:
        row = {**row, "padding": ""}
        row["padding"] = "x" * (size - len(json.dumps(row)))
    return json.dumps(row).encode()


def random_claude_row(rng, number, hours):
    texts = [f"message {number}.{index}" for index in range(rng.randint(1, 3))]
    row = claude_row(texts, hours, rng.choice(("user", "assistant")))
    blocks = row["message"]["content"]
    if row["type"] == "assistant" and rng.random() < 0.3:
        blocks.insert(rng.randint(0, len(blocks)), {"type": "thinking", "thinking": f"hidden {number}"})
    if rng.random() < 0.5:
        row["uuid"] = str(UUID(int=rng.getrandbits(128)))
    return row, texts


def random_gemini_row(rng, number, hours):
    row = {"step_index": number, "created_at": timestamp(hours)}
    body = f"message {number}"
    form = rng.choice(("user", "wrapped user", "reply", "tool", "hidden"))
    if form == "user":
        return {**row, "source": "USER_EXPLICIT", "type": "USER_INPUT", "content": body}, [body]
    if form == "wrapped user":
        content = (f"<USER_REQUEST>\n{body}\n</USER_REQUEST>\n"
                   "<ADDITIONAL_METADATA>hidden</ADDITIONAL_METADATA>")
        return {**row, "source": "USER_EXPLICIT", "type": "USER_INPUT", "content": content}, [body]
    if form == "reply":
        return {**row, "source": "MODEL", "type": "PLANNER_RESPONSE", "content": body}, [body]
    if form == "tool":
        status = rng.choice(tuple(GEMINI_LABELS))
        return {**row, "source": "MODEL", "type": "GENERIC", "status": status}, [GEMINI_LABELS[status]]
    return {**row, "source": "SYSTEM", "type": "OTHER", "content": f"hidden {number}"}, []


def large_records(rng, rows):
    """Choose the size of up to 8 large records, spread out or in one run that uses up the scan budget."""
    count = min(rows, rng.choice((0, 2, 8)))
    if rng.random() < 0.5:
        start = rng.randint(0, rows - count)
        positions = range(start, start + count)
    else:
        positions = rng.sample(range(rows), count)
    return {position: rng.choice((rng.randint(MAX_TAIL // 2, MAX_TAIL - 1), MAX_TAIL,
                                  MAX_TAIL + 1, rng.randint(MAX_TAIL + 2, 3 * MAX_TAIL)))
            for position in positions}


def write_random_transcript(path, seed, make_row):
    """Write a transcript and return the texts that the page must show, oldest first."""
    rng = random.Random(seed)
    rows = rng.randint(1, 400)
    ages = sorted((rng.choice(AGES) for _ in range(rows)), reverse=True)
    sizes = large_records(rng, rows)
    expected = []
    with path.open("wb") as target:
        for number, hours in enumerate(ages):
            if rng.random() < 0.1:
                target.write(rng.choice(NOT_JSON) + b"\n")
            row, texts = make_row(rng, number, hours)
            size = sizes.get(number)
            target.write(encode(row, size) + b"\n")
            # The reader skips a record that is larger than MAX_TAIL.
            if size is None or size <= MAX_TAIL:
                expected.extend(texts)
    return expected


class HistoryPagingTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "conversation.jsonl"

    def walk(self, provider="claude"):
        """Page back to the start. Return all events, oldest first, and the kinds of position used."""
        adapter = TranscriptAdapter(self.path, provider=provider)
        page = live = adapter.snapshot()
        pages = [live["events"]]
        kinds = set()
        while (cursor := page["earlier"]) is not None:
            self.assertLess(len(pages), MAX_PAGES, "Paging did not reach the start")
            if isinstance(cursor, str):
                kinds.add(cursor.partition(":")[0])
            else:
                # A page that is not full ended because it used up its scan budget.
                kinds.add("full" if len(page["events"]) >= MAX_EVENTS else "budget")
            page = adapter.earlier_page(live["generation"], cursor)
            self.assertLessEqual(len(page["events"]), MAX_EVENTS)
            pages.append(page["events"])
        return [event for events in reversed(pages) for event in events], kinds

    def check(self, expected, provider="claude"):
        events, kinds = self.walk(provider)
        self.assertEqual([event["text"] for event in events], expected)
        self.assertEqual(len({event["id"] for event in events}), len(events), "An event id repeats")
        return kinds

    def check_seeds(self, seeds, provider, make_row):
        kinds = set()
        for seed in range(seeds):
            with self.subTest(provider=provider, seed=seed):
                expected = write_random_transcript(self.path, seed, make_row)
                kinds |= self.check(expected, provider)
        return kinds

    def test_random_claude_transcripts_show_every_message_once(self):
        kinds = self.check_seeds(150, "claude", random_claude_row)
        # Guard the generator: the seeds must reach all four kinds of position.
        self.assertEqual(kinds, {"full", "budget", "row", "scan"})

    def test_random_gemini_transcripts_show_every_message_once(self):
        kinds = self.check_seeds(50, "gemini", random_gemini_row)
        self.assertIn("full", kinds)

    def test_row_with_more_blocks_than_one_page(self):
        for hours in (5, 1):
            for blocks in (MAX_EVENTS + 1, 2 * MAX_EVENTS, 205):
                with self.subTest(hours=hours, blocks=blocks):
                    rows = [[f"before {index}"] for index in range(100)]
                    rows.append([f"block {index}" for index in range(blocks)])
                    rows.extend([f"after {index}"] for index in range(30))
                    self.path.write_bytes(b"".join(encode(claude_row(texts, hours)) + b"\n" for texts in rows))
                    self.check([body for texts in rows for body in texts])

    def test_unfinished_last_line_appears_once_after_its_newline(self):
        self.path.write_bytes(encode(claude_row(["first"], 1)) + b"\n" + encode(claude_row(["last"], 1)))
        adapter = TranscriptAdapter(self.path)
        self.assertEqual([event["text"] for event in adapter.snapshot()["events"]], ["first"])
        self.check(["first"])
        with self.path.open("ab") as target:
            target.write(b"\n")
        self.assertEqual([event["text"] for event in adapter.snapshot()["events"]], ["first", "last"])
        self.check(["first", "last"])

    def test_paging_stops_at_rows_older_than_seven_days(self):
        # At least one full page is recent: the first view may fill free space with older rows.
        for recent in (MAX_EVENTS, MAX_EVENTS + 1, 2 * MAX_EVENTS, 2 * MAX_EVENTS + 1, 205):
            with self.subTest(recent=recent):
                expected = [f"recent {index}" for index in range(recent)]
                rows = [claude_row([f"old {index}"], 24 * 9) for index in range(100)]
                rows += [claude_row([body], 24 * 5 if index < recent // 2 else 5)
                         for index, body in enumerate(expected)]
                self.path.write_bytes(b"".join(encode(row) + b"\n" for row in rows))
                self.check(expected)


if __name__ == "__main__":
    unittest.main()
