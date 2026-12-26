"""The settings of the page: who can change them, what is stored, and what every device gets.

`python3 tests/test_settings_api.py --serve` runs a site with no agent for tests/test_first_name.js."""

import http.client
import json
import sqlite3
import stat
import sys
import unittest
from contextlib import closing
from copy import copy
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room import link_health, sessions, sessions_api, settings_api, transcript
from parlor_room.access import COOKIE, digest
from parlor_room.routes import Device
from parlor_room.room import api, members, pipeline, store
from parlor_room.settings_api import beside
from parlor_room.site_config import MAX_LINK_LABEL, MAX_LINK_URL, SiteLink
from test_agent_tokens import TapCase
from test_logout import REFUSED_ORIGIN, UNAUTHORIZED, ServedCase
from test_room_catalog import row_of
from test_room_menu_api import MenuCase as RoomCase
from test_room_menu_api import ORIGIN
from test_rooms_api import RoutesCase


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
            self.access.sign_out(digest(self.other))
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



class LinkTests(ServedCase):
    handbook = {"label": "Handbook", "url": "https://handbook.example.com/"}
    builds = {"label": "Builds", "url": "http://builds.example.com/"}

    def save(self, body, token=None):
        return self.call("POST", "/api/settings/links", token, data=body)

    def site(self, token):
        code, answer = self.call("GET", "/api/sessions", token)
        self.assertEqual(code, 200)
        return answer["site"]

    def test_links_show_in_order_on_every_device_beside_the_configuration(self):
        configured = {"label": "Help", "url": "https://help.example.com/"}
        site = replace(self.settings.site, links=(SiteLink(**configured),))
        with patch.object(self.settings, "site", site):
            before = self.site(self.token)
            self.assertEqual(before["links"], [configured])
            self.assertNotIn("quickLinks", before)
            base = []
            for links in ([self.handbook, self.builds], [self.builds, self.handbook], []):
                body = {"links": links}
                self.assertEqual(self.save({"base": base, **body}, self.token), (200, body))
                base = links
                for token in (self.token, self.other):
                    expected = {**before, "quickLinks": links} if links else before
                    self.assertEqual(self.site(token), expected)
                self.assertEqual(json.loads(beside(self.access, "links").read_text()), body)
            self.assertEqual(stat.S_IMODE(beside(self.access, "links").stat().st_mode), 0o600)
            log = self.log.getvalue()
            self.assertIn('"action":"set_links"', log)
            for link in (self.handbook, self.builds):
                self.assertNotIn(link["label"], log)
                self.assertNotIn(link["url"], log)

    def test_an_old_list_cannot_replace_another_devices_changes(self):
        original = [self.handbook, self.builds]
        extra = {"label": "News", "url": "https://news.example.com/"}
        changed = {**self.handbook, "url": "https://new.example.com/"}
        self.assertEqual(self.save({"base": [], "links": original}, self.token)[0], 200)
        for first, second in (
            ([*original, extra], [self.builds, self.handbook]),
            ([self.builds], [*original, extra]),
            ([changed, self.builds], [self.handbook]),
            ([self.builds, self.handbook], [*original, extra]),
            ([], [*original, extra]),
        ):
            with self.subTest(first=first, second=second):
                base = self.site(self.token)["quickLinks"]
                stale = self.site(self.other)["quickLinks"]
                self.assertEqual(self.save({"base": base, "links": first}, self.token)[0], 200)
                self.assertEqual(self.save({"base": stale, "links": second}, self.other),
                                 (409, {"error": "links_changed"}))
                latest = self.site(self.other).get("quickLinks", [])
                self.assertEqual(latest, first)
                self.assertEqual(self.save({"base": latest, "links": original}, self.other)[0], 200)

    def test_a_missing_or_bad_base_cannot_replace_links(self):
        self.assertEqual(self.save({"base": [], "links": [self.handbook]}, self.token)[0], 200)
        for body in ({"links": []}, {"base": None, "links": []}, {"base": [{}], "links": []}):
            with self.subTest(body=body):
                self.assertEqual(self.save(body, self.other), (422, {"error": "invalid_links"}))
                self.assertEqual(self.site(self.token)["quickLinks"], [self.handbook])

    def test_only_a_signed_in_owner_changes_links(self):
        body = {"base": [], "links": [self.handbook]}
        self.assertEqual(self.save(body), UNAUTHORIZED)
        self.assertEqual(self.save(body, "x" * 43), UNAUTHORIZED)
        principal = self.access.principal
        for role in ("viewer", "operator"):
            with self.subTest(role=role), patch.object(
                self.access, "principal", lambda token: replace(principal(token), role=role)
            ):
                self.assertEqual(self.save(body, self.token)[0], 403)
        self.assertFalse(beside(self.access, "links").exists())

    def test_a_device_revoked_while_waiting_changes_nothing(self):
        self.save({"base": [], "links": [self.handbook]}, self.token)
        with patch.object(Device, "allowed", return_value=False):
            self.assertEqual(self.save({"base": [self.handbook], "links": []}, self.other), UNAUTHORIZED)
        self.assertEqual(self.site(self.token)["quickLinks"], [self.handbook])

    def test_bad_lists_change_nothing(self):
        self.save({"base": [], "links": [self.handbook]}, self.token)
        url_values = ("javascript:alert(1)", "data:text/plain,hi", "example.com", "https://user@example.com/",
                      "https://example.com/a b", "https://example.com\\a", "https://example.com/\na",
                      "https://example.com/\u202e", "https://example.com/" + "a" * MAX_LINK_URL, 7)
        rows = [{**self.builds, "url": value} for value in url_values]
        rows += [{**self.builds, "label": "x" * (MAX_LINK_LABEL + 1)}, {**self.builds, "label": False},
                 {**self.builds, "extra": True}, "link", [], {"label": "Missing address"}]
        bodies = [{"links": [self.handbook, row]} for row in rows]
        bodies += [{"links": [self.builds] * 21}, {"links": None}, {"links": self.builds}, {"links": "links"}, {}]
        path = beside(self.access, "links")
        before = path.read_bytes(), path.stat().st_ino
        for body in bodies:
            with self.subTest(body=str(body)[:120]):
                self.assertEqual(self.save({"base": [self.handbook], **body}, self.token),
                                 (422, {"error": "invalid_links"}))
                self.assertEqual((path.read_bytes(), path.stat().st_ino), before)
        self.assertEqual(self.site(self.other)["quickLinks"], [self.handbook])

    def test_a_bad_request_or_a_bad_file_cannot_wipe_the_saved_links(self):
        broken = {"label": "Broken", "url": "javascript:alert(1)"}
        self.assertEqual(self.save({"base": [], "links": [self.handbook, self.builds]}, self.token)[0], 200)
        path = beside(self.access, "links")
        # One table for both: a save whose `links` or `base` is missing or not a list is refused with no write, and
        # a stored file with one bad link keeps its good rows for the next save.
        kept = path.read_bytes(), path.stat().st_ino
        for body in ({"base": [self.handbook, self.builds]}, {"links": [self.handbook, self.builds]}, {},
                     {"links": None, "base": [self.handbook, self.builds]},
                     {"links": self.builds, "base": [self.handbook, self.builds]},
                     {"links": "links", "base": [self.handbook, self.builds]},
                     {"links": [self.handbook, self.builds], "base": None},
                     {"links": [self.handbook, self.builds], "base": self.builds},
                     {"links": [self.handbook, self.builds], "base": 7}):
            with self.subTest(body=str(body)[:120]):
                self.assertEqual(self.save(body, self.token), (422, {"error": "invalid_links"}))
                self.assertEqual((path.read_bytes(), path.stat().st_ino), kept)
        self.assertEqual(self.site(self.other)["quickLinks"], [self.handbook, self.builds])
        # Each row: the stored file, what the page shows, the save, the answer and the file after.
        for stored, shown, body, answer, after in (
            # A bad row hides its own row alone, so a stale base cannot write over the good rows.
            ([self.handbook, broken, self.builds], [self.handbook, self.builds],
             {"base": [], "links": []}, (409, {"error": "links_changed"}), [self.handbook, broken, self.builds]),
            # The page shows the good rows, so their list is the base the next save compares against, and the
            # bad row leaves with the file it was written in.
            ([self.handbook, broken, self.builds], [self.handbook, self.builds],
             {"base": [self.handbook, self.builds], "links": [self.builds]}, (200, {"links": [self.builds]}),
             [self.builds]),
            # A file of bad rows alone shows none, and a save from an empty base repairs it.
            ([broken, broken], [], {"base": [], "links": [self.handbook]}, (200, {"links": [self.handbook]}),
             [self.handbook]),
            # A stored list beyond the limit shows no row, and the save is refused rather than writing over the
            # good rows it hides.
            ([self.handbook] * 21, [], {"base": [], "links": []}, (409, {"error": "links_changed"}),
             [self.handbook] * 21),
        ):
            with self.subTest(stored=str(stored)[:120]):
                path.write_text(json.dumps({"links": stored}) + "\n")
                self.assertEqual(self.site(self.token).get("quickLinks", []), shown)
                self.assertEqual(self.save(body, self.token), answer)
                self.assertEqual(json.loads(path.read_text()), {"links": after})

    def test_damaged_files_show_no_quick_links(self):
        # One bad link among good ones shows the good rows, as the table above checks.
        bad_lists = (None, {}, [self.handbook] * 21)
        files = [b"", b"{", b"[]", b"{}", b"\xff\xfe", b"[" * 10000]
        files.extend(json.dumps({"links": value}).encode() for value in bad_lists)
        path = beside(self.access, "links")
        for data in files:
            with self.subTest(data=data[:40]):
                path.write_bytes(data)
                self.assertNotIn("quickLinks", self.site(self.token))


