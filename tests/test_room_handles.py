"""The @ names of a room: a new one for an agent, what the old one still does, and what the link brings.

The first half goes over a real server and the real room modules, on a simulated clock. The second half has a catalog and
real registrations. All names are invented.
"""

import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from parlor_room.room import agents, members, store
from test_registry import Room
from test_room_catalog import LINKED, NAMES, RoomsCase
from test_room_menu_api import CRITIC, LIVE_SOCKET, NO_PROFILE, MenuCase

DAY = 24 * 3600


class HandleCase(MenuCase):
    """The room `desk` with `claude-a` and `planner-b`, each with its ID as its default handle."""

    def give(self, handle, member="claude-a", **more):
        """One request with a new handle; return the status and the handle or the error."""
        status, answer = self.call("profile", member=member, **NO_PROFILE, handle=handle, **more)
        return status, answer["handle"] if status == 200 else answer["error"]

    def names(self, text):
        """The members that a new message with this text names."""
        self.say(text)
        # The notice of an older ask whose time is over can stand behind the new message.
        return [row for row in self.snapshot()["messages"] if row["text"] == text][-1]["mentions"]

    def shown(self, place=0):
        member = self.snapshot()["members"][place]
        return member["handle"], member["handles"], [row["handle"] for row in member["reserved"]]


