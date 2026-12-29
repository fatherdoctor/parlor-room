"""The catalog of the rooms: its limits and the import of a configured room.

Every room has real files in a temporary folder. No server runs and nobody is woken; tests/test_rooms_api.py has the
routes and tests/test_room_service_catalog.py the start of the server. The deletion tests and the stop tests stand in
tests/test_room_catalog_more.py, which imports the base case and the helpers from here. All names are invented.
"""

import contextlib
import io
import json
import sqlite3
import stat
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room import settings_api as page_settings
from parlor_room.main import main
from parlor_room.room import agents, catalog, images, members, pipeline, settings_api, store, wake
from parlor_room.room.pipeline import Message, PostContext, Principal, Refusal
from parlor_room.sessions import Settings
from parlor_room.site_config import RoomMember

OPERATOR = Principal("operator", "operator")
NAMES = ("rivet", "moss", "kite", "scout", "juniper", "pebble", "extra-1", "extra-2", "extra-3")


def row_of(name, **fields):
    """A member row of the configuration."""
    return {"session": name, "handle": name, "token_sha256": f"{NAMES.index(name) + 1:064x}", **fields}


RUNNER = {"runner": {"id": "planner", "label": "Planner", "provider": "codex", "uid": 4243}, "handle": "planner",
          "wake_socket": "/nonexistent/planner.sock", "token_sha256": "f" * 64}


class RoomsCase(unittest.TestCase):
    """A site with nine sessions, all linked by a stand-in. `blocks` are the rooms of the configuration."""

    blocks = ()

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.data = self.folder / "rooms"
        self.count = 0
        self.log = self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.addCleanup(store.configure, ())
        self.settings = self.configure()
        self.links = {name: RoomMember(name, name, f"{number + 1:064x}", f"/nonexistent/{name}.sock")
                      for number, name in enumerate(NAMES)}
        self.enterContext(patch.object(agents, "linked", lambda: self.links))
        # No thread of the wakes: nobody is asked for anything here.
        self.enterContext(patch.object(wake, "consider", lambda room_id, seq: None))
        self.enterContext(patch.object(catalog.Catalog, "current", None))
        self.enterContext(patch.object(members.Site, "settings", self.settings))

    def block(self, name, rows, **fields):
        return {"id": name, "label": name.title(), "database": str(self.folder / "old" / f"{name}.sqlite3"),
                "member_socket": str(self.folder / f"{name}.sock"), "members": rows, **fields}

    def configuration(self):
        return {"bind": "127.0.0.1", "port": 0, "hosts": ["parlor-room.test"], "clients": ["127.0.0.1/32"],
                "access_file": str(self.folder / "access.json"), "agent_socket": str(self.folder / "agents.sock"),
                "sessions": [{"id": name, "provider": "claude", "label": name.title(), "owner_uid": 4242,
                              "transcript": f"/nonexistent/{name}.jsonl"} for name in NAMES],
                **({"rooms": [self.block(*block) for block in self.blocks]} if self.blocks else {})}

    def configure(self):
        return Settings(self.configuration())

    def open(self):
        """The start of the server, as far as the catalog goes."""
        self.settings = members.Site.settings = self.configure()
        catalog.open_catalog(self.settings)
        self.rooms = catalog.Catalog.current
        return self.rooms

    def ids(self):
        return [room.id for room in catalog.open_rooms(self.settings)]

    def say(self, room_id, text="Good morning."):
        self.count += 1
        return pipeline.operator_post(pipeline.real_gates(), PostContext(
            room_id, OPERATOR, f"{self.count:032x}", text, device_owner=f"device-{self.count}")).seq

    def texts(self, room_id):
        with store.transaction(room_id) as tx:
            return [message["body"] for message in store.latest(tx, 100)]

    def query(self, room_id, sql, *params):
        with store.transaction(room_id) as tx:
            return [tuple(row) for row in tx.execute(sql, params)]

    def asked(self, room_id):
        """The agents with an open ask, one for each ask."""
        return [row[0] for row in self.query(
            room_id, "SELECT member_id FROM reply_triggers WHERE state = 'open' ORDER BY trigger_seq, member_id")]

    def change(self, act, room_id, name):
        return settings_api.change_roster(getattr(settings_api, act), self.settings, pipeline.real_gates(), room_id, name, {})

    def picture(self, room_id, number=1):
        """Store an image as an upload does, and return the name of its file."""
        with store.transaction(room_id) as tx:
            tx.execute("INSERT INTO images (image_id, uploader, client_msg_id, seq, type, bytes, width, height, sha256,"
                       " created_at) VALUES (?, 'phone', ?, ?, 'image/png', 8, 4, 3, ?, ?)",
                       (f"{number:032x}", f"{number:032x}", number, "a" * 64, int(tx.now)))
            images.Folder(tx).write(f"{number:032x}.png", b"invented")
        return f"{number:032x}.png"

    def refused(self, code, error, call, *args, **more):
        with self.assertRaises(Refusal) as caught:
            call(*args)
        self.assertEqual((caught.exception.code, caught.exception.error, {key: getattr(caught.exception, "more", {}).get(key)
                                                                          for key in more}), (code, error, more))

    def files(self):
        return sorted(str(path.relative_to(self.folder)) for path in self.folder.rglob("*")
                      if path.is_file() and path.suffix != ".lock")


