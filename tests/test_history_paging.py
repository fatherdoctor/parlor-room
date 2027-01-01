"""Paging a transcript back to its start shows every message exactly once.

The transcripts are random but seeded, and all text is invented. A failure names its seed.
"""

import base64
import json
import random
import tempfile
import threading
import tracemalloc
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID

from parlor_room import sessions_api
from parlor_room.transcript import (
    MAX_EVENTS, MAX_PICTURE_SCAN, MAX_RECORD, MAX_TAIL, ReadBefore, TranscriptAdapter)


MAX_PAGES = 100
# All ages stay hours away from the 2-hour and 7-day limits, so a slow run gives the same result.
AGES = (48, 5, 1)
NOT_JSON = (b"not json", b"", b'{"cut": ', b"\xff broken")
GEMINI_LABELS = {"DONE": "Tool result", "ERROR": "Tool failed", "CANCELED": "Tool canceled"}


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
        status = rng.choice(("DONE", "CANCELED"))
        stopped = ["[Request interrupted by user]"] if status == "CANCELED" else []
        return {**row, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": status, "content": body}, [body, *stopped]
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

    def test_a_page_says_when_it_ends_at_the_seven_days(self):
        """(the page, its records, whether it ends at the seven days, whether a page is before it)."""
        hidden_old = {**claude_row(["hidden"], 24 * 9, "user"), "isMeta": True}
        cases = (
            ("the seven days", [claude_row(["m0"], 24 * 9), claude_row(["m1"], 5)], True, False),
            ("the start", [claude_row(["m0"], 5), claude_row(["m1"], 5)], False, False),
            ("a hidden old record at the start", [hidden_old, claude_row(["m1"], 5)], False, False),
            ("a cursor", [claude_row([f"m{number}"], 5) for number in range(MAX_EVENTS + 1)], False, True),
        )
        for name, rows, week, more in cases:
            with self.subTest(end=name):
                self.path.write_bytes(b"".join(encode(row) + b"\n" for row in rows))
                adapter = TranscriptAdapter(self.path)
                generation = adapter.snapshot()["generation"]
                before = str(self.path.stat().st_size)
                page = adapter.earlier_page(generation, before)
                self.assertEqual((page["week"], page["earlier"] is not None), (week, more))
                session = SimpleNamespace(lock=threading.Lock(), adapter=adapter)
                request = SimpleNamespace(
                    settings=SimpleNamespace(sessions={"a": session}),
                    query={"session": ["a"], "generation": [generation], "before": [before]},
                    device=SimpleNamespace(role="viewer"),
                )
                viewed = sessions_api.history(request)
                self.assertEqual((viewed.code, viewed.data["week"], viewed.data["earlier"] is not None),
                                 (200, week, more))


class PictureTests(unittest.TestCase):
    """Claude records each picture as base64 text. It takes no place from the conversation."""

    def picture(self, size):
        data = base64.b64encode(random.Random(1).randbytes(size * 3 // 4)).decode()
        return {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": data}}

    def said(self, body, *pictures):
        row = claude_row([body], 1, "user")
        row["message"]["content"].extend(pictures)
        return row

    def result(self, *pictures):
        row = claude_row([], 1, "user")
        row["message"]["content"] = [{"type": "tool_result", "tool_use_id": "call", "content": list(pictures)}]
        return row

    def adapter(self, rows, tail=b""):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "session.jsonl"
        path.write_bytes(b"".join(encode(row) + b"\n" for row in rows) + tail)
        return TranscriptAdapter(path)

    def everything(self, adapter):
        """All texts from the oldest to the newest, read as the page does while a person scrolls up."""
        page = adapter.snapshot()
        view, texts, pages = page["generation"], [event["text"] for event in page["events"]], 1
        while page["earlier"] is not None:
            page = adapter.earlier_page(view, page["earlier"])
            texts = [event["text"] for event in page["events"]] + texts
            pages += 1
            self.assertLess(pages, MAX_PAGES)
        return texts

    def test_a_picture_takes_no_text_away(self):
        cases = {"small": [2000], "a block": [MAX_TAIL], "two blocks": [2 * MAX_TAIL], "many": [MAX_TAIL // 2] * 30,
                 "huge": [MAX_RECORD - 4096]}
        for name, sizes in cases.items():
            for place in ("start", "middle", "end"):
                pictures = [self.result(self.picture(size)) for size in sizes]
                before = [] if place == "start" else ["before"]
                after = [] if place == "end" else ["after"]
                rows = [claude_row([body], 1) for body in before] + pictures + [claude_row([body], 1) for body in after]
                with self.subTest(name, place=place):
                    self.assertEqual(self.everything(self.adapter(rows)),
                                     before + ["Image not shown"] * len(pictures) + after)

    def test_a_prompt_with_pictures_shows_its_text_and_one_quiet_line(self):
        picture = self.picture(MAX_TAIL)
        for body, shown in (("[Image #7] Which shelf?", ["Which shelf?"]), ("[Image #1] [Image #2]\nBoth", ["Both"]),
                            ("[Image #3]", []), ("Look at [Image #4] here", ["Look at [Image #4] here"])):
            with self.subTest(body):
                events = self.adapter([self.said(body, picture, picture)]).snapshot()["events"]
                self.assertEqual([event["text"] for event in events], [*shown, "Image not shown"])
                self.assertEqual(events[-1]["kind"], "notice")
        self.assertEqual(self.everything(self.adapter([self.said("[Image #7] only words")])), ["[Image #7] only words"])

    def test_the_text_of_the_same_record_stays_whole_at_each_block_border(self):
        words = 'He said "\\ yes\n' + "é" * 40
        for shift in range(0, 300, 7):
            row = {**self.said(words, self.picture(MAX_TAIL - 400)), "padding": "x" * shift}
            row["message"]["content"].append({"type": "text", "text": words})
            with self.subTest(shift):
                self.assertEqual(self.everything(self.adapter([row, claude_row(["after"], 1)])),
                                 [words, words, "Image not shown", "after"])

    def test_a_record_that_is_cut_or_too_large_is_left_out_alone(self):
        whole = encode(self.said("late", self.picture(3 * MAX_TAIL)))
        adapter = self.adapter([claude_row(["before"], 1)], whole[:-200])
        self.assertEqual(self.everything(adapter), ["before"])
        with adapter.path.open("ab") as target:
            target.write(whole[-200:] + b"\n")
        self.assertEqual(self.everything(adapter), ["before", "late", "Image not shown"])
        rows = [claude_row(["before"], 1), self.said("too large", self.picture(MAX_RECORD)), claude_row(["after"], 1)]
        self.assertEqual(self.everything(self.adapter(rows)), ["before", "after"])

    def test_a_refresh_reads_only_what_is_new_while_the_file_grows(self):
        rows = [claude_row([f"message {number} " + "word " * 900], 1) for number in range(400)]
        rows[380:380] = [self.result(self.picture(2 * MAX_TAIL))] * 3
        adapter = self.adapter(rows)
        adapter.snapshot()
        whole = encode(self.said("[Image #1] new", self.picture(MAX_TAIL)))
        steps = [encode(claude_row(["next"], 1)) + b"\n", whole[:9000], whole[9000:] + b"\n",
                 b"".join(encode(claude_row([f"more {number}"], 1)) + b"\n" for number in range(3)), b""]
        for number, added in enumerate(steps):
            with adapter.path.open("ab") as target:
                target.write(added)
            with self.subTest(number), patch("parlor_room.transcript.json.loads", side_effect=json.loads) as loads:
                events = adapter.snapshot()["events"]
                # The new records, and at most two old ones where the 1 MiB of a view ends.
                self.assertLessEqual(loads.call_count, added.count(b"\n") + 2)
                self.assertEqual(events, TranscriptAdapter(adapter.path).snapshot()["events"])
        self.assertEqual(events[-5]["text"], "new")

    def test_a_file_that_did_not_only_grow_is_read_again(self):
        old = [claude_row([f"old {number}"], 1) for number in range(50)]
        for count in (10, 50, 90):
            adapter = self.adapter(old)
            adapter.snapshot()
            rows = [claude_row([f"new {number}"], 1) for number in range(count)]
            adapter.path.write_bytes(b"".join(encode(row) + b"\n" for row in rows))
            with self.subTest(count):
                self.assertEqual(self.everything(adapter), [f"new {number}" for number in range(count)])

    def test_sixty_megabytes_stay_bounded_and_are_read_once(self):
        rows = []
        picture = self.picture(1024 * 1024)
        for number in range(60):
            rows += [claude_row([f"message {number}"], 1), self.result(picture)]
        adapter = self.adapter(rows)
        read = ReadBefore.read
        fresh = []

        def counted(blocks, source, start, end):
            fresh.append(0 if (start, end) in blocks.blocks else end - start)
            return read(blocks, source, start, end)

        with patch.object(ReadBefore, "read", counted):
            tracemalloc.start()
            self.addCleanup(tracemalloc.stop)
            first = adapter.snapshot()["events"]
            self.assertLessEqual(sum(fresh), MAX_PICTURE_SCAN + 2 * 1024 * 1024)
            self.assertLess(tracemalloc.get_traced_memory()[1], 24 * 1024 * 1024)
            fresh.clear()
            self.assertEqual(adapter.snapshot()["events"], first)
            self.assertLess(sum(fresh), 2 * 1024 * 1024)
        self.assertGreater(len(first), MAX_EVENTS)
        self.assertEqual([text for text in self.everything(adapter) if text != "Image not shown"],
                         [f"message {number}" for number in range(60)])


if __name__ == "__main__":
    unittest.main()
