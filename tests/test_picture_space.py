"""The space that the pictures in the folder of an agent's account take: the limit in bytes, and one copy of each
picture that Codex generated. All pictures and sessions are invented."""

import base64
import os
import threading
import unittest
from contextlib import suppress
from unittest.mock import patch

from parlor_room import pictures
from parlor_room.pictures import Owner
from parlor_room.room.pipeline import Refusal

from test_codex_rollout import PairedHistory
from test_pictures import DAY, SIZE, PictureCase, number
from test_room_images import png
from test_transcript_codex import THREAD, encode, item


class LimitTests(PictureCase):
    def setUp(self):
        super().setUp()
        self.own = self.folder / "pictures"
        self.owner = Owner(self.own)

    def issue(self, value):
        return self.owner.issue(png(value), "The shelf", "rivet", f"call-{value}")

    def kept(self):
        """The names and the bytes of all that is in the folder."""
        return {path.name: path.read_bytes() for path in self.own.iterdir()}

    def ids(self):
        return {name.partition(".")[0] for name in self.kept()}

    def limit(self, size):
        return patch.object(pictures, "TOTAL_BYTES", size)

    def age(self, picture_id, seconds):
        for path in self.own.glob(f"{picture_id}.*"):
            stamp = path.stat().st_mtime - seconds
            os.utime(path, (stamp, stamp))

    def test_the_oldest_over_a_day_go_whole_and_one_of_today_stays(self):
        first, second = self.issue(1), self.issue(2)
        before = self.kept()
        full = sum(map(len, before.values()))
        with self.limit(full):
            for call in (lambda: self.issue(3), lambda: self.owner.put(png(3), "The shelf")):
                self.refused(507, call)
                self.assertEqual(self.kept(), before, "a refused picture leaves nothing and takes nothing")
            self.age(first, DAY + 1)
            third = self.issue(3)
            self.assertEqual(self.ids(), {second, third})
            self.assertLessEqual(sum(map(len, self.kept().values())), full)
        self.age(second, DAY + 1)
        with self.limit(full - 1):
            self.owner.sweep()
            self.assertEqual(self.ids(), {third}, "a sweep without a new picture keeps the limit too")
        with self.limit(1):
            self.owner.sweep()
            self.assertEqual(self.ids(), {third})

    def test_the_pictures_of_a_send_count(self):
        self.enterContext(patch.dict(os.environ, {pictures.FOLDER_VARIABLE: str(self.own)}))

        def send(attempt):
            attempt.state = "delivered"

        def images():
            return {path.stem for path in self.own.glob("*.png")}

        with self.limit(SIZE):
            for submission, (name, values, state, there) in enumerate((
                    ("two that do not fit together", (1, 2), "unsent", set()),
                    ("one", (1,), "delivered", {number(1)}),
                    ("the same one again takes no more", (1,), "delivered", {number(1)}),
                    ("another one of today", (2,), "unsent", {number(1)})), 1):
                with self.subTest(name):
                    records = [({"id": number(value), "type": "image/png", "size": SIZE}, png(value)) for value in values]
                    self.assertEqual(pictures.attempt(number(submission), records, send)["state"], state)
                    self.assertEqual(images(), there)

    def test_two_writers_at_once_do_not_pass_the_limit_together(self):
        self.issue(1)
        size = sum(map(len, self.kept().values()))
        both, results, real = threading.Barrier(2), [], Owner.sweep

        def sweep(owner, *fields):
            real(owner, *fields)
            # Without a lock both writers meet here, after the look at the total and before a write.
            with suppress(threading.BrokenBarrierError):
                both.wait(0.5)

        def write(value):
            try:
                results.append(self.issue(value))
            except Refusal as refusal:
                results.append(refusal.code)

        with self.limit(2 * size), patch.object(Owner, "sweep", sweep):
            writers = [threading.Thread(target=write, args=(value,)) for value in (2, 3)]
            for writer in writers:
                writer.start()
            for writer in writers:
                writer.join(10)
        self.assertEqual((len(results), results.count(507)), (2, 1))
        self.assertEqual(len(self.ids()), 2)

    def test_only_the_same_picture_of_the_same_call_is_one_copy(self):
        first = self.issue(1)
        self.assertEqual(Owner(self.own).issue(png(1), "The shelf", "rivet", "call-1"), first)
        others = {self.owner.issue(png(value), caption, session, call) for value, caption, session, call in (
            (2, "The shelf", "rivet", "call-1"), (1, "Another", "rivet", "call-1"),
            (1, "The shelf", "moss", "call-1"), (1, "The shelf", "rivet", "call-2"))}
        self.assertEqual(len(others | {first}), 5)


class GeneratedTests(PairedHistory, unittest.TestCase):
    def test_each_start_uses_the_copy_that_is_there(self):
        for way in ("live", "saved"):
            made = {"id": f"made-{way}", "result": base64.b64encode(png()).decode()}
            if way == "saved":
                with self.path.open("ab") as stream:
                    stream.write(encode(item("ImageGeneration", 0, **made)))
            folder = self.home / way

            def start():
                """One new process that reads the history; the names of the pictures that are there after it."""
                adapter = self.connect()
                if way == "live":
                    self.wire.next_read_events = [{"method": "item/completed", "params": {
                        "threadId": THREAD, "turnId": "turn-27", "item": {"type": "imageGeneration", **made}}}]
                adapter.snapshot()
                return [path.name for path in folder.glob("*.png")]

            with self.subTest(way), patch.dict(os.environ, {pictures.FOLDER_VARIABLE: str(folder)}):
                first = start()
                self.assertEqual(len(first), 1)
                self.assertEqual(start(), first)
                (folder / first[0]).unlink()
                again = start()
                self.assertEqual(len(again), 1)
                self.assertNotEqual(again, first)
                self.assertEqual(start(), again)


if __name__ == "__main__":
    unittest.main()
