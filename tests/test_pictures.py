"""The server's list of pictures, the submissions and the owner's folder, over real files in a temporary folder. All
pictures, devices and sessions are invented."""

import os
import secrets
import socketserver
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room import claude_terminal, files, gemini_terminal, pictures, terminal_gate
from parlor_room.pictures import MIB, Owner, Pictures
from parlor_room.room.pipeline import Refusal

from test_room_images import JPEG, WEBP, chunk, png

ROOT = Path(__file__).resolve().parents[1]
NOW = 1797724800.0
MINUTE, DAY = 60, 24 * 3600
SIZE = len(png())
GIF = b"GIF89a" + bytes(20)
MOVING_BODY = b"WEBPVP8X" + struct.pack("<I", 10) + bytes((2, 0, 0, 0, 3, 0, 0, 2, 0, 0))
MOVING = b"RIFF" + struct.pack("<I", len(MOVING_BODY)) + MOVING_BODY
PLACE = b"Exif\0\0MM\0*" + b"invented place"
JPEG_WITH_PLACE = JPEG[:2] + b"\xff\xe1" + (len(PLACE) + 2).to_bytes(2, "big") + PLACE + JPEG[2:]


def sized(size):
    """A PNG of exactly so many bytes."""
    head, tail = png()[:33], chunk(b"IEND")
    return head + chunk(b"IDAT", bytes(size - len(head) - len(tail) - 12)) + tail


def number(value):
    return f"{value:032x}"


class PictureCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.stored = self.folder / "images" / "pictures.sqlite"
        self.now = NOW
        self.restart()

    def restart(self):
        self.list = Pictures(self.folder, clock=lambda: self.now)

    def save(self, value=1, data=None, session="rivet", device="phone", declared="image/png"):
        return self.list.save(session, device, number(value), png(value) if data is None else data, declared)["id"]

    def begin(self, value, ids, session="rivet", device="phone", text="Which shelf?", again=None):
        return self.list.begin(number(value), session, device, ids, text, None if again is None else number(again))

    def sent(self, value):
        """A picture in a message that arrived."""
        picture_id = self.save(value)
        self.begin(value, [picture_id])
        self.list.end(number(value), "delivered", f"message-{value}")
        return picture_id

    def files(self):
        return {path.name for path in self.stored.iterdir()} if self.stored.exists() else set()

    def refused(self, code, call, *args, **fields):
        with self.assertRaises(Refusal) as caught:
            call(*args, **fields)
        self.assertEqual(caught.exception.code, code, caught.exception.error)