STANDARD = {"name": None, "look": None, "face": None}


class HiddenTests(ServedCase):
    def hidden(self, chat, value, token=None, **kwargs):
        return self.call("POST", "/api/settings/hidden", token, data={"chat": chat, "hidden": value}, **kwargs)

    def test_permissions_validation_and_revocation_leave_the_store_unchanged(self):
        self.assertEqual(self.hidden("demo", True, self.token), (200, {"chat": "demo", "hidden": True}))
        path = beside(self.access, "hidden")
        before = path.read_bytes()
        for chat, value, expected in [("demo", 1, (422, "invalid_hidden")), ("demo", None, (422, "invalid_hidden")),
                                      ([], True, (404, "unknown_chat")), ("gone", True, (404, "unknown_chat"))]:
            with self.subTest(chat=chat, value=value):
                code, body = self.hidden(chat, value, self.token)
                self.assertEqual((code, body["error"]), expected)
                self.assertEqual(path.read_bytes(), before)
        self.assertEqual(self.hidden("demo", False), UNAUTHORIZED)
        self.assertEqual(self.hidden("demo", False, self.token, origin="http://other.test"), REFUSED_ORIGIN)
        principal = self.access.principal
        for role in ("viewer", "operator"):
            with patch.object(self.access, "principal", lambda token: replace(principal(token), role=role)):
                self.assertEqual(self.hidden("demo", False, self.token)[0], 403)
        with self.access.locked():
            answer = self.in_thread(lambda: self.hidden("demo", False, self.other))
            self.access.sign_out(digest(self.other))
        self.assertEqual(answer(), UNAUTHORIZED)
        self.assertEqual(path.read_bytes(), before)
        records = [json.loads(line) for line in self.log.getvalue().splitlines()]
        record = next(row for row in records if row.get("action") == "set_hidden" and row.get("result") == "accepted")
        self.assertNotIn("demo", json.dumps(record))
        self.assertNotIn("Demo", json.dumps(record))

    def test_filter_labels_roles_and_restore_at_saved_place(self):
        rows = self.settings.static_sessions
        for name in ("moss", "kite"):
            row = copy(rows["demo"])
            row.id, row.label = name, name.title()
            rows[name] = row
        self.call("POST", "/api/settings/chat", self.token, data={"chat": "demo", **STANDARD, "name": "Desk"})
        self.call("POST", "/api/settings/order", self.token, data={"chat": "kite", "before": "demo"})
        for name in ("moss", "demo", "moss"):
            self.assertEqual(self.hidden(name, True, self.token)[0], 200)
        self.assertEqual(settings_api.read_hidden(self.access), ["moss", "demo"])
        for role in ("owner", "operator", "viewer", "unknown", None):
            request = SimpleNamespace(settings=self.settings, query={}, device=SimpleNamespace(role=role))
            answer = sessions_api.list_sessions(request).data
            self.assertEqual([row["id"] for row in answer["sessions"]], ["kite"])
            self.assertEqual(answer["site"].get("hidden"),
                             [{"id": "moss", "label": "Moss"}, {"id": "demo", "label": "Desk"}]
                             if role == "owner" else None)
        self.assertEqual(self.call("GET", "/api/sessions", self.other)[1]["site"]["hidden"],
                         [{"id": "moss", "label": "Moss"}, {"id": "demo", "label": "Desk"}])
        request.device = None
        self.assertNotIn("hidden", sessions_api.list_sessions(request).data["site"])
        self.assertEqual(self.hidden("demo", False, self.token)[0], 200)
        self.assertEqual(self.hidden("demo", False, self.token)[0], 200)
        self.assertEqual([row["id"] for row in self.call("GET", "/api/sessions", self.token)[1]["sessions"]],
                         ["kite", "demo"])
        moss = rows.pop("moss")
        self.assertNotIn("hidden", self.call("GET", "/api/sessions", self.token)[1]["site"])
        rows["moss"] = moss
        self.assertNotIn("moss", [row["id"] for row in self.call("GET", "/api/sessions", self.token)[1]["sessions"]])
        rows.pop("moss")
        self.assertEqual(self.hidden("moss", False, self.token), (200, {"chat": "moss", "hidden": False}))
        self.assertEqual(settings_api.read_hidden(self.access), [])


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
            self.access.sign_out(digest(self.other))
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
        self.assertEqual(self.row(self.token)["given"], {"name": "Night desk"})

    def test_a_missing_field_leaves_what_was_chosen_while_null_clears_it(self):
        seeded = {"name": "Night desk", "look": "teal", "face": "owl"}
        for missing in STANDARD:
            self.assertEqual(self.give(self.token, **seeded)[0], 200)
            body = {"chat": "demo", **{key: None for key in STANDARD if key != missing}}
            with self.subTest(missing=missing):
                self.assertEqual(self.call("POST", "/api/settings/chat", self.token, data=body),
                                 (200, {"chat": "demo", "agent": "demo", "given": {missing: seeded[missing]}}))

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

    def post_chat(self, body):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            connection.request("POST", "/api/settings/chat", json.dumps(body), {
                "Host": "parlor-room.test", "Origin": ORIGIN, "Content-Type": "application/json",
                "Cookie": f"parlor_room_operator={self.token}"})
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def give(self, chat, **values):
        return self.post_chat({"chat": chat, **STANDARD, **values})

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

    def test_hidden_direct_room_and_group_refusal(self):
        request = SimpleNamespace(settings=self.settings, body={"chat": "solo", "hidden": True},
                                  device=SimpleNamespace(allowed=lambda: True))
        hide = settings_api.saving(settings_api.set_hidden)
        self.assertEqual(hide(request).data, {"chat": "solo", "hidden": True})
        path = beside(self.settings.access, "hidden")
        before = path.read_bytes()
        request.body["chat"] = "desk"
        refused = hide(request)
        self.assertEqual((refused.code, refused.data), (422, {"error": "invalid_hidden"}))
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(set(self.rows()), {"desk", "claude-a"})
        request.body = {"chat": "solo", "hidden": False}
        self.assertEqual(hide(request).code, 200)
        self.assertIn("solo", self.rows())

    def test_the_icon_is_the_one_of_the_room_and_the_names_stay_two(self):
        self.assertEqual(self.call("profile", name="Critic", look="rose", face="owl")[0], 200)
        self.assertEqual(self.rows()["desk"]["members"][0],
                         {"id": "claude-a", "session": "claude-a", "name": "Critic", "look": "rose", "face": "owl"})
        status, answer = self.give("claude-a", name="Day desk", look="teal", face="frog")
        self.assertEqual((status, answer), (200, {"chat": "claude-a", "agent": "claude-a", "given": {"name": "Day desk"}}))
        self.assertEqual(self.shown()["claude-a"], {"name": "Critic", "look": "teal", "face": "frog"})
        # One chat name over the site: the one-to-one chat holds the name of the room, not the list's.
        self.assertEqual(self.shown("solo")["claude-a"], {"name": "Critic", "look": "teal", "face": "frog"})
        rows = self.rows()
        self.assertEqual((rows["claude-a"]["label"], rows["claude-a"]["given"]), ("Claude desk", {"name": "Day desk"}))
        # A new name in the room leaves the one of the list.
        self.assertEqual(self.call("profile", name="Judge", look="teal", face="frog")[0], 200)
        self.assertEqual(self.rows()["claude-a"]["given"], {"name": "Day desk"})

    def test_room_name_writes_every_room_or_none_and_the_formal_name_streams(self):
        # The site-wide chat name writes every open room the agent is in, and a name another member takes in any of
        # them refuses all of them before the first write.
        self.assertEqual(self.give("claude-a", room_name="Critic")[0], 200)
        self.assertEqual((self.shown()["claude-a"]["name"], self.shown("solo")["claude-a"]["name"]),
                         ("Critic", "Critic"))
        self.assertEqual(self.give("claude-a", room_name="Planner"), (409, {"error": "name_taken"}))
        self.assertEqual((self.shown()["claude-a"]["name"], self.shown("solo")["claude-a"]["name"]),
                         ("Critic", "Critic"))
        # A wrong room name is refused like any other field, and a group room is no agent.
        self.assertEqual(self.give("claude-a", room_name=7), (422, {"error": "invalid_room_name"}))
        self.assertEqual(self.give("desk", room_name="Hall"), (422, {"error": "invalid_room_name"}))
        # The formal name of the chat list streams as `list_name`, so a change shows without a reload.
        self.assertEqual(self.give("claude-a", name="Day desk")[0], 200)
        shown = json.loads(api.snapshot(pipeline.real_gates(), "desk", access=self.settings.access))
        members = {member["id"]: member["list_name"] for member in shown["members"]}
        self.assertEqual(members, {"claude-a": "Day desk", "planner-b": "Planner"})
        # A name the person takes refuses like any other taken name, and changes nothing.
        self.assertEqual(self.request("person", {"name": "Keeper", "look": None, "face": None})[0], 200)
        self.assertEqual(self.give("claude-a", room_name="Keeper"), (409, {"error": "name_taken"}))
        self.assertEqual((self.shown()["claude-a"]["name"], self.shown("solo")["claude-a"]["name"]),
                         ("Critic", "Critic"))

    def test_a_direct_room_stands_for_its_member_and_a_group_room_for_nobody(self):
        self.assertEqual(self.give("solo", name="Night shift", face="owl")[0], 200)
        rows = self.rows()
        self.assertEqual((rows["solo"]["label"], rows["solo"]["given"]), ("Solo", {"name": "Night shift"}))
        self.assertNotIn("given", rows["claude-a"])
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
        self.assertEqual(self.give("claude-a", room_name="Harbor"),
                         (200, {"chat": "claude-a", "agent": "claude-a", "given": {"room_name": "Harbor"}}))
        self.assertEqual(self.rows()["claude-a"]["given"], {"room_name": "Harbor"})
        self.assertEqual(self.post_chat({"chat": "claude-a", "room_name": None}),
                         (200, {"chat": "claude-a", "agent": "claude-a", "given": {}}))
        self.assertNotIn("given", self.rows()["claude-a"])

    def test_a_partial_chat_save_keeps_the_other_names_and_face(self):
        self.assertEqual(self.give("claude-a", name="Formal Z", room_name="Beacon", look="teal", face="owl")[0], 200)
        status, answer = self.post_chat({"chat": "claude-a", "look": "rose"})
        self.assertEqual((status, answer), (200, {"chat": "claude-a", "agent": "claude-a", "given": {"name": "Formal Z"}}))
        self.assertEqual(self.rows()["claude-a"]["given"], {"name": "Formal Z"})
        for room_id in ("desk", "solo"):
            self.assertEqual(self.shown(room_id)["claude-a"], {"name": "Beacon", "look": "rose", "face": "owl"})

    def test_set_chat_updates_a_room_where_the_member_was_removed(self):
        self.assertEqual(self.give("claude-a", room_name="Old")[0], 200)
        self.assertEqual(self.call("remove")[0], 200)
        self.assertEqual(self.give("claude-a", room_name="Harbor", look="teal", face="frog")[0], 200)
        self.assertEqual(self.call("add")[0], 200)
        self.assertEqual(self.shown("desk")["claude-a"], {"name": "Harbor", "look": "teal", "face": "frog"})

    def test_clearing_a_room_profile_drops_a_saved_room_name(self):
        rooms = self.settings.rooms
        self.settings.rooms = ()
        try:
            self.assertEqual(self.give("claude-a", room_name="Harbor")[1]["given"], {"room_name": "Harbor"})
        finally:
            self.settings.rooms = rooms
        self.assertEqual(self.call("profile", name=None, look=None, face=None)[0], 200)
        self.assertNotIn("given", self.rows()["claude-a"])

    def test_a_room_that_cannot_be_read_leaves_the_list(self):
        self.assertIn("members", self.rows()["desk"])
        (self.folder / "rooms" / "desk.sqlite3").write_bytes(b"no database")
        rows = self.rows()
        self.assertNotIn("members", rows["desk"])
        self.assertEqual(rows["claude-a"]["label"], "Claude desk")
        # Where its icon belongs is not known now, so nothing is stored in the wrong place.
        self.assertEqual(self.give("claude-a", name="Day desk", face="owl")[0], 503)
        self.assertNotIn("given", self.rows()["claude-a"])


