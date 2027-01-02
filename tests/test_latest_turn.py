"""The prompt of the latest turn, found from the end of a transcript (parlor_room/latest_turn.py)."""

import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from parlor_room.latest_turn import NO_TURN, LatestTurn


TOOL = b"tool " + b"x" * 994 + b"\n"


def decide(row):
    if row == b"end":
        return NO_TURN
    return (row.decode(), None) if row.startswith(b"turn ") else None


class Counted(io.FileIO):
    """A file that counts the bytes read from it."""

    count = 0

    def read(self, size=-1):
        data = super().read(size)
        self.count += len(data)
        return data


class LatestTurnTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="parlor-room-turn-test-")
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "view.jsonl"
        self.turns = LatestTurn(decide)

    def look(self):
        """The ID of the turn, and how many bytes the look read."""
        with Counted(self.path) as source:
            return self.turns.read(source)[0], source.count

    def append(self, data):
        with self.path.open("ab") as out:
            out.write(data)

    def test_the_newest_complete_row_that_decides_wins_wherever_the_blocks_end(self):
        for name, content, expected in (
                ("an empty file", b"", None),
                ("a prompt far back", b"turn old\nturn a\n" + b"tool\n" * 30, "turn a"),
                ("the first row", b"turn a\n" + b"tool\n" * 30, "turn a"),
                ("an interruption after it", b"turn a\ntool\nend\ntool\n", None),
                ("a prompt after an interruption", b"turn old\nend\nturn a\n\n\ntool\n", "turn a"),
                ("a prompt that is not complete", b"turn a\ntool\nturn new", "turn a"),
                ("only a row that is not complete", b"turn a", None)):
            for length in range(20):
                with self.subTest(name, length=length), patch("parlor_room.latest_turn.BLOCK", 16):
                    long = b"y" * length
                    self.path.write_bytes(content.replace(b"turn a", b"turn a" + long).replace(b"tool", b"tool" + long))
                    self.turns = LatestTurn(decide)
                    self.assertEqual(self.look()[0], expected and expected + long.decode())

    def test_the_look_back_has_an_end(self):
        for name, content, limit, expected in (
                ("the prompt starts at the limit", b"tool\nturn a\ntool\n", 12, "turn a"),
                ("the prompt starts before the limit", b"tool\nturn a\ntool\n", 11, None),
                ("the limit cuts a row where a prompt seems to start", b"tool turn a\ntool\n", 12, None)):
            with self.subTest(name), patch("parlor_room.latest_turn.MAX_TURN_SCAN", limit):
                self.path.write_bytes(content)
                self.turns = LatestTurn(decide)
                self.assertEqual(self.look()[0], expected)

    def test_a_long_transcript_is_read_once_and_then_only_what_is_new(self):
        self.path.write_bytes(b"turn a\n" + TOOL * 2000)
        turn, count = self.look()
        self.assertEqual(turn, "turn a")
        self.assertGreater(count, 2_000_000)
        for name, new, expected in (
                ("nothing new", b"", "turn a"),
                ("a tool result", TOOL, "turn a"),
                ("half a prompt", b"turn", "turn a"),
                ("the rest of it", b" b\n", "turn b"),
                ("an interruption", b"end\n", None),
                ("a tool result after it", TOOL, None),
                ("a newer prompt", b"turn c\n", "turn c")):
            with self.subTest(name):
                self.append(new)
                turn, count = self.look()
                self.assertEqual(turn, expected)
                self.assertLess(count, 4096)

    def test_a_file_that_did_not_only_grow_is_read_again(self):
        def shorter():
            self.path.write_bytes(b"turn b\n")

        def longer():
            self.path.write_bytes(b"turn b\n" + TOOL * 9)

        def same_size():
            self.path.write_bytes(self.path.read_bytes().replace(b"turn a", b"turn b"))
            os.utime(self.path, ns=(1, 1))

        def another_file():
            other = self.path.with_name("other.jsonl")
            other.write_bytes(self.path.read_bytes().replace(b"turn a", b"turn b"))
            os.replace(other, self.path)

        for change in (shorter, longer, same_size, another_file):
            with self.subTest(change.__name__):
                self.path.write_bytes(TOOL + b"turn a\ntool\n")
                self.turns = LatestTurn(decide)
                self.assertEqual(self.look()[0], "turn a")
                change()
                self.assertEqual(self.look()[0], "turn b")

    def test_a_turn_is_not_kept_over_rows_that_nobody_read(self):
        with patch("parlor_room.latest_turn.MAX_TURN_SCAN", 5000):
            self.path.write_bytes(b"turn a\n")
            self.assertEqual(self.look()[0], "turn a")
            self.append(TOOL * 4)
            self.assertEqual(self.look()[0], "turn a")
            self.append(b"end\n" + TOOL * 6)
            self.assertIsNone(self.look()[0])
            self.append(TOOL)
            self.assertIsNone(self.look()[0])


if __name__ == "__main__":
    unittest.main()