class ChangeTests(HandleCase):
    def test_an_old_handle_is_reserved_for_thirty_days_and_then_taken_over(self):
        self.assertEqual(self.give("helper"), (200, "helper"))
        self.assertEqual(self.give("juniper"), (200, "juniper"))
        until = int(self.now) + 30 * DAY
        self.assertEqual(self.names("@helper hello"), ["claude-a"])
        self.assertEqual(self.shown(), ("juniper", ["juniper", "helper", "claude-a"], ["helper", "claude-a"]))
        self.assertEqual(self.snapshot()["members"][0]["reserved"][0], {"handle": "helper", "until": until})
        self.now += 29 * DAY
        self.assertEqual(self.call("profile", member="planner-b", **NO_PROFILE, handle="helper"), (409, {
            "error": "handle_reserved", "agent": "claude-a", "name": "Claude desk", "until": until, "retry_after": None}))
        self.assertEqual(self.names("@helper hello"), ["claude-a"])
        self.now += 2 * DAY
        self.assertEqual(self.names("@helper hello"), ["claude-a"], "nobody took it yet")
        self.assertEqual(self.give("helper", "planner-b"), (200, "helper"))
        self.assertEqual(self.names("@helper hello"), ["planner-b"])
        self.assertEqual(self.names("@juniper and @planner-b"), ["claude-a", "planner-b"])
        # The old message of the first member stays marked.
        self.assertEqual(self.shown(), ("juniper", ["juniper", "helper", "claude-a"], []))

    def test_a_freed_handle_can_be_taken_at_once(self):
        self.give("helper")
        self.give("juniper")
        self.assertEqual(self.give("helper", "planner-b"), (409, "handle_reserved"))
        for _ in range(2):
            self.assertEqual(self.call("profile", **NO_PROFILE, free="helper"),
                             (200, {"profile": NO_PROFILE, "handle": "juniper"}))
            self.assertEqual(self.shown()[2], ["claude-a"])
        self.assertEqual(self.names("@helper hello"), ["claude-a"], "free, and nobody took it yet")
        self.assertEqual(self.give("helper", "planner-b"), (200, "helper"))
        self.assertEqual(self.names("@helper hello"), ["planner-b"])
        self.assertEqual(self.give("helper"), (409, "handle_taken"))
        # The one that has it is out of the room: the word names nobody, and nobody else.
        self.call("remove", member="planner-b")
        self.assertEqual(self.names("@helper hello"), [])
        self.assertEqual(self.snapshot()["removed"][0]["handle"], "helper")

    def test_an_open_ask_and_a_waiting_wake_stay_with_the_agent(self):
        self.say("@claude-a please review the plan")
        ((trigger,),) = self.rows("SELECT trigger_id FROM reply_triggers")
        self.assertEqual(self.give("juniper"), (200, "juniper"))
        self.restart()
        self.tick()
        self.assertEqual(self.asked, [LIVE_SOCKET])
        read = self.read()
        self.assertEqual((read["you"], [item["trigger"] for item in read["triggers"]]),
                         ({"id": "claude-a", "handle": "juniper"}, [trigger]))
        self.reply(trigger)
        self.assertEqual(self.rows("SELECT member_id FROM reply_triggers WHERE state = 'open'"), [])
        self.assertEqual(self.read("planner-b")["items"][-1]["from"], "juniper")

    def test_each_refusal_changes_nothing(self):
        self.call("profile", member="planner-b", **CRITIC, handle="scout")
        cases = [({"handle": handle}, 422, "invalid_handle") for handle in (
            "-ab", "ab-", "x" * 21, "a", "", "a b", "@kite", "everyone", "You", "k\u0131te", 7, ["kite"])]
        cases += [({"free": handle}, 422, "invalid_handle") for handle in ("claude-a", "kite", "scout", "planner-b", 7, None)]
        cases += [({"handle": handle}, 409, "handle_taken") for handle in ("scout", "SCOUT", "critic", "planner")]
        cases += [({"handle": "planner-b"}, 409, "handle_reserved"), ({"name": "Scout"}, 409, "name_taken"),
                  # One bad value of four, and none is written.
                  ({"handle": "kite", "free": "moss"}, 422, "invalid_handle"),
                  ({"handle": "kite", "name": "Scout"}, 409, "name_taken")]
        for out in (False, True):
            if out:
                self.call("remove", member="planner-b")
            before = self.state()
            for fields, code, error in cases:
                with self.subTest(fields=fields, out=out):
                    status, answer = self.call("profile", **{**NO_PROFILE, **fields})
                    self.assertEqual((status, answer["error"]), (code, error))
                    self.assertEqual(self.state(), before)

    def test_capital_letters_a_null_and_a_missing_key(self):
        self.assertEqual(self.give("Juniper"), (200, "juniper"))
        changed = self.state()
        self.assertEqual(self.call("profile", **NO_PROFILE), (200, {"profile": NO_PROFILE}), "answered as before")
        self.assertEqual(self.shown()[0], "juniper")
        self.assertEqual(self.give("juniper"), (200, "juniper"))
        self.assertEqual(self.state(), changed)
        self.assertEqual(self.give(None), (200, "claude-a"))
        self.assertEqual(self.names("@juniper hello"), ["claude-a"])
        # One request can leave a handle and free it.
        self.assertEqual(self.give("kite", free="claude-a"), (200, "kite"))
        self.assertEqual(self.shown(), ("kite", ["kite", "claude-a", "juniper"], ["juniper"]))

    def test_two_members_that_ask_for_one_handle_at_once(self):
        with ThreadPoolExecutor(2) as pool:
            answers = list(pool.map(lambda member: self.give("juniper", member), ("claude-a", "planner-b")))
        self.assertEqual(sorted(answers), [(200, "juniper"), (409, "handle_taken")])
        self.assertEqual(sum(member["handle"] == "juniper" for member in self.snapshot()["members"]), 1)

    def test_a_database_of_an_older_version(self):
        self.say("@claude-a hello")
        self.rows("DROP TABLE room_handles")
        self.restart()
        self.assertEqual(self.shown(), ("claude-a", ["claude-a"], []))
        self.assertEqual(self.give("juniper"), (200, "juniper"))
        self.restart()
        self.assertEqual(self.shown()[0], "juniper")

    def test_a_member_keeps_its_last_eight_old_handles_and_every_reserved_one(self):
        for number in range(10):
            self.give(f"word-{number}")
        self.assertEqual(len(self.shown()[1]), 11)
        self.now += 31 * DAY
        self.give("kite")
        self.assertEqual(self.shown()[1], ["kite", *(f"word-{number}" for number in range(9, 1, -1))])
        self.assertEqual((self.names("@word-1 hello"), self.names("@word-2 hello")), ([], ["claude-a"]))

    def test_no_request_of_a_member_changes_a_handle(self):
        base = {"id": "0" * 32, "room": "desk", "token": "x", "handle": "juniper"}
        for verb in ("profile", *members.Request.FIELDS):
            with self.subTest(verb=verb):
                self.refused(422, "invalid_message", members.Request.check, {**base, "verb": verb}, self.settings.room)


class LinkedCase(RoomsCase):
    """A site whose agents linked themselves: each has a registration, and the configuration names none."""

    def setUp(self):
        self.site = Room()
        self.addCleanup(self.site.temp.cleanup)
        super().setUp()
        self.enterContext(patch.object(agents, "linked", LINKED))
        self.open()

    def configuration(self):
        return {**super().configuration(), "sessions": [], "registrations": [self.site.grant]}

    def register(self, name, handle=None):
        """What `link --room` writes, with or without --handle. Return the default handle of every linked agent."""
        self.site.write(f"{name}.json", self.site.row(
            id=name, label=name.title(), token_sha256=f"{NAMES.index(name) + 1:064x}",
            wake_socket=str(self.site.root / f"{name}.wake.sock"), **({} if handle is None else {"handle": handle})))
        return self.look()

    def look(self):
        self.settings.registry.scanned = None
        return {agent_id: member.handle for agent_id, member in agents.linked().items()}

    def drop(self, name):
        (self.site.folder / f"{name}.json").unlink()
        return self.look()

    def give(self, room_id, name, handle):
        with store.transaction(room_id) as tx:
            return members.set_handle(tx, name, handle)

    def handles(self, room_id):
        with store.transaction(room_id) as tx:
            return {member.member_id: member.handle for member in members.roster(tx)}

    def names(self, room_id, text):
        ((found,),) = self.query(room_id, "SELECT mentions FROM messages WHERE seq = ?", self.say(room_id, text))
        return json.loads(found)


