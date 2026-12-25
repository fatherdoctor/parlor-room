"""The settings of the page: who can change them, what is stored, and what every device gets."""

import http.client
import json
import stat
from dataclasses import replace
from unittest.mock import patch

from parlor_room import settings_api
from parlor_room.settings_api import beside
from test_logout import REFUSED_ORIGIN, UNAUTHORIZED, ServedCase
from test_room_menu_api import MenuCase as RoomCase
from test_room_menu_api import ORIGIN


class ColorTests(ServedCase):
    def color(self, value, token=None, **kwargs):
        return self.call("POST", "/api/settings/color", token, data={"color": value}, **kwargs)

    def site(self, token):
        code, answer = self.call("GET", "/api/sessions", token)
        self.assertEqual(code, 200)
        return answer["site"]

    def test_a_choice_shows_on_every_device_and_goes_back(self):
        self.assertNotIn("color", self.site(self.token))
        for value in ("warm", "#ffe100", "lime"):
            self.assertEqual(self.color(value, self.token), (200, {"color": value}))
            self.assertEqual(self.site(self.token)["color"], value)
            self.assertEqual(self.site(self.other)["color"], value)
        self.assertEqual(stat.S_IMODE(beside(self.access, "color").stat().st_mode), 0o600)
        self.assertEqual(self.color(None, self.other), (200, {"color": None}))
        self.assertNotIn("color", self.site(self.token))
        self.assertIn('"action":"set_color"', self.log.getvalue())

    def test_only_a_signed_in_device_changes_it(self):
        self.color("warm", self.token)
        self.assertEqual(self.color("lime"), UNAUTHORIZED)
        self.assertEqual(self.color("lime", "x" * 43), UNAUTHORIZED)
        self.assertEqual(self.color("lime", self.token, origin="http://other.test"), REFUSED_ORIGIN)
        self.call("POST", "/api/logout", self.other)
        self.assertEqual(self.color("lime", self.other), UNAUTHORIZED)
        self.assertEqual(self.site(self.token)["color"], "warm")

    def test_a_device_that_is_revoked_while_it_waits_changes_nothing(self):
        self.color("warm", self.token)
        with self.access.locked():
            answer = self.in_thread(lambda: self.color("lime", self.other))
            record = self.access.read()
            record["sessions"] = record["sessions"][:1]
            self.access.write(record)
        self.assertEqual(answer(), UNAUTHORIZED)
        self.assertEqual(self.site(self.token)["color"], "warm")

    def test_a_bad_value_is_refused_and_changes_nothing(self):
        self.color("warm", self.token)
        for value in ("blue", "pink", "", "#fff", "#FFFFFF", "#ffffff\n", "url(x)", 7, True, ["warm"], {"a": 1}):
            with self.subTest(value=value):
                self.assertEqual(self.color(value, self.token), (422, {"error": "invalid_color"}))
        self.assertEqual(self.call("POST", "/api/settings/color", self.token, data={"other": 1})[0], 422)
        self.assertEqual(self.site(self.token)["color"], "warm")

    def test_a_bad_stored_value_is_the_standard(self):
        for text in ("", "{", "[]", "7", "null", '{"color": "pink"}', '{"color": 7}', '{"color": ["warm"]}',
                     "[" * 100000, json.dumps({"color": "#ffffff" + "0" * 500})):
            with self.subTest(text=text[:20]):
                beside(self.access, "color").write_text(text)
                self.assertNotIn("color", self.site(self.token))
        beside(self.access, "color").write_bytes(b"\xff\xfe")
        self.assertNotIn("color", self.site(self.token))



STANDARD = {"name": None, "look": None, "face": None}


