"""The five routes of the menu at an agent's face, over a real server and the real room modules.

Only the endpoint of a member and the thread of the wake controller are stand-ins: a test makes each pass itself
(`tick`), on a simulated clock. All rooms, members and messages are invented, and every file lies in a temporary
folder.
"""

import contextlib
import http.client
import io
import json
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from parlor_room import audit, room, server
from parlor_room.room import api, endpoint, members, pipeline, settings_api, store, wake, wake_ledger
from parlor_room.room.endpoint import Answer
from parlor_room.room.pipeline import PostContext, Principal, Refusal
from parlor_room.routes import Device
from parlor_room.sessions import Settings
from parlor_room.site_config import RoomMember

from room_fakes import NOW, OPERATOR

ORIGIN = "http://parlor-room.test"
WORDS = ("mute", "nudge", "remove", "add", "profile")
CRITIC = {"name": "Critic", "look": "rose", "face": "owl"}
NO_PROFILE = {"name": None, "look": None, "face": None}
# What a request holds besides the room and the member.
FIELDS = {"mute": {"muted": True}, "profile": CRITIC}
LIVE_SOCKET, RUNNER_SOCKET = "/nonexistent/claude-a.sock", "/nonexistent/runner.sock"
LIVE = {"session": "claude-a", "handle": "claude-a", "token_sha256": "ab" * 32, "wake_socket": LIVE_SOCKET}
RUNNER = {"runner": {"id": "planner-b", "label": "Planner", "provider": "codex", "uid": 4243},
          "handle": "planner-b", "wake_socket": RUNNER_SOCKET, "token_sha256": "cd" * 32}


class MenuCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.now, self.count = NOW, 0
        self.asked = []  # the wake socket of each request that reached an endpoint
        self.signals = []  # what the wake controller was told
        wake.Controller.stop()
        self.addCleanup(wake.Controller.stop)
        for owner, name, value in (
                (room, "WINDOWS", False), (audit, "_STRICT_FIELDS", True), (store, "CLOCK", lambda: self.now),
                (pipeline, "CLOCK", lambda: self.now), (wake, "MONOTONIC", lambda: self.now),
                (wake_ledger, "LEDGER", wake_ledger.Ledger()), (endpoint, "ask", self.endpoint),
                (wake.Controller, "signal", staticmethod(lambda *args: self.signals.append(args)))):
            self.enterContext(patch.object(owner, name, value))
        self.addCleanup(store.configure, ())
        self.settings = Settings({
            "bind": "127.0.0.1", "port": 0, "hosts": ["parlor-room.test"], "clients": ["127.0.0.1/32"],
            "access_file": str(self.folder / "access.json"),
            "sessions": [{"id": "claude-a", "provider": "claude", "label": "Claude desk",
                          "transcript": "/nonexistent/claude-a.jsonl", "owner_uid": 4242}],
            "rooms": [self.block("desk", [LIVE, RUNNER]), self.block("solo", [LIVE], form="direct")]})
        self.enterContext(patch.object(members.Site, "settings", self.settings))
        self.token = self.settings.access.redeem(self.settings.access.issue())
        self.log = self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.server = server.Server(self.settings)
        self.addCleanup(self.server.server_close)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(self.server.shutdown)

    def block(self, name, rows, **fields):
        return {"id": name, "label": name.title(), "database": str(self.folder / "rooms" / f"{name}.sqlite3"),
                "member_socket": str(self.folder / f"{name}.sock"), "members": rows, **fields}

    def endpoint(self, socket_path, owner_uid, word, request_id, cause=None, wake_id=None):
        self.asked.append(socket_path)
        return Answer("accepted", written=True)

    # The operator's side.

    def call(self, word, origin=ORIGIN, token=None, **fields):
        """One press in the menu, with the values of `FIELDS` unless the test says otherwise."""
        return self.request(word, {"room": "desk", "member": "claude-a", **FIELDS.get(word, {}), **fields},
                            origin, token)

    def request(self, word, body, origin=ORIGIN, token=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            connection.request("POST", f"/api/room/{word}", json.dumps(body), {
                "Host": "parlor-room.test", "Origin": origin, "Content-Type": "application/json",
                "Cookie": f"parlor_room_operator={token or self.token}"})
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def say(self, body):
        """One operator message; return its `seq`."""
        self.count += 1
        return pipeline.operator_post(pipeline.real_gates(), PostContext(
            "desk", OPERATOR, f"{self.count:032x}", body, device_owner=f"device-{self.count}")).seq

    def snapshot(self, room_id="desk"):
        return json.loads(api.snapshot(pipeline.real_gates(), room_id))

    # The member's side.

    def read(self, member_id="claude-a"):
        listener = members.Listener(self.settings.room)
        return listener.read(pipeline.real_gates(), Principal(member_id, "agent"), {})[0]

    def reply(self, trigger_id, member_id="claude-a"):
        self.count += 1
        return pipeline.member_post(pipeline.real_gates(), PostContext(
            "desk", Principal(member_id, "agent"), f"{self.count:032x}", "Reviewed.", trigger_id=trigger_id))

    def refused(self, code, error, call, *args):
        with self.assertRaises(Refusal) as caught:
            call(*args)
        self.assertEqual((caught.exception.code, caught.exception.error), (code, error))

    # The room.

    def rows(self, sql, *params):
        with store.transaction("desk") as tx:
            return [tuple(row) for row in tx.execute(sql, params)]

    def state(self):
        """All that a press can change."""
        return (self.rows("SELECT * FROM mutes"), self.rows("SELECT * FROM room_removed"),
                self.rows("SELECT * FROM room_profile"), self.rows("SELECT * FROM room_handles ORDER BY rowid"),
                self.rows("SELECT trigger_id, state FROM reply_triggers"),
                self.rows("SELECT trigger_id, state FROM wake_state"),
                self.rows("SELECT * FROM delivery_marks"), list(self.signals))

    def tick(self, seconds=0):
        self.now += seconds
        wake.Controller.run("desk")

    def restart(self):
        wake.Controller.stop()
        store.configure(self.settings.rooms)


class RefusalTests(MenuCase):
    def test_a_refused_request_changes_nothing(self):
        self.say("@claude-a please review the plan")
        self.tick()
        self.now += wake.OPEN_SECONDS
        cases = [("a foreign origin", 403, {"origin": "http://other.example.org"}),
                 ("a signed-out device", 401, {"token": "x" * 43}),
                 ("an unknown room", 404, {"room": "attic"}), ("a room of a wrong type", 404, {"room": ["desk"]}),
                 ("an unknown member", 404, {"member": "nobody-z"}), ("the operator", 404, {"member": "operator"}),
                 ("a member of a wrong type", 422, {"member": ["claude-a"]}), ("no member", 422, {"member": None})]
        before = self.state()
        for word in WORDS:
            for name, code, fields in cases:
                with self.subTest(word=word, case=name):
                    self.assertEqual(self.call(word, **fields)[0], code)
                    self.assertEqual(self.state(), before)
            with self.subTest(word=word, case="revoked while it waits"), \
                    patch.object(Device, "allowed", return_value=False):
                self.assertEqual(self.call(word)[0], 401)
                self.assertEqual(self.state(), before)
        for muted in ("true", 1, None):
            with self.subTest(muted=muted):
                self.assertEqual(self.call("mute", muted=muted)[0], 422)
                self.assertEqual(self.state(), before)
        self.assertEqual(self.call("remove", member="nobody-z")[1]["error"], "unknown_member")
        self.assertNotIn("nobody-z", self.log.getvalue())

    def test_a_one_to_one_chat_offers_and_takes_only_nudge_and_mute(self):
        self.assertEqual(self.snapshot("solo")["offers"], ["nudge", "mute"])
        self.assertEqual(self.snapshot()["offers"], ["nudge", "mute", "remove", "add"])
        self.assertEqual([self.call(word, room="solo")[0] for word in ("nudge", "mute", "remove", "add")],
                         [200, 200, 409, 409])
        self.assertEqual((len(self.snapshot("solo")["members"]), self.snapshot("solo")["removed"]), (1, []))


class PressTests(MenuCase):
    def test_the_same_press_twice_gives_the_same_answer_and_one_record_each(self):
        for word, fields, answer in (("mute", {"muted": True}, {"muted": True}),
                                     ("mute", {"muted": False}, {"muted": False}),
                                     ("remove", {}, {"in_room": False, "needs_mention": False}),
                                     ("add", {}, {"in_room": True, "open_asks": 0, "needs_mention": True}),
                                     ("profile", {}, {"profile": CRITIC}),
                                     ("profile", NO_PROFILE, {"profile": NO_PROFILE})):
            with self.subTest(word=word, fields=fields):
                self.log.truncate(0)
                self.log.seek(0)
                self.assertEqual(self.call(word, **fields), (200, answer))
                changed = self.state()
                self.now += 5
                self.assertEqual(self.call(word, **fields), (200, answer))
                self.assertEqual(self.state(), changed)
                records = [json.loads(line) for line in self.log.getvalue().splitlines()]
                principal = self.settings.access.principal(self.token)
                self.assertEqual([{key: record[key] for key in record if key != "time"} for record in records],
                                 [{"action": f"room_{word}", "result": "accepted", "room_id": "desk",
                                   "member_id": "claude-a", "actor_id": principal.account_id,
                                   "device_id": principal.device_id}] * 2)

    def test_a_nudge_wakes_once_more_for_what_is_not_read(self):
        self.assertEqual(self.call("nudge"), (200, {"state": "nothing"}))
        self.say("@claude-a please review the plan")
        self.tick()
        status, answer = self.call("nudge")
        self.assertEqual((status, answer["state"], answer["retry_after"] > 0), (200, "later", True))
        self.now += wake.OPEN_SECONDS
        # Two quick presses are one wake.
        self.assertEqual([self.call("nudge") for _ in range(2)], [(200, {"state": "sent"})] * 2)
        self.tick()
        self.assertEqual(self.call("nudge")[1]["state"], "later")
        self.tick()
        self.assertEqual(self.asked, [LIVE_SOCKET] * 2)
        self.read()
        self.assertEqual(self.call("nudge"), (200, {"state": "nothing"}))
        self.call("mute")
        self.assertEqual(self.call("nudge"), (409, {"error": "muted", "retry_after": None}))


class ProfileTests(MenuCase):
    def profiles(self, room_id="desk"):
        return [member["profile"] for member in self.snapshot(room_id)["members"]]

    def test_each_refusal_names_its_field_and_changes_nothing(self):
        cases = {
            (422, "invalid_name"): [{"name": name} for name in (
                "", " ", "x" * 41, " Critic", "Cri\ntic", "Cri\u202etic", "Critic\u200f", 7, ["Critic"], "You",
                "OPERATOR", "Everyone", "aLL", "@all", "@")],
            (409, "name_taken"): [{"name": name} for name in ("planner-b", "Planner-B", "@planner-b", "PLANNER")],
            (422, "invalid_look"): [{"look": look} for look in ("pink", "Teal", "", 7, ["teal"])],
            (422, "invalid_face"): [{"face": face} for face in ("Owl", "o", "x" * 17, "owl\n", "../owl", 7, ["owl"])]}
        before = self.state()
        for (code, error), bodies in cases.items():
            for fields in bodies:
                with self.subTest(fields=fields):
                    self.assertEqual(self.call("profile", **fields), (code, {"error": error, "retry_after": None}))
                    self.assertEqual(self.state(), before)

    def test_a_missing_field_leaves_what_was_chosen_while_null_clears_it(self):
        seeded = {"name": "Beacon", "look": "teal", "face": "owl"}
        for field in ("name", "look", "face"):
            with self.subTest(missing=field):
                self.assertEqual(self.call("profile", **seeded), (200, {"profile": seeded}))
                body = {"room": "desk", "member": "claude-a", **{key: None for key in seeded if key != field}}
                expected = {key: seeded[key] if key == field else None for key in seeded}
                self.assertEqual(self.request("profile", body), (200, {"profile": expected}))
        self.assertEqual(self.call("profile", **seeded), (200, {"profile": seeded}))
        self.assertEqual(self.request("profile", {"room": "desk", "member": "claude-a", "look": "rose"}),
                         (200, {"profile": {"name": "Beacon", "look": "rose", "face": "owl"}}))
        self.assertEqual(self.profiles("solo"), [{"name": "Beacon", "look": "rose", "face": "owl"}])

    def test_two_members_that_ask_for_one_name_at_once(self):
        with ThreadPoolExecutor(2) as pool:
            answers = list(pool.map(lambda member: self.call("profile", member=member, face=None),
                                    ("claude-a", "planner-b")))
        self.assertEqual(sorted(status for status, _ in answers), [200, 409])
        self.assertEqual(sorted(profile["name"] or "" for profile in self.profiles()), ["", "Critic"])

    def test_a_new_name_stays_over_a_restart_and_the_handle_stays(self):
        # Markup is text: the server keeps it as it is, and the page draws no HTML of it.
        for name in ("<b>Critic</b>", "Critic"):
            self.assertEqual(self.call("profile", name=name)[0], 200)
            self.assertEqual(self.profiles(), [{**CRITIC, "name": name}, NO_PROFILE])
        self.restart()
        self.assertEqual(self.profiles(), [CRITIC, NO_PROFILE])
        self.assertEqual(self.snapshot()["members"][0]["handle"], "claude-a")
        # No message, no ask and no wake came of it, and a mention still works by the handle only.
        self.assertEqual((self.snapshot()["messages"], self.signals), ([], []))
        self.say("@critic hello")
        self.assertEqual(self.rows("SELECT member_id FROM reply_triggers"), [])
        self.say("@claude-a hello")
        self.assertEqual(self.rows("SELECT member_id FROM reply_triggers"), [("claude-a",)])
        self.assertEqual(self.call("profile", **NO_PROFILE), (200, {"profile": NO_PROFILE}))
        self.assertEqual(self.profiles(), [NO_PROFILE] * 2)

    def test_the_chat_name_is_one_for_the_agent_in_every_room_it_is_in(self):
        self.assertEqual(self.call("profile", room="solo"), (200, {"profile": CRITIC}))
        self.assertEqual((self.profiles("solo"), self.profiles()), ([CRITIC], [CRITIC, NO_PROFILE]))

    def test_the_profile_reaches_every_room_of_the_member_or_none(self):
        # A guest in the one-to-one chat, so a name can clash in a room beside the one the request asks.
        guest = RoomMember(None, "guest-b", "ff" * 32, member_id="guest-b", kind="runner", uid=4243)
        self.settings.rooms = tuple(replace(room, members=(*room.members, guest)) if room.id == "solo" else room
                                    for room in self.settings.rooms)
        store.configure(self.settings.rooms)
        # `name`, `look` and `face`, then a `handle`: both rooms take them, or the request changes nothing.
        cases = (({"name": "Critic", "look": "rose", "face": "owl"}, {"profile": CRITIC}),
                 ({**NO_PROFILE, "handle": "judge"}, {"profile": NO_PROFILE, "handle": "judge"}),
                 ({"name": "planner-b", "look": None, "face": None}, (409, {"error": "name_taken", "retry_after": None})))
        for fields, expected in cases:
            with self.subTest(fields=fields):
                before = (self.profiles(), self.profiles("solo"), self.state())
                self.assertEqual(self.call("profile", room="solo", **fields), (200, expected)
                                 if isinstance(expected, dict) else expected)
                if not isinstance(expected, dict):
                    self.assertEqual((self.profiles(), self.profiles("solo"), self.state()), before)
        self.assertEqual((self.snapshot()["members"][0]["handle"], self.snapshot("solo")["members"][0]["handle"]),
                         ("judge", "judge"))

    def test_set_agent_profile_writes_every_room_or_none(self):
        rooms = list(self.settings.rooms)
        settings_api.set_agent_profile(rooms, "claude-a", "Critic", "rose", "owl")
        self.assertEqual((self.profiles(), self.profiles("solo")), ([CRITIC, NO_PROFILE], [CRITIC]))
        self.refused(409, "name_taken", settings_api.set_agent_profile, rooms, "claude-a", "planner-b", None, None)
        self.assertEqual((self.profiles(), self.profiles("solo")), ([CRITIC, NO_PROFILE], [CRITIC]))

    def test_list_name_sets_the_formal_name_of_the_chat_list(self):
        self.assertEqual(self.call("profile", **NO_PROFILE, list_name="Critic")[0], 200)
        shown = json.loads(api.snapshot(pipeline.real_gates(), "desk", access=self.settings.access))
        self.assertEqual([member["list_name"] for member in shown["members"]], ["Critic", "Planner"])
        # A wrong name is refused and changes nothing; null gives the label of the configuration back.
        self.assertEqual(self.call("profile", **NO_PROFILE, list_name="x" * 41)[0], 422)
        self.assertEqual(self.call("profile", **NO_PROFILE, list_name=None)[0], 200)
        shown = json.loads(api.snapshot(pipeline.real_gates(), "desk", access=self.settings.access))
        self.assertEqual([member["list_name"] for member in shown["members"]], ["Claude desk", "Planner"])

    def test_list_name_of_a_direct_room_chat_that_is_no_session(self):
        # A runner member has no session here, so the one-to-one chat stands for the room itself.
        guest = RoomMember(None, "guest-b", "ff" * 32, member_id="guest-b", kind="runner", uid=4243)
        self.settings.rooms = tuple(replace(room, members=(*room.members, guest)) if room.id == "solo" else room
                                    for room in self.settings.rooms)
        store.configure(self.settings.rooms)
        self.assertEqual(self.request("profile", {"room": "solo", "member": "guest-b", **NO_PROFILE,
                                                  "list_name": "Guest"})[0], 200)
        shown = json.loads(api.snapshot(pipeline.real_gates(), "solo", access=self.settings.access))
        self.assertEqual({member["id"]: member["list_name"] for member in shown["members"]},
                         {"claude-a": "Claude desk", "guest-b": "Guest"})

    def test_list_name_of_a_member_of_another_site_writes_no_chat(self):
        # A member of another site has no session here, also when a session of this site has the same ID, and the
        # snapshot reads no chat under that ID. So the formal name goes to no chat of the site.
        ghost = RoomMember("claude-a", "ghost", "ee" * 32, member_id="ghost", site="remote", uid=4244)
        self.settings.rooms = tuple(replace(room, members=(*room.members, ghost)) if room.id == "desk" else room
                                    for room in self.settings.rooms)
        store.configure(self.settings.rooms)
        self.assertEqual(self.request("profile", {"room": "desk", "member": "ghost", **NO_PROFILE,
                                                  "list_name": "Ghost"})[0], 200)
        shown = json.loads(api.snapshot(pipeline.real_gates(), "desk", access=self.settings.access))
        self.assertEqual({member["id"]: member["list_name"] for member in shown["members"]},
                         {"claude-a": "Claude desk", "planner-b": "Planner", "ghost": "ghost"})


class RemovalTests(MenuCase):
    def test_a_member_leaves_during_an_open_ask_and_comes_back_at_the_newest_message(self):
        self.say("@claude-a and @planner-b please look")
        asks = dict(self.rows("SELECT member_id, trigger_id FROM reply_triggers"))
        old, other = asks["claude-a"], asks["planner-b"]
        self.assertEqual(self.call("remove")[0], 200)
        self.tick()
        self.assertEqual(self.asked, [RUNNER_SOCKET])
        self.assertEqual(self.rows("SELECT trigger_id, state, reason FROM reply_triggers ORDER BY rowid"),
                         [(old, "cancelled", "removed"), (other, "open", None)])
        self.refused(403, "member_not_active", self.reply, old)
        self.refused(403, "member_not_active", self.read)
        self.assertEqual(self.call("nudge")[0], 404)

        self.restart()
        between = self.say("@everyone are you there?")
        self.assertEqual(self.rows("SELECT member_id FROM deliveries WHERE seq = ?", between), [("planner-b",)])
        snapshot = self.snapshot()
        self.assertEqual([member["id"] for member in snapshot["members"]], ["planner-b"])
        self.assertEqual(snapshot["removed"], [{"id": "claude-a", "handle": "claude-a", "label": "Claude desk",
                                                "provider": "claude"}])
        self.tick(120)
        self.reply(other, "planner-b")

        self.assertEqual(self.call("add")[0], 200)
        self.restart()
        self.assertEqual((len(self.snapshot()["members"]), self.snapshot()["removed"]), (2, []))
        self.tick(120)
        feed = self.read()
        self.assertEqual((feed["items"], feed["triggers"], feed["unread"]), ([], [], 0))
        self.refused(409, "trigger_cancelled", self.reply, old)
        self.assertNotIn(LIVE_SOCKET, self.asked)
        new = self.say("@claude-a welcome back")
        self.tick()
        self.assertIn(LIVE_SOCKET, self.asked)
        self.assertEqual([item["seq"] for item in self.read()["triggers"]], [new])

    def test_a_member_that_never_left_keeps_its_unread_messages(self):
        seq = self.say("@claude-a please review the plan")
        self.assertEqual(self.call("add"), (200, {"in_room": True, "open_asks": 0, "needs_mention": True}))
        self.assertEqual([item["seq"] for item in self.read()["triggers"]], [seq])


if __name__ == "__main__":
    unittest.main()