class LimitTests(RoomsCase):
    def test_a_name_is_free_visible_and_short(self):
        self.open().create("Garden", ["rivet"])
        for label in ("", " Garden", "x" * 61, "a\nb", "a\u202eb", 7, None, ["Garden"]):
            with self.subTest(label=label):
                self.refused(422, "invalid_label", self.rooms.create, label, ["rivet"])
        for label in ("Garden", "GARDEN", "\uff27arden"):
            with self.subTest(label=label):
                self.refused(409, "label_taken", self.rooms.create, label, ["rivet"])
        self.assertEqual(len(self.ids()), 1)

    def test_the_agents_of_a_new_room(self):
        self.open()
        for ids in (None, [], "rivet", ["rivet", "rivet"], [7], [["rivet"]]):
            with self.subTest(ids=ids):
                self.refused(422, "invalid_agents", self.rooms.create, "Garden", ids)
        self.refused(409, "limit", self.rooms.create, "Garden", list(NAMES), limit="agents", most=8)
        self.refused(409, "not_linked", self.rooms.create, "Garden", ["rivet", "nobody"], agent="nobody")
        self.links["moss"] = RoomMember("moss", "rivet", "e" * 64)
        self.refused(409, "handle_taken", self.rooms.create, "Garden", ["rivet", "moss"], agent="moss")
        self.links["planner"] = RoomMember(None, "planner", "f" * 64, member_id="planner", kind="runner", uid=4243)
        self.refused(409, "not_linked", self.rooms.create, "Garden", ["planner"], agent="planner")
        self.assertEqual((self.ids(), [name for name in self.files() if name.endswith(".sqlite")]), ([], []))
        self.assertEqual(len(self.rooms.create("Garden", [name for name in NAMES if name != "moss"]).agents), 8)

    def test_a_ninth_room_and_a_ninth_room_of_one_agent(self):
        self.open()
        for number in range(8):
            row = self.rooms.create(f"Room {number}", ["rivet"])
        self.refused(409, "limit", self.rooms.create, "Room 8", ["moss"], limit="rooms", most=8)
        self.assertEqual(self.rooms.rooms_of("rivet"), self.ids())
        with patch.object(catalog, "MAX_ROOMS", 9):
            self.refused(409, "limit", self.rooms.create, "Room 8", ["rivet"], limit="rooms_of_agent", agent="rivet")
            other = self.rooms.create("Room 8", ["moss"])
            self.refused(409, "limit", self.change, "add", other.id, "rivet", limit="rooms_of_agent", agent="rivet")
            # An agent that left a room is not in it.
            self.change("remove", row.id, "rivet")
            self.assertIs(self.change("add", other.id, "rivet")["in_room"], True)

    def test_a_ninth_agent_of_a_room(self):
        room = self.open().create("Garden", list(NAMES[:8]))
        self.refused(409, "limit", self.change, "add", room.id, NAMES[8], limit="agents", most=8)
        self.change("remove", room.id, "rivet")
        self.assertIs(self.change("add", room.id, NAMES[8])["in_room"], True)
        self.refused(409, "limit", self.change, "add", room.id, "rivet", limit="agents")
        self.assertEqual(self.rooms.present(self.rooms.rows[room.id]), list(NAMES[1:9]))

    def test_an_old_revision_and_a_room_that_is_not_there(self):
        room = self.open().create("Garden", ["rivet"])
        self.assertEqual(self.rooms.rename(room.id, 1, "Orchard").revision, 2)
        self.change("add", room.id, "moss")
        now = self.rooms.rows[room.id].revision
        self.change("add", room.id, "moss")
        self.assertEqual(self.rooms.rows[room.id].revision, now, "the same call again changes nothing")
        for revision in (1, now - 1, now + 1, str(now), True):
            with self.subTest(revision=revision):
                self.refused(409, "stale", self.rooms.rename, room.id, revision, "Meadow")
                self.refused(409, "stale", self.rooms.delete, room.id, revision, True)
        for room_id in ("r-00000000", "nowhere", None, 7, "../catalog"):
            with self.subTest(room_id=room_id):
                self.refused(404, "unknown_room", self.rooms.rename, room_id, 1, "Meadow")
                self.refused(404, "unknown_room", self.rooms.delete, room_id, 1, True)
        with store.transaction(room.id) as tx:
            self.assertEqual(tx.room.label, "Orchard")

    def test_every_room_opens_again_after_a_start(self):
        first = self.open().create("Garden", ["rivet", "moss"])
        second = self.rooms.create("Orchard", ["kite"])
        self.say(first.id, "Water the beans.")
        self.change("remove", first.id, "moss")
        before = (self.ids(), self.rooms.rows)
        self.open()
        self.assertEqual((self.ids(), self.rooms.rows), before)
        self.assertEqual(self.texts(first.id), ["Water the beans.", "Moss left the room."])
        self.assertEqual((self.rooms.present(self.rooms.rows[first.id]), self.texts(second.id)), (["rivet"], []))
        self.assertEqual({stat.S_IMODE(path.stat().st_mode) for path in self.data.iterdir()}, {0o600})
        self.assertEqual(stat.S_IMODE(self.data.stat().st_mode), 0o700)

    def test_an_agent_that_lost_its_link_keeps_its_place_and_nobody_can_be_it(self):
        room = self.open().create("Garden", ["rivet", "moss"])
        del self.links["moss"]
        self.open()
        with store.transaction(room.id) as tx:
            gone = tx.room.members[1]
        self.assertEqual((gone.member_id, gone.handle, gone.wake_socket), ("moss", "moss", None))
        for digest in ("", "0" * 64):
            self.assertIs(members.Identity.holds(gone, digest or "e3b0c442" * 8), False)

    def test_an_agent_comes_back_only_while_it_is_linked(self):
        room = self.open().create("Garden", ["rivet", "moss"])
        self.change("remove", room.id, "moss")
        link = self.links.pop("moss")
        for restart in (False, True):
            with self.subTest(restart=restart):
                if restart:
                    self.open()
                before = (self.rooms.rows, self.texts(room.id))
                self.refused(409, "not_linked", self.change, "add", room.id, "moss", agent="moss")
                self.assertEqual((self.rooms.rows, self.texts(room.id)), before)
                self.assertEqual(self.rooms.present(self.rooms.rows[room.id]), ["rivet"])
        self.links["moss"] = link
        self.assertIs(self.change("add", room.id, "moss")["in_room"], True)


