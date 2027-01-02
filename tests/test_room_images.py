"""The image store, over the real store in a temporary folder. All pictures, devices and messages are invented."""

import json
import os
import stat
import struct
import tempfile
import threading
import unittest
import zlib
from collections import namedtuple
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room.room import image_check, images, members, pipeline, rate, store
from parlor_room.room.pipeline import PostContext, Principal, Refusal

FIXTURES = Path(__file__).resolve().parent / "fixtures"
NOW = 1797724800.0
HOUR, DAY = 3600, 24 * 3600
OPERATOR = Principal("operator", "operator")

Room = namedtuple("Room", "id database kind")


def chunk(name, body=b""):
    return struct.pack(">I", len(body)) + name + body + struct.pack(">I", zlib.crc32(name + body))


def png(number=1, *extra):
    """A small PNG. Every number gives other bytes of the same length."""
    header = chunk(b"IHDR", struct.pack(">IIBBBBB", 4, 3, 8, 0, 0, 0, 0))
    return b"".join((b"\x89PNG\r\n\x1a\n", header, *extra, chunk(b"IDAT", number.to_bytes(8, "big")), chunk(b"IEND")))


JPEG = (b"\xff\xd8\xff\xc0\x00\x0b\x08\x00\x03\x00\x04\x01\x01\x11\x00"
        b"\xff\xda\x00\x08\x01\x01\x00\x00\x3f\x00\x12\x34\xff\xd9")
WEBP_BODY = b"WEBPVP8L" + struct.pack("<I", 6) + b"\x2f" + struct.pack("<I", 3 | 2 << 14) + b"\x55"
WEBP = b"RIFF" + struct.pack("<I", len(WEBP_BODY)) + WEBP_BODY
SIZE = len(png())


class ImageCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.rooms = Path(folder.name) / "rooms"
        self.folder = self.rooms / "images" / "desk.sqlite3"
        self.now = NOW
        for target, name, value in ((store, "CLOCK", lambda: self.now), (members, "roster", lambda tx: ()),
                                    (images.Folder, "unsettled", {})):
            stand_in = patch.object(target, name, value)
            stand_in.start()
            self.addCleanup(stand_in.stop)
        self.addCleanup(store.configure, ())
        # The real gates that a post with an image passes; the others have nothing to do here.
        self.gates = SimpleNamespace(
            store=store, rate=rate, images=images, mentions=SimpleNamespace(whole_room=lambda body: False),
            fanout=SimpleNamespace(stage=lambda tx, stored, sender: []),
            wake=SimpleNamespace(consider=lambda room_id, seq: None))
        self.start()

    def start(self):
        """A start of the server: nothing in memory is left."""
        images.Folder.unsettled.clear()
        store.configure([Room("desk", str(self.rooms / "desk.sqlite3"), "local"),
                         Room("lab", str(self.rooms / "lab.sqlite3"), "local")])

    def upload(self, number=1, data=None, owner="device-1", declared="image/png", room_id="desk"):
        image, clean = images.Upload.checked(png(number) if data is None else data, declared)
        with store.transaction(room_id) as tx:
            return images.save(tx, owner, f"{number:032x}", image, clean)

    def post(self, number=1, image=None, owner="device-1", room_id="desk"):
        return pipeline.operator_post(self.gates, PostContext(room_id, OPERATOR, f"{number:032x}", "Please look.",
                                                              device_owner=owner, image=image))

    def both(self, number=1, **fields):
        """One message with an image: the record and the `Stored`."""
        record = self.upload(number, **fields)
        return record, self.post(number, record["image_id"])

    def call(self, function, *args):
        with store.transaction("desk") as tx:
            return function(tx, *args)

    def execute(self, sql, params=()):
        with store.transaction("desk") as tx:
            return [tuple(row) for row in tx.execute(sql, params)]

    def ids(self):
        return {row[0] for row in self.execute("SELECT image_id FROM images")}

    def files(self):
        return {path.name for path in self.folder.iterdir()} if self.folder.exists() else set()

    def deliver(self, seq, state="staged", member_id="claude-a"):
        self.execute("INSERT INTO deliveries (seq, member_id, state, offline, mentioned) VALUES (?, ?, ?, 0, 0)",
                     (seq, member_id, state))

    def assert_refused(self, code, error, call, *args, **fields):
        with self.assertRaises(Refusal) as caught:
            call(*args, **fields)
        self.assertEqual((caught.exception.code, caught.exception.error), (code, error))
        return caught.exception


