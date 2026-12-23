import tomllib
import unittest
from fnmatch import fnmatchcase
from unittest.mock import patch

import test_room_pipeline as source
from parlor_room import sessions
from parlor_room.room import cli
from parlor_room.sessions import Session, Settings
from parlor_room.site_config import RoomConfig, RoomMember, load_site_config, parse_room

ConfiguredRoomCase = source.ConfiguredRoomCase
PlainAdapter = source.PlainAdapter
ROOT = source.ROOT
TOKEN = source.TOKEN
member_row = source.member_row
room_block = source.room_block
run = source.run
session_row = source.session_row


class RoomMemberSessionTests(ConfiguredRoomCase):
    """Which sessions a room block may name."""

    def test_a_member_must_name_a_configured_session(self):
        with self.assertRaisesRegex(ValueError, "not configured"):
            Settings(self.config(room=room_block(members=[member_row("claude-z")])))

    def test_a_member_may_name_a_session_an_owner_links_later(self):
        grant = {"uid": 4242, "dir": "/nonexistent/links", "providers": ["claude"], "roots": ["/nonexistent"]}
        settings = Settings(self.config(room=room_block(members=[member_row("claude-z")]),
                                        registrations=[grant]))
        self.assertEqual(settings.room.members[0].session, "claude-z")

    def test_a_member_session_needs_one_owner_uid(self):
        rows = {"no owner": session_row(owner_uid=None),
                "two owners": session_row(send=True, input_socket="/nonexistent/in", input_uid=4243)}
        for name, row in rows.items():
            with self.subTest(name), self.assertRaisesRegex(ValueError, "owner UID"):
                Settings(self.config(row, room=room_block()))
        # The same sessions load without a room block.
        for row in rows.values():
            self.assertIsNone(Settings(self.config(row)).room)

    def test_a_raw_codex_socket_is_not_a_member(self):
        row = {"id": "codex-a", "provider": "codex", "label": "Codex", "socket": "/nonexistent/codex.sock",
               "thread": "thread-a", "owner_uid": 4242}
        with self.assertRaisesRegex(ValueError, "owner read socket"):
            Settings(self.config(row, room=room_block(members=[member_row("codex-a")])))
        self.assertEqual(Session(row).owner(), (4242, None))

    def test_the_room_id_is_not_a_session_id(self):
        with self.assertRaisesRegex(ValueError, "repeats a session ID"):
            Settings(self.config(room=room_block(id="claude-a")))


class RoomBlockTests(unittest.TestCase):
    def test_the_block_of_the_design_parses(self):
        parsed = parse_room(room_block(members=[member_row(), {"session": "gemini-b", "handle": "gemini-b",
                                                              "token_sha256": "cd" * 32}]))
        self.assertEqual(parsed, RoomConfig(
            "room", "Room", "/var/lib/parlor-room/room.sqlite3", "/run/parlor-room/members.sock",
            (RoomMember("claude-a", "claude-a", TOKEN, "/srv/parlor-links/claude-a/wake.sock"),
             RoomMember("gemini-b", "gemini-b", "cd" * 32, None))))

    def many(self, count):
        return [{"session": f"agent-{number}", "handle": f"agent-{number}", "token_sha256": f"{number:064x}"}
                for number in range(count)]

    def test_at_most_eight_members(self):
        self.assertEqual(len(parse_room(room_block(members=self.many(8))).members), 8)
        self.assertEqual(parse_room(room_block(members=[])).members, ())
        with self.assertRaisesRegex(ValueError, "at most 8"):
            parse_room(room_block(members=self.many(9)))

    def test_a_bad_block_is_refused(self):
        second = {"session": "gemini-b", "handle": "gemini-b", "token_sha256": "cd" * 32}
        without_label = room_block()
        del without_label["label"]
        without_token = member_row()
        del without_token["token_sha256"]
        bad = {
            "not an object": [], "null": None, "a missing field": without_label,
            "an unknown field": room_block(allow_stubs=True),
            "an empty ID": room_block(id=""), "a padded ID": room_block(id=" room"), "a numeric ID": room_block(id=7),
            "an empty label": room_block(label=""), "a long label": room_block(label="x" * 61),
            "a label with a line break": room_block(label="Room\nTwo"),
            "a relative database": room_block(database="room.sqlite3"),
            "a database that is no text": room_block(database=None),
            "a relative member socket": room_block(member_socket="members.sock"),
            "one path for both": room_block(member_socket="/var/lib/parlor-room/room.sqlite3"),
            "members that are no list": room_block(members={"claude-a": member_row()}),
            "a member that is no object": room_block(members=["claude-a"]),
            "a member without a token": room_block(members=[without_token]),
            "a member with an unknown field": room_block(members=[member_row(role="operator")]),
            "a member session that is no text": room_block(members=[member_row(session=["claude-a"])]),
            "a padded member session": room_block(members=[member_row(session="claude-a ")]),
            "a one-letter handle": room_block(members=[member_row(handle="a")]),
            "a long handle": room_block(members=[member_row(handle="a" * 25)]),
            "an upper-case handle": room_block(members=[member_row(handle="Claude-A")]),
            "a handle with a space": room_block(members=[member_row(handle="claude a")]),
            "a handle with a line break": room_block(members=[member_row(handle="claude-a\n")]),
            "a handle that is no text": room_block(members=[member_row(handle=7)]),
            "a short token hash": room_block(members=[member_row(token_sha256="ab" * 31)]),
            "an upper-case token hash": room_block(members=[member_row(token_sha256="AB" * 32)]),
            "a token hash that is not hex": room_block(members=[member_row(token_sha256="zz" * 32)]),
            "a token hash that is no text": room_block(members=[member_row(token_sha256=7)]),
            "a relative wake socket": room_block(members=[member_row(wake_socket="wake.sock")]),
            "a null wake socket": room_block(members=[member_row(wake_socket=None)]),
            "a session named twice": room_block(members=[member_row(), {**second, "session": "claude-a"}]),
            "a handle used twice": room_block(members=[member_row(), {**second, "handle": "claude-a"}]),
            "a token used twice": room_block(members=[member_row(), {**second, "token_sha256": TOKEN}]),
            "a wake socket used twice": room_block(members=[
                member_row(), {**second, "wake_socket": "/srv/parlor-links/claude-a/wake.sock"}]),
        }
        for name, block in bad.items():
            with self.subTest(name), self.assertRaises(ValueError):
                parse_room(block)

    def test_every_configuration_passes_the_room_rules(self):
        config = {"sessions": [session_row()]}
        self.assertNotIn("room", load_site_config(config)[0])
        self.assertEqual(load_site_config({**config, "room": room_block()})[0]["room"], room_block())
        for block in (None, room_block(label=""), room_block(id="claude-a")):
            with self.subTest(block=block), self.assertRaises(ValueError):
                load_site_config({**config, "room": block})