class ListTests(PictureCase):
    def test_what_a_save_takes(self):
        for name, data, declared, code in (
                ("a GIF", GIF, "image/png", 415), ("another type than declared", png(), "image/jpeg", 415),
                ("a moving picture", MOVING, "image/webp", 422), ("one byte over 1 MiB", sized(MIB + 1), "image/png", 413)):
            with self.subTest(name):
                self.refused(code, self.save, 1, data, declared=declared)
        self.assertEqual(list(self.folder.iterdir()), [], "a refused picture makes no file")
        for value, (name, data, declared, kept) in enumerate((
                ("1 MiB", sized(MIB), "image/png", sized(MIB)), ("WebP", WEBP, "image/webp", WEBP),
                ("a text part", png(1, chunk(b"tEXt", b"Comment\0Invented")), "image/png", png(1)),
                ("a place", JPEG_WITH_PLACE, "image/jpeg", JPEG)), 1):
            with self.subTest(name):
                picture_id = self.save(value, data, declared=declared)
                self.assertEqual(self.list.open("rivet", picture_id, "phone")[1], kept)
                self.assertEqual(self.save(value, data, declared=declared), picture_id, "a repeat is the same picture")
        self.refused(409, self.save, 1, png(9))
        for path in (self.folder / "pictures.sqlite", *self.stored.iterdir()):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_waiting_pictures_have_a_number_and_a_time(self):
        first = [self.save(value) for value in range(1, 9)]
        self.refused(429, self.save, 9)
        self.save(9, device="tablet")
        self.now += 61 * MINUTE
        self.save(10)
        # The window of the count is an hour, and the life of a picture is longer: one that waits is still there.
        self.assertEqual(self.list.open("rivet", first[0], "phone")[1], png(1))
        self.now = NOW + 25 * 3600 - 1
        self.assertEqual(self.list.open("rivet", first[0], "phone")[1], png(1))
        self.now += 1
        self.list.sweep()
        self.refused(404, self.list.open, "rivet", first[0], "phone")
        self.assertEqual(len(self.files()), 1)

    def test_a_picture_that_no_send_took_is_kept_under_pressure(self):
        """One that waits is kept out of the way of a new upload, also past the first day, until its own time goes.
        When the protected ones fill the place, the refusal of a full place stays."""
        with patch.object(pictures, "TOTAL_BYTES", SIZE + 1):
            waiting = self.save(1)
            self.now += DAY + 1
            self.refused(507, self.save, 2)
            self.assertEqual(self.list.open("rivet", waiting, "phone")[1], png(1))
            self.now = NOW + 25 * 3600 - 1
            self.assertEqual(self.list.open("rivet", waiting, "phone")[1], png(1))
            self.now = NOW + 25 * 3600
            self.list.sweep()
            self.refused(404, self.list.open, "rivet", waiting, "phone")
            self.assertEqual(self.files(), set())
            self.save(2)

    def test_an_upload_answers_with_the_time_it_has_left(self):
        """The answer of an upload carries the time that is left of it: the clock of this store, and the original
        creation. A repeat reports the time left on the original row, and grants no renewal."""
        first = self.list.save("rivet", "phone", number(1), png(1), "image/png")
        self.assertEqual(first["expires_in"], 25 * 3600)
        self.now += 3600
        again = self.list.save("rivet", "phone", number(1), png(1), "image/png")
        self.assertEqual((again["id"], again["expires_in"]), (first["id"], 24 * 3600))
        self.now = NOW + 25 * 3600 - 1
        self.assertEqual(self.list.save("rivet", "phone", number(1), png(1), "image/png")["expires_in"], 1)
        for name, code, call in (
                ("another byte", 409, lambda: self.list.save("rivet", "phone", number(1), png(2), "image/png")),
                ("another device", 404, lambda: self.list.open("rivet", first["id"], "tablet")),
                ("another session", 404, lambda: self.list.open("moss", first["id"], "phone"))):
            with self.subTest(name):
                self.refused(code, call)

    def test_a_device_has_twenty_uploads_in_ten_minutes(self):
        for value in range(1, 21):
            self.sent(value)
        self.refused(429, self.save, 21)
        self.now += 10 * MINUTE + 1
        self.save(21)

    def test_what_a_submission_takes(self):
        ids = [self.save(value) for value in range(1, 7)]
        self.begin(1, [ids[5]])
        for name, code, wanted, fields in (
                ("a fifth picture", 422, ids[:5], {}), ("no picture", 422, [], {}),
                ("another session", 409, ids[:1], {"session": "moss"}), ("another device", 409, ids[:1], {"device": "tablet"}),
                ("one that is bound", 409, [ids[0], ids[5]], {})):
            with self.subTest(name):
                self.refused(code, self.begin, 2, wanted, **fields)
        # The refusals bound nothing, so the same pictures can still go, in the order of the request.
        self.assertEqual(self.begin(2, [ids[3], ids[1]]).pictures, (ids[3], ids[1]))
        # A picture that no submission took is gone when its life is over, and one that a submission holds stays.
        self.now = NOW + 25 * 3600
        self.refused(409, self.begin, 3, ids[:1])
        self.assertEqual(self.begin(2, [ids[3], ids[1]]).pictures, (ids[3], ids[1]))

    def test_the_oldest_go_when_the_place_is_full(self):
        with patch.object(pictures, "TOTAL_BYTES", 3 * SIZE):
            old = [self.sent(1), self.sent(2)]
            self.now += 2 * DAY
            self.sent(3)
            self.sent(4)
            self.refused(410, self.list.open, "rivet", old[0], "phone")
            self.assertEqual(self.list.open("rivet", old[1], "phone")[1], png(2))
            self.sent(5)
            self.assertEqual([row["removed"] for row in self.list.describe("rivet", "message-2")], [True])
            self.assertEqual(len(self.files()), 3)
            self.refused(507, self.save, 6)

    def test_after_30_days_the_caption_stays(self):
        self.list.save_shown("rivet", "call-1", number(1), png(), "The shelf")
        self.now += 30 * DAY - 1
        self.list.sweep()
        self.assertEqual(len(self.files()), 1)
        self.now += 1
        self.list.sweep()
        self.assertEqual(self.files(), set())
        row, = self.list.describe("rivet", "call-1")
        self.assertEqual((row["removed"], row["caption"]), (True, "The shelf"))
        self.refused(410, self.list.open, "rivet", row["id"], "phone")

    def test_a_picture_of_an_agent_has_one_session_and_one_call(self):
        first = self.list.save_shown("rivet", "call-1", number(1), png(), "The shelf")
        self.assertEqual(self.list.save_shown("rivet", "call-1", number(1), png(), "The shelf"), first)
        self.refused(409, self.list.save_shown, "moss", "call-1", number(1), png(), "")
        self.refused(409, self.list.save_shown, "rivet", "call-2", number(1), png(), "")
        for session, call in ((None, "call-1"), ("rivet", None), ("rivet", "")):
            self.refused(422, self.list.save_shown, session, call, number(2), png(), "")
        self.assertEqual(self.list.describe("rivet", "call-1"), [first])
        self.assertEqual(self.list.describe("moss", "call-1") + self.list.describe("rivet", "call-2"), [])

    def test_nothing_is_made_before_the_first_picture(self):
        self.list.start()
        self.list.sweep()
        self.assertEqual(self.list.describe("rivet", "message-1"), [])
        self.refused(404, self.list.open, "rivet", number(1), "phone")
        self.refused(409, self.begin, 1, [number(1)])
        self.assertEqual(list(self.folder.iterdir()), [])