class SaveTests(ImageCase):
    def test_the_file_is_private_and_has_a_name_of_the_server(self):
        record = self.upload()
        self.assertRegex(record["image_id"], r"\A[0-9a-f]{32}\Z")
        self.assertNotEqual(record["image_id"], f"{1:032x}")
        self.assertEqual({**record, "image_id": None, "sha256": None},
                         {"image_id": None, "type": "image/png", "bytes": SIZE, "width": 4, "height": 3,
                          "sha256": None})
        path = self.folder / f"{record['image_id']}.png"
        self.assertEqual(self.files(), {path.name})
        self.assertEqual(path.read_bytes(), png())
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        for folder in (self.folder, self.folder.parent):
            self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o700)

    def test_each_type_has_its_extension(self):
        for number, (declared, data, extension) in enumerate((
                ("image/png", png(), "png"), ("image/jpeg", JPEG, "jpg"), ("image/webp", WEBP, "webp"))):
            with self.subTest(type=declared):
                record = self.upload(number, data, declared=declared)
                self.assertEqual(record["type"], declared)
                self.assertIn(f"{record['image_id']}.{extension}", self.files())

    def test_the_stored_bytes_are_the_clean_ones(self):
        record = self.upload(data=png(1, chunk(b"tEXt", b"Comment\0Invented Person")))
        self.assertEqual((self.folder / f"{record['image_id']}.png").read_bytes(), png())
        self.assertEqual(record["bytes"], SIZE)

    def test_bad_bytes_are_refused_before_a_transaction(self):
        with patch.object(store, "transaction", side_effect=AssertionError("a transaction opened")):
            self.assert_refused(415, "image_type", self.upload, data=b"<svg/>")
            self.assert_refused(415, "image_type", self.upload, declared="image/jpeg")
            self.assert_refused(422, "invalid_image", self.upload, data=png()[:-1])
            with patch.object(image_check, "MAX_SIDE", 3):
                self.assert_refused(422, "invalid_image", self.upload)
        self.assertFalse(self.rooms.exists())

    def test_a_link_as_the_folder_is_refused(self):
        elsewhere = self.rooms.parent / "elsewhere"
        for link in (self.folder.parent, self.folder):
            with self.subTest(link=link.name):
                self.call(images.healthy)
                elsewhere.mkdir(mode=0o700)
                link.parent.mkdir(mode=0o700, exist_ok=True)
                link.symlink_to(elsewhere)
                self.assert_refused(503, "policy_unavailable", self.upload)
                self.assertIs(self.call(images.healthy), False)
                self.assertEqual(list(elsewhere.iterdir()), [])
                link.unlink()
                elsewhere.rmdir()

    def test_a_readable_folder_is_refused_and_the_text_goes_on(self):
        self.upload()
        for folder in (self.folder.parent, self.folder):
            with self.subTest(folder=folder.name):
                folder.chmod(0o750)
                self.assert_refused(503, "policy_unavailable", self.upload, 2)
                self.start()
                self.assertIs(self.call(images.healthy), False)
                folder.chmod(0o700)
        self.assertEqual(self.post().seq, 1)
        self.assertEqual((len(self.files()), len(self.ids())), (1, 1))

    def test_a_repeat_returns_the_first_record(self):
        first = self.upload()
        self.assertEqual(self.upload(), first)
        self.post(1, first["image_id"])
        self.assertEqual(self.upload(), first)
        self.assertEqual((len(self.files()), self.ids()), (1, {first["image_id"]}))

    def test_other_bytes_under_the_same_id_are_a_conflict(self):
        first = self.upload()
        self.assert_refused(409, "image_conflict", self.upload, data=png(2))
        self.assertEqual(self.ids(), {first["image_id"]})
        # The ID belongs to its device owner.
        self.assertNotEqual(self.upload(data=png(2), owner="device-2")["image_id"], first["image_id"])

    def test_a_failed_write_leaves_nothing(self):
        with patch.object(images.os, "replace", side_effect=OSError("invented")):
            self.assert_refused(503, "policy_unavailable", self.upload)
        self.assertEqual((self.files(), self.ids()), (set(), set()))

    def test_a_post_is_not_held_while_an_image_is_checked(self):
        checking, go_on, results = threading.Event(), threading.Event(), []
        inspect = image_check.inspect

        def slow(data):
            checking.set()
            go_on.wait(30)
            return inspect(data)

        with patch.object(image_check, "inspect", slow), patch.object(store, "BUSY_SECONDS", 0):
            thread = threading.Thread(target=lambda: results.append(self.upload()))
            thread.start()
            try:
                self.assertTrue(checking.wait(30))
                self.assertEqual(self.post(2).seq, 1)
                self.assertEqual(results, [])
            finally:
                go_on.set()
                thread.join(30)
        self.assertEqual(len(results), 1)


