"""The border settings routes of an exchange room (docs/designs/v05-exchange-room.md, section 7, task 24).

One table per promise, with the like cases together. The room is a real one in a temporary folder, and the partner
is South of `exchange_fakes.two_sites()`, which states its numbers in the `takes` of the fixture. Every site,
member and text is invented, and no test reaches further than this computer: the routes are called as `server.py`
calls them, with no socket of any kind.
"""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from parlor_room.exchange import api_settings, records
from parlor_room.exchange.api_settings import MATCH
from parlor_room.room import store
from parlor_room.site_config import RoomConfig

import exchange_fakes as fakes
from exchange_fakes import FIXTURE, ROOM


class SharedRoom(RoomConfig):
    """A room block that holds the `exchange` block of section 3.1. The configuration of this version does not read
    that block yet, so the test names it here; the store keys a room by its `id`, as it does for every room."""

    exchange = {"site_slug": "north", "operator_name": "North desk"}


class SettingsCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="exchange-settings-")
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.addCleanup(store.configure, ())
        self.room = SharedRoom(ROOM, "North and South", str(self.folder / "exchange.sqlite3"),
                               str(self.folder / "member.sock"), (), kind="shared")
        store.configure((self.room,))
        self.north, self.south = fakes.two_sites()
        for name in ("exchange_settings", "exchange_partner"):
            self.made(name)

    def tx(self):
        return store.transaction(ROOM)

    def made(self, name):
        """One table of section 3.4 as its owner makes it. `border.py` owns the settings and `roster.py` the
        partner; until then the test makes both from the record of the table."""
        table = records.TABLES[name]
        with self.tx() as tx:
            tx.execute(f"CREATE TABLE {name} ({', '.join(table.columns)},"
                       f" PRIMARY KEY ({', '.join(table.primary)}))")

    def ask(self, method, body=None, query=None):
        """One request as `server.py` gives it. The Host, the Origin, the cookie and the role are checked before a
        handler, so a handler sees the room, the body and the query only."""
        request = SimpleNamespace(settings=SimpleNamespace(rooms=(self.room,)), device=None, body=body,
                                  query={"room": [ROOM]} if query is None else query)
        return api_settings.ROUTES[method, "/api/exchange/settings"].handler(request)

    def post(self, change, revision, preview):
        return self.ask("POST", {"room": ROOM, "change": change, "revision": revision, "preview": preview})

    def numbers(self):
        """The border numbers as the read answers them."""
        return self.ask("GET").data["settings"]

    def revision(self):
        return self.ask("GET").data["revision"]

    def set(self, name, value):
        """One row of `exchange_settings` as the store holds it, without a request."""
        columns = ", ".join(records.TABLES["exchange_settings"].columns)
        with self.tx() as tx:
            tx.execute(f"INSERT OR REPLACE INTO exchange_settings ({columns}) VALUES (?, ?)", (name, value))

    def forget(self, name):
        """One row of `exchange_settings` gone, as it was before this test wrote it."""
        with self.tx() as tx:
            tx.execute("DELETE FROM exchange_settings WHERE key = ?", (name,))

    def stored(self):
        """Every row of `exchange_settings`: the numbers that are stored, and the revision."""
        columns = ", ".join(records.TABLES["exchange_settings"].columns)
        with self.tx() as tx:
            return {row["key"]: row["value"] for row in tx.execute(f"SELECT {columns} FROM exchange_settings")}

    def partner(self, takes):
        """One row of `exchange_partner` as `roster.py` writes it: what South of `two_sites()` states about this
        pairing, with the `takes` that this test gives. `None` states nothing."""
        row, table = FIXTURE["rows"]["exchange_partner"], records.TABLES["exchange_partner"]
        values = (self.south.pair, row["confirmed"], row["release"], json.dumps(row["formats"]),
                  json.dumps(row["features"]), json.dumps(takes))
        with self.tx() as tx:
            tx.execute(f"INSERT OR REPLACE INTO exchange_partner ({', '.join(table.columns)})"
                       f" VALUES ({', '.join('?' for _ in table.columns)})", values)