class LinkedTests(LinkedCase):
    def test_an_accepted_handle_stays_with_its_agent(self):
        self.assertEqual(self.register("rivet", "helper"), {"rivet": "helper"})
        for restart in (False, True):
            with self.subTest(restart=restart):
                self.assertEqual(self.drop("rivet"), {})
                if restart:
                    self.open()
                # Nobody else gets it while its agent is away.
                self.assertEqual(self.register("kite", "helper"), {})
                self.assertEqual(self.register("rivet"), {"rivet": "helper"})
                self.assertEqual(agents.state(self.settings.sessions["kite"])["line"], agents.HANDLE_TAKEN)
                self.drop("kite")

    def test_an_agent_without_a_handle_comes_into_no_room(self):
        self.register("rivet", "rivet")
        self.assertEqual(self.register("moss"), {"rivet": "rivet", "moss": None})
        self.refused(409, "not_linked", self.rooms.create, "Garden", ["moss"], agent="moss")
        garden = self.rooms.create("Garden", ["rivet"]).id
        self.refused(409, "not_linked", self.change, "add", garden, "moss", agent="moss")
        self.register("moss", "moss")
        self.assertIs(self.change("add", garden, "moss")["in_room"], True)

    def test_a_new_handle_at_the_link_is_the_new_default_and_a_chosen_one_stays(self):
        self.register("rivet", "helper")
        garden, orchard = (self.rooms.create(label, ["rivet"]).id for label in ("Garden", "Orchard"))
        self.give(orchard, "rivet", "juniper")
        self.register("rivet", "scout")
        for _ in range(2):
            self.assertEqual((self.handles(garden), self.handles(orchard)), ({"rivet": "scout"}, {"rivet": "juniper"}))
            self.assertEqual((self.names(garden, "@helper hello"), self.names(orchard, "@helper hello")), (["rivet"],) * 2)
            self.open()
        self.assertEqual(self.give(orchard, "rivet", None), "scout")

    def test_a_number_is_no_choice_so_a_later_link_replaces_it(self):
        self.register("rivet", "helper")
        self.register("moss", "moss")
        garden = self.rooms.create("Garden", ["rivet"]).id
        self.give(garden, "rivet", "moss")
        self.assertEqual(self.change("add", garden, "moss")["handle"], "moss2")
        self.register("moss", "juniper")
        self.assertEqual(self.handles(garden), {"rivet": "moss", "moss": "juniper"})

    def test_a_new_default_that_a_rename_sees_first_is_not_lost(self):
        self.register("rivet", "helper")
        garden = self.rooms.create("Garden", ["rivet"])
        with patch.object(self, "look", dict):
            self.register("rivet", "scout")
        self.settings.registry.scanned = None
        self.rooms.rename(garden.id, garden.revision, "Orchard")
        self.assertEqual(self.handles(garden.id), {"rivet": "scout"})

    def test_an_agent_whose_handle_is_not_free_in_a_room_gets_a_number_there(self):
        self.register("rivet", "helper")
        self.register("moss", "moss")
        garden = self.rooms.create("Garden", ["rivet"]).id
        self.give(garden, "rivet", "kite")
        self.register("rivet", "scout")
        self.assertEqual(self.register("pebble", "helper")["pebble"], "helper", "free on the site, reserved in the room")
        self.give(garden, "rivet", "moss")
        for name, handle in (("pebble", "helper2"), ("moss", "moss2")):
            with self.subTest(name=name):
                self.assertEqual(self.change("add", garden, name)["handle"], handle)
        self.open()
        self.assertEqual(self.handles(garden), {"rivet": "moss", "pebble": "helper2", "moss": "moss2"})
        self.assertEqual(self.names(garden, "@helper and @moss"), ["rivet"])
        # In a room where it is free the agent has it.
        orchard = self.rooms.create("Orchard", ["moss"]).id
        self.assertEqual(self.handles(orchard), {"moss": "moss"})


del MenuCase, RoomsCase


if __name__ == "__main__":
    unittest.main()
