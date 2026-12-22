"""The color setting: who can change it, what is stored, and what every device gets."""

import json
import stat

from parlor_room.settings_api import color_path
from test_logout import REFUSED_ORIGIN, UNAUTHORIZED, ServedCase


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
        self.assertEqual(stat.S_IMODE(color_path(self.access).stat().st_mode), 0o600)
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
                color_path(self.access).write_text(text)
                self.assertNotIn("color", self.site(self.token))
        color_path(self.access).write_bytes(b"\xff\xfe")
        self.assertNotIn("color", self.site(self.token))

