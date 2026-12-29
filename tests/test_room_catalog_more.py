"""The deletion tests and the stop tests of test_room_catalog.py, split so that each file stays under 600 working lines.

The base case, the helpers and the module constants stay in `test_room_catalog.py`; this file imports the base case
and `row_of` from there. The base case holds no test of its own, so none runs twice.
"""

import contextlib
import json
import os
import shutil
import sqlite3
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from parlor_room.room import catalog, members, settings_api, store
from parlor_room.room.pipeline import Message
from test_room_catalog import RoomsCase, row_of


class Stop(BaseException):
    """The process ends here. No code of the room catches it."""


class DeleteTests(RoomsCase):
    blocks = (("desk", [row_of("rivet")]),)

    def setUp(self):
        super().setUp()
        self.open()
        self.garden = self.rooms.create("Garden", ["rivet", "moss"]).id
        self.orchard = self.rooms.create("Orchard", ["rivet"]).id
        for room_id in ("desk", self.garden, self.orchard):
            self.say(room_id, f"In {room_id}.")
            self.file_name = self.picture(room_id)

    def remove(self, room_id, erase):
        self.rooms.delete(room_id, self.rooms.rows[room_id].revision, erase)
        self.rooms.finish(room_id)

    def test_the_files_move_aside_or_are_erased_and_those_of_another_room_stay(self):
        for room_id in (self.garden, "desk"):
            for erase in (False, True):
                with self.subTest(room_id=room_id, erase=erase):
                    self.doCleanups()
                    self.setUp()
                    room_id = self.garden if room_id != "desk" else room_id
                    name = Path(store.Database.configured[room_id].room.database).name
                    before = self.files()
                    own = [path for path in before if name in path]
                    self.assertEqual(len(own), 2)
                    self.remove(room_id, erase)
                    kept = [] if erase else [f"rooms/deleted/{room_id}/{name}",
                                             f"rooms/deleted/{room_id}/images/{name}/{self.file_name}"]
                    self.assertEqual(self.files(), sorted([path for path in before if path not in own] + kept))
                    self.assertEqual(self.texts(self.orchard), [f"In {self.orchard}."])
                    self.refused(410, "room_deleted", self.say, room_id)

    def test_only_the_word_true_erases(self):
        for erase in (1, "true", None, [True], False):
            with self.subTest(erase=erase):
                room = self.rooms.create("Meadow", ["moss"])
                self.remove(room.id, erase)
                self.assertTrue((self.data / "deleted" / room.id / f"{room.id}.sqlite").is_file())

    def test_the_open_asks_end_and_what_moved_can_be_read(self):
        self.say(self.garden, "@rivet please look")
        self.assertEqual(self.asked(self.garden), ["rivet"])
        self.remove(self.garden, False)
        moved = sqlite3.connect(self.data / "deleted" / self.garden / f"{self.garden}.sqlite")
        with contextlib.closing(moved):
            self.assertEqual(moved.execute("SELECT state, reason FROM reply_triggers").fetchall(), [("cancelled", "removed")])
            self.assertEqual(moved.execute("SELECT COUNT(*) FROM messages").fetchone(), (2,))

    def test_a_transaction_that_is_open_ends_before_the_files_move(self):
        inside, leave = threading.Event(), threading.Event()

        def hold():
            with store.transaction(self.garden) as tx:
                inside.set()
                leave.wait(10)
                store.append(tx, Message("operator", "operator", "d" * 32, "The last line.", standing="local"))

        holder = threading.Thread(target=hold)
        holder.start()
        inside.wait(10)
        self.rooms.delete(self.garden, 1, False)
        self.refused(410, "room_deleted", self.texts, self.garden)
        with patch.object(catalog, "CLOSE_SECONDS", 0.05):
            self.assertIn("could not be moved yet", self.rooms.finish(self.garden))
        self.assertTrue((self.data / f"{self.garden}.sqlite").is_file())
        leave.set()
        self.rooms.finish(self.garden)
        holder.join()
        with contextlib.closing(sqlite3.connect(self.data / "deleted" / self.garden / f"{self.garden}.sqlite")) as moved:
            self.assertIn(("The last line.",), moved.execute("SELECT body FROM messages").fetchall())

    def test_a_link_and_the_file_of_another_room_are_not_touched(self):
        outside = self.folder / "outside"
        outside.mkdir()
        (outside / "keep.txt").write_text("keep")
        deleted = self.data / "deleted"
        # The folder of the deleted rooms is a link to somewhere else.
        deleted.symlink_to(outside)
        self.rooms.delete(self.garden, 1, True)
        self.assertIn("could not be erased yet", self.rooms.finish(self.garden))
        deleted.unlink()
        # So is the folder of this one room.
        deleted.mkdir(mode=0o700)
        (deleted / self.garden).symlink_to(outside)
        self.assertIn("could not be erased yet", self.rooms.finish(self.garden))
        self.assertEqual((outside / "keep.txt").read_text(), "keep")
        self.assertTrue((self.data / f"{self.garden}.sqlite").is_file())

        # The path of the configured room holds the file of another one now.
        other = self.folder / "old" / "desk.sqlite3"
        other.unlink()
        os.link(self.data / f"{self.orchard}.sqlite", other)
        self.rooms.delete("desk", 1, True)
        self.assertIn("could not be erased yet", self.rooms.finish("desk"))
        self.assertTrue(other.is_file())
        self.assertEqual(self.texts(self.orchard), [f"In {self.orchard}."])

    def test_a_kept_copy_is_never_written_over(self):
        self.rooms.delete("desk", 1, False)
        with patch.object(catalog.Catalog, "change", side_effect=OSError("no space")):
            self.assertIn("could not be moved yet", self.rooms.finish("desk"))
        kept = self.data / "deleted" / "desk" / "desk.sqlite3"
        before = kept.read_bytes()
        # An older server made the file of the configured room again.
        database = store.Database(self.settings.rooms[0])
        with database.transaction():
            pass
        self.open()
        self.assertEqual((kept.read_bytes(), self.rooms.rows["desk"].files), (before, "here"))
        self.assertTrue((self.folder / "old" / "desk.sqlite3").is_file())
        (self.data / "one").write_bytes(b"one")
        (self.data / "two").write_bytes(b"two")
        with self.assertRaisesRegex(ValueError, "there already"):
            catalog.Files.move(self.data / "one", self.data / "two")
        self.assertEqual((self.data / "two").read_bytes(), b"two")

    def test_a_strange_entry_beside_the_images_stays_and_the_deletion_ends(self):
        outside = self.folder / "outside"
        outside.write_text("keep")
        folder = self.data / "images" / f"{self.garden}.sqlite"
        (folder / "notes").mkdir()
        (folder / "link.png").symlink_to(outside)
        self.remove(self.garden, True)
        self.assertEqual(self.rooms.rows[self.garden].files, "gone")
        self.assertEqual((sorted(os.listdir(folder)), outside.read_text()), (["link.png", "notes"], "keep"))
        self.assertFalse((self.data / "deleted" / self.garden).exists())
        record = json.loads(self.log.getvalue().splitlines()[-1])
        self.assertEqual((record["action"], record["result"], record["count"]), ("room_files", "kept", 2))

        # The whole folder can be a link too. Nothing behind it is read.
        shutil.rmtree(self.data / "images" / f"{self.orchard}.sqlite")
        (self.data / "images" / f"{self.orchard}.sqlite").symlink_to(self.folder / "old")
        self.remove(self.orchard, True)
        self.assertEqual(self.rooms.rows[self.orchard].files, "gone")
        self.assertTrue((self.folder / "old" / "desk.sqlite3").is_file())

    def test_no_other_change_waits_for_the_files_of_a_deletion(self):
        inside, leave = threading.Event(), threading.Event()
        real = catalog.Files.aside

        def slow(database, folder):
            inside.set()
            leave.wait(10)
            return real(database, folder)

        with patch.object(catalog.Files, "aside", slow):
            self.rooms.delete(self.garden, 1, True)
            finishing = threading.Thread(target=self.rooms.finish, args=(self.garden,))
            finishing.start()
            inside.wait(10)
            done = threading.Event()

            def change():
                self.rooms.create("Meadow", ["moss"])
                self.change("add", self.orchard, "kite")
                done.set()

            threading.Thread(target=change, daemon=True).start()
            in_time = done.wait(5)
            leave.set()
            finishing.join()
        self.assertTrue(in_time, "the change waited for the files")
        self.assertEqual(self.rooms.rows[self.garden].files, "gone")

    def test_an_id_and_a_path_of_the_catalog_lead_nowhere_else(self):
        for room_id in ("../../outside", "a/b", "..", ".", "/etc", "r-1\u00e9", "x" * 64 + "/"):
            with self.subTest(room_id=room_id):
                folder = self.rooms.deleted_folder(room_id)
                self.assertEqual((folder.parent, folder.name in ("..", ".")), (self.data / "deleted", False))
        for change in ("UPDATE rooms SET id = '../outside' WHERE database IS NULL", "UPDATE rooms SET state = 'odd'",
                       "UPDATE rooms SET database = '../outside.sqlite'", "UPDATE rooms SET database = '/a/../b'",
                       "UPDATE rooms SET label = ''", "PRAGMA user_version = 9"):
            with self.subTest(change=change):
                copy = (self.data / "catalog.sqlite").read_bytes()
                with contextlib.closing(sqlite3.connect(self.data / "catalog.sqlite")) as damaged, damaged:
                    damaged.execute("DELETE FROM rooms WHERE label = 'Orchard'")
                    damaged.execute(change)
                self.open()
                self.assertIn("Rooms cannot be made now", self.rooms.trouble)
                self.assertEqual(self.ids(), ["desk"], "the rooms of the configuration open as they stand")
                self.refused(503, "rooms_off", self.rooms.create, "Meadow", ["rivet"])
                (self.data / "catalog.sqlite").write_bytes(copy)
        self.open()
        self.assertIsNone(self.rooms.trouble)