class ReadTests(SettingsCase):
    def test_the_read_answers_every_border_number_with_its_ceiling_and_the_revision(self):
        answer = self.ask("GET")
        self.assertEqual((answer.code, answer.data["revision"]), (200, 0))
        self.assertEqual(set(answer.data["settings"]), set(records.BORDER))
        for name, limit in records.BORDER.items():
            with self.subTest(name=name):
                self.assertEqual(answer.data["settings"][name],
                                 {"value": limit.default, "default": limit.default,
                                  "ceiling": limit.ceiling, "floor": limit.floor})
        self.set("member_per_hour", 20)
        self.assertEqual((self.revision(), self.numbers()["member_per_hour"]["value"]), (0, 20))

    def test_a_row_that_holds_no_value_of_its_limit_refuses_and_assumes_nothing(self):
        # (name, the row)
        cases = [("a number that is text", ("member_per_hour", "many")),
                 ("a number under its floor", ("late_days", 0)),
                 ("a switch that is no 0 or 1", ("paused_outside", 2)),
                 ("a revision that is no whole number", (records.SETTINGS_REVISION, None)),
                 ("a revision that is a fraction", (records.SETTINGS_REVISION, 1.5))]
        for name, (key, value) in cases:
            with self.subTest(name):
                self.set(key, value)
                # Both routes, and a write whose revision is no longer the stored one: a table that cannot be
                # read refuses first, and its numbers are no default.
                for answer in (self.ask("GET"), self.post({"member_per_hour": 20}, 7, preview=False),
                               self.post({"member_per_hour": 20}, 7, preview=True)):
                    self.assertEqual((answer.code, answer.data),
                                     (503, {"error": "exchange_unavailable", "retry_after": None}))
                if key in records.BORDER:
                    self.set(key, records.BORDER[key].default)   # the room is as it was before
                else:
                    self.forget(key)                             # and the revision row was not there

    def test_a_table_that_is_not_there_refuses_and_assumes_nothing(self):
        # As when `border.py` has not made the table yet: the room is there, and its numbers are not.
        with self.tx() as tx:
            tx.execute("DROP TABLE exchange_settings")
        for answer in (self.ask("GET"), self.post({"member_per_hour": 20}, 0, preview=False),
                       self.post({"member_per_hour": 20}, 0, preview=True)):
            self.assertEqual((answer.code, answer.data),
                             (503, {"error": "exchange_unavailable", "retry_after": None}))
        self.made("exchange_settings")
        self.assertEqual(self.revision(), 0)          # and the room reads again once the table is there


