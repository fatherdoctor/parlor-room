"""The rooms of the configuration: the list, the room kind, the member kind, the profile, the links and the ledger.

Every refusal is checked with its reason. All rooms, members and addresses are invented, and no test opens a
database, a member socket or a wake endpoint.
"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from parlor_room import config_store, room
from parlor_room.sessions import Settings
from parlor_room.site_config import (LOOKS, MAX_GROUP_ROOMS, Profile, RoomConfig, RoomLink, RoomMember,
                                     load_site_config, parse_room, parse_rooms, parse_wake_ledger)


TOKEN = "ab" * 32
OTHER_TOKEN = "cd" * 32
MAIL = {"label": "Mail thread", "url": "https://mail.example.org/threads/{id}"}
LOCAL_ONLY = r"v0\.2 opens local rooms only"


def session_row(identifier="claude-a", **fields):
    return {"id": identifier, "provider": "claude", "label": f"Helper {identifier}",
            "transcript": f"/nonexistent/{identifier}.jsonl", "owner_uid": 4242, **fields}


def live_row(session="claude-a", **fields):
    return {"session": session, "handle": session, "token_sha256": TOKEN, **fields}


def runner_row(runner=None, **fields):
    """A member row of a runner; `runner` changes fields of its `runner` object."""
    return {"runner": {"id": "planner-b", "label": "Planner", "provider": "codex", "uid": 4243, **(runner or {})},
            "handle": "planner-b", "wake_socket": "/srv/parlor-links/agent-b/runner.sock",
            "token_sha256": OTHER_TOKEN, **fields}


def block(identifier="desk", **fields):
    return {"id": identifier, "label": "Desk", "database": f"/var/lib/parlor-room/{identifier}.sqlite3",
            "member_socket": f"/run/parlor-room/{identifier}.sock", "members": [live_row()], **fields}


def direct(identifier="planner-chat", **fields):
    return block(identifier, **{"form": "direct", "members": [runner_row()], **fields})


def without(row, key):
    return {name: value for name, value in row.items() if name != key}


class RefusalCase(unittest.TestCase):
    def load(self, **fields):
        """The rooms of a configuration that passed every rule of `site_config`."""
        config = load_site_config({"sessions": [session_row(), session_row("claude-c")], **fields})[0]
        return parse_rooms(config)

    def refused(self, reason, **fields):
        with self.assertRaisesRegex(ValueError, reason):
            self.load(**fields)

    def member_refused(self, reason, *rows):
        self.refused(reason, rooms=[block(members=list(rows))])


class RecordTests(unittest.TestCase):
    def test_a_member_built_by_position_is_a_live_member(self):
        member = RoomMember("claude-a", "claude-a", TOKEN, "/srv/parlor-links/agent-a/wake.sock")
        self.assertEqual((member.member_id, member.kind, member.site), ("claude-a", "live", "local"))
        self.assertEqual((member.label, member.provider, member.uid, member.profile), (None, None, None, None))
        self.assertEqual(RoomMember("claude-a", "a-one", TOKEN, member_id="kept").member_id, "kept")

    def test_a_room_built_by_position_is_a_local_group_room(self):
        built = RoomConfig("desk", "Desk", "/nonexistent/desk.sqlite3", "/nonexistent/desk.sock", ())
        self.assertEqual((built.kind, built.form, built.waker, built.links), ("local", "group", "room", ()))


class RoomsTests(RefusalCase):
    def test_the_list_of_the_design_parses(self):
        rooms = self.load(rooms=[block(kind="local", form="group", waker="room", members=[
            live_row(wake_socket="/srv/parlor-links/agent-a/wake.sock", site="local",
                     profile={"name": "Reviewer", "look": "teal"}),
            runner_row()])])
        self.assertEqual(rooms, (RoomConfig(
            "desk", "Desk", "/var/lib/parlor-room/desk.sqlite3", "/run/parlor-room/desk.sock",
            (RoomMember("claude-a", "claude-a", TOKEN, "/srv/parlor-links/agent-a/wake.sock",
                        profile=Profile("Reviewer", "teal")),
             RoomMember(None, "planner-b", OTHER_TOKEN, "/srv/parlor-links/agent-b/runner.sock", "planner-b",
                        "runner", "local", "Planner", "codex", 4243))),))

    def test_the_short_form_is_a_list_with_one_room(self):
        self.assertEqual(self.load(room=block()), self.load(rooms=[block()]))

    def test_no_room_and_an_empty_list_are_no_rooms(self):
        self.assertEqual(self.load(), ())
        self.assertEqual(self.load(rooms=[]), ())

    def test_rooms_must_be_a_list_of_blocks(self):
        for rooms in (None, {}, block(), "desk"):
            with self.subTest(rooms=rooms):
                self.refused("rooms as a list", rooms=rooms)
        self.refused("A room block holds", rooms=["desk"])

    def test_room_beside_rooms_is_refused(self):
        self.refused("never both", room=block(), rooms=[direct()])
        self.refused("never both", room=block(), rooms=[])

    def test_a_second_group_room_is_refused(self):
        self.assertEqual(MAX_GROUP_ROOMS, 1)
        self.refused("at most 1 group room", rooms=[block(), block("second")])

    def test_eight_direct_rooms_stand_beside_the_group_room(self):
        rooms = [direct(f"chat-{number}") for number in range(8)]
        self.assertEqual([item.form for item in self.load(rooms=[*rooms, block()])], ["direct"] * 8 + ["group"])
        self.refused("at most 8 direct rooms", rooms=[*rooms, direct("chat-8")])

    def test_a_repeated_id_database_or_member_socket_is_refused(self):
        first = block()
        self.refused("Two rooms share one ID", rooms=[first, direct(id="desk")])
        self.refused("Two rooms share one database", rooms=[first, direct(database=first["database"])])
        self.refused("Two rooms share one member socket",
                     rooms=[first, direct(member_socket=first["member_socket"])])
        # Another spelling of one path is the same file.
        for path in ("/var/lib/parlor-room//desk.sqlite3", "/var/lib/./parlor-room/desk.sqlite3",
                     "//var/lib/parlor-room/desk.sqlite3", "/var/lib/other/../parlor-room/desk.sqlite3"):
            with self.subTest(path=path):
                self.refused("Two rooms share one database", rooms=[first, direct(database=path)])

    def test_a_database_that_is_a_member_socket_is_refused(self):
        self.refused("different paths", room=block(member_socket="/var/lib/parlor-room//desk.sqlite3"))
        self.refused("member socket of another", rooms=[block(), direct(database=block()["member_socket"])])

    def test_no_room_has_the_id_of_a_session(self):
        self.refused("repeats a session ID", rooms=[block(), direct("claude-a")])

    def test_a_shared_room_is_refused(self):
        self.refused(LOCAL_ONLY, rooms=[block(kind="shared")])
        self.refused(LOCAL_ONLY, room=block(kind="shared"))

    def test_an_unknown_kind_form_or_waker_is_refused(self):
        for key, reason in (("kind", "room kind must be one of: local, shared"),
                            ("form", "room form must be one of: group, direct"),
                            ("waker", "room waker must be one of: room, outside")):
            for value in ("mailbox", "", "Local", None, True, ["room"], {}):
                with self.subTest(key=key, value=value):
                    self.refused(reason, rooms=[block(**{key: value})])

    def test_both_wakers_parse(self):
        for waker in ("room", "outside"):
            with self.subTest(waker=waker):
                self.assertEqual(self.load(rooms=[block(waker=waker)])[0].waker, waker)

    def test_an_unknown_or_missing_key_of_a_block_is_refused(self):
        self.refused("A room block holds", rooms=[block(standing="local")])
        for key in ("id", "label", "database", "member_socket", "members"):
            with self.subTest(key=key):
                self.refused("A room block holds", rooms=[without(block(), key)])

    def test_a_direct_room_has_exactly_one_member(self):
        self.assertEqual(len(self.load(rooms=[direct()])[0].members), 1)
        for members in ([live_row(), runner_row()], []):
            with self.subTest(members=len(members)):
                self.refused("exactly one member", rooms=[direct(members=members)])


class MemberTests(RefusalCase):
    def test_a_member_of_another_site_is_refused(self):
        self.member_refused(LOCAL_ONLY, live_row(site="outside"))
        self.member_refused(LOCAL_ONLY, runner_row(site="outside"))
        for site in ("elsewhere", None, []):
            with self.subTest(site=site):
                self.member_refused("site must be one of", live_row(site=site))

    def test_a_row_holds_a_session_or_a_runner(self):
        self.member_refused("never both", {**runner_row(), "session": "claude-a"})
        self.member_refused("never both", {**runner_row(), "session": None})
        self.member_refused("one of session and runner", without(live_row(), "session"))

    def test_a_runner_needs_a_wake_socket(self):
        self.member_refused("needs a wake_socket", without(runner_row(), "wake_socket"))
        for path in (None, "runner.sock", ""):
            with self.subTest(path=path):
                self.member_refused("absolute path", runner_row(wake_socket=path))
        # A live member without one still parses: it is never woken.
        self.assertIsNone(self.load(room=block())[0].members[0].wake_socket)

    def test_a_runner_needs_an_unprivileged_uid(self):
        for uid in (0, -1, True, "4243", 4243.0, None):
            with self.subTest(uid=uid):
                self.member_refused("unprivileged owner UID", runner_row({"uid": uid}))

    def test_a_runner_has_one_of_three_providers(self):
        for provider in ("claude", "codex", "gemini"):
            with self.subTest(provider=provider):
                rooms = self.load(rooms=[block(members=[runner_row({"provider": provider})])])
                self.assertEqual(rooms[0].members[0].provider, provider)
        for provider in ("agy", "Codex", "", None, ["codex"]):
            with self.subTest(provider=provider):
                self.member_refused("runner provider must be one of", runner_row({"provider": provider}))

    def test_a_malformed_runner_is_refused(self):
        self.member_refused("A runner holds exactly", runner_row({"access": "owner"}))
        for runner in (None, "planner-b", {}, {"id": "planner-b", "provider": "codex", "uid": 4243}):
            with self.subTest(runner=runner):
                self.member_refused("A runner holds exactly", {**runner_row(), "runner": runner})
        for identifier in ("", " planner", "x" * 65, "two\nlines", 7):
            with self.subTest(identifier=identifier):
                self.member_refused("A runner ID is", runner_row({"id": identifier}))
        for label in ("", "x" * 61, "two\nlines", None):
            with self.subTest(label=label):
                self.member_refused("A runner label is", runner_row({"label": label}))

    def test_each_reserved_handle_is_refused(self):
        for handle in ("everyone", "all", "operator", "you", "room", "notice"):
            for written in (handle, handle.upper(), handle.capitalize()):
                with self.subTest(handle=written):
                    self.member_refused("is reserved", live_row(handle=written))
                    self.member_refused("is reserved", runner_row(handle=written))
        self.assertEqual(self.load(rooms=[block(members=[live_row(handle="all-hands")])])[0].members[0].handle,
                         "all-hands")

    def test_no_member_has_the_id_of_the_operator(self):
        sessions = [session_row("operator")]
        self.refused('cannot have the ID "operator"', sessions=sessions,
                     room=block(members=[live_row("operator", handle="helper")]))
        self.member_refused('cannot have the ID "operator"', runner_row({"id": "operator"}))
        # The session itself loads as before when no room names it.
        self.assertEqual(self.load(sessions=sessions), ())
        self.assertEqual(self.load(sessions=sessions, room=block(members=[runner_row()]))[0].id, "desk")

    def test_a_runner_id_is_not_a_session_id(self):
        # `claude-c` is a session that no room names; `claude-z` is one that an owner may link later.
        self.member_refused("runner ID repeats a session ID", runner_row({"id": "claude-c"}))
        self.refused("runner ID repeats a session ID", rooms=[
            block(members=[live_row("claude-z")]), direct(members=[runner_row({"id": "claude-z"})])])
        self.member_refused("share one session or runner ID", live_row("claude-z"), runner_row({"id": "claude-z"}))

    def test_one_runner_in_two_rooms_is_one_agent(self):
        group = block(members=[runner_row()])
        rooms = self.load(rooms=[group, direct()])
        self.assertEqual([item.members[0].member_id for item in rooms], ["planner-b", "planner-b"])
        for change in ({"uid": 4244}, {"provider": "claude"}):
            with self.subTest(change=change):
                self.refused("same provider and uid",
                             rooms=[group, direct(members=[runner_row(change)])])


class ProfileTests(RefusalCase):
    def profile(self, profile):
        return self.load(rooms=[block(members=[live_row(profile=profile)])])[0].members[0].profile

    def named(self, reason, name):
        self.member_refused(reason, live_row(profile={"name": name}), runner_row())

    def test_both_fields_are_optional(self):
        self.assertEqual(self.profile({}), Profile())
        self.assertEqual(self.profile({"name": "x" * 40}), Profile("x" * 40))
        self.assertEqual(LOOKS, ("teal", "blue", "violet", "rose", "amber", "green", "slate", "brown"))
        for look in LOOKS:
            with self.subTest(look=look):
                self.assertEqual(self.profile({"look": look}), Profile(None, look))

    def test_a_name_that_is_not_plain_text_is_refused(self):
        for name in ("Re\x07viewer", "Re\nviewer", "Re\u200bviewer", "Re\u202eviewer", "x" * 41, "", " Reviewer",
                     7, None):
            with self.subTest(name=name):
                self.named("A chat name is 1 to 40", name)

    def test_the_operators_names_are_refused(self):
        for name in ("You", "you", "YOU", "operator", "Operator", "@You", "\uff39\uff4f\uff55"):
            with self.subTest(name=name):
                self.named('cannot be "You" or "operator"', name)

    def test_the_handle_of_another_member_is_refused(self):
        for name in ("planner-b", "Planner-B", "@planner-b"):
            with self.subTest(name=name):
                self.named("handle of another room member", name)
        # Its own handle says nothing wrong.
        self.assertEqual(self.profile({"name": "claude-a"}), Profile("claude-a"))

    def test_a_name_that_two_members_share_is_refused(self):
        for second in ("Reviewer", "reviewer"):
            with self.subTest(second=second):
                self.member_refused("share one chat name", live_row(profile={"name": "Reviewer"}),
                                    runner_row(profile={"name": second}))
        # In two rooms one name is no confusion.
        rooms = self.load(rooms=[block(members=[live_row(profile={"name": "Reviewer"})]),
                                 direct(members=[runner_row(profile={"name": "Reviewer"})])])
        self.assertEqual(len(rooms), 2)

    def test_another_look_or_shape_is_refused(self):
        for look in ("pink", "Teal", "", None, ["teal"], "teal; color: red"):
            with self.subTest(look=look):
                self.member_refused("look must be one of", live_row(profile={"look": look}))
        for profile in (None, [], "Reviewer", {"name": "Reviewer", "role": "operator"}):
            with self.subTest(profile=profile):
                self.member_refused("profile holds only name and look", live_row(profile=profile))


class LinkTests(RefusalCase):
    def links_refused(self, reason, links):
        self.refused(reason, rooms=[block(links=links)])

    def test_links_parse_in_their_order(self):
        links = {"mail": MAIL, "ticket": {"label": "x" * 40, "url": "http://tickets.example.org:8080/?item={id}#top"}}
        self.assertEqual(self.load(rooms=[block(links=links)])[0].links, (
            RoomLink("mail", "Mail thread", "https://mail.example.org/threads/{id}"),
            RoomLink("ticket", "x" * 40, "http://tickets.example.org:8080/?item={id}#top")))
        self.assertEqual(self.load(rooms=[block(links={})])[0].links, ())

    def test_a_kind_of_other_characters_is_refused(self):
        for kind in ("m", "x" * 17, "Mail", "mail-box", "mail2", "m\u00e4il", "mail\n", ""):
            with self.subTest(kind=kind):
                self.links_refused("link kind is 2 to 16", {kind: MAIL})

    def test_a_fifth_kind_is_refused(self):
        kinds = ("mail", "ticket", "page", "note", "plan")
        self.assertEqual(len(self.load(rooms=[block(links=dict.fromkeys(kinds[:4], MAIL))])[0].links), 4)
        self.links_refused("at most 4 kinds", dict.fromkeys(kinds, MAIL))

    def test_the_id_stands_once_and_after_the_host(self):
        for url in ("https://mail.example.org/threads/", "https://mail.example.org/{id}/{id}",
                    "https://mail.example.org/{ID}", "https://{id}/threads", "https://{id}.example.org/threads",
                    "https://mail.example.org{id}", "https://{id}.example.org/{id}"):
            with self.subTest(url=url):
                self.links_refused("exactly once, after the host", {"mail": {**MAIL, "url": url}})

    def test_another_scheme_or_a_broken_address_is_refused(self):
        for url in ("javascript:alert({id})", "ftp://mail.example.org/{id}", "data:text/html,{id}", "{id}",
                    "//mail.example.org/{id}", "/threads/{id}", "https:///{id}", "HTTPS://mail.example.org/{id}",
                    "https://mail.example.org\\{id}", "https://mail.example.org/a b/{id}",
                    "https://user:x@mail.example.org/{id}", "https://mail.example.org:{id}/", 7, None):
            with self.subTest(url=url):
                self.links_refused("full http or https URL", {"mail": {**MAIL, "url": url}})

    def test_another_shape_is_refused(self):
        for links in (None, [], [{"kind": "mail", **MAIL}], "mail"):
            with self.subTest(links=links):
                self.links_refused("links are an object", links)
        for row in (None, MAIL["url"], {"url": MAIL["url"]}, {**MAIL, "icon": "star"}):
            with self.subTest(row=row):
                self.links_refused("exactly label and url", {"mail": row})
        for label in ("", " Mail", "x" * 41, "Mail\nthread", 7):
            with self.subTest(label=label):
                self.links_refused("link label is 1 to 40", {"mail": {**MAIL, "label": label}})


class WakeLedgerTests(RefusalCase):
    def test_the_default_stands_beside_the_first_rooms_database(self):
        rooms = self.load(rooms=[direct(database="/srv/first/chat.sqlite3"), block()])
        self.assertEqual(parse_wake_ledger({}, rooms), "/srv/first/wake-ledger.jsonl")
        self.assertIsNone(parse_wake_ledger({}, ()))

    def test_a_path_that_is_not_absolute_is_refused(self):
        for path in ("wake-ledger.jsonl", "./wake-ledger.jsonl", "", None, 7, "/srv/a\x00b"):
            with self.subTest(path=path):
                self.refused("wake_ledger must be an absolute path", room=block(), wake_ledger=path)

    def test_the_ledger_never_replaces_a_file_of_a_room(self):
        for path in (block()["database"], block()["member_socket"], "/var/lib/parlor-room//desk.sqlite3"):
            with self.subTest(path=path):
                self.refused("path of its own", room=block(), wake_ledger=path)
        self.refused("path of its own", room=block(database="/var/lib/parlor-room/wake-ledger.jsonl"))


class SettingsTests(unittest.TestCase):
    """The settings of a server. The test flag stands in for the modules that are not built, and a mock for
    `room.configure`, so no store and no ledger keeps an invented room."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        for name, value in (("WINDOWS", False), ("ALLOW_STUBS", True)):
            changed = patch.object(room, name, value)
            changed.start()
            self.addCleanup(changed.stop)
        configure = patch.object(room, "configure")
        self.configure = configure.start()
        self.addCleanup(configure.stop)

    def config(self, *rows, **fields):
        return {"bind": "127.0.0.1", "port": 0, "hosts": ["parlor-room.test"], "clients": ["127.0.0.1/32"],
                "access_file": str(self.folder / "access.json"), "sessions": list(rows or [session_row()]),
                **fields}

    def test_a_configuration_without_rooms_runs_as_before(self):
        with patch.object(room, "start_check") as check:
            settings = Settings(self.config())
        check.assert_not_called()
        self.configure.assert_not_called()
        self.assertEqual((settings.room, settings.rooms, settings.wake_ledger), (None, (), None))
        self.assertEqual(list(settings.sessions), ["claude-a"])

    def test_room_alone_parses_as_before(self):
        wake_socket = "/srv/parlor-links/agent-a/wake.sock"
        settings = Settings(self.config(room=block(members=[live_row(wake_socket=wake_socket)])))
        self.assertEqual(settings.room.members[0], RoomMember("claude-a", "claude-a", TOKEN, wake_socket))
        self.assertEqual(settings.rooms, (settings.room,))
        self.assertEqual(settings.wake_ledger, "/var/lib/parlor-room/wake-ledger.jsonl")

    def test_the_rooms_keep_the_order_of_the_file_and_room_is_the_group_room(self):
        settings = Settings(self.config(rooms=[direct(), block()], wake_ledger="/srv/shared/wakes.jsonl"))
        self.assertEqual([item.id for item in settings.rooms], ["planner-chat", "desk"])
        self.assertIs(settings.room, settings.rooms[1])
        self.assertEqual(settings.wake_ledger, "/srv/shared/wakes.jsonl")
        # Direct rooms alone: there is no group room.
        self.assertIsNone(Settings(self.config(rooms=[direct()])).room)

    def test_the_rooms_are_configured_once_after_the_start_check(self):
        order = []
        self.configure.side_effect = lambda *args: order.append(("configure", args))
        with patch.object(room, "start_check", side_effect=lambda: order.append("start_check")) as check:
            settings = Settings(self.config(rooms=[block(), direct()]))
        self.assertEqual(order, ["start_check", ("configure", (settings.rooms, settings.wake_ledger))])
        check.assert_called_once_with()

    def test_a_refused_configuration_configures_nothing(self):
        cases = {
            "not built yet": ({"rooms": [block()]}, False),
            LOCAL_ONLY: ({"rooms": [block(kind="shared")]}, True),
            "not configured": ({"rooms": [block(members=[live_row("claude-z")])]}, True),
            "absolute path": ({"rooms": [block()], "wake_ledger": "wakes.jsonl"}, True),
        }
        for reason, (fields, allowed) in cases.items():
            with self.subTest(reason=reason), patch.object(room, "ALLOW_STUBS", allowed), \
                    patch.object(room, "stubs", return_value=("mutes",)):
                with self.assertRaisesRegex(ValueError, reason):
                    Settings(self.config(**fields))
        self.configure.assert_not_called()

    def test_the_session_rules_hold_for_a_live_member_of_every_room(self):
        raw = {"id": "codex-a", "provider": "codex", "label": "Codex", "socket": "/nonexistent/codex.sock",
               "thread": "thread-a", "owner_uid": 4242}
        cases = (("not configured", [session_row()], "claude-z"),
                 ("owner UID", [session_row(), session_row("claude-n", owner_uid=None)], "claude-n"),
                 ("owner read socket", [session_row(), raw], "codex-a"))
        for reason, rows, member in cases:
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                Settings(self.config(*rows, rooms=[block(), direct(members=[live_row(member)])]))

    def test_a_runner_needs_no_session(self):
        settings = Settings(self.config(rooms=[block(members=[runner_row()])]))
        member = settings.room.members[0]
        self.assertIsNone(member.session)
        self.assertEqual((member.member_id, member.kind, member.uid), ("planner-b", "runner", 4243))

    def test_a_refused_save_keeps_the_last_good_file(self):
        path = self.folder / "config.json"
        path.write_text(json.dumps(self.config()))
        before = path.read_text()
        for name, bad in (("shared", block(kind="shared")), ("outside", block(members=[live_row(site="outside")]))):
            with self.subTest(name), self.assertRaisesRegex(config_store.ConfigError, LOCAL_ONLY):
                config_store.save_config(path, self.config(rooms=[bad]), Settings)
            self.assertEqual(path.read_text(), before)


class SingleBlockTests(unittest.TestCase):
    def test_parse_room_checks_one_block_alone(self):
        self.assertEqual(parse_room(block()).members, (RoomMember("claude-a", "claude-a", TOKEN),))
        with self.assertRaisesRegex(ValueError, LOCAL_ONLY):
            parse_room(block(kind="shared"))


if __name__ == "__main__":
    unittest.main()