class ProfileTests(RoomsCase):
    """An agent has one chat name and one face over all rooms; the start unifies what the rooms stored apart."""

    blocks = (("desk", [row_of("rivet"), row_of("moss")],),)

    def stored(self, room_id, member_id="rivet"):
        return self.query(room_id, "SELECT name, look, face FROM room_profile WHERE member_id = ?", member_id)

    def test_one_chat_name_and_face_for_the_agent_in_every_room(self):
        self.open()
        hall = self.rooms.create("Hall", ["rivet", "kite"]).id
        # Each room stores its own name and face for the same agent, as an older server left them.
        for room_id, name in (("desk", "Rivet here"), (hall, "Rivet there")):
            with store.transaction(room_id) as tx:
                members.set_profile(tx, "rivet", name, "teal", "owl")
        with store.transaction("desk") as tx:
            members.Handles.set(tx, "rivet", "rivet-x")
        self.count += 1
        pipeline.member_note(pipeline.real_gates(), PostContext(
            "desk", Principal("rivet", "agent"), f"{self.count:032x}", "Blue it is."))
        self.say("desk", "Water the beans.")
        messages = self.query("desk", "SELECT seq, sender_id, body FROM messages")
        handles = self.query("desk", 'SELECT handle, member_id, "current" FROM room_handles ORDER BY rowid')
        self.open()
        # The oldest room gives the one name and face; the messages and the reserved old handle stay.
        self.assertEqual(self.rooms.profile_of("rivet"), {"name": "Rivet here", "look": "teal", "face": "owl"})
        self.assertEqual((self.stored("desk"), self.stored(hall)), ([("Rivet here", "teal", "owl")],) * 2)
        self.assertEqual(self.query("desk", "SELECT seq, sender_id, body FROM messages"), messages)
        self.assertEqual(self.query("desk", 'SELECT handle, member_id, "current" FROM room_handles ORDER BY rowid'), handles)
        # A new room and an add take the one profile with them.
        garden = self.rooms.create("Garden", ["rivet"])
        self.assertEqual(self.stored(garden.id), [("Rivet here", "teal", "owl")])
        meadow = self.rooms.create("Meadow", ["moss"])
        self.change("add", meadow.id, "rivet")
        self.assertEqual(self.stored(meadow.id), [("Rivet here", "teal", "owl")])

    def test_a_room_that_already_shows_the_one_name_is_not_rewritten(self):
        self.blocks = (("desk", [row_of("rivet", profile={"name": "Rivet here"})],),)
        self.open()
        hall = self.rooms.create("Hall", ["rivet"]).id
        for room_id, name in (("desk", None), (hall, "Rivet here")):
            with store.transaction(room_id) as tx:
                members.set_profile(tx, "rivet", name, "teal", "owl")
        self.open()  # The one name is saved now; desk shows it through its configuration.
        with patch.object(catalog.Catalog, "apply_profile") as applied:
            self.open()
        self.assertEqual(applied.call_count, 0)

    def test_a_failed_profile_write_leaves_the_start_and_the_rooms_alone(self):
        self.open()
        with store.transaction("desk") as tx:
            members.set_profile(tx, "rivet", "Rivet here", None, None)
        with patch.object(catalog.Catalog, "set_profile", side_effect=sqlite3.OperationalError):
            self.open()
        self.assertEqual(self.stored("desk"), [("Rivet here", None, None)])

    def test_one_start_fills_a_room_without_a_row_and_checks_its_clashes(self):
        self.open()
        hall = self.rooms.create("Hall", ["rivet", "kite"]).id
        with store.transaction(hall) as tx:
            members.set_profile(tx, "rivet", "Harbor", "teal", "owl")
        self.open()
        self.assertEqual((self.stored("desk"), self.stored(hall)), ([("Harbor", "teal", "owl")],) * 2)

        garden = self.rooms.create("Garden", ["kite", "moss"]).id
        meadow = self.rooms.create("Meadow", ["kite"]).id
        orchard = self.rooms.create("Orchard", ["kite"]).id
        with store.transaction(meadow) as tx:
            members.set_profile(tx, "kite", "Moss", None, None)
        with store.transaction(orchard) as tx:
            members.set_profile(tx, "kite", "Beacon", None, None)
        self.open()
        self.assertEqual(self.rooms.profile_of("kite")["name"], "Beacon")
        self.assertEqual((self.stored(garden, "kite"), self.stored(meadow, "kite"), self.stored(orchard, "kite")),
                         ([("Beacon", None, None)],) * 3)

    def test_a_removed_member_that_comes_back_takes_the_new_or_cleared_name(self):
        self.open()
        hall = self.rooms.create("Hall", ["rivet", "kite"]).id
        settings_api.profile(pipeline.real_gates(), "desk", "rivet",
                             {"name": "Old", "look": "teal", "face": "owl"}, self.settings)
        self.change("remove", hall, "rivet")
        self.rooms.set_profile("rivet", "Harbor", "rose", "frog")
        with store.transaction("desk") as tx:
            members.set_profile(tx, "rivet", "Harbor", "rose", "frog")
        self.change("add", hall, "rivet")
        self.assertEqual(self.stored(hall), [("Harbor", "rose", "frog")])
        self.open()
        self.assertEqual((self.stored("desk"), self.stored(hall)), ([("Harbor", "rose", "frog")],) * 2)

        self.change("remove", hall, "rivet")
        self.rooms.set_profile("rivet", None, None, None)
        with store.transaction("desk") as tx:
            members.set_profile(tx, "rivet", None, None, None)
        self.change("add", hall, "rivet")
        self.assertEqual(self.stored(hall), [])
        self.open()
        self.assertEqual((self.stored("desk"), self.stored(hall)), ([], []))

    def test_a_second_room_that_fails_answers_503_and_the_next_start_keeps_the_new_name(self):
        self.open()
        hall = self.rooms.create("Hall", ["rivet", "kite"]).id
        settings_api.profile(pipeline.real_gates(), "desk", "rivet",
                             {"name": "Old", "look": "teal", "face": "owl"}, self.settings)
        real = members.set_profile

        def flaky(tx, member_id, name, look, face):
            if tx.room.id == hall:
                raise sqlite3.OperationalError("locked")
            return real(tx, member_id, name, look, face)

        request = SimpleNamespace(
            settings=self.settings,
            body={"room": "desk", "member": "rivet", "name": "Beacon", "look": "rose", "face": "frog"},
            device=SimpleNamespace(allowed=lambda: True))
        with patch.object(members, "set_profile", flaky):
            response = settings_api.ROUTES["POST", "/api/room/profile"].handler(request)
        self.assertEqual((response.code, response.data["error"]), (503, "room_unavailable"))
        self.open()
        self.assertEqual((self.stored("desk"), self.stored(hall)), ([("Beacon", "rose", "frog")],) * 2)

        chat_request = SimpleNamespace(
            settings=self.settings,
            body={"chat": "rivet", "name": None, "room_name": "Harbor", "look": "teal", "face": "owl"},
            device=SimpleNamespace(allowed=lambda: True))
        with patch.object(members, "set_profile", flaky):
            response = page_settings.ROUTES["POST", "/api/settings/chat"].handler(chat_request)
        self.assertEqual((response.code, response.data["error"]), (503, "room_unavailable"))
        self.open()
        self.assertEqual((self.stored("desk"), self.stored(hall)), ([("Harbor", "teal", "owl")],) * 2)

        clear_request = SimpleNamespace(
            settings=self.settings,
            body={"room": "desk", "member": "rivet", "name": None, "look": None, "face": None},
            device=SimpleNamespace(allowed=lambda: True))
        with patch.object(members, "set_profile", flaky):
            response = settings_api.ROUTES["POST", "/api/room/profile"].handler(clear_request)
        self.assertEqual((response.code, response.data["error"]), (503, "room_unavailable"))
        self.open()
        self.assertEqual((self.stored("desk"), self.stored(hall)), ([], []))


