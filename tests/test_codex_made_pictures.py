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
from test_codex_rollout import PairedHistory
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
            ("the old type with a failed status",
             [item("ImageGeneration", id=NAME, result=coded(small), status="failed")], MADE, None),
            ("the old type with a failure",
             [item("ImageGeneration", id=NAME, result=coded(small), failure={"message": "refused"})], MADE, None),
            ("a data address", [extension(result="data:image/png;base64," + coded(large))], MADE, large),
            ("a failure", [extension(small, failure={"message": "refused"})], MADE, None),
            ("a status that is not completed", [extension(small, status="failed")], MADE, None),
            ("a missing status", [extension(small, status=None)], MADE, None),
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

    def test_later_record_replaces_a_picture_after_refresh(self):
        first, second = png(1), png(2)
        for index, (later, expected) in enumerate(((extension(second), second),
                                                    (extension(second, status="failed"), None),
                                                    (extension(), None),
                                                    (extension(result="invalid"), None))):
            with self.subTest(index=index):
                adapter = self.adapter(f"refresh-{index}", [extension(first)])
                (self.root / f"store-{index}").mkdir()
                store = pictures.Pictures(self.root / f"store-{index}")
                adapter.save_generated = lambda item_id, data: store.replace_generated(
                    THREAD, item_id, pictures.digest(THREAD + item_id)[:32], data)
                adapter.snapshot()
                with (self.root / f"refresh-{index}" / "rollout.jsonl").open("ab") as stream:
                    stream.write(encode(later))
                events = adapter.snapshot()["events"]
                self.assertEqual([event["text"] for event in events if event["id"] == NAME], [MADE])
                self.assertEqual(NAME in adapter.generated, expected is not None)
                rows = store.describe(THREAD, NAME)
                self.assertEqual(len(rows), int(expected is not None))
                if expected:
                    self.assertEqual(store.open(THREAD, rows[0]["id"], "device")[1], expected)
                self.assertEqual(store.describe(THREAD, OTHER), [])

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

    def test_an_earlier_record_on_an_older_page_does_not_bring_its_picture_back(self):
        first, second = png(1), png(2)
        # Older than the two hours that a view always shows, so that each page ends at its limit of rows.
        talk = [[told(f"{part}-{number}", hours=3) for number in range(90)] for part in ("middle", "new")]
        adapter = self.adapter("pages", [extension(first, hours=3), *talk[0], extension(second, hours=3), *talk[1]])
        view = adapter.snapshot()
        cursor, met = view["earlier"], 0
        for _ in range(10):
            if cursor is None:
                break
            page = adapter.earlier_page(view["generation"], cursor)
            cursor = page["earlier"]
            if NAME in [row["id"] for row in page["events"]]:
                met += 1
                self.assertEqual(pictures.redeem(adapter.generated[NAME], THREAD, NAME)[0], second)
        self.assertIsNone(cursor)
        self.assertEqual(met, 2, "the two records are on two older pages")

    def test_a_picture_that_was_removed_for_its_age_stays_away(self):
        now = [1_797_724_800]
        store = pictures.Pictures(self.root, clock=lambda: now[0])
        receipt = pictures.digest(NAME)[:32]
        store.replace_generated(THREAD, NAME, receipt, png(1))
        now[0] += pictures.KEEP_SECONDS + 1
        with self.assertRaises(pictures.Refusal):
            store.replace_generated(THREAD, NAME, receipt, png(1))
        self.assertEqual([row["removed"] for row in store.describe(THREAD, NAME)], [True])
        store.replace_generated(THREAD, NAME, receipt, png(2))
        self.assertEqual([row["removed"] for row in store.describe(THREAD, NAME)], [False])


class LinkedPictureTests(PairedHistory, unittest.TestCase):
    def test_a_later_record_replaces_the_picture_over_the_link_of_the_owner(self):
        owner = self.home / "owner"
        self.enterContext(patch.dict(os.environ, {pictures.FOLDER_VARIABLE: str(owner)}))
        self.connect(True)
        store = self.session.picture_store = pictures.Pictures(self.home)
        entries, receipts = set(), set()  # Every picture that the page or the owner's account had for the item.
        for record, expected in ((extension(png(1)), png(1)), (extension(png(2)), png(2)),
                                 (extension(png(2), status="failed"), None), (extension(png(1)), png(1)),
                                 (extension(), None)):
            with self.subTest(status=record["payload"]["item"]["status"], kept=expected is not None):
                with self.path.open("ab") as stream:
                    stream.write(encode(record))
                shown = [row for row in self.session.read()["events"] if row["id"] == NAME]
                self.assertEqual([row["kind"] for row in shown], ["picture" if expected else "notice"])
                now = {entry["id"] for entry in shown[0].get("pictures", [])}
                self.assertEqual([store.open("rivet", entry, "kite")[1] for entry in now],
                                 [expected] if expected else [])
                self.assertEqual({row["id"] for row in store.describe("rivet", NAME)}, now)
                for entry in entries - now:
                    with self.assertRaises(pictures.Refusal):
                        store.open("rivet", entry, "kite")
                valid = set(self.owner.generated.values())
                self.assertEqual(len(valid), len(now))
                for receipt in receipts - valid:
                    with self.assertRaises(pictures.Refusal):
                        pictures.redeem(receipt, THREAD, NAME)
                entries |= now
                receipts |= valid

    def test_a_missing_receipt_alone_removes_no_picture(self):
        self.enterContext(patch.dict(os.environ, {pictures.FOLDER_VARIABLE: str(self.home / "owner")}))
        self.connect(True)
        store = self.session.picture_store = pictures.Pictures(self.home)
        with self.path.open("ab") as stream:
            stream.write(encode(extension(png(1))))
        self.session.read()
        kept = store.describe("rivet", NAME)
        self.assertEqual(len(kept), 1)
        self.owner.generated.clear()
        with patch.object(pictures.Owner, "issue", side_effect=OSError):
            self.session.read()
        self.assertEqual(self.owner.generated, {})
        self.assertEqual(store.describe("rivet", NAME), kept)


if __name__ == "__main__":
    unittest.main()