class ChatTests(ServedCase):
    """The name and the icon of an agent that is in no room."""

    def give(self, token=None, chat="demo", origin=None, **values):
        return self.call("POST", "/api/settings/chat", token, data={"chat": chat, **STANDARD, **values},
                         **({"origin": origin} if origin else {}))

    def row(self, token):
        return self.call("GET", "/api/sessions", token)[1]["sessions"][0]

    def test_a_name_shows_on_every_device_and_goes_back(self):
        before = self.row(self.token)
        self.assertNotIn("given", before)
        given = {"name": "Night desk", "look": "rose", "face": "owl"}
        self.assertEqual(self.give(self.token, **given), (200, {"chat": "demo", "agent": "demo", "given": given}))
        for token in (self.token, self.other):
            # The label of the configuration is untouched.
            self.assertEqual(self.row(token), {**before, "given": given})
        self.assertEqual(stat.S_IMODE(beside(self.access, "chats").stat().st_mode), 0o600)
        self.assertEqual(self.give(self.other)[0], 200)
        self.assertEqual(self.row(self.token), before)
        self.assertIn('"action":"set_chat"', self.log.getvalue())
        self.assertNotIn("Night desk", self.log.getvalue())

    def test_only_a_signed_in_device_changes_it(self):
        self.give(self.token, name="Night desk")
        self.assertEqual(self.give(name="Other"), UNAUTHORIZED)
        self.assertEqual(self.give(self.token, name="Other", origin="http://other.test"), REFUSED_ORIGIN)
        with self.access.locked():
            answer = self.in_thread(lambda: self.give(self.other, name="Other"))
            record = self.access.read()
            record["sessions"] = record["sessions"][:1]
            self.access.write(record)
        self.assertEqual(answer(), UNAUTHORIZED)
        self.assertEqual(self.row(self.token)["given"], {"name": "Night desk"})

    def test_a_bad_value_is_refused_and_changes_nothing(self):
        self.give(self.token, name="Night desk")
        for field, values in {"name": ("", " a", "a\nb", "x" * 41, 7, ["a"], "a\u202eb"),
                              "look": ("pink", "", 7, ["rose"]), "face": ("Owl", "../x", "", 7)}.items():
            for value in values:
                with self.subTest(field=field, value=value):
                    self.assertEqual(self.give(self.token, **{field: value}), (422, {"error": f"invalid_{field}"}))
        for chat in ("nobody", "", None, 7, ["demo"]):
            with self.subTest(chat=chat):
                self.assertEqual(self.give(self.token, chat=chat), (404, {"error": "unknown_chat"}))
        for missing in STANDARD:
            body = {"chat": "demo", **{key: None for key in STANDARD if key != missing}}
            with self.subTest(missing=missing):
                self.assertEqual(self.call("POST", "/api/settings/chat", self.token, data=body)[0], 422)
        self.assertEqual(self.row(self.token)["given"], {"name": "Night desk"})

    def test_a_bad_stored_value_falls_back(self):
        before = self.row(self.token)
        for text in ("", "{", "[]", "7", '{"demo": 7}', '{"demo": {"name": 7, "look": "pink", "face": "../x"}}',
                     '{"demo": {"name": " "}}', "[" * 100000):
            with self.subTest(text=text[:40]):
                beside(self.access, "chats").write_text(text)
                self.assertEqual(self.row(self.token), before)
        # The good values of a damaged entry stay.
        beside(self.access, "chats").write_text('{"demo": {"name": "Night desk", "look": "pink"}, "gone": {"face": "owl"}}')
        self.assertEqual(self.row(self.token)["given"], {"name": "Night desk"})
        # An agent that is not linked now keeps its choice through a change of another one.
        self.give(self.token, name="Day desk")
        self.assertEqual(json.loads(beside(self.access, "chats").read_text()),
                         {"gone": {"face": "owl"}, "demo": {"name": "Day desk"}})