class ImportTests(RoomsCase):
    blocks = (("desk", [row_of("rivet"), row_of("moss"), RUNNER]), ("solo", [row_of("kite")], ))

    def block(self, name, rows, **fields):
        return super().block(name, rows, **{**fields, **({"form": "direct"} if name == "solo" else {})})

    def test_a_room_without_notes_keeps_that_in_the_catalog(self):
        block = self.block
        with patch.object(self, "block", lambda name, rows: block(name, rows, notes=False)):
            self.open()
        self.assertEqual({room.id: room.notes for room in catalog.open_rooms(self.settings)}, {"desk": False, "solo": False})

    def test_the_notes_command_has_every_open_room_and_only_reads(self):
        config = self.folder / "config.json"
        config.write_text(json.dumps(self.configuration()))
        config.chmod(0o600)

        def notes():
            with contextlib.redirect_stdout(io.StringIO()) as out:
                main(["notes", str(config)])
            return out.getvalue().splitlines()

        self.assertEqual(notes(), ["Desk: nothing is counted yet", "Solo: nothing is counted yet"])
        self.assertFalse(self.data.exists() or (self.folder / "old").exists(), "before the first start it makes nothing")
        garden = self.open().create("Garden", ["rivet", "moss"]).id
        gone = self.rooms.create("Orchard", ["kite"]).id
        self.rooms.delete(gone, 1, False)
        self.count += 1
        pipeline.member_note(pipeline.real_gates(), PostContext(garden, Principal("rivet", "agent"), f"{self.count:032x}", "Blue it is."))
        # An upload that the server writes just now. A server that opens the room would take it away.
        upload = self.data / "images" / f"{garden}.sqlite" / "on-its-way"
        upload.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        upload.write_bytes(b"half")
        before = {path: (path.stat().st_mtime_ns, path.stat().st_size) for path in self.folder.rglob("*")}
        lines = notes()
        self.assertEqual({path: (path.stat().st_mtime_ns, path.stat().st_size) for path in self.folder.rglob("*")}, before)
        self.assertEqual([line.split(":")[0] for line in lines], ["Solo", "Desk", "Garden"])
        self.assertIn("Garden: 1 notes in 1.0 hours", lines[2])

    def v02(self):
        """The room as an older server left it."""
        self.say("desk", "From before.")

    def test_a_configured_room_opens_with_its_messages_and_a_second_start_changes_nothing(self):
        self.v02()
        path = self.folder / "old" / "desk.sqlite3"
        inode = path.stat().st_ino
        self.open()
        self.assertEqual((self.ids(), self.texts("desk")), (["solo", "desk"], ["From before."]))
        self.assertEqual(self.rooms.rows["desk"].database, str(path))
        self.assertEqual([agent for agent, _ in self.rooms.rows["desk"].agents], ["rivet", "moss", "planner"])
        with store.transaction("desk") as tx:
            # The rows are those of the block, with the runner and the tokens.
            self.assertEqual(tx.room.members, self.settings.rooms[0].members)
        rows = self.rooms.rows
        self.open()
        self.assertEqual((self.rooms.rows, path.stat().st_ino), (rows, inode))

    def test_the_page_owns_the_room_from_then_on(self):
        self.open().rename("desk", 1, "Hall")
        self.change("remove", "desk", "moss")
        self.change("add", "desk", "scout")
        self.open()
        self.assertEqual(catalog.open_rooms(self.settings)[1].label, "Hall")
        self.assertEqual(self.rooms.present(self.rooms.rows["desk"]), ["rivet", "planner", "scout"])

    def test_the_start_says_what_the_block_does_not_do_any_more(self):
        self.open()
        self.assertNotIn("The page keeps", self.log.getvalue())
        self.open()
        self.assertNotIn("The page keeps", self.log.getvalue(), "nothing differs")
        block = self.block("desk", [row_of("rivet"), row_of("moss"), RUNNER, row_of("scout")], label="Hall")
        with patch.object(self, "configuration", return_value={**self.configuration(), "rooms": [block]}):
            self.open()
            lines = [line for line in self.log.getvalue().splitlines() if "The page keeps" in line]
            self.assertEqual(lines, ["parlor-room: The page keeps the room desk. The label and the members of its block in the "
                                     "configuration are not used: change the room on the page."])
            self.assertEqual((catalog.open_rooms(self.settings)[0].label, self.rooms.present(self.rooms.rows["desk"])),
                             ("Desk", ["rivet", "moss", "planner"]))
            self.rooms.delete("desk", 1, False)
            self.rooms.finish("desk")
            self.log.truncate(0)
            self.open()
            self.assertNotIn("The page keeps", self.log.getvalue())

    def test_deleted_on_the_page_it_stays_deleted(self):
        self.v02()
        self.open().delete("desk", 1, False)
        self.rooms.finish("desk")
        for _ in range(2):
            self.assertEqual(self.ids(), ["solo"])
            self.refused(410, "room_deleted", self.texts, "desk")
            self.assertTrue((self.data / "deleted" / "desk" / "desk.sqlite3").is_file())
            self.assertFalse((self.folder / "old" / "desk.sqlite3").exists())
            self.open()

    def test_a_runner_stays_and_goes_nowhere_else(self):
        self.links["planner"] = self.settings.rooms[0].members[2]
        self.open()
        other = self.rooms.create("Garden", ["rivet"])
        self.refused(409, "not_linked", self.change, "add", other.id, "planner", agent="planner")
        self.change("remove", "desk", "planner")
        self.assertIs(self.change("add", "desk", "planner")["in_room"], True)

    def test_two_rooms_with_one_file_stop_the_start(self):
        self.open()
        link = self.folder / "old" / "solo.sqlite3"
        link.unlink(missing_ok=True)
        with store.transaction("desk"):
            pass
        link.symlink_to(self.folder / "old" / "desk.sqlite3")
        with self.assertRaisesRegex(ValueError, "the database file of another room"):
            self.open()

    def test_the_configured_agents_are_linked_with_the_row_of_the_group_first(self):
        real = self.settings.rooms
        with patch.object(agents, "linked", LINKED):
            found = agents.linked()
            self.assertEqual(list(found), ["rivet", "moss", "planner", "kite"])
            self.assertIs(found["rivet"], real[0].members[0])
            # The row of the block has no wake socket.
            for name, word in (("rivet", "no_wake"), ("scout", "not_linked")):
                self.assertEqual(agents.state(self.settings.sessions[name])["state"], word)
            with patch.object(members.Roster, "is_active", return_value=False):
                self.assertEqual(agents.state(self.settings.sessions["rivet"]),
                                 {"state": "not_running", "line": "Its session is not running."})


