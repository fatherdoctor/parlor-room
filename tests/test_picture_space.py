"""The size limit of the picture folder of an agent account, and the one copy of a picture that Codex generated. All
pictures and sessions are invented."""

import base64
import os
import tempfile
import threading
import time
import unittest
from contextlib import suppress
from pathlib import Path
from unittest.mock import patch

from parlor_room import pictures
from parlor_room.pictures import Owner
from parlor_room.room.pipeline import Refusal

from picture_delivery_rig import PNG, value
from test_codex_rollout import PairedHistory
from test_room_images import png
from test_transcript_codex import THREAD, encode, item

DAY = 24 * 3600


class SpaceTests(unittest.TestCase):
    def setUp(self):
        self.own = Path(self.enterContext(tempfile.TemporaryDirectory())) / "pictures"
        self.enterContext(patch.dict(os.environ, {pictures.FOLDER_VARIABLE: str(self.own)}))
        self.owner = Owner()

    def files(self):
        return {path.name: path.stat().st_size for path in self.own.iterdir() if path.is_file()}

    def ids(self):
        return {name.partition(".")[0] for name in self.files()}

    def limit(self, size):
        return patch.object(pictures, "TOTAL_BYTES", size)

    def shown(self, number, days=0):
        """A picture with a caption and a receipt that is so many days old."""
        picture_id = self.owner.issue(png(number), "The shelf", "rivet", f"call-{number}")
        stamp = time.time() - days * DAY
        for path in self.own.glob(f"{picture_id}.*"):
            os.utime(path, (stamp, stamp))
        return picture_id

    def send(self, picture_id, number):
        data, sent = png(number), []

        def submit(attempt):
            sent.append(attempt.files)
            attempt.state = "unsure"

        answer = pictures.attempt(value(), [({"id": picture_id, "type": "image/png", "size": len(data)}, data)], submit)
        return answer["state"], len(sent)

    def test_the_oldest_over_a_day_makes_room(self):
        for name, write in (("a shown one", lambda: self.owner.issue(png(9), "The shelf", "rivet", "call-9")),
                            ("a plain one", lambda: self.owner.put(png(9))),
                            ("a sent one", lambda: self.send(value(), 9))):
            with self.subTest(name):
                for path in self.own.glob("*.*"):
                    path.unlink()
                older, old, today = self.shown(1, days=2), self.shown(2, days=3), self.shown(3)
                total = sum(self.files().values())
                with self.limit(total):
                    write()
                self.assertLessEqual(sum(self.files().values()), total)
                self.assertNotIn(old, self.ids(), "the picture, its caption and its receipt go together")
                self.assertLess({older, today}, self.ids())

    def test_a_new_one_that_does_not_fit_is_refused_whole(self):
        today = self.shown(1)
        before = self.files()
        with self.limit(sum(before.values())):
            for write in (lambda: self.owner.put(png(2)), lambda: self.owner.issue(png(2), "", "rivet", "call-2"),
                          lambda: self.owner.issue(png(2), "", "rivet", "call-2", once=True)):
                with self.assertRaises(Refusal) as caught:
                    write()
                self.assertEqual((caught.exception.code, caught.exception.error), (507, "pictures_full"))
            self.assertEqual(self.send(value(), 2), ("unsent", 0))
        self.assertEqual(self.files(), before)
        self.assertEqual(self.owner.redeem(today, "rivet", "call-1"), (png(1), "The shelf"))

    def test_a_picture_that_is_sent_again_counts_once(self):
        picture_id = value()
        self.assertEqual(self.send(picture_id, 1), ("unsure", 1))
        with self.limit(len(png())):
            self.assertEqual(self.send(picture_id, 1), ("unsure", 1))
        self.assertEqual(self.ids(), {picture_id})

    def test_a_sweep_without_a_new_picture_keeps_the_limit_too(self):
        self.shown(1, days=2)
        today = self.shown(2)
        with self.limit(1):
            self.owner.sweep()
        self.assertEqual(self.ids(), {today})

    def test_two_writers_at_once_make_one_copy(self):
        both, found, real = threading.Barrier(2), [], Owner.find

        def find(owner, session, call):
            result = real(owner, session, call)
            # Without a lock both writers meet here, after the look and before a write.
            with suppress(threading.BrokenBarrierError):
                both.wait(0.5)
            return result

        def write():
            found.append(Owner().issue(png(), "", "rivet", "call-1", once=True))

        with patch.object(Owner, "find", find):
            writers = [threading.Thread(target=write) for _ in range(2)]
            for writer in writers:
                writer.start()
            for writer in writers:
                writer.join(10)
        self.assertEqual((len(found), set(found)), (2, self.ids()))


class GeneratedTests(PairedHistory, unittest.TestCase):
    """One picture of Codex, from the saved history and from a live notification. Each `start` is a new process."""

    def setUp(self):
        super().setUp()
        self.own = self.home / "owner"
        self.enterContext(patch.dict(os.environ, {pictures.FOLDER_VARIABLE: str(self.own)}))
        self.encoded = base64.b64encode(PNG).decode()

    def start(self, live):
        adapter = self.connect()
        if live:
            made = dict(id="Pebble", type="imageGeneration", result=self.encoded)
            self.wire.next_read_events = [
                dict(method="item/completed", params=dict(threadId=THREAD, turnId="turn-27", item=made))]
        row = next(row for row in adapter.snapshot()["events"] if row["id"] == "Pebble")
        return row, adapter.generated.get("Pebble")

    def prepare(self, live):
        for path in self.own.glob("*.*"):
            path.unlink()
        made = b"" if live else encode(item("ImageGeneration", 0, id="Pebble", result=self.encoded))
        self.path.write_bytes(self.data + made)

    def kept(self):
        return {path.stem for path in self.own.glob("*.png")}

    def test_two_starts_make_one_copy(self):
        for live in (False, True):
            with self.subTest(live=live):
                self.prepare(live)
                first = self.start(live)[1]
                self.assertEqual(self.start(live)[1], first)
                self.assertEqual(self.kept(), {first})

    def test_a_receipt_without_its_picture_gets_a_new_copy(self):
        for live in (False, True):
            with self.subTest(live=live):
                self.prepare(live)
                first = self.start(live)[1]
                (self.own / f"{first}.png").unlink()
                second = self.start(live)[1]
                self.assertNotEqual(second, first)
                self.assertEqual(self.kept(), {second})
                self.assertEqual(pictures.redeem(second, THREAD, "Pebble")[0], PNG)

    def test_a_full_folder_says_so_in_the_row(self):
        for live in (False, True):
            with self.subTest(live=live):
                self.prepare(live)
                with patch.object(pictures, "TOTAL_BYTES", 1):
                    row, picture_id = self.start(live)
                self.assertIsNone(picture_id)
                self.assertIn("full", row["text"])
                self.assertEqual(list(self.own.glob("*.*")), [])


if __name__ == "__main__":
    unittest.main()