class RoomProfileTests(RoutesCase):
    blocks = (("orchard", [row_of("moss"), row_of("rivet", profile={"name": "Rivet"})]),)

    def test_partial_room_edits_keep_the_catalog_name(self):
        garden = self.made()["id"]
        for name, change in (("Moss", {"look": "rose"}), ("Moss", {"handle": "rivet-alt"}),
                             ("Rivet", {"look": "rose"})):
            with self.subTest(name=name, change=change):
                self.rooms.set_profile("rivet", name, "teal", None)
                for room_id in (garden, "orchard"):
                    self.rooms.apply_profile(room_id, "rivet")
                with store.transaction("orchard") as tx:
                    self.assertIsNone(members.Profiles.stored(tx)["rivet"]["name"])

                status, answer = self.call("/api/room/profile", {"room": "orchard", "member": "rivet", **change})
                self.assertEqual(status, 200, answer)
                snapshot = json.loads(api.snapshot(pipeline.real_gates(), garden))
                shown = next(member["profile"]["name"] for member in snapshot["members"] if member["id"] == "rivet")
                self.assertEqual((shown, self.rooms.profile_of("rivet")["name"]), (name, name))


class NameQuestionTests(TapCase):
    """The question for a chat name: once for each agent that the person allows, and answered for good."""

    SKIP = {"ask_name": False}

    def join(self, *names):
        for name in names:
            self.link(name)
            self.allow(name)

    def another_device(self):
        return self.settings.access.redeem(self.settings.access.issue())

    def asks(self, name, device=None):
        status, answer = self.call("/api/sessions", device=device)
        self.assertEqual(status, 200)
        row = next(row for row in answer["sessions"] if row["id"] == name)
        return row.get("given", {}).get("ask_name", False)

    def save(self, chat, **values):
        return self.call("/api/settings/chat", {"chat": chat, **values})

    def test_a_new_agent_is_asked_for_on_every_device_until_one_answer(self):
        other = self.another_device()
        self.join("rivet", "moss")
        for name, answer in (("rivet", self.SKIP), ("moss", {"room_name": "Gruff"})):
            with self.subTest(answer=answer):
                self.assertEqual((self.asks(name), self.asks(name, other)), (True, True))
                # A color is no name.
                status, saved = self.save(name, look="rose")
                self.assertEqual((status, saved["given"].get("ask_name"), self.asks(name)), (200, True, True))
                status, saved = self.save(name, **answer)
                self.assertEqual((status, "ask_name" in saved["given"]), (200, False))
                self.assertEqual((self.asks(name), self.asks(name, other)), (False, False))
        # For good: also without the name, and after a restart.
        self.assertEqual(self.save("moss", room_name=None)[0], 200)
        self.start()
        for name in ("rivet", "moss"):
            self.assertEqual((self.asks(name), self.asks(name, other)), (False, False), name)

    def test_an_open_question_stays_over_a_restart(self):
        self.join("rivet")
        self.assertTrue(self.asks("rivet"))
        self.start()
        self.assertTrue(self.asks("rivet"))

    def test_a_chosen_name_shows_in_each_room(self):
        self.join("rivet")
        self.assertTrue(self.asks("rivet"))
        rooms = [self.rooms.create(label, ["rivet"]).id for label in ("Garden", "Orchard")]
        self.assertEqual(self.save("rivet", room_name="Gruff", look="rose")[0], 200)
        rooms.append(self.rooms.create("Harbor", ["rivet"]).id)
        for room_id in rooms:
            shown = json.loads(api.snapshot(pipeline.real_gates(), room_id))["members"]
            self.assertEqual([(member["profile"]["name"], member["profile"]["look"]) for member in shown],
                             [("Gruff", "rose")])
        self.assertFalse(self.asks("rivet"))

    def test_an_agent_from_before_the_update_is_not_asked_for(self):
        self.join("rivet")
        self.link("kite")
        self.assertEqual(self.tap("not-now", "kite")[0], 200)
        self.assertTrue(self.asks("rivet"))
        # The files as the version before left them.
        self.stop()
        with closing(sqlite3.connect(self.folder / "catalog.sqlite")) as connection, connection:
            connection.execute("DROP TABLE agent_name_questions")
        self.start()
        self.assertFalse(self.asks("rivet"))
        # Nobody was let in before with "Not now", so that agent is new when it is allowed.
        self.allow("kite")
        self.join("moss")
        self.start()
        self.assertEqual([self.asks(name) for name in ("rivet", "kite", "moss")], [False, True, True])

    def test_only_skip_is_taken_and_it_changes_nothing_else(self):
        self.join("rivet")
        self.assertTrue(self.asks("rivet"))
        garden = self.rooms.create("Garden", ["rivet"]).id
        refused = (422, {"error": "invalid_ask_name"})
        for chat, values in (("rivet", {"ask_name": True}), ("rivet", {"ask_name": None}), ("rivet", {"ask_name": 0}),
                             ("rivet", {**self.SKIP, "name": "Night desk"}), (garden, self.SKIP)):
            with self.subTest(chat=chat, values=values):
                self.assertEqual(self.save(chat, **values), refused)
        self.assertTrue(self.asks("rivet"))
        self.assertEqual(self.save("rivet", name="Night desk")[0], 200)
        self.assertEqual(self.save("rivet", **self.SKIP),
                         (200, {"chat": "rivet", "agent": "rivet", "given": {"name": "Night desk"}}))


