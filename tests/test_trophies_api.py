"""Trophies: who gives and takes them, what is stored, and what each device gets."""

import json
import secrets
import stat
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import ANY, patch

from parlor_room import trophies_api
from parlor_room.access import digest
from parlor_room.settings_api import beside
from test_logout import REFUSED_ORIGIN, UNAUTHORIZED, ServedCase
from test_room_menu_api import MenuCase


GIVEN = (200, {"ok": True})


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

    def give(self, chat="basil", kind="cup", why="Found the lost recipe book.", token=None, ident=None, **kwargs):
        data = {"chat": chat, "kind": kind, "why": why, "id": ident or secrets.token_hex(16)}
        return self.call("POST", "/api/trophies/give", token, data=data, **kwargs)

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
            self.assertEqual(self.give(token=self.token), GIVEN)
        found = self.rows()["basil"]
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
        self.assertEqual(self.take(ident, self.other), GIVEN)
        self.assertEqual([one["kind"] for one in self.rows()["basil"]["now"]], ["turd"])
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
                ({"why": "x" * 81}, 422, "invalid_why"), ({"why": "turned\u202earound"}, 422, "invalid_why"),
                ({"why": "\U0001f600" * 41}, 422, "invalid_why"), ({"ident": "basil"}, 422, "invalid_id"),
                ({"ident": ["x"]}, 422, "invalid_id")):
            with self.subTest(change=change):
                self.assertEqual(self.give(**change, token=self.token), (code, {"error": error}))
        for ident in (None, ["x"], "basil"):
            self.assertEqual(self.take(ident, self.token)[0], 404)
        self.assertEqual(self.path.read_bytes(), before)

    def test_a_row_that_could_not_be_read_again_is_not_written(self):
        self.give(token=self.token)
        before = self.path.read_bytes()
        with patch.object(trophies_api, "agent_of", lambda *_: "x" * (trophies_api.MAX_SESSION_ID + 1)):
            self.assertEqual(self.give(token=self.token), (422, {"error": "invalid_trophy"}))
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(len(self.rows()["basil"]["now"]), 1)

    def test_a_direct_room_without_a_member_does_not_break_the_list(self):
        self.give(token=self.token)
        with patch.object(trophies_api, "open_rooms", lambda _: [SimpleNamespace(id="r1", form="direct", members=())]):
            self.assertEqual(len(self.rows()["basil"]["now"]), 1)

    def test_a_repeat_after_a_lost_answer_gives_nothing_more(self):
        ident = secrets.token_hex(16)
        for kind in ("star", "star", "star"):
            self.assertEqual(self.give(kind=kind, token=self.token, ident=ident), GIVEN)
        self.assertEqual((len(self.rows()["basil"]["now"]), self.rows()["basil"]["wins"]["star"]["count"]), (1, 1))
        # The same ID for another trophy is no repeat, and is not answered as one.
        for change in ({"chat": "juniper"}, {"kind": "cup"}, {"why": "Another line."}):
            with self.subTest(change=change):
                self.assertEqual(self.give(**{"kind": "star", **change}, token=self.token, ident=ident),
                                 (409, {"error": "already_given"}))
        # Also after it moved on, and after it was taken away.
        self.give("juniper", "star", token=self.token)
        self.assertEqual(self.give(kind="star", token=self.token, ident=ident), GIVEN)
        self.assertEqual([one["kind"] for one in self.rows()["juniper"]["now"]], ["star"])
        gone = self.rows()["juniper"]["now"][0]["id"]
        self.take(gone, self.token)
        self.assertEqual(self.give("juniper", "star", token=self.token, ident=gone), (404, {"error": "unknown_trophy"}))
        # However many were taken away since.
        rows, taken, whole = trophies_api.stored(self.access)
        trophies_api.write(self.access, rows, taken + [f"{index:032x}" for index in range(500)], whole)
        self.assertEqual(self.give("juniper", "star", token=self.token, ident=gone), (404, {"error": "unknown_trophy"}))
        # The same trophy for the same reason, given twice on purpose.
        for _ in range(2):
            self.give("juniper", token=self.token)
        self.assertEqual([one["kind"] for one in self.rows()["juniper"]["now"]], ["cup", "cup"])

    def test_a_take_of_a_trophy_that_moved_on_keeps_the_win(self):
        for order, answer, left in ((("give", "take"), (409, {"error": "trophy_moved"}), 1),
                                    (("take", "give"), GIVEN, 0)):
            with self.subTest(order=order):
                self.path.unlink(missing_ok=True)
                self.give(kind="star", token=self.token)
                ident = self.rows()["basil"]["now"][0]["id"]
                acts = {"give": lambda: self.give("juniper", "star", token=self.other),
                        "take": lambda ident=ident: self.take(ident, self.token)}
                self.assertEqual({act: acts[act]() for act in order}, {"give": GIVEN, "take": answer})
                rows = self.rows()
                self.assertEqual([one["kind"] for one in rows["juniper"]["now"]], ["star"])
                self.assertEqual(rows["basil"], {"now": [], "wins": {"star": {"count": 1, "last": ANY}}} if left else None)

    def test_a_file_with_any_damage_shows_no_trophy_and_is_kept(self):
        self.give(kind="star", token=self.token)
        [good] = json.loads(self.path.read_text())["trophies"]
        other = {**good, "id": "0" * 32}
        bad_rows = [{**good, key: value} for key, value in (
            ("id", 7), ("id", "0" * 12), ("agent", ""), ("agent", 7), ("agent", ["basil"]), ("agent", {"basil": 1}),
            ("kind", ["star"]), ("kind", "crown"), ("why", "<b>\n"), ("why", ["x"]), ("at", True), ("at", -1), ("by", None),
            ("by", ["x"]), ("moved", 1), ("more", 1))]
        whole = {"trophies": [good], "taken": []}
        texts = ["", "{", "[]", "7", "[" * 100000, "{}", '{"trophies": 7, "taken": []}',
                 *(json.dumps({**whole, "trophies": rows}) for rows in (
                     *([other | {"moved": True}, row] for row in bad_rows), [good, None],
                     [good, {**good, "moved": True}], [good, other], [{**good, "kind": "cup", "moved": True}])),
                 *(json.dumps({**whole, "taken": taken}) for taken in (7, [7], [good["id"]]))]
        # A key that comes twice, which the parser would hide: at the top, in a row, and written in another way.
        text = json.dumps(whole)
        texts += [text.replace("{", '{"trophies": "damaged", ', 1), text.replace("{", '{"taken": [], ', 1),
                  *(text.replace('{"id"', f'{{{key}: "cup", "id"') for key in ('"kind"', '"\\u006bind"', '"id"'))]
        for data in (b"\xff", *(text.encode() for text in texts)):
            with self.subTest(data=data[:300]):
                self.path.write_bytes(data)
                self.assertEqual(self.rows(), {"demo": None, "basil": None, "juniper": None})
        # Two damaged files after each other: both are kept.
        damaged = [b"first", b"second", texts[-5].encode(), texts[-3].encode()]
        for data in damaged:
            self.path.write_bytes(data)
            self.assertEqual(self.give(token=self.token), GIVEN)
            self.assertEqual(len(self.rows()["basil"]["now"]), 1)
        kept = sorted(self.folder.glob(f"{self.path.name}.failed-*"))
        self.assertEqual([path.read_bytes() for path in kept], damaged)

    def test_a_file_that_cannot_be_read_now_is_not_replaced(self):
        self.give(token=self.token)
        before = self.path.read_bytes()
        with patch.object(trophies_api, "open", side_effect=OSError("Too many open files"), create=True):
            self.assertIsNone(self.rows()["basil"])
            self.assertEqual(self.give(token=self.token)[0], 503)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(len(self.rows()["basil"]["now"]), 1)

    def test_a_long_history_stops_no_trophy_and_a_full_file_stays_readable(self):
        row = {"agent": "basil", "kind": "star", "why": "\U0001f600" * 40, "at": 1000, "by": "x", "moved": True}
        rows = [{**row, "id": f"{index:032x}"} for index in range(2500)]
        trophies_api.write(self.access, rows, [], True)
        self.assertEqual(self.give(kind="star", token=self.token), GIVEN)
        self.assertEqual(self.rows()["basil"]["wins"]["star"]["count"], 2501)
        before = self.path.read_bytes()
        with patch.object(trophies_api, "MAX_FILE", len(before)):
            self.assertEqual(self.give(token=self.token), (409, {"error": "too_many"}))
            self.assertEqual(self.path.read_bytes(), before)
            self.assertEqual(self.rows()["basil"]["wins"]["star"]["count"], 2501)
            # The ID that stays is shorter than the row that goes, so taking away always fits.
            self.assertEqual(self.take(self.rows()["basil"]["now"][0]["id"], self.token), GIVEN)
            self.assertEqual(self.rows()["basil"]["wins"]["star"]["count"], 2500)

    def test_the_record_names_no_agent_trophy_or_reason(self):
        self.give(token=self.token)
        self.take(self.rows()["basil"]["now"][0]["id"], self.token)
        log = self.log.getvalue()
        for action in ("trophy_give", "trophy_take"):
            self.assertIn(f'"action":"{action}","result":"accepted"', log)
        for word in ("basil", "cup", "recipe"):
            self.assertNotIn(word, log)


class RoomTrophyTests(MenuCase):
    def test_a_direct_room_stands_for_its_agent_and_a_group_has_no_trophy(self):
        owner = SimpleNamespace(account_id=self.settings.access.accounts()["accounts"][0]["id"])
        body = {"chat": "solo", "kind": "owl", "why": "Kept watch.", "id": "0" * 32}
        trophies_api.give(SimpleNamespace(settings=self.settings, device=owner, body=body))
        found = trophies_api.shown(self.settings)
        self.assertEqual({chat: [one["kind"] for one in row["now"]] for chat, row in found.items()},
                         {"claude-a": ["owl"], "solo": ["owl"]})
        self.refused(422, "invalid_agent", trophies_api.give,
                     SimpleNamespace(settings=self.settings, device=owner, body={**body, "chat": "desk"}))