class RoomChatTests(RoomCase):
    """An agent that is in rooms has one icon there and in the list, and two names."""

    def give(self, chat, **values):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            connection.request("POST", "/api/settings/chat", json.dumps({"chat": chat, **STANDARD, **values}), {
                "Host": "parlor-room.test", "Origin": ORIGIN, "Content-Type": "application/json",
                "Cookie": f"parlor_room_operator={self.token}"})
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def rows(self):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            connection.request("GET", "/api/sessions", headers={
                "Host": "parlor-room.test", "Cookie": f"parlor_room_operator={self.token}"})
            return {row["id"]: row for row in json.loads(connection.getresponse().read())["sessions"]}
        finally:
            connection.close()

    def shown(self, room_id="desk"):
        return {member["id"]: member["profile"] for member in self.snapshot(room_id)["members"]}

    def test_the_icon_is_the_one_of_the_room_and_the_names_stay_two(self):
        self.assertEqual(self.call("profile", name="Critic", look="rose", face="owl")[0], 200)
        self.assertEqual(self.rows()["desk"]["members"][0],
                         {"id": "claude-a", "session": "claude-a", "look": "rose", "face": "owl"})
        self.assertEqual(self.rows()["claude-a"]["given"], {"look": "rose", "face": "owl"})
        status, answer = self.give("claude-a", name="Day desk", look="teal", face="frog")
        self.assertEqual((status, answer), (200, {"chat": "claude-a", "agent": "claude-a",
                                                  "given": {"name": "Day desk", "look": "teal", "face": "frog"}}))
        self.assertEqual(self.shown()["claude-a"], {"name": "Critic", "look": "teal", "face": "frog"})
        self.assertEqual(self.shown("solo")["claude-a"], {"name": None, "look": "teal", "face": "frog"})
        rows = self.rows()
        self.assertEqual((rows["claude-a"]["label"], rows["claude-a"]["given"]),
                         ("Claude desk", {"name": "Day desk", "look": "teal", "face": "frog"}))
        # A new name in the room leaves the one of the list; standard removes only the icon from the file.
        self.assertEqual(self.call("profile", name="Judge", look=None, face=None)[0], 200)
        self.assertEqual(self.rows()["claude-a"]["given"], {"name": "Day desk"})

    def test_a_direct_room_stands_for_its_member_and_a_group_room_for_nobody(self):
        self.assertEqual(self.give("solo", name="Night shift", face="owl")[0], 200)
        rows = self.rows()
        self.assertEqual((rows["solo"]["label"], rows["solo"]["given"]), ("Solo", {"name": "Night shift"}))
        self.assertEqual(rows["claude-a"]["given"], {"face": "owl"})
        self.assertEqual(self.shown()["claude-a"]["face"], "owl")
        self.assertEqual(self.give("desk", name="Hall"), (422, {"error": "invalid_name"}))

    def test_a_group_room_takes_a_picture_and_nothing_else(self):
        before = self.rows()
        self.assertEqual(self.give("desk", face="lamp"), (200, {"chat": "desk", "agent": None, "given": {"face": "lamp"}}))
        refused = {"a name": ({"name": "Hall"}, 422, "invalid_name"),
                   "a name with a picture": ({"name": "Hall", "face": "table"}, 422, "invalid_name"),
                   "a color": ({"look": "rose", "face": "table"}, 422, "invalid_look"),
                   "a path": ({"face": "../x"}, 422, "invalid_face"),
                   "an unknown room": ({"chat": "attic", "face": "table"}, 404, "unknown_chat")}
        for name, (values, code, error) in refused.items():
            with self.subTest(name):
                self.assertEqual(self.give(**{"chat": "desk", **values}), (code, {"error": error}))
        principal = self.settings.access.principal
        with patch.object(self.settings.access, "principal", lambda token: replace(principal(token), role="viewer")):
            self.assertEqual(self.give("desk", face="table")[0], 403, "a viewer")
            self.assertEqual(self.rows()["desk"]["given"], {"face": "lamp"}, "a viewer sees the picture")
        self.token = self.settings.access.redeem(self.settings.access.issue())
        self.assertEqual(self.rows(), {**before, "desk": {**before["desk"], "given": {"face": "lamp"}}}, "another device")
        self.assertEqual(self.give("desk"), (200, {"chat": "desk", "agent": None, "given": {}}))
        self.assertEqual(self.rows(), before)

    def test_the_picture_goes_with_its_room(self):
        for chat in ("desk", "claude-a"):
            self.assertEqual(self.give(chat, **({"face": "lamp"} if chat == "desk" else {"name": "Day desk"}))[0], 200)
        with patch.object(settings_api, "is_deleted", lambda settings, chat: chat == "desk"):
            self.rows()
        self.assertEqual(json.loads(beside(self.settings.access, "chats").read_text()), {"claude-a": {"name": "Day desk"}})

    def test_a_removed_member_is_an_agent_outside_the_room(self):
        self.settings.rooms = self.settings.rooms[:1]
        self.assertEqual(self.call("remove")[0], 200)
        self.assertEqual(self.give("claude-a", face="owl")[1]["given"], {"face": "owl"})
        self.assertEqual([member["id"] for member in self.rows()["desk"]["members"]], ["planner-b"])

    def test_a_room_that_cannot_be_read_leaves_the_list(self):
        self.assertIn("members", self.rows()["desk"])
        (self.folder / "rooms" / "desk.sqlite3").write_bytes(b"no database")
        rows = self.rows()
        self.assertNotIn("members", rows["desk"])
        self.assertEqual(rows["claude-a"]["label"], "Claude desk")
        # Where its icon belongs is not known now, so nothing is stored in the wrong place.
        self.assertEqual(self.give("claude-a", name="Day desk", face="owl")[0], 503)
        self.assertNotIn("given", self.rows()["claude-a"])