class WaitingTests(ImageCase):
    def test_a_fifth_waiting_upload_is_refused(self):
        records = [self.upload(number) for number in range(4)]
        self.now += 600.5
        refusal = self.assert_refused(429, "rate_limited", self.upload, 4)
        self.assertEqual(refusal.retry_after, 3000)
        self.assertEqual(len(self.files()), 4)
        # A repeat is no new upload, and another device owner has its own four.
        self.assertEqual(self.upload(3), records[3])
        self.upload(4, owner="device-2")
        # A message that uses one makes room.
        self.post(0, records[0]["image_id"])
        self.upload(4)

    def test_a_waiting_upload_goes_after_60_minutes(self):
        waiting, _ = self.upload(1), self.both(2)
        self.now += HOUR - 1
        self.call(images.sweep)
        self.assertIn(waiting["image_id"], self.ids())
        self.now += 1
        self.call(images.sweep)
        self.assertNotIn(waiting["image_id"], self.ids())
        self.call(images.sweep)
        self.assertEqual((len(self.ids()), len(self.files())), (1, 1))

    def test_a_new_upload_does_not_count_the_ones_that_ran_out(self):
        for number in range(4):
            self.upload(number)
        self.now += HOUR
        self.upload(4)
        self.assertEqual(len(self.ids()), 1)

    def test_an_upload_from_a_clock_that_ran_ahead_grows_old(self):
        self.now = NOW + 1000 * DAY
        self.upload()
        self.now = NOW
        self.call(images.sweep)
        self.assertEqual(len(self.ids()), 1)
        self.now += HOUR
        self.call(images.sweep)
        self.assertEqual(self.ids(), set())


class AttachTests(ImageCase):
    def refused(self, *args, **fields):
        """The post is refused and stores nothing."""
        before = self.execute("SELECT COUNT(*) FROM messages")
        self.assert_refused(422, "invalid_image", self.post, *args, **fields)
        self.assertEqual(self.execute("SELECT COUNT(*) FROM messages"), before)

    def test_an_image_attaches_to_one_message_once(self):
        record, stored = self.both()
        self.assertEqual(self.call(images.describe, [stored.seq]), {stored.seq: record})
        self.refused(2, record["image_id"])
        # A repeated send returns the message with its image.
        self.assertEqual(self.post(1, record["image_id"]), stored)
        self.assertEqual(self.call(images.describe, [stored.seq]), {stored.seq: record})

    def test_a_message_takes_one_image(self):
        _, stored = self.both()
        second = self.upload(2)
        self.assert_refused(422, "invalid_image", self.call, images.attach, second["image_id"], stored, OPERATOR)

    def test_an_unknown_image_is_refused(self):
        self.refused(1, "5f" * 16)

    def test_the_image_of_another_device_owner_is_refused(self):
        record = self.upload()
        self.refused(1, record["image_id"], owner="device-2")
        self.post(1, record["image_id"])

    def test_an_upload_that_ran_out_is_refused_before_the_sweep_too(self):
        record = self.upload()
        self.now += HOUR
        self.refused(1, record["image_id"])

    def test_an_agent_attaches_nothing(self):
        record, stored = self.upload(), self.post()
        self.assert_refused(422, "invalid_image", self.call, images.attach, record["image_id"], stored,
                            Principal("claude-a", "agent"))