class SessionOwnerTests(unittest.TestCase):
    def owner(self, **fields):
        row = {"id": "demo", "provider": "plain", "label": "Demo", **fields}
        with patch.dict(sessions.ADAPTERS, {"plain": lambda config: PlainAdapter()}):
            return Session(row).owner()

    def test_the_owner_is_the_configured_uid(self):
        self.assertEqual(self.owner(owner_uid=4242), (4242, None))
        self.assertEqual(self.owner(input_uid=4243), (4243, None))
        self.assertEqual(self.owner(owner_uid=4242, input_uid=4242), (4242, None))

    def test_a_session_without_one_plain_owner_has_none(self):
        for fields in ({}, {"owner_uid": 4242, "input_uid": 4243}, {"owner_uid": 0}, {"owner_uid": -1},
                       {"owner_uid": True}, {"owner_uid": "4242"}, {"owner_uid": 4242.0}, {"owner_uid": [4242]}):
            with self.subTest(fields=fields):
                self.assertEqual(self.owner(**fields), (None, None))

    def test_the_owner_process_is_returned_as_a_copy(self):
        process = {"pid": 4321, "start_ticks": 99}
        owner = self.owner(owner_uid=4242, owner_process=process)
        self.assertEqual(owner, (4242, process))
        self.assertIsNot(owner[1], process)

    def test_a_malformed_owner_process_is_never_read_as_none(self):
        for process in ({"pid": 4321}, {"pid": True, "start_ticks": 99}, {"pid": 0, "start_ticks": 99},
                        "4321", [4321, 99]):
            with self.subTest(process=process):
                self.assertEqual(self.owner(owner_uid=4242, owner_process=process), (None, None))

    def test_a_transcript_session_reports_the_process_its_adapter_holds_now(self):
        session = Session(session_row(owner_process={"pid": 4321, "start_ticks": 99}))
        self.assertEqual(session.owner(), (4242, {"pid": 4321, "start_ticks": 99}))
        # The adapter adopts a restarted owner process from its gate.
        session.adapter.owner_process = {"pid": 4400, "start_ticks": 120}
        self.assertEqual(session.owner(), (4242, {"pid": 4400, "start_ticks": 120}))
        self.assertEqual(Session(session_row()).owner(), (4242, None))


class MemberCommandTests(unittest.TestCase):
    def test_the_server_hands_the_member_command_to_the_room(self):
        with patch.object(cli, "run", return_value=0) as member:
            self.assertEqual(run("member", "read"), (0, "", ""))
        self.assertEqual(member.call_args.args[0].command, "member")
        with patch.object(cli, "run", return_value=3):
            self.assertEqual(run("member", "read")[0], 3)


class PackagingTests(unittest.TestCase):
    def setUp(self):
        self.project = tomllib.loads((ROOT / "pyproject.toml").read_text())

    def test_every_package_folder_is_packaged(self):
        patterns = self.project["tool"]["setuptools"]["packages"]["find"]["include"]
        folders = [path.parent for path in (ROOT / "parlor_room").rglob("__init__.py")]
        self.assertIn(ROOT / "parlor_room" / "room", folders)
        for folder in folders:
            package = ".".join(folder.relative_to(ROOT).parts)
            with self.subTest(package=package):
                self.assertTrue(any(fnmatchcase(package, pattern) for pattern in patterns))

    def test_the_script_is_the_main_of_the_package(self):
        self.assertEqual(self.project["project"]["scripts"]["parlor-room"], "parlor_room.__main__:main")

    def test_the_notices_are_packaged(self):
        self.assertIn(["notices/*.txt"], self.project["tool"]["setuptools"]["data-files"].values())

    def test_the_notice_points_to_the_folder_of_module_notices(self):
        self.assertIn("see notices/", (ROOT / "NOTICE").read_text())
        self.assertTrue((ROOT / "notices" / "core.txt").is_file())
