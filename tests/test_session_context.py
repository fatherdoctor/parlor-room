"""The model, effort, permission mode and branch of a session in its snapshot. All rows are invented."""

import json
import os
import tempfile
import unittest
from pathlib import Path

from parlor_room.transcript import TranscriptAdapter


def reply(model="model-a", effort="medium", branch="main", **more):
    return {"type": "assistant", "effort": effort, "gitBranch": branch,
            "message": {"role": "assistant", "model": model, "content": "A reply"}, **more}


def prompt(mode, **more):
    return {"type": "user", "permissionMode": mode, "message": {"role": "user", "content": "A prompt"}, **more}


def mode_row(mode):
    return {"type": "permission-mode", "permissionMode": mode}


def without(row, *keys):
    return {key: value for key, value in row.items() if key not in keys}


ALL = {"model": "model-a", "effort": "medium", "branch": "main", "permission_mode": "auto"}
CASES = (
    ("all four, the newest values",
     [prompt("plan"), reply("model-old", "low", "old"), mode_row("auto"), reply()], ALL),
    ("the mode of a typed prompt", [mode_row("plan"), prompt("auto"), reply()], ALL),
    ("the model changes in the middle", [mode_row("auto"), reply(), reply("model-b"), reply("model-b")],
     {**ALL, "model": "model-b"}),
    ("the newest reply is synthetic", [mode_row("auto"), reply(), reply("<synthetic>", "low")], ALL),
    ("the newest rows are of a helper",
     [mode_row("auto"), reply(), reply("model-b", "low", "other", isSidechain=True), prompt("plan", isSidechain=True)],
     ALL),
    ("no effort and no branch checked out", [mode_row("auto"), without(reply(branch="HEAD"), "effort")],
     {"model": "model-a", "permission_mode": "auto"}),
    ("the branch was left", [reply(), {"type": "system", "gitBranch": "HEAD"}],
     {"model": "model-a", "effort": "medium"}),
    ("a number, a long text and a line break", [mode_row("au\nto"), reply(7, "x" * 200)], {"branch": "main"}),
    ("no field at all", [{"type": "user", "message": {"role": "user", "content": "A prompt"}}], None),
)


class SessionContextTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "conversation.jsonl"

    def write(self, rows, mode="w"):
        with self.path.open(mode, encoding="utf-8") as target:
            target.writelines(json.dumps(row) + "\n" for row in rows)

    def test_the_snapshot_has_the_newest_usable_values(self):
        for name, rows, expected in CASES:
            with self.subTest(name):
                self.write(rows)
                adapter = TranscriptAdapter(self.path)
                self.assertEqual(adapter.snapshot().get("context"), expected)
                self.assertEqual(adapter.snapshot().get("context"), expected, "a second read, from the kept records")

    def test_a_grown_file_updates_the_values_and_a_new_file_starts_empty(self):
        self.write([mode_row("auto"), reply()])
        adapter = TranscriptAdapter(self.path)
        self.assertEqual(adapter.snapshot()["context"], ALL)
        self.write([reply("model-b")], "a")
        self.assertEqual(adapter.snapshot()["context"], {**ALL, "model": "model-b"})
        # More than one read covers, so the rows with the fields are out of reach.
        filler = {"type": "other", "padding": "x" * 200_000}
        self.write([filler] * 8, "a")
        self.assertEqual(adapter.snapshot()["context"], {**ALL, "model": "model-b"})

        # The old file is still there while the new one is made, so the two never share an inode.
        old, self.path = self.path, self.path.with_name("next.jsonl")
        self.write([reply(effort=None, branch=None)])
        os.replace(self.path, old)
        self.assertEqual(adapter.snapshot()["context"], {"model": "model-a"})

    def test_a_gemini_session_takes_the_values_of_its_gate(self):
        self.write([reply()])
        adapter = TranscriptAdapter(self.path, "synthetic", provider="gemini", input_uid=1000)
        for given, expected in (({**ALL, "effort": 7, "other": "x"}, without(ALL, "effort")), ("text", None),
                                (None, None)):
            with self.subTest(given=given):
                adapter.exchange = lambda request, **options: {"ready": True, "context": given}
                self.assertEqual(adapter.snapshot().get("context"), expected)


if __name__ == "__main__":
    unittest.main()