class RemovalTests(ImageCase):
    def test_a_pruned_message_takes_its_row_and_its_file(self):
        old, stored = self.both(1)
        self.deliver(stored.seq)
        self.call(images.open_for_member, "claude-a", stored.seq)
        self.now += 31 * DAY
        new, _ = self.both(2)
        with patch.object(store, "KEEP_MESSAGES", 1):
            with store.transaction("desk") as tx:
                store.prune(tx)
                # Not before the commit.
                images.sweep(tx)
                self.assertIn(f"{old['image_id']}.png", self.files())
        self.assertEqual(self.ids(), {new["image_id"]})
        self.assertEqual(self.execute("SELECT * FROM image_reads"), [])
        self.call(images.summary)
        self.assertEqual(self.files(), {f"{new['image_id']}.png"})

    def test_a_rollback_of_a_prune_leaves_the_row_and_the_file(self):
        record, stored = self.both()
        # The second round finds the note of the first one, while its own prune is not committed either.
        for _ in range(2):
            with self.assertRaises(RuntimeError):
                with store.transaction("desk") as tx:
                    images.prune(tx, stored.seq + 1)
                    images.sweep(tx)
                    raise RuntimeError("invented")
        self.call(images.sweep)
        self.assertEqual((self.ids(), self.files()), ({record["image_id"]}, {f"{record['image_id']}.png"}))
        self.assertEqual(self.call(images.describe, [stored.seq]), {stored.seq: record})

    def test_a_file_that_cannot_be_deleted_is_tried_again(self):
        _, stored = self.both()
        self.call(images.prune, stored.seq + 1)
        with patch.object(Path, "unlink", side_effect=PermissionError("invented")):
            self.call(images.sweep)
        self.assertEqual(len(self.files()), 1)
        self.call(images.sweep)
        self.assertEqual(self.files(), set())

    def test_over_the_total_the_oldest_image_goes_first(self):
        (_, first), (second_record, second) = self.both(1), self.both(2)
        with patch.object(images, "TOTAL_BYTES", 2 * SIZE):
            # Exactly 24 hours is not older than 24 hours.
            self.now += DAY
            self.assert_refused(507, "image_store_full", self.upload, 3)
            self.assertEqual((len(self.files()), len(self.ids())), (2, 2))
            self.now += 1
            third = self.upload(3)
        self.call(images.sweep)
        self.assertEqual(self.call(images.describe, [first.seq, second.seq]),
                         {first.seq: {"removed": True}, second.seq: second_record})
        self.assertEqual(self.files(), {f"{record['image_id']}.png" for record in (second_record, third)})
        self.assertEqual(self.call(store.get, first.seq)["body"], "Please look.")

    def test_with_no_old_image_the_upload_is_refused(self):
        self.both(1)
        self.upload(2)
        with patch.object(images, "TOTAL_BYTES", 2 * SIZE):
            self.assert_refused(507, "image_store_full", self.upload, 3)
        # An image that no total can hold removes nothing.
        self.now += 2 * DAY
        with patch.object(images, "TOTAL_BYTES", SIZE - 1):
            self.assert_refused(507, "image_store_full", self.upload, 3)
        self.assertEqual(self.execute("SELECT COUNT(*) FROM images WHERE removed_at IS NOT NULL"), [(0,)])


