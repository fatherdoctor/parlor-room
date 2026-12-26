"""Trophies: who gives and takes them, what is stored, and what each device gets."""

import json
import stat
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room import trophies_api
from parlor_room.access import digest
from parlor_room.settings_api import beside
from test_logout import REFUSED_ORIGIN, UNAUTHORIZED, ServedCase
from test_room_menu_api import MenuCase


class TrophyTests(ServedCase):
    def setUp(self):
        super().setUp()
        # Two more agents, as copies of the first one under other IDs.
        demo = self.settings.static_sessions["demo"]
        for name in ("basil", "juniper"):
            twin = SimpleNamespace(**vars(demo), description=lambda name=name: {
                "id": name, "label": name.title(), "provider": "fake", "send": False, "approvals": False})
            twin.id = name
            self.settings.static_sessions[name] = twin
        self.path = beside(self.access, "trophies")

    def give(self, chat="basil", kind="cup", why="Found the lost recipe book.", token=None, **kwargs):
        return self.call("POST", "/api/trophies/give", token, data={"chat": chat, "kind": kind, "why": why}, **kwargs)

    def take(self, ident, token=None, **kwargs):
        return self.call("POST", "/api/trophies/take", token, data={"id": ident}, **kwargs)

    def rows(self, token=None):
        code, answer = self.call("GET", "/api/sessions", token or self.token)
        self.assertEqual(code, 200)
        return {row["id"]: row.get("trophies") for row in answer["sessions"]}

    def as_role(self, role):
        principal = self.access.principal
        return patch.object(self.access, "principal", lambda token: replace(principal(token), role=role))

    def test_a_trophy_shows_on_every_device_and_goes_away(self):
        self.assertEqual(self.rows(), {"demo": None, "basil": None, "juniper": None})
        with patch.object(trophies_api, "time", SimpleNamespace(time=lambda: 1797724800)):
            code, answer = self.give(token=self.token)
        self.assertEqual(code, 200)
        found = answer["trophies"]["basil"]
        ident = found["now"][0]["id"]
        self.assertEqual(found, {"now": [{"id": ident, "kind": "cup", "why": "Found the lost recipe book.",
                                          "at": 1797724800, "by": "Owner"}], "wins": {}})
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.give(kind="turd", why="Deleted the holiday photos.", token=self.other)
        for token in (self.token, self.other):
            self.assertEqual([one["kind"] for one in self.rows(token)["basil"]["now"]], ["turd", "cup"])
            self.assertIsNone(self.rows(token)["juniper"])
        with self.as_role("viewer"):
            self.assertEqual([one["kind"] for one in self.rows()["basil"]["now"]], ["turd", "cup"])
        code, answer = self.take(ident, self.other)
        self.assertEqual((code, [one["kind"] for one in answer["trophies"]["basil"]["now"]]), (200, ["turd"]))
        self.assertEqual(self.take(ident, self.other), (404, {"error": "unknown_trophy"}))

    def test_only_a_signed_in_owner_gives_and_takes(self):
        self.give(token=self.token)
        ident = self.rows()["basil"]["now"][0]["id"]
        before = self.path.read_bytes()
        for act in (self.give, lambda **kwargs: self.take(ident, **kwargs)):
            self.assertEqual(act(), UNAUTHORIZED)
            self.assertEqual(act(token="x" * 43), UNAUTHORIZED)
            self.assertEqual(act(token=self.token, origin="http://other.test"), REFUSED_ORIGIN)
            for role in ("viewer", "operator"):
                with self.as_role(role):
                    self.assertEqual(act(token=self.token)[0], 403)
        # Signed out while the request waits for the lock.
        with self.access.locked():
            answer = self.in_thread(lambda: self.take(ident, self.other))
            self.access.sign_out(digest(self.other))
        self.assertEqual(answer(), UNAUTHORIZED)
        self.assertEqual(self.path.read_bytes(), before)

    def test_a_weekly_trophy_moves_on_and_its_wins_are_counted(self):
        for day, chat in enumerate(("basil", "basil", "juniper")):
            with patch.object(trophies_api, "time", SimpleNamespace(time=lambda: 1000 + day)):
                self.assertEqual(self.give(chat, "star", token=self.token)[0], 200)
        rows = self.rows()
        self.assertEqual(rows["basil"], {"now": [], "wins": {"star": {"count": 2, "last": 1001}}})
        self.assertEqual(([one["kind"] for one in rows["juniper"]["now"]], rows["juniper"]["wins"]),
                         (["star"], {"star": {"count": 1, "last": 1002}}))
        # The other weekly trophy and the others stay where they are.
        self.give("basil", "bolt", token=self.token)
        self.give("juniper", "cup", token=self.token)
        self.give("basil", "cup", token=self.token)
        rows = self.rows()
        self.assertEqual([one["kind"] for one in rows["juniper"]["now"]], ["cup", "star"])
        # The one that is taken away does not go back to the holder before, and is no win.
        self.take(rows["juniper"]["now"][1]["id"], self.token)
        rows = self.rows()
        self.assertEqual(([one["kind"] for one in rows["basil"]["now"]], rows["basil"]["wins"]["star"]["count"]),
                         (["cup", "bolt"], 2))
        self.assertEqual(rows["juniper"]["wins"], {})

    def test_a_bad_request_changes_nothing(self):
        self.give(token=self.token)
        before = self.path.read_bytes()
        for change, code, error in (
                ({"chat": "gone"}, 404, "unknown_chat"), ({"chat": ["basil"]}, 404, "unknown_chat"),
                ({"kind": "crown"}, 422, "invalid_kind"), ({"kind": ["cup"]}, 422, "invalid_kind"),
                ({"why": None}, 422, "invalid_why"), ({"why": ""}, 422, "invalid_why"),
                ({"why": " "}, 422, "invalid_why"), ({"why": "two\nlines"}, 422, "invalid_why"),
                ({"why": "x" * 81}, 422, "invalid_why"), ({"why": "turned\u202earound"}, 422, "invalid_why")):
            with self.subTest(change=change):
                self.assertEqual(self.give(**change, token=self.token), (code, {"error": error}))
        with patch.object(trophies_api, "MAX_ROWS", 1):
            self.assertEqual(self.give(token=self.token), (409, {"error": "too_many"}))
        for ident in (None, ["x"], "basil"):
            self.assertEqual(self.take(ident, self.token)[0], 404)
        self.assertEqual(self.path.read_bytes(), before)

    def test_a_damaged_file_shows_no_trophy_and_is_kept(self):
        for data in (b"", b"{", b"\xff", b"[]", b"7", b'{"trophies": 7}', b'{"trophies": [7, {}, null]}',
                     b"[" * 100000):
            with self.subTest(data=data[:30]):
                self.path.write_bytes(data)
                self.assertEqual(self.rows(), {"demo": None, "basil": None, "juniper": None})
        self.assertEqual(self.give(token=self.token)[0], 200)
        self.assertEqual(beside(self.access, "trophies.failed").read_bytes(), data)
        # One bad row hides itself alone.
        good = json.loads(self.path.read_text())["trophies"]
        for key, value in (("id", 7), ("agent", ""), ("agent", 7), ("kind", ["cup"]), ("why", "<b>\n"),
                           ("at", True), ("at", -1), ("by", None), ("moved", 1)):
            with self.subTest(key=key, value=value):
                self.path.write_text(json.dumps({"trophies": [{**good[0], key: value}, *good]}))
                self.assertEqual(len(self.rows()["basil"]["now"]), 1)

    def test_the_record_names_no_agent_trophy_or_reason(self):
        self.give(token=self.token)
        self.take(self.rows()["basil"]["now"][0]["id"], self.token)
        log = self.log.getvalue()
        for action in ("trophy_give", "trophy_take"):
            self.assertIn(f'"action":"{action}","result":"accepted"', log)
        for word in ("basil", "cup", "recipe"):
            self.assertNotIn(word, log)

    def test_the_largest_file_can_be_read(self):
        row = {"id": "0" * 12, "agent": "\U0001f600" * 64, "kind": "broom", "why": "\U0001f600" * 80, "at": 2 ** 40 - 1,
               "by": "x" * 64, "moved": False}
        trophies_api.write(self.access, [row] * trophies_api.MAX_ROWS, True)
        self.assertEqual(trophies_api.stored(self.access), ([row] * trophies_api.MAX_ROWS, True))


class RoomTrophyTests(MenuCase):
    def test_a_direct_room_stands_for_its_agent_and_a_group_has_no_trophy(self):
        owner = SimpleNamespace(account_id=self.settings.access.accounts()["accounts"][0]["id"])
        body = {"chat": "solo", "kind": "owl", "why": "Kept watch."}
        found = trophies_api.give(SimpleNamespace(settings=self.settings, device=owner, body=body))["trophies"]
        self.assertEqual({chat: [one["kind"] for one in row["now"]] for chat, row in found.items()},
                         {"claude-a": ["owl"], "solo": ["owl"]})
        self.refused(422, "invalid_agent", trophies_api.give,
                     SimpleNamespace(settings=self.settings, device=owner, body={**body, "chat": "desk"}))
