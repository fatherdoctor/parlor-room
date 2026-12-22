"""The start and the end of the rooms of a server: with no room, with a catalog that cannot be used, and again after a
stop. No wake endpoint answers. All names are invented.
"""

import contextlib
import io
import json
import sys
import unittest
from unittest.mock import patch

from parlor_room import room as rooms_package
from parlor_room.room import agents, catalog, endpoint, members, service, wake, wake_ledger
from parlor_room.room.endpoint import Answer
from parlor_room.server import Server, main
from parlor_room.site_config import load_site_config
from test_room_catalog import LINKED, NAMES, RoomsCase, row_of


class EmptySiteTests(RoomsCase):
    def test_the_first_room_of_a_site_with_no_room_block(self):
        with service.running(self.settings):
            self.assertEqual((catalog.open_rooms(self.settings), self.files()), ((), []), "nothing is made before it is asked")
            room = catalog.Catalog.current.create("Garden", ["rivet"])
            service.opened(room.id)
            self.assertTrue(wake.Controller.rooms[room.id].thread.is_alive())
            self.assertEqual(wake_ledger.LEDGER.path, str(self.data / "wake-ledger.jsonl"))
        self.assertEqual((wake.Controller.rooms, catalog.Catalog.current, members.Site.settings), ({}, None, None))
        with service.running(self.settings):
            self.assertEqual(self.ids(), [room.id])
            self.assertTrue(wake.Controller.rooms[room.id].thread.is_alive())

    def test_the_ledger_of_a_site_without_a_configured_room_lets_a_wake_out(self):
        asked = []

        def answer(socket_path, *_):
            asked.append(socket_path)
            return Answer("accepted", written=True)

        with patch.object(endpoint, "ask", answer), service.running(self.settings):
            room = catalog.Catalog.current.create("Garden", ["rivet"])
            wake.Controller.of(room.id)
            self.say(room.id, "How is the soil?")
            wake.Controller.run(room.id)
        self.assertEqual(asked, ["/nonexistent/rivet.sock"])

    def serve(self, *argv):
        path = self.folder / "config.json"
        path.write_text(json.dumps({**self.configuration(), "sessions": []}))
        path.chmod(0o600)
        seen = []
        with (patch.object(Server, "serve_forever", lambda server, *args: seen.append(catalog.Catalog.current)),
              contextlib.redirect_stdout(io.StringIO())):
            main([*argv, str(path)])
        return seen

    def test_only_serve_opens_the_catalog_and_check_makes_no_file(self):
        self.serve("check")
        self.assertEqual(self.files(), ["config.json"])
        with patch.object(sys.stdout, "isatty", return_value=True, create=True), contextlib.suppress(SystemExit):
            path = self.folder / "config.json"
            with contextlib.redirect_stdout(io.StringIO()):
                main(["key", str(path), "http://parlor-room.test"])
        self.assertFalse(self.data.exists())
        (current,) = self.serve("serve")
        self.assertIsNotNone(current)
        self.assertFalse(self.data.exists())

    def test_a_windows_host_starts_no_room(self):
        with patch.object(rooms_package, "WINDOWS", True), patch.object(service, "running") as running:
            self.assertEqual(self.serve("serve"), [None])
        running.assert_not_called()


