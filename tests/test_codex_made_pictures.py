"""The pictures that Codex made, from a saved session file in the form of each known version, through the real reader.

All records are invented, and every picture is made when the test runs."""

import base64
import json
import os
import random
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from parlor_room import pictures
from parlor_room.codex_adapter import CodexAdapter
from test_codex_adapter import MOCK_SOCKET, ScriptedWebSocket
from test_room_images import JPEG, WEBP, chunk, png
from test_transcript_codex import THREAD, encode, item, meta, texts, told

NAME, OTHER = "Scout", "Moss"
MADE, SAVED = "Picture made", "File saved"
PLACE = "/invented/made.png"


def sized(size, seed=1):
    """A PNG of exactly so many bytes. Its data is mixed, as in a real picture, so the scan knows its base64 text."""
    head, tail = png()[:33], chunk(b"IEND")
    return head + chunk(b"IDAT", random.Random(seed).randbytes(size - len(head) - len(tail) - 12)) + tail


def coded(data):
    return base64.b64encode(data).decode()


def extension(data=None, name=NAME, **changes):
    """The item of Codex 0.180.0, with the field names of its saved file."""
    fields = {"kind": "image_gen.generation", "status": "completed", "id": name, "generationId": "generation-1",
              "result": "" if data is None else coded(data), "savedPath": PLACE, "revisedPrompt": "A small harbor",
              "transparentBackground": False, "failure": None, "startedAtMs": 1, "completedAtMs": 2}
    return item("Extension", **{**fields, **changes})


class MadePictureTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def adapter(self, name, records):
        """The adapter of a new session file with these records, and with a picture folder of its own."""
        folder = self.root / name
        folder.mkdir()
        self.enterContext(patch.dict(os.environ, {pictures.FOLDER_VARIABLE: str(folder / "pictures")}))
        path = folder / "rollout.jsonl"
        path.write_bytes(b"".join(map(encode, [meta(), *records])))
        wire = ScriptedWebSocket(None)
        wire.return_thread, wire.settings = THREAD, {"path": str(path)}
        adapter = CodexAdapter(MOCK_SOCKET, THREAD, rollout_root=folder)
        adapter._open = lambda: wire
        self.addCleanup(adapter.close)
        return adapter

    def test_each_form_shows_its_line_and_keeps_its_own_picture(self):
        small, second, large = png(1), png(2), sized(300_000)
        limit = pictures.SHOW_BYTES
        # (name, records, the line of the item or None, the picture that is kept or None)
        table = (
            ("the extension", [extension(large)], MADE, large),
            ("the extension without a path", [extension(small, savedPath=None)], MADE, small),
            ("the extension with the other name of the path",
             [extension(small, savedPath=None, saved_path=PLACE)], MADE, small),
            ("the old type", [item("ImageGeneration", id=NAME, result=coded(large))], MADE, large),
            ("a data address", [extension(result="data:image/png;base64," + coded(large))], MADE, large),
            ("a failure", [extension(small, failure={"message": "refused"})], MADE, None),
            ("a status that is not completed", [extension(small, status="failed")], MADE, None),
            ("a path and no bytes", [extension()], MADE, None),
            ("a path and no result", [extension(result=None)], MADE, None),
            ("two records of one item", [extension(small), extension(second)], MADE, second),
            ("a later record that failed", [extension(small), extension(second, status="failed")], MADE, None),
            ("a JPEG", [extension(JPEG)], MADE, JPEG),
            ("a WebP", [extension(WEBP)], MADE, WEBP),
            ("bytes of another type", [extension(b"GIF89a" + bytes(20))], MADE, None),
            ("text that is no base64", [extension(result="not base64")], MADE, None),
            ("a picture at the limit", [extension(sized(limit))], MADE, sized(limit)),
            ("a picture over the limit", [extension(sized(limit + 1))], MADE, None),
            ("an extension of another kind", [extension(small, kind="image")], SAVED, None),
            ("another kind without a path", [extension(small, kind="image", savedPath=None)], None, None),
        )
        for number, (name, records, line, kept) in enumerate(table):
            with self.subTest(name):
                # The neighbor has the bytes of a picture too, and is no picture that Codex made.
                neighbor = extension(small, OTHER, kind="notes.export")
                adapter = self.adapter(f"row-{number}", [told("Before"), *records, neighbor, told("After")])
                events = adapter.snapshot()["events"]
                self.assertEqual(texts(events), ["Before", *([line] if line else []), SAVED, "After"])
                self.assertEqual([row["text"] for row in events if row["id"] == NAME], [line] if line else [])
                self.assertNotIn(PLACE, json.dumps(events))
                self.assertEqual(set(adapter.generated), {NAME} if kept else set())
                if kept:
                    receipt = adapter.generated[NAME]
                    self.assertEqual(pictures.redeem(receipt, THREAD, NAME)[0], kept)
                    for thread, call in ((THREAD, OTHER), ("another thread", NAME)):
                        with self.assertRaises(pictures.Refusal):
                            pictures.redeem(receipt, thread, call)

    def test_fifteen_pictures_in_a_row_leave_the_messages_readable(self):
        names = [f"made-{number}" for number in range(15)]
        made = [extension(sized(3_300_000, number), name) for number, name in enumerate(names)]
        adapter = self.adapter("many", [told("Before"), *made, told("Newer"), told("Newest")])
        view = adapter.snapshot()
        self.assertEqual(texts(view["events"])[-2:], ["Newer", "Newest"])
        rows, cursor = view["events"], view["earlier"]
        for _ in range(20):
            if cursor is None:
                break
            page = adapter.earlier_page(view["generation"], cursor)
            rows, cursor = page["events"] + rows, page["earlier"]
        self.assertIsNone(cursor)
        self.assertEqual(texts(rows), ["Before", *[MADE] * 15, "Newer", "Newest"])
        self.assertEqual([row["id"] for row in rows if row["text"] == MADE], names)
        self.assertEqual(set(adapter.generated), set(names))


if __name__ == "__main__":
    unittest.main()