class NamingSite(TapCase):
    """The site of tests/test_first_name.js: the real server and its files. Only the terminal of an agent is played: it
    takes each message and answers with a pitch."""

    def answer(self, session, message, generation, message_id=None):
        reply = "Here is one.\n\n[pitch]\nname: Gruff\nlook: rose\nvoice: Dry and short."
        with open(self.room.root / f"{session.id}.jsonl", "a", encoding="utf-8") as target:
            for role, text in (("user", message), ("assistant", reply)):
                target.write(json.dumps({"type": role, "message": {"role": role, "content": text}}) + "\n")
        session.refreshed = 0
        return "confirmed"

    def serve(self):
        """Print the address and the cookies of two devices. Each line of the input is an agent that asks to join."""
        status = {"ready": True, "reason": "ready", "available": True, "generation": "a" * 32}
        answer = self.answer
        for owner, name, value in (
            (sessions.Session, "send", lambda session, *words: answer(session, *words)),
            (transcript.TranscriptAdapter, "exchange", lambda adapter, request, **limits: status),
            (link_health.Health, "round", lambda health: None),
        ):
            self.enterContext(patch.object(owner, name, value))
        host = f"127.0.0.1:{self.server.server_port}"
        self.settings.hosts = frozenset([host])
        devices = [self.device, self.settings.access.redeem(self.settings.access.issue())]
        print(json.dumps({"origin": f"http://{host}", "cookie": COOKIE, "devices": devices}), flush=True)
        for line in sys.stdin:
            name = line.strip()
            self.link(name, transcript=str(self.room.make_transcript(f"{name}.jsonl")))
            print(name, flush=True)


if __name__ == "__main__":
    if sys.argv[1:] == ["--serve"]:
        result = NamingSite("serve").run()
        for _, trace in (*result.errors, *result.failures):
            print(trace, file=sys.stderr)
        sys.exit(not result.wasSuccessful())
    unittest.main()