class ConfiguredTests(RoomsCase):
    blocks = (("desk", [row_of("rivet"), row_of("moss")]),)

    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(agents, "linked", LINKED))

    def test_the_socket_of_the_configured_room_lets_a_new_agent_in(self):
        with service.running(self.settings):
            self.assertTrue((self.folder / "desk.sock").exists())
            listener = members.Listener.serving["desk"]
            with patch.object(agents, "linked", lambda: self.links):
                self.change("add", "desk", "kite")
            self.assertEqual([member.member_id for member in listener.room.members], ["rivet", "moss", "kite"])

    def test_a_deleted_configured_room_opens_no_socket_at_the_next_start(self):
        with service.running(self.settings):
            catalog.Catalog.current.delete("desk", 1, False)
            service.closed("desk")
        with service.running(self.settings):
            self.assertFalse((self.folder / "desk.sock").exists())
            self.assertEqual(self.ids(), [])

    def test_room_data_that_cannot_be_used_leaves_the_rooms_of_the_configuration(self):
        def open_to_others():
            self.data.mkdir()
            self.data.chmod(0o755)

        def a_link():
            (self.folder / "elsewhere").mkdir(mode=0o700)
            self.data.mkdir(mode=0o700)
            (self.data / "catalog.sqlite").symlink_to(self.folder / "elsewhere" / "x")

        def damaged():
            self.data.mkdir(mode=0o700)
            (self.data / "catalog.sqlite").write_bytes(b"no database at all, but long enough to be read as one")
            (self.data / "catalog.sqlite").chmod(0o600)

        for spoil in (open_to_others, a_link, damaged):
            with self.subTest(spoil=spoil.__name__):
                self.doCleanups()
                self.setUp()
                spoil()
                with service.running(self.settings):
                    self.assertEqual(self.ids(), ["desk"])
                    self.say("desk")
                    self.assertIn(str(self.data), catalog.Catalog.current.trouble)
                    self.assertIn("0700", catalog.Catalog.current.trouble)
                    # Taking an agent out works as before, without the catalog.
                    self.assertIs(self.change("remove", "desk", "moss")["in_room"], False)
                records = [json.loads(line) for line in self.log.getvalue().splitlines()]
                self.assertEqual([record["result"] for record in records if record["action"] == "room_catalog"], ["failed"])

    def test_a_stop_between_the_row_and_the_files_is_finished_by_the_start(self):
        with service.running(self.settings):
            garden = catalog.Catalog.current.create("Garden", ["rivet"]).id
            catalog.Catalog.current.delete(garden, 1, True)
        with service.running(self.settings):
            self.assertEqual([name for name in self.files() if garden in name], [])
            self.assertEqual(catalog.Catalog.current.rows[garden].files, "gone")


class FolderTests(unittest.TestCase):
    def load(self, **fields):
        rows = [{"id": name, "provider": "claude", "label": name, "transcript": "/nonexistent/x", "owner_uid": 4242}
                for name in NAMES[:1]]
        return load_site_config({"sessions": rows, **fields})[1].room_data

    def test_where_the_rooms_are(self):
        self.assertEqual(self.load(access_file="/srv/room/access.json"), "/srv/room/rooms")
        self.assertEqual(self.load(access_file="/srv/room/access.json", room_data="/srv/data//rooms/"), "/srv/data/rooms")
        self.assertIsNone(self.load())
        for folder in ("rooms", 7, None, ""):
            with self.subTest(folder=folder), self.assertRaisesRegex(ValueError, "room_data must be an absolute path"):
                self.load(room_data=folder)

    def test_no_path_of_the_configuration_lies_on_the_catalog_or_the_deleted_rooms(self):
        def block(**fields):
            return {"id": "desk", "label": "Desk", "database": "/srv/data/desk.sqlite3", "member_socket": "/srv/desk.sock",
                    "members": [row_of("rivet")], **fields}

        self.assertEqual(self.load(room_data="/srv/data", rooms=[block()]), "/srv/data")
        for path in ("/srv/data/catalog.sqlite", "/srv/data/./catalog.sqlite", "/srv/data/deleted", "/srv/data/deleted/x"):
            for fields in ({"rooms": [block(database=path)]}, {"rooms": [block(member_socket=path)]},
                           {"rooms": [block()], "wake_ledger": path}):
                with self.subTest(fields=fields), self.assertRaisesRegex(ValueError, "lies on the catalog"):
                    self.load(room_data="/srv/data", **fields)

    def test_no_browser_gets_the_folder(self):
        site = load_site_config({"sessions": [], "access_file": "/srv/room/access.json"})[1]
        self.assertNotIn("/srv/room", json.dumps(site.description()))


del RoomsCase


if __name__ == "__main__":
    unittest.main()