class StartTests(ImageCase):
    def stop_after_the_rename(self):
        # The room has started, so no other transaction of this start sweeps the folder.
        self.ids()
        image, clean = images.Upload.checked(png(), "image/png")
        with self.assertRaises(SystemExit):
            with store.transaction("desk") as tx:
                images.save(tx, "device-1", f"{1:032x}", image, clean)
                raise SystemExit
        self.assertEqual((len(self.files()), self.ids()), (1, set()))

    def test_a_stop_before_the_commit_leaves_a_file_that_the_next_start_removes(self):
        self.stop_after_the_rename()
        self.start()
        self.ids()
        self.assertEqual(self.files(), set())

    def test_without_a_stop_the_next_sweep_removes_it(self):
        self.stop_after_the_rename()
        self.call(images.sweep)
        self.assertEqual(self.files(), set())

    def test_a_start_keeps_the_files_that_have_a_row(self):
        (record, stored), waiting = self.both(1), self.upload(2)
        (self.folder / ("tmp-" + "ab" * 16)).write_bytes(b"half a file")
        self.start()
        self.assertEqual(self.call(images.describe, [stored.seq]), {stored.seq: record})
        self.assertEqual(self.files(), {f"{record['image_id']}.png", f"{waiting['image_id']}.png"})

    def test_a_row_without_a_file_is_marked_as_removed(self):
        (record, stored), waiting = self.both(1), self.upload(2)
        for name in self.files():
            (self.folder / name).unlink()
        self.start()
        self.assertEqual(self.call(images.describe, [stored.seq]), {stored.seq: {"removed": True}})
        self.assertEqual(self.ids(), {record["image_id"]})
        # The upload that no message used can come again.
        self.assertNotEqual(self.upload(2)["image_id"], waiting["image_id"])

    def test_a_missing_folder_changes_nothing_and_its_return_brings_the_images_back(self):
        (record, stored), waiting = self.both(1), self.upload(2)
        self.deliver(stored.seq)
        ids, files, aside = self.ids(), self.files(), self.rooms.parent / "aside"
        self.assertEqual(len(files), 2)
        for folder in (self.folder, self.folder.parent):
            with self.subTest(missing=folder.name):
                folder.rename(aside)
                self.start()
                self.assertEqual(self.call(images.describe, [stored.seq]), {stored.seq: record})
                self.assertEqual(self.ids(), ids)
                self.assert_refused(410, "image_gone", self.call, images.open_for_member, "claude-a", stored.seq)
                aside.rename(folder)
                self.start()
                self.assertEqual(self.call(images.describe, [stored.seq]), {stored.seq: record})
                self.assertEqual((self.ids(), self.files()), (ids, files))
                _, path = self.call(images.open_for_member, "claude-a", stored.seq)
                self.assertEqual(Path(path).read_bytes(), png(1))
        self.assertEqual(self.upload(2), waiting)

    def test_without_a_picture_of_a_message_a_missing_folder_is_an_empty_one(self):
        waiting = self.upload()
        (self.folder / f"{waiting['image_id']}.png").unlink()
        self.folder.rmdir()
        self.start()
        self.assertEqual(self.ids(), set())
        self.assertEqual(self.files(), set())
        self.assertNotEqual(self.upload()["image_id"], waiting["image_id"])

    def test_a_room_never_removes_the_files_of_another_room_beside_it(self):
        self.both()
        self.start()
        self.upload(room_id="lab")
        self.start()
        self.post(5, room_id="lab")
        self.assertEqual(len(self.files()), 1)
        self.assertEqual(len(list((self.rooms / "images" / "lab.sqlite3").iterdir())), 1)