class StopTests(RoomsCase):
    """A stop between any two steps, then a start."""

    blocks = (("desk", [row_of("rivet")]),)

    def stop_at(self, owner, name, call, before=True):
        real = getattr(owner, name)

        def stopping(*args, **fields):
            if not before:
                real(*args, **fields)
            raise Stop

        # A static method is called without its class.
        fixed = isinstance(owner.__dict__.get(name), staticmethod)
        with patch.object(owner, name, staticmethod(stopping) if fixed else stopping), self.assertRaises(Stop):
            call()

    def test_making_a_room(self):
        self.open()
        for owner, name, before in ((catalog.Catalog, "insert", True), (catalog.Catalog, "insert", False),
                                    (store, "ensure_schema", False), (store.Transaction, "commit", False),
                                    (catalog.Catalog, "read", True)):
            with self.subTest(at=name, before=before):
                self.stop_at(owner, name, lambda: self.rooms.create("Garden", ["rivet"]), before)
                self.open()
                self.assertEqual(self.ids(), ["desk"])
        self.stop_at(store.Database, "enter", lambda: self.rooms.create("Garden", ["rivet"]))
        self.open()
        # The row was committed: the room is there, whole.
        self.assertEqual([self.rooms.rows[room_id].label for room_id in self.ids()], ["Desk", "Garden"])
        self.say(self.ids()[1])

    def test_adding_an_agent_that_was_never_here(self):
        self.open()
        for owner, name, before in ((catalog.Catalog, "change", True), (catalog.Catalog, "renew", True),
                                    (settings_api, "notice", True), (settings_api, "notice", False),
                                    (members.Removal, "start_at_newest", False)):
            with self.subTest(at=name, before=before):
                room = self.rooms.create(f"At {name} {before}", ["rivet"])
                self.say(room.id, "An ask from before.")
                self.stop_at(owner, name, lambda: self.change("add", room.id, "moss"), before)
                self.open()
                self.assertEqual(self.rooms.present(self.rooms.rows[room.id]), ["rivet"])
                self.assertEqual(self.texts(room.id), ["An ask from before."])
                answer = self.change("add", room.id, "moss")
                self.assertEqual(answer, {"in_room": True, "open_asks": 1, "needs_mention": True})
                self.assertEqual(self.texts(room.id)[1:], ["Moss joined. It sees the room from here on.",
                                                           "Two agents are here now. Write @name or @everyone to ask."])

    def test_deleting_a_room(self):
        self.open()
        steps = ((store.Database, "close", True), (store.Database, "wait", True), (catalog.Catalog, "put_away", True),
                 (catalog.Files, "private_folder", True), (catalog.Files, "move", True), (catalog.Files, "move", False),
                 (catalog.Files, "aside", False), (catalog.Files, "sync", False), (catalog.shutil, "rmtree", True),
                 (catalog.shutil, "rmtree", False), (catalog.Catalog, "put_away", False))
        for erase in (False, True):
            for owner, name, before in steps:
                if name == "rmtree" and not erase:
                    continue
                with self.subTest(at=name, before=before, erase=erase):
                    room = self.rooms.create("Garden", ["rivet"])
                    self.say(room.id, "Water the beans.")
                    names = [self.picture(room.id, number) for number in (1, 2)]

                    def delete():
                        self.rooms.delete(room.id, 1, erase)
                        self.rooms.finish(room.id)

                    self.stop_at(owner, name, delete, before)
                    self.open()
                    self.assertEqual(self.ids(), ["desk"])
                    self.assertEqual(self.rooms.rows[room.id].files, "gone")
                    found = [path for path in self.files() if room.id in path]
                    self.assertEqual(found, [] if erase else [
                        *(f"rooms/deleted/{room.id}/images/{room.id}.sqlite/{name}" for name in names),
                        f"rooms/deleted/{room.id}/{room.id}.sqlite"])
                    if not erase:
                        moved = sqlite3.connect(self.data / "deleted" / room.id / f"{room.id}.sqlite")
                        with contextlib.closing(moved):
                            self.assertEqual(moved.execute("SELECT COUNT(*) FROM images WHERE removed_at IS NULL").fetchone(),
                                             (2,), "the database still knows its images")
                    self.refused(410, "room_deleted", self.texts, room.id)

    def test_before_the_row_is_written_nothing_is_deleted(self):
        room = self.open().create("Garden", ["rivet"])
        self.stop_at(catalog.Catalog, "read", lambda: self.rooms.delete(room.id, 1, True))
        self.open()
        self.assertEqual(self.ids(), ["desk", room.id])
        self.assertEqual(self.texts(room.id), [])

    def test_another_disk(self):
        room = self.open().create("Garden", ["rivet"])
        self.say(room.id, "Water the beans.")
        rename = os.rename

        def far(source, target):
            raise OSError(18, "Invalid cross-device link")

        with patch.object(catalog.os, "rename", far):
            self.stop_at(catalog.os, "replace", lambda: (self.rooms.delete(room.id, 1, False), self.rooms.finish(room.id)))
            self.assertTrue((self.data / f"{room.id}.sqlite").is_file())
            self.open()
            # A stop after the copy has its name: the next start only takes the source away.
            other = self.rooms.create("Orchard", ["rivet"])
            self.stop_at(catalog.os, "unlink", lambda: (self.rooms.delete(other.id, 1, False), self.rooms.finish(other.id)))
            self.assertTrue((self.data / f"{other.id}.sqlite").is_file())
            self.open()
            self.assertEqual(self.rooms.rows[other.id].files, "gone")
            self.assertEqual([path for path in self.files() if other.id in path],
                             [f"rooms/deleted/{other.id}/{other.id}.sqlite"])
        self.assertIs(os.rename, rename)
        self.assertEqual([path for path in self.files() if room.id in path], [f"rooms/deleted/{room.id}/{room.id}.sqlite"])


if __name__ == "__main__":
    unittest.main()