class ChangeTests(SettingsCase):
    def test_a_preview_and_the_same_body_sent_to_save_give_the_same_check(self):
        for name, value in (("member_per_hour", 20), ("partner_per_minute", 1), ("late_days", 1),
                            ("paused_outside", True), ("show_limits", False)):
            with self.subTest(name=name):
                self.set(name, records.BORDER[name].default)
                before, revision = self.stored(), self.revision()
                first = self.post({name: value}, revision, preview=True)
                self.assertEqual((first.code, first.data["preview"], first.data["revision"]), (200, True, revision))
                self.assertEqual(self.stored(), before)               # a preview writes nothing
                second = self.post({name: value}, revision, preview=False)
                self.assertEqual((second.code, second.data["preview"], second.data["revision"]),
                                 (200, False, revision + 1))
                # The same check: the same values and the same checks, and only the preview and the revision differ.
                first_check = {key: item for key, item in first.data.items() if key not in ("preview", "revision")}
                second_check = {key: item for key, item in second.data.items() if key not in ("preview", "revision")}
                self.assertEqual(first_check, second_check)
                self.assertEqual(self.numbers()[name]["value"], value)
                self.assertEqual(self.stored()[name], int(value))

    def test_a_value_outside_its_limit_is_the_same_refusal_from_a_preview_and_from_a_save(self):
        ceiling = records.BORDER["member_per_hour"].ceiling
        # (name, the change, the word of the check)
        cases = [("above the ceiling", {"member_per_hour": ceiling + 1}, "ceiling"),
                 ("below the floor", {"member_per_hour": -1}, "floor"),
                 ("a number for a switch", {"paused_outside": 1}, "kind"),
                 ("a switch for a number", {"member_per_hour": True}, "kind"),
                 ("a text where a number is", {"late_days": "seven"}, "kind"),
                 ("a name that is no border number", {"nonsense": 1}, "unknown"),
                 ("a match that is no true", {MATCH: "yes"}, "kind")]
        for name, change, word in cases:
            with self.subTest(name):
                before, revision = self.stored(), self.revision()
                found = [{"key": key, "why": word} for key in change]
                for preview in (True, False):
                    answer = self.post(change, revision, preview)
                    self.assertEqual((answer.code, answer.data),
                                     (422, {"error": "invalid_setting", "retry_after": None, "checks": found}))
                self.assertEqual(self.stored(), before)               # neither a preview nor a save wrote a row

    def test_a_body_that_is_no_change_is_refused_the_same_way(self):
        # (name, the body)
        cases = [("a change that is no object", {"room": ROOM, "change": [], "revision": 0, "preview": False}),
                 ("no change at all", {"room": ROOM, "revision": 0, "preview": False}),
                 ("a preview that is text", {"room": ROOM, "change": {}, "revision": 0, "preview": "yes"}),
                 ("a preview that is a number", {"room": ROOM, "change": {}, "revision": 0, "preview": 1})]
        for name, body in cases:
            with self.subTest(name):
                answer = self.ask("POST", body)
                self.assertEqual((answer.code, answer.data), (422, {"error": "invalid_setting", "retry_after": None}))

    def test_a_write_names_the_room_in_its_audit_record(self):
        saved = self.post({"member_per_hour": 20}, 0, preview=False)
        above = self.post({"member_per_hour": 999}, self.revision(), preview=False)
        stale = self.post({"member_per_hour": 20}, 7, preview=False)
        # (name, the answer, the fields of the record that `server.py` writes for it)
        cases = [("a save", saved, {"room_id": ROOM}),
                 ("a value above a ceiling", above, {"room_id": ROOM, "code": "invalid_setting"}),
                 ("a revision of another device", stale, {"room_id": ROOM, "code": "stale_revision"})]
        for name, answer, fields in cases:
            with self.subTest(name):
                self.assertEqual(answer.audit, fields)

    def test_a_revision_that_is_no_longer_the_stored_one_is_refused(self):
        for name, revision in (("a number of another device", 7), ("text", "0"), ("a switch", True),
                               ("nothing", None)):
            with self.subTest(name):
                before = self.stored()
                for preview in (True, False):
                    answer = self.post({"member_per_hour": 20}, revision, preview)
                    self.assertEqual((answer.code, answer.data),
                                     (409, {"error": "stale_revision", "retry_after": None}))
                self.assertEqual(self.stored(), before)

    def test_matching_the_partner_proposes_the_lower_number_and_applies_nothing(self):
        stated = FIXTURE["rows"]["exchange_partner"]["takes"]         # South takes 12 an hour
        self.set("member_per_hour", 20)          # this site allows more than South takes
        # (name, what South states, what the button proposes)
        cases = [("the partner states less", stated, {"member_per_hour": 12}),
                 ("the partner states the same", {**stated, "member_per_hour": 20}, {}),
                 ("the partner states more", {**stated, "member_per_hour": 60}, {}),
                 ("only the lower of five numbers",
                  {**stated, "partner_per_hour": 40, "partner_per_minute": 1, "late_days": 2, "long_absence": 10},
                  {"member_per_hour": 12, "partner_per_minute": 1, "late_days": 2, "long_absence": 10}),
                 ("a statement that is no number", {"member_per_hour": "many"}, {}),
                 ("no statement at all", None, {})]
        for name, words, proposed in cases:
            with self.subTest(name):
                self.partner(words)
                before, revision = self.stored(), self.revision()
                for preview in (True, False):
                    answer = self.post({MATCH: True}, revision, preview)
                    self.assertEqual((answer.code, answer.data["proposed"], answer.data["checks"]),
                                     (200, proposed, []))
                    self.assertEqual(answer.data["revision"], revision)
                    # A match proposes; it applies nothing by itself, also when it is sent to save.
                    self.assertEqual(self.stored(), before)


class RoomTests(SettingsCase):
    def test_a_room_that_is_unknown_or_holds_no_exchange_block_is_one_answer(self):
        local = RoomConfig("desk", "Attic", str(self.folder / "desk.sqlite3"), str(self.folder / "desk.sock"), ())
        store.configure((self.room, local))
        for method, room_id in (("GET", "no-such-room"), ("GET", "desk"), ("POST", "desk")):
            with self.subTest(method=method, room=room_id):
                answer = self.ask(method, {"room": room_id} if method == "POST" else None, {"room": [room_id]})
                self.assertEqual((answer.code, answer.data["error"]), (404, "no_exchange"))


if __name__ == "__main__":
    unittest.main()