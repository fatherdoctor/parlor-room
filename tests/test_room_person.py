"""How the person is shown in the rooms: who can change it, what is stored, and what every device gets."""

import http.client
import json
import stat
from unittest.mock import patch

from parlor_room.person import person_path
from parlor_room.routes import Device

from test_room_menu_api import CRITIC, NO_PROFILE, MenuCase

ME = {"name": "Captain", "look": "green", "face": "bear"}


class PersonTests(MenuCase):
    def put(self, values, **kwargs):
        return self.request("person", values, **kwargs)

    def shown(self, token=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        self.addCleanup(connection.close)
        connection.request("GET", "/api/sessions", headers={
            "Host": "parlor-room.test", "Cookie": f"parlor_room_operator={token or self.token}"})
        return json.loads(connection.getresponse().read())["site"].get("person")

    def test_a_choice_shows_on_every_device_and_goes_back(self):
        other = self.settings.access.redeem(self.settings.access.issue())
        self.assertIsNone(self.shown())
        self.assertEqual(self.put(ME), (200, {"person": ME}))
        self.assertEqual((self.shown(), self.shown(other)), (ME, ME))
        self.assertEqual(stat.S_IMODE(person_path(self.settings.access).stat().st_mode), 0o600)
        self.assertIn('"action":"room_person"', self.log.getvalue())
        self.assertNotIn("Captain", self.log.getvalue())
        self.assertEqual(self.put(NO_PROFILE, token=other), (200, {"person": NO_PROFILE}))
        self.assertIsNone(self.shown())

    def test_no_agent_gets_the_name(self):
        self.put(ME)
        self.say("@claude-a please review the plan")
        self.assertNotIn("Captain", json.dumps(self.read()))

    def test_only_the_signed_in_person_changes_it(self):
        self.put(ME)
        changed = {**ME, "face": "cat"}
        self.assertEqual(self.put(changed, token="x" * 43)[0], 401)
        self.assertEqual(self.put(changed, origin="http://other.example.org")[0], 403)
        with patch.object(Device, "allowed", return_value=False):
            self.assertEqual(self.put(changed)[0], 401)
        self.assertEqual(self.shown(), ME)

    def test_a_refusal_names_its_field_and_changes_nothing(self):
        self.put(ME)
        for error, values in [
                *(("invalid_name", {"name": name}) for name in ("", " x", "x" * 41, "You", "@everyone", "a\u202eb", 7)),
                *(("invalid_look", {"look": look}) for look in ("pink", 7, ["teal"])),
                *(("invalid_face", {"face": face}) for face in ("Owl", "x", "../owl", 7))]:
            with self.subTest(values=values):
                code, answer = self.put({**ME, **values})
                self.assertEqual((code, answer["error"]), (422, error))
        for key in ME:
            with self.subTest(missing=key):
                self.assertEqual(self.put({k: v for k, v in ME.items() if k != key})[0], 422)
        self.assertEqual(self.shown(), ME)

    def test_the_person_and_a_member_never_have_one_name(self):
        self.assertEqual(self.call("profile"), (200, {"profile": CRITIC}))
        for name in ("critic", "@Planner", "claude-a"):
            with self.subTest(name=name):
                self.assertEqual(self.put({**ME, "name": name})[1]["error"], "name_taken")
        self.assertEqual(self.put(ME)[0], 200)
        self.assertEqual(self.call("profile", member="planner-b", name="CAPTAIN")[1]["error"], "name_taken")

    def test_a_bad_stored_value_is_the_standard(self):
        self.put(ME)
        path = person_path(self.settings.access)
        for text in ("", "{", "[]", "7", "null", "[" * 100000, '{"name": "You", "look": "pink", "face": 7}'):
            with self.subTest(text=text[:20]):
                path.write_text(text)
                self.assertIsNone(self.shown())
        path.write_bytes(b"\xff\xfe")
        self.assertIsNone(self.shown())
        path.write_text(json.dumps({**ME, "look": "pink"}))
        self.assertEqual(self.shown(), {**ME, "look": None}, "the other two still count")