LINKED = agents.linked  # before any stand-in


class OneAgentTests(RoomsCase):
    """While one agent is in the room, a message that names nobody is for it."""

    def test_the_rule_follows_who_is_in_the_room(self):
        room = self.open().create("Garden", ["rivet"]).id
        self.say(room, "How is the soil?")
        self.assertEqual(self.asked(room), ["rivet"], "once")
        self.assertEqual(self.change("add", room, "moss")["needs_mention"], True)
        self.say(room, "How is the soil?")
        self.assertEqual(self.asked(room), ["rivet"])
        self.say(room, "@moss How is the soil?")
        self.assertEqual(self.asked(room), ["rivet", "moss"])
        self.assertEqual(self.change("remove", room, "moss"), {"in_room": False, "needs_mention": False})
        self.say(room, "And now?")
        self.assertEqual(self.asked(room), ["rivet", "rivet"])
        self.assertEqual(self.change("remove", room, "rivet")["needs_mention"], True, "nobody is here")
        self.say(room, "Anybody?")
        self.assertEqual(self.asked(room), [])

    def test_a_muted_agent_is_still_the_one_and_an_agents_own_post_asks_nobody(self):
        room = self.open().create("Garden", ["rivet"]).id
        gates = pipeline.real_gates()
        with store.transaction(room) as tx:
            gates.mutes.set_muted(tx, "rivet", True)
            self.assertIs(gates.fanout.Audience.one(tx), True)
        self.say(room, "How is the soil?")
        self.assertEqual(self.asked(room), [])
        self.change("add", room, "moss")
        self.change("remove", room, "rivet")
        with store.transaction(room) as tx:
            stored = store.append(tx, Message("rivet", "agent", "e" * 32, "Dry."))
            gates.fanout.stage(tx, stored, Principal("rivet", "agent"))
        self.assertEqual(self.asked(room), [])

    def test_two_posts_beside_an_add_each_follow_their_own_transaction(self):
        room = self.open().create("Garden", ["rivet"]).id
        inside, posted = threading.Event(), []

        def post():
            inside.wait(10)
            posted.append(self.say(room, "During the add."))

        thread = threading.Thread(target=post)
        thread.start()
        real = settings_api.notice

        def slow(gates, tx, text):
            # The post waits for this transaction: it is stored after the second agent came in.
            inside.set()
            threading.Event().wait(0.2)
            real(gates, tx, text)

        self.say(room, "Before the add.")
        with patch.object(settings_api, "notice", slow):
            self.change("add", room, "moss")
        thread.join()
        self.assertEqual(self.asked(room), ["rivet"])
        self.assertEqual(self.texts(room), ["Before the add.", "Moss joined. It sees the room from here on.",
                                            "Two agents are here now. Write @name or @everyone to ask.", "During the add."])

    def test_the_new_agent_sees_nothing_from_before_and_each_notice_comes_once(self):
        room = self.open().create("Garden", ["rivet", "moss"]).id
        self.say(room, "@everyone Which beans?")
        self.say(room, "@moss And the water?")
        for _ in range(2):
            self.assertEqual(self.change("add", room, "kite"), {"in_room": True, "open_asks": 2, "needs_mention": True})
        gates = pipeline.real_gates()
        with store.transaction(room) as tx:
            feed = gates.fanout.feed(tx, "kite", None, 20)
        self.assertEqual((feed["items"], feed["triggers"], feed["unread"]), ([], [], 0))
        for _ in range(2):
            self.change("remove", room, "moss")
        self.assertEqual(self.texts(room)[2:], ["Kite joined. It sees the room from here on.", "Moss left the room."])
        self.assertNotIn("moss", self.asked(room))
        # The others read who came and went.
        with store.transaction(room) as tx:
            self.assertEqual([item["body"] for item in gates.fanout.feed(tx, "rivet", None, 20)["items"]][-2:],
                             ["Kite joined. It sees the room from here on.", "Moss left the room."])


if __name__ == "__main__":
    unittest.main()