class SubmissionTests(PictureCase):
    def test_a_known_id_starts_nothing(self):
        ids = [self.save(1), self.save(2)]
        self.assertTrue(self.begin(1, ids).started)
        again = self.begin(1, ids)
        self.assertEqual((again.started, again.state, again.pictures), (False, "asked", tuple(ids)))
        for name, wanted, fields in (("another text", ids, {"text": "Another"}), ("other pictures", ids[:1], {}),
                                     ("another order", ids[::-1], {}), ("another session", ids, {"session": "moss"}),
                                     ("another device", ids, {"device": "tablet"})):
            with self.subTest(name):
                self.refused(409, self.begin, 1, wanted, **fields)

    def test_two_at_the_same_moment_are_one(self):
        ids, together, answers = [self.save()], threading.Barrier(2), []

        def press():
            together.wait(5)
            answers.append(self.begin(1, ids))

        threads = [threading.Thread(target=press) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        self.assertEqual(sorted(answer.started for answer in answers), [False, True])
        self.assertEqual({answer.state for answer in answers}, {"asked"})

    def test_the_changes_of_a_state(self):
        for value, (states, allowed) in enumerate((
                (("delivered",), True), (("unsent",), True), (("unsure",), True), (("unsure", "delivered"), True),
                (("unsure", "unsent"), False), (("delivered", "unsure"), False), (("delivered", "unsent"), False),
                (("unsent", "delivered"), False), (("unsent", "unsure"), False)), 1):
            with self.subTest(states):
                ids = [self.save(value)]
                self.begin(value, ids)
                for state in states[:-1]:
                    self.end(value, state)
                if allowed:
                    self.end(value, states[-1])
                    self.end(value, states[-1])  # the same word twice is no error
                else:
                    self.refused(409, self.end, value, states[-1])
                self.assertEqual(self.begin(value, ids).state, states[-1] if allowed else states[0])

    def end(self, value, state):
        self.list.end(number(value), state, f"message-{value}" if state == "delivered" else None)

    def test_one_message_belongs_to_one_submission(self):
        self.sent(1)
        self.begin(2, [self.save(2)])
        self.refused(409, self.list.end, number(2), "delivered", "message-1")

    def test_unsent_frees_the_pictures_for_a_new_id(self):
        ids = [self.save(1), self.save(2)]
        self.begin(1, ids)
        self.end(1, "unsent")
        self.assertFalse(self.begin(1, ids).started)
        self.assertTrue(self.begin(2, ids).started)

    def test_a_new_process_starts_nothing_and_is_unsure(self):
        ids = [self.save()]
        self.begin(1, ids)
        code = ("import sys; from parlor_room.pictures import Pictures\n"
                "folder, now, submission, picture = sys.argv[1:]\n"
                "answer = Pictures(folder, clock=lambda: float(now)).begin(submission, 'rivet', 'phone', [picture], 'Which shelf?')\n"
                "print(answer.started, answer.state)")
        done = subprocess.run([sys.executable, "-B", "-c", code, str(self.folder), str(self.now), number(1), *ids], cwd=ROOT,
                              capture_output=True, text=True, timeout=30)
        self.assertEqual((done.stdout.split(), done.stderr), (["False", "unsure"], ""))
        self.restart()
        self.end(1, "delivered")
        self.assertEqual([row["id"] for row in self.list.describe("rivet", "message-1")], ids)


class AgainTests(PictureCase):
    def first(self, state, value=1):
        ids = [self.save(value)]
        self.begin(value, ids)
        if state != "asked":
            self.list.end(number(value), state, f"message-{value}" if state == "delivered" else None)
        return ids

    def test_only_an_unsure_one_of_the_same_session_and_device_counts(self):
        for value, (state, fields) in enumerate((
                ("delivered", {}), ("unsent", {}), ("asked", {}), ("unsure", {"session": "moss"}),
                ("unsure", {"device": "tablet"})), 1):
            with self.subTest(state=state, **fields):
                self.refused(409, self.begin, 100 + value, self.first(state, value), again=value, **fields)
        # Without the word `again` the pictures of an unsure one are bound.
        self.refused(409, self.begin, 200, self.first("unsure", 9))

    def test_both_keep_their_own_pictures(self):
        for value, order in ((1, (0, 1)), (2, (1, 0))):
            with self.subTest(order=order):
                old = self.first("unsure", value)
                second = self.begin(100 + value, old, again=value)
                self.assertTrue(second.started)
                self.assertFalse(set(second.pictures) & set(old))
                self.assertFalse(self.begin(100 + value, old, again=value).started)
                sends = ((value, tuple(old)), (100 + value, second.pictures))
                for index in order:
                    self.list.end(number(sends[index][0]), "delivered", f"message-{sends[index][0]}")
                for submission, ids in sends:
                    rows = self.list.describe("rivet", f"message-{submission}")
                    self.assertEqual(tuple(row["id"] for row in rows), ids)
                    self.assertEqual(self.list.open("rivet", ids[0], "tablet")[1], png(value))

    def test_a_copy_counts_for_the_whole_place(self):
        old = self.first("unsure")
        with patch.object(pictures, "TOTAL_BYTES", 2 * SIZE - 1):
            self.refused(507, self.begin, 2, old, again=1)
        self.assertEqual(len(self.files()), 1)
        self.assertTrue(self.begin(2, old, again=1).started)


class OwnerTests(PictureCase):
    def setUp(self):
        super().setUp()
        self.own = self.folder / "state" / "pictures"
        self.owner = Owner(self.own)

    def test_a_picture_is_clean_and_private(self):
        for name, data, extension, kept in (
                ("a text part", png(1, chunk(b"tEXt", b"Comment\0Invented")), "png", png(1)),
                ("a place", JPEG_WITH_PLACE, "jpg", JPEG), ("WebP", WEBP, "webp", WEBP)):
            with self.subTest(name):
                picture_id = self.owner.put(data, "The shelf\nwith your\x07 measures")
                self.assertEqual(self.owner.get(picture_id), (kept, "The shelf with your measures"))
                self.assertEqual((self.own / f"{picture_id}.{extension}").read_bytes(), kept)
        self.assertEqual(stat.S_IMODE(self.own.stat().st_mode), 0o700)
        self.assertEqual({stat.S_IMODE(path.stat().st_mode) for path in self.own.iterdir()}, {0o600})
        self.refused(415, self.owner.put, GIF)
        self.refused(413, self.owner.put, sized(5 * MIB + 1))

    def test_a_file_goes_after_30_days(self):
        old, new = self.owner.put(png(1)), self.owner.put(png(2))
        other = self.own / "notes"
        other.write_text("kept")
        for path in (other, *self.own.glob(f"{old}.*")):
            os.utime(path, (NOW, path.stat().st_mtime - 30 * DAY - 1))
        self.owner.sweep()
        self.refused(404, self.owner.get, old)
        self.assertEqual(self.owner.get(new)[0], png(2))
        self.assertTrue(other.exists())

    def test_after_30_days_nothing_is_given_out_without_a_sweep(self):
        plain, shown = self.owner.put(png(1)), self.owner.issue(png(2), "The shelf", "rivet", "call-1")
        written = [path.stat().st_mtime for path in self.own.iterdir()]
        self.owner.clock = lambda: min(written) + 30 * DAY - 1
        self.assertEqual(self.owner.get(plain)[0], png(1))
        self.assertEqual(self.owner.redeem(shown, "rivet", "call-1"), (png(2), "The shelf"))
        self.owner.clock = lambda: max(written) + 30 * DAY
        self.refused(404, self.owner.get, plain)
        self.refused(404, self.owner.redeem, shown, "rivet", "call-1")
        # Each file counts: a new receipt or caption makes no old picture young.
        for path in self.own.glob("*.[jt]*"):
            os.utime(path, (NOW, max(written) + DAY))
        self.refused(404, self.owner.redeem, shown, "rivet", "call-1")
        self.assertEqual(len(list(self.own.iterdir())), 5)

    def test_a_running_gate_sweeps_without_a_new_picture(self):
        for module in (terminal_gate, claude_terminal, gemini_terminal):
            with self.subTest(module.__name__), patch.dict(os.environ, {pictures.FOLDER_VARIABLE: str(self.own)}):
                def old():
                    picture_id = self.owner.issue(png(), "", "rivet", "call-1")
                    for path in self.own.glob(f"{picture_id}.*"):
                        os.utime(path, (NOW, path.stat().st_mtime - 30 * DAY - 1))

                looks = []

                def serve_forever(server):
                    new = self.owner.put(png(2))
                    for later in (0, pictures.SWEEP_SECONDS - 1, pictures.SWEEP_SECONDS):
                        old()
                        with patch.object(pictures.time, "monotonic", return_value=1000 + later):
                            server.service_actions()
                        looks.append(len(list(self.own.iterdir())))
                    self.assertEqual(self.owner.get(new)[0], png(2))
                    for path in self.own.iterdir():
                        path.unlink()

                with patch.object(socketserver.BaseServer, "serve_forever", serve_forever):
                    module.serve(SimpleNamespace(endpoint=self.folder / "gate.sock"))
                self.assertEqual(looks, [2, 5, 2])

    def test_a_folder_that_cannot_be_used_ends_no_gate(self):
        with patch.dict(os.environ, {pictures.FOLDER_VARIABLE: "not/a/whole/path"}):
            pictures.owner_sweeps()()

    def test_a_receipt_is_for_one_session_and_one_call(self):
        first = self.owner.issue(png(1), "The shelf", "rivet", "call-1")
        second = self.owner.issue(png(2), "", "moss", "call-2")
        # The wrong ones ask first, and once more after a restart: it changes nothing.
        for owner in (self.owner, Owner(self.own)):
            for wrong in ((first, "moss", "call-1"), (first, "moss", "call-2"), (first, "rivet", "call-2"),
                          (second, "rivet", "call-1"), (first, "rivet", None), (secrets.token_hex(16), "rivet", "call-1")):
                with self.subTest(wrong[1:]):
                    self.refused(404, owner.redeem, *wrong)
            self.refused(404, owner.get, first)
            self.assertEqual(owner.redeem(first, "rivet", "call-1"), (png(1), "The shelf"))
            self.assertEqual(owner.redeem(second, "moss", "call-2"), (png(2), ""))

    def test_an_environment_value_names_another_folder(self):
        with patch.dict(os.environ, {pictures.FOLDER_VARIABLE: str(self.own)}):
            picture_id = pictures.issue(png(), "", "rivet", "call-1")
            self.assertEqual(pictures.redeem(picture_id, "rivet", "call-1")[0], png())
        self.assertTrue((self.own / f"{picture_id}.png").exists())


class OpeningTests(PictureCase):
    """What is no picture, for both folders."""

    def places(self):
        """For each folder: the path, a call that makes a picture, and one that opens it."""
        owner = Owner(self.folder / "own")
        values = iter(range(1, 100))
        yield (self.stored, lambda: self.save(next(values)), lambda picture_id: self.list.open("rivet", picture_id, "phone")[1])
        yield (self.folder / "own", lambda: owner.issue(png(), "", "rivet", "call-1"),
               lambda picture_id: owner.redeem(picture_id, "rivet", "call-1")[0])
        yield self.folder / "own", lambda: owner.put(png()), lambda picture_id: owner.get(picture_id)[0]

    def test_a_name_that_is_no_id(self):
        for index, (folder, make, look) in enumerate(self.places()):
            make()
            (folder.parent / "x.png").write_bytes(png())
            for value in ("../x", "x", "", "a" * 31, "a" * 33, "A" * 32, "a" * 32 + "\n", "a" * 32, None):
                with self.subTest(place=index, value=value):
                    self.refused(404, look, value)

    def test_a_file_that_is_not_the_one_that_was_kept(self):
        other = self.folder / "elsewhere"

        def link(path):
            path.symlink_to(path.rename(other))

        def pipe(path):
            path.unlink()
            os.mkfifo(path, 0o600)

        ways = {"a link": link, "a pipe": pipe, "a hard link": lambda path: os.link(path, other),
                "open to others": lambda path: path.chmod(0o644), "missing": Path.unlink,
                "changed": lambda path: path.write_bytes(png(99))}
        for index, (folder, make, look) in enumerate(self.places()):
            for name, change in ways.items():
                if index == 2 and name == "changed":
                    continue  # `get` has no record to compare with
                with self.subTest(name, place=index):
                    other.unlink(missing_ok=True)
                    picture_id = make()
                    look(picture_id)
                    change(folder / f"{picture_id}.png")
                    self.refused(404, look, picture_id)

    def test_a_folder_that_is_a_link(self):
        for index, (folder, make, look) in enumerate(self.places()):
            with self.subTest(place=index):
                picture_id = make()
                moved = folder.rename(self.folder / f"moved-{index}")
                folder.symlink_to(moved)
                self.refused(404, look, picture_id)
                folder.unlink()
                moved.rename(folder)
                look(picture_id)


class FilePolicyTests(PictureCase):
    """The list of files inherits `expire` and `make_room` from the picture store and keeps its own policy."""

    def test_an_ordinary_file_still_goes_after_an_hour(self):
        ordinary = files.Files(self.folder, clock=lambda: self.now)
        self.assertEqual((ordinary.waiting_seconds, ordinary.keep_waiting), (3600, False))
        self.assertEqual((self.list.waiting_seconds, self.list.keep_waiting), (25 * 3600, True))
        record = ordinary.save("rivet", "phone", number(1), "note.txt", b"x" * 40)
        kept = self.folder / "images" / "files.sqlite" / f"{record['id']}.bin"
        self.now += 3599
        ordinary.sweep()
        self.assertTrue(kept.exists())
        self.now += 2
        ordinary.sweep()
        self.assertFalse(kept.exists())


if __name__ == "__main__":
    unittest.main()
