"""How a gate finds the latest turn in a long transcript: what it finds, what it reads, and where it ends.

The gates themselves are in tests/test_claude_terminal.py and tests/test_gemini_terminal.py.
"""

import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from parlor_room.latest_turn import NO_TURN, LatestTurn


LIMIT = 1_000_000


def decide(line):
    """Rows of this test: `turn NAME ...` starts a turn, `end` ends it, and any other row says nothing."""
    words = line[:40].split()
    if words[:1] == [b"turn"]:
        return words[1].decode(), None
    return NO_TURN if words == [b"end"] else None


class Counted(io.FileIO):
    """A file that counts the bytes read from it."""
    count = 0

    def read(self, size=-1):
        data = super().read(size)
        self.count += len(data)
        return data


class LatestTurnTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="parlor-room-latest-turn-")
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "view.jsonl"
        self.path.touch()
        self.turns = LatestTurn(decide)

    def add(self, data):
        with self.path.open("ab") as out:
            out.write(data)

    def look(self):
        """The ID of the turn, and how many bytes the look read."""
        with Counted(self.path) as source:
            return self.turns.read(source)[0], source.count

    def test_the_newest_word_counts_wherever_the_rows_begin_and_end(self):
        block = 256 * 1024
        for name, data, expected in (
                ("an empty file", b"", None),
                ("one row", b"turn a\n", "a"),
                ("a row that is not complete", b"turn a", None),
                ("a turn behind another", b"turn a\nx\nturn b\nx\n", "b"),
                ("a turn that ended", b"turn a\nend\nx\n", None),
                ("blank rows", b"\n\nturn a\n\n\n", "a"),
                ("a row of one block behind it", b"turn a\n" + b"x" * (block - 1) + b"\n", "a"),
                ("a newline at the edge of a block", b"turn a\n" + b"x" * block + b"\n", "a"),
                ("a very long row behind it", b"turn a\n" + b"x" * 3 * block + b"\nx\n", "a"),
                ("a very long prompt", b"turn a\nturn b " + b"x" * 3 * block + b"\nx\n", "b"),
                ("a long row that is not complete", b"turn a\n" + b"x" * 3 * block, "a")):
            with self.subTest(name):
                self.path.write_bytes(data)
                self.turns = LatestTurn(decide)
                self.assertEqual(self.look()[0], expected)

    def test_a_long_transcript_is_read_once_and_then_only_what_is_new(self):
        self.add(b"turn a\n" + (b"x" * 999 + b"\n") * 5000)
        turn, count = self.look()
        self.assertEqual(turn, "a")
        self.assertGreaterEqual(count, 5_000_000)
        for name, data, expected in (
                ("nothing new", b"", "a"),
                ("a row that says nothing", b"x\n", "a"),
                ("the start of a prompt", b"turn ", "a"),
                ("the rest of it", b"b\n", "b"),
                ("the end of the turn", b"end\n", None),
                ("a row behind the end", b"x\n", None),
                ("the next prompt", b"turn c\n", "c")):
            with self.subTest(name):
                self.add(data)
                turn, count = self.look()
                self.assertEqual(turn, expected)
                self.assertLess(count, 4096)

    def test_a_file_that_did_not_only_grow_is_read_again(self):
        rows = b"x\n" * 1000
        for name, data in (("a shorter text", b"turn b\n"),
                           ("a text of the same size", b"turn b\n" + rows),
                           ("a longer text", b"turn b\n" + b"y\n" * 2000)):
            with self.subTest(name):
                self.path.write_bytes(b"turn a\n" + rows)
                os.utime(self.path, ns=(1, 1))
                self.turns = LatestTurn(decide)
                self.assertEqual(self.look()[0], "a")
                self.path.write_bytes(data)
                self.assertEqual(self.look()[0], "b")
        other = self.path.with_name("other.jsonl")
        other.write_bytes(self.path.read_bytes().replace(b"turn b", b"turn c"))
        os.replace(other, self.path)
        self.assertEqual(self.look()[0], "c")

    def test_the_look_back_has_an_end_and_never_guesses_behind_it(self):
        filler = b"x" * (LIMIT + 10)
        with patch("parlor_room.latest_turn.MAX_TURN_SCAN", LIMIT):
            for name, before, after, expected in (
                    ("the prompt is the first row within reach", b"", b"end\nturn a\n" + b"x" * (LIMIT - 8) + b"\n", "a"),
                    ("the prompt starts one byte too far back", b"", b"end\nturn a\n" + b"x" * (LIMIT - 7) + b"\n", None),
                    ("a known turn, and more new rows than one look reads", b"turn a\n", b"end\n" + filler + b"\n", None),
                    ("the same, with no complete row within reach", b"turn a\n", b"end\n" + filler, None),
                    ("a turn too far back at the first look",b"turn a\n" + filler + b"\n", b"x\n", None)):
                with self.subTest(name):
                    self.turns = LatestTurn(decide)
                    self.path.write_bytes(before)
                    self.look()
                    self.add(after)
                    self.assertEqual(self.look()[0], expected)
            # A turn that was found stays, however long it gets, while each look reads all new rows.
            self.path.write_bytes(b"turn a\n")
            self.turns = LatestTurn(decide)
            for _ in range(5):
                self.assertEqual(self.look()[0], "a")
                self.add(b"x" * (LIMIT // 2) + b"\n")


if __name__ == "__main__":
    unittest.main()