class ReadTests(ImageCase):
    def test_a_member_with_the_message_gets_the_file_and_it_is_noted(self):
        record, stored = self.both()
        self.deliver(stored.seq)
        path = str(self.folder / f"{record['image_id']}.png")
        self.assertEqual(self.call(images.open_for_member, "claude-a", stored.seq), (record, path))
        self.now += 5
        self.call(images.open_for_member, "claude-a", stored.seq)
        self.assertEqual(self.execute("SELECT * FROM image_reads"), [(record["image_id"], "claude-a", int(NOW))])

    def test_a_member_without_a_visible_row_gets_nothing(self):
        _, stored = self.both()
        self.deliver(stored.seq, "suppressed")
        for member_id in ("claude-a", "planner-b"):
            with self.subTest(member=member_id):
                self.assert_refused(404, "no_image", self.call, images.open_for_member, member_id, stored.seq)
        self.assertEqual(self.execute("SELECT * FROM image_reads"), [])

    def test_a_message_without_an_image(self):
        stored = self.post()
        self.deliver(stored.seq)
        self.assert_refused(404, "no_image", self.call, images.open_for_member, "claude-a", stored.seq)
        self.assertEqual(self.call(images.describe, [stored.seq]), {})
        self.assertEqual(self.call(images.describe, []), {})

    def test_a_removed_image_is_gone(self):
        record, stored = self.both()
        self.deliver(stored.seq)
        (self.folder / f"{record['image_id']}.png").unlink()
        self.assert_refused(410, "image_gone", self.call, images.open_for_member, "claude-a", stored.seq)
        self.start()
        self.assert_refused(410, "image_gone", self.call, images.open_for_member, "claude-a", stored.seq)
        self.assertEqual(self.execute("SELECT * FROM image_reads"), [])

    def test_a_file_that_is_a_link_or_not_private_is_refused(self):
        record, stored = self.both()
        self.deliver(stored.seq)
        path = self.folder / f"{record['image_id']}.png"
        path.chmod(0o640)
        self.assert_refused(503, "policy_unavailable", self.call, images.open_for_member, "claude-a", stored.seq)
        path.chmod(0o600)
        path.rename(self.folder / "elsewhere.png")
        path.symlink_to(self.folder / "elsewhere.png")
        self.assert_refused(503, "policy_unavailable", self.call, images.open_for_member, "claude-a", stored.seq)

    def test_a_file_of_another_owner_is_refused(self):
        info = SimpleNamespace(st_mode=stat.S_IFREG | 0o600, st_uid=os.geteuid() + 1)
        self.upload()
        with store.transaction("desk") as tx:
            folder = images.Folder(tx)
            with patch.object(images.Folder, "check"), patch.object(images.os, "lstat", return_value=info):
                with self.assertRaisesRegex(ValueError, "image file belongs to another account"):
                    folder.private_file("invented.png")

    def test_the_operator_opens_an_image_by_its_id(self):
        record = self.upload()
        self.assertEqual(self.call(images.Row.open_id, record["image_id"]),
                         (record, str(self.folder / f"{record['image_id']}.png")))
        self.assert_refused(404, "no_image", self.call, images.Row.open_id, "5f" * 16)

    def test_the_summary_has_the_shape_of_the_fixture(self):
        self.assertEqual(self.call(images.summary), {})
        record, stored = self.both(1)
        self.post(2)
        summary = self.call(images.summary)
        self.assertEqual(summary, {stored.msg_id: {key: record[key] for key in record if key != "sha256"}})
        fixture = json.loads((FIXTURES / "room_snapshot.json").read_text(encoding="utf-8"))["images"]
        self.assertEqual({frozenset(value) for value in summary.values()},
                         {frozenset(value) for value in fixture.values()})
        self.execute("UPDATE images SET removed_at = ?", (int(NOW),))
        self.assertEqual(self.call(images.summary), {stored.msg_id: {"removed": True}})

    def test_healthy_needs_the_tables(self):
        with store.transaction("desk") as tx:
            self.assertIs(images.healthy(tx), True)
            tx.execute("DROP TABLE image_reads")
            self.assertIs(images.healthy(tx), False)
        self.assertIs(images.healthy(None), False)


if __name__ == "__main__":
    unittest.main()
