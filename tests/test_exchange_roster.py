"""Two invented sites using room transactions and the shared exchange examples."""

import json
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import exchange_fakes as fakes
from parlor_room.exchange import keys, outbox, records, roster
from parlor_room.room import members, store
from parlor_room.room.pipeline import Refusal
from parlor_room.room.roster import Handles
from parlor_room.site_config import Profile, RoomConfig, RoomExchange, RoomMember


HELLO = fakes.FIXTURE["envelopes"]["hello"]
STATEMENT = fakes.FIXTURE["envelopes"]["roster"]
AGENT, OPERATOR = STATEMENT["members"]
LOCAL = {k: AGENT[k] for k in records.ROSTER_MEMBER_FIELDS[2:]}
LOCAL.update(member_id="moss", name="Moss")
EMPTY = dict(members=[], confirmed=[], takes=None)


class ExchangeRoster(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.north, self.south = fakes.two_sites()
        self.enterContext(patch.object(store, "CLOCK", lambda: self.north.now))
        self.rooms = [SimpleNamespace(id=site.site_slug, kind="shared",
                                      database=str(Path(folder) / "rooms" / (site.site_slug + ".sqlite3")))
                      for site in (self.north, self.south)]
        self.addCleanup(store.configure, ())
        store.configure(self.rooms)

    @contextmanager
    def open(self, site, **settings):
        with store.transaction(site.site_slug) as tx:
            roster.ensure_schema(tx)
            settings.setdefault("max_outside_members", roster.LIMIT.default)
            yield roster.Roster(tx, site.pair, **settings)

    def test_statements_cannot_write_local_rows_or_grant_asks(self):
        with self.open(self.north) as room:
            room.sync_local([LOCAL])
            self.assertFalse(room.members()[0]["asks"])
            room.asks(LOCAL["member_id"], True)
            before = room.members()
            proposal = room.statement()["members"][0]
            room.receive(dict(STATEMENT, members=[dict(AGENT, id=proposal["id"]), OPERATOR],
                              confirmed=[dict(id=proposal["id"], rev=proposal["rev"])]))
            stored = room.tx.execute("SELECT * FROM exchange_members WHERE site='local'")
            self.assertEqual([dict(row) for row in stored], before)
            self.assertFalse(room.confirmed(proposal["id"]))
            for member_id in (records.OUTSIDE_PREFIX + proposal["id"], "kite"):
                with self.subTest(member=member_id), self.assertRaises(Refusal):
                    room.asks(member_id, True)
            self.assertFalse(room.asks(LOCAL["member_id"], False)["asks"])

    def test_two_sites_confirm_current_proposals_only(self):
        with self.open(self.north) as north, self.open(self.south) as south:
            north.hello(HELLO)
            south.hello(HELLO)
            north.sync_local([LOCAL])
            south.sync_local([dict(LOCAL, member_id="kite", name="Kite", handle="draft")])
            north.receive(south.statement())
            south.receive(north.statement())
            for here, there, handle in ((north, south, "review"), (south, north, "draft")):
                member = here.statement()["members"][0]
                self.assertEqual(set(member), set(records.ROSTER_MEMBER_FIELDS))
                self.assertEqual(member["handle"], handle)
                self.assertTrue(there.confirmed(member["id"]))
            old = south.statement()
            self.assertFalse(north.active("moss"))
            north.receive(old)
            self.assertTrue(north.active("moss"))
            outside = records.OUTSIDE_PREFIX + old["members"][0]["id"]
            for mention, north_id, south_id in (
                ("@review", "moss", records.OUTSIDE_PREFIX + north.statement()["members"][0]["id"]),
                ("@draft", outside, "kite"), ("@north/review", None, None), ("@south/draft", None, None),
            ):
                with self.subTest(mention=mention):
                    self.assertEqual(north.resolve(mention), north_id)
                    self.assertEqual(south.resolve(mention), south_id)
            first = north.statement()["members"][0]
            self.assertEqual(old["confirmed"], [dict(id=first["id"], rev=1)])
            north.sync_local([dict(LOCAL, handle="draft")])
            north.receive(old)
            self.assertFalse(north.active("moss"))
            second = north.statement()["members"][0]
            self.assertEqual((second["id"], second["rev"]), (first["id"], 2))
            south.receive(north.statement())
            self.assertTrue(south.confirmed(first["id"]))
            north.receive(south.statement())
            self.assertTrue(north.active("moss"))
            south.receive(EMPTY)
            north.receive(south.statement())
            self.assertFalse(north.active("moss"))

    def test_a_speculative_acknowledgment_does_not_confirm_a_future_revision(self):
        with self.open(self.north) as room:
            member = LOCAL.copy()
            room.sync_local([member])
            for field, value in dict(name="Scout", look="blue", kind="runner", provider="codex",
                                     model="draft").items():
                with self.subTest(field=field):
                    old = room.statement()["members"][0]
                    room.hello(HELLO)
                    room.receive(dict(EMPTY, confirmed=[dict(id=old["id"], rev=old["rev"] + 1)]))
                    member[field] = value
                    room.sync_local([member])
                    room.sync_local([member])
                    self.assertEqual(room.statement()["members"][0]["rev"], old["rev"] + 1)
                    self.assertFalse(room.active("moss"))

    def test_same_site_conflicts_and_capacity(self):
        cases = ((dict(handle="review"), "handle_taken"), (dict(handle="everyone"), "handle_taken"),
                 (dict(name=AGENT["name"].upper()), "handle_taken"), (dict(name="@Operator"), "handle_taken"),
                 (dict(name="\uff2auniper"), "handle_taken"), (dict(name="Juniper\u200b"), "handle_taken"),
                 (dict(name="Review"), "handle_taken"), ({}, "no_free_place"))
        for number, (change, error) in enumerate(cases, 1):
            with self.subTest(change=change), self.open(self.north, max_outside_members=1) as room:
                other = dict(AGENT, id=f"{number:012x}", handle="draft", name="Scout")
                other.update(change)
                room.hello(HELLO)
                room.receive(dict(STATEMENT, members=[AGENT, other]))
                self.assertTrue(room.confirmed(AGENT["id"]))
                self.assertFalse(room.confirmed(other["id"]))
                self.assertEqual(room.outside_blocks(room.members())[other["id"]], error)
        with self.open(self.north) as room, self.assertRaises(Refusal):
            room.sync_local([dict(LOCAL, member_id=f"draft-{i}", handle=f"draft-{i}", name=f"Scout {i}")
                             for i in range(records.ROOM_MEMBERS)])

    def test_withdrawal_survives_restart_and_rejoining(self):
        with self.open(self.north) as room:
            room.sync_local([LOCAL])
            previous = room.statement()["members"][0]
            room.sync_local([])
            room.hello(HELLO)
            room.receive(STATEMENT)
            for member in STATEMENT["members"]:
                self.assertTrue(room.confirmed(member["id"]))
            room.receive(STATEMENT)
        store.configure(self.rooms)
        with self.open(self.north) as room:
            room.receive(STATEMENT)
            self.assertEqual(room.tx.execute("SELECT COUNT(*) FROM messages WHERE kind='notice'").fetchone()[0], 2)
            room.receive(EMPTY)
            room.receive(STATEMENT)
            self.assertFalse(room.confirmed(AGENT["id"]))
            room.sync_local([LOCAL])
            self.assertNotEqual(previous["id"], room.statement()["members"][0]["id"])

    def test_invalid_revision_or_role_withdraws_and_legacy_refusal_stays_out(self):
        for index, change in enumerate((dict(handle="draft"), dict(rev=1), dict(rev=3, role="operator"),
                                        dict(rev=3, name="Moss")), 1):
            with self.subTest(change=change), self.open(self.north) as room:
                room.hello(HELLO)
                member = dict(AGENT, id=f"{index:012x}", rev=2)
                room.receive(dict(STATEMENT, members=[member]))
                self.assertTrue(room.confirmed(member["id"]))
                if index == 4:
                    room.tx.execute("UPDATE exchange_members SET state='refused', confirmed_rev=NULL WHERE crossing_id=?",
                                    (member["id"],))
                room.receive(dict(STATEMENT, members=[dict(member, **change)]))
                self.assertFalse(room.confirmed(member["id"]))

    def test_room_places_are_retried_when_a_local_agent_leaves(self):
        with self.open(self.north) as room:
            local = [dict(LOCAL, member_id=f"draft-{i}", handle=f"draft-{i}", name=f"Scout {i}")
                     for i in range(records.ROOM_MEMBERS - 1)]
            room.sync_local(local)
            room.hello(HELLO)
            other = dict(AGENT, id="1" * 12, handle="draft", name="Pebble")
            room.receive(dict(STATEMENT, members=[AGENT, other, OPERATOR]))
            self.assertTrue(room.confirmed(AGENT["id"]))
            self.assertTrue(room.confirmed(OPERATOR["id"]))
            self.assertFalse(room.confirmed(other["id"]))
            room.sync_local(local[:-1], pairing=dict(pair=self.north.pair, state="confirmed", partner_label="North desk"))
            self.assertTrue(room.confirmed(other["id"]))

    def test_partner_after_restart_and_different_releases(self):
        newer = dict(HELLO, release="0.6", formats=[1, 2], features=["draft", "review"])
        with self.open(self.north) as room:
            room.hello(HELLO)
            room.sync_local([LOCAL])
            proposal = room.statement()["members"][0]
            room.receive(dict(STATEMENT, confirmed=[dict(id=proposal["id"], rev=proposal["rev"])]))
            room.hello(newer)
        with self.assertRaises(RuntimeError), self.open(self.north) as room:
            room.hello(HELLO)
            room.receive(EMPTY)
            raise RuntimeError
        store.configure(self.rooms)
        with self.open(self.north) as room:
            self.assertTrue(room.active("moss"))
            partner = room.partner()
            self.assertEqual(partner, dict(pair=self.north.pair, takes=STATEMENT["takes"],
                                           **{k: newer[k] for k in ("release", "confirmed", "formats", "features")}))
            for formats, features, expected in (([1], ["review", "text"], ({1}, {"review"})),
                                                ([3], [], (set(), set()))):
                with self.subTest(formats=formats):
                    local = dict(HELLO, formats=formats, features=features)
                    self.assertEqual(roster.common(local, partner), dict(formats=expected[0], features=expected[1]))
            room.receive(EMPTY)
            self.assertIsNone(room.partner()["takes"])
            self.assertTrue(room.partner()["confirmed"])

    def _pair_rooms(self, *, handle="rivet", name="Rivet"):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        north_key = keys.Keys(folder / "north.pair", "north", "north", "North", clock=lambda: self.north.now)
        south_key = keys.Keys(folder / "south.pair", "south", "south", "South", clock=lambda: self.north.now)
        invitation = north_key.invite()
        south_key.accept(invitation)
        north_rec, south_rec = north_key.record(), south_key.record()
        offer = fakes.FakeSite(state="invited", pairing=bytes.fromhex(north_rec[records.PAIR_FILE_PRIVATE[0]]))
        offer.pair, offer.site = north_rec["pair"], north_rec["site"]
        north_key.pin(*offer.from_partner("hello", origin=south_rec["site"], site_slug="south", label="South"))
        for key in (north_key, south_key):
            row = key.record()
            key.confirm(row["pair"], row["revision"], through=0, apply=lambda *_: None)
        configs = {}
        for slug, key, op in (("north", north_key, "North"), ("south", south_key, "South")):
            block = RoomExchange(slug, self.north.repository, str(key.file.path), str(folder / f"{slug}.sock"), 4250, op)
            member = RoomMember(None, handle, "0" * 64, member_id=slug + "_agent", kind="runner",
                                profile=Profile(name, "teal"))
            configs[slug] = RoomConfig(slug, slug.title(), str(folder / f"{slug}.sqlite3"),
                                       str(folder / f"{slug}.member.sock"), (member,), kind="shared", exchange=block)
        other = RoomConfig("other", "Other", str(folder / "other.sqlite3"), str(folder / "other.sock"),
                           (RoomMember(None, handle, "0" * 64, member_id="south_agent", kind="runner",
                                       profile=Profile(name, "teal")),))
        store.configure((configs["north"], configs["south"], other))
        return north_key, south_key, configs, other

    def _entry(self, room_cfg, member_id, handle, name):
        return dict(member_id=member_id, role="agent", handle=handle, name=name, look="teal",
                    kind="runner", provider="claude", model="draft")

    def test_the_inviting_site_keeps_its_name_when_the_other_roster_comes_first(self):
        north_key, south_key, configs, _ = self._pair_rooms()
        books = {}
        for slug, key, other in (("south", south_key, "north"), ("north", north_key, "south")):
            with store.transaction(slug) as tx:
                book = roster.Roster(tx, key.record()["pair"])
                book.hello(dict(HELLO, label=other.title(), site_slug=other))
                if slug == "north":
                    book.receive(books["south"], pairing=north_key.record())
                    self.assertFalse(book.confirmed(books["south"]["members"][0]["id"]))
                book.sync_local([self._entry(configs[slug], f"{slug}_agent", "rivet", "Rivet")], pairing=key.record())
                books[slug] = book.statement()
        self.assertEqual(books["north"]["members"][0]["handle"], "rivet")
        with store.transaction("south") as tx:
            book = roster.Roster(tx, south_key.record()["pair"])
            book.receive(books["north"], pairing=south_key.record())
            books["south"] = book.statement()
        self.assertEqual(books["south"]["members"][0]["handle"], "rivet2")
        with store.transaction("north") as tx:
            book = roster.Roster(tx, north_key.record()["pair"])
            book.receive(books["south"], pairing=north_key.record())
            self.assertTrue(book.confirmed(books["south"]["members"][0]["id"]))
            self.assertEqual(book.statement()["members"][0]["handle"], "rivet")

    def test_simultaneous_clashes_and_added_agent_numbering(self):
        north_key, south_key, configs, _ = self._pair_rooms()
        hello_n = dict(HELLO, label="North", site_slug="north")
        hello_s = dict(HELLO, label="South", site_slug="south")
        with store.transaction("north") as tx:
            n_book = roster.Roster(tx, north_key.record()["pair"])
            n_book.hello(hello_s)
            n_book.sync_local([self._entry(configs["north"], "north_agent", "rivet", "Rivet")],
                              pairing=north_key.record())
            # Before rosters cross, South's agent does not resolve here.
            self.assertEqual(n_book.resolve("@rivet"), "north_agent")
        with store.transaction("south") as tx:
            s_book = roster.Roster(tx, south_key.record()["pair"])
            s_book.hello(hello_n)
            s_book.sync_local([self._entry(configs["south"], "south_agent", "rivet", "Rivet")],
                              pairing=south_key.record())
            n_stmt = None
        with store.transaction("north") as tx:
            n_stmt = roster.Roster(tx, north_key.record()["pair"]).statement()
        # Accepting site yields (`rivet2`) and keeps partner's `rivet`; greeting again changes nothing.
        with store.transaction("south") as tx:
            s_book = roster.Roster(tx, south_key.record()["pair"])
            s_book.receive(n_stmt, pairing=south_key.record())
            s_book.hello(hello_n)
            s_book.receive(n_stmt, pairing=south_key.record())
            notices = [r["body"] for r in tx.execute("SELECT body FROM messages WHERE kind='notice'")]
            self.assertIn("Rivet is @rivet2 here.", notices)
            self.assertEqual(notices.count("Rivet is @rivet2 here."), 1)
            s_stmt = s_book.statement()
        with store.transaction("north") as tx:
            n_book = roster.Roster(tx, north_key.record()["pair"])
            # Initial clash waits while own keeps `rivet`; then `rivet2` is admitted.
            n_book.receive(dict(s_stmt, members=[dict(m, handle="rivet", rev=1) for m in s_stmt["members"]]),
                           pairing=north_key.record())
            self.assertEqual(n_book.outside_blocks(n_book.members())[s_stmt["members"][0]["id"]], "handle_taken")
            n_book.receive(s_stmt, pairing=north_key.record())
            n_stmt = n_book.statement()
        with store.transaction("south") as tx:
            roster.Roster(tx, south_key.record()["pair"]).receive(n_stmt, pairing=south_key.record())
        # Survives restart and keeps the other room untouched.
        store.configure(tuple(configs.values()) + (RoomConfig(
            "other", "Other", str(configs["south"].database).replace("south.", "other."),
            str(configs["south"].member_socket).replace("south.", "other."),
            (RoomMember(None, "rivet", "0" * 64, member_id="south_agent", kind="runner"),)),))
        for slug in ("north", "south"):
            with store.transaction(slug) as tx:
                by_handle = {m.handle: m.site for m in members.roster(tx)}
                self.assertEqual(by_handle, {"rivet": "local" if slug == "north" else "outside",
                                             "rivet2": "outside" if slug == "north" else "local"})
        with store.transaction("other") as tx:
            self.assertEqual([m.handle for m in members.roster(tx)], ["rivet"])

        # The owner gives the agent its first name back while the partner has it: the kept `rivet2` is still its own.
        with store.transaction("south") as tx:
            Handles.set(tx, "south_agent", "rivet")
            s_book = roster.Roster(tx, south_key.record()["pair"])
            before = s_book.statement()["members"]
            (own,) = [m for m in members.roster(tx) if m.site == "local"]
            self.assertEqual(own.handle, "rivet")
            s_book.sync_local([self._entry(configs["south"], "south_agent", own.handle, "Rivet")],
                              pairing=south_key.record())
            self.assertEqual(s_book.statement()["members"], before)
            self.assertEqual({m.handle: m.site for m in members.roster(tx)}, {"rivet": "outside", "rivet2": "local"})

        # Adding a local agent whose handle is taken gets `rivet3` when `rivet2` is also taken.
        with store.transaction("south") as tx:
            s_book = roster.Roster(tx, south_key.record()["pair"])
            s_book.sync_local([
                self._entry(configs["south"], "south_agent", "rivet2", "Rivet"),
                self._entry(configs["south"], "moss_agent", "rivet", "Moss"),
            ], pairing=south_key.record())
            handles = {m["member_id"]: m["handle"] for m in s_book.members() if m["site"] == "local"}
            self.assertEqual(handles["moss_agent"], "rivet3")
            s_book.sync_local([
                self._entry(configs["south"], "south_agent", "rivet2", "Rivet"),
                self._entry(configs["south"], "kite_agent", "kite", "Rivet3"),
                self._entry(configs["south"], "juniper_agent", "rivet", "Juniper"),
            ], pairing=south_key.record())
            handles = {m["member_id"]: m["handle"] for m in s_book.members() if m["site"] == "local"}
            self.assertEqual(handles["juniper_agent"], "rivet4")

    def test_a_person_of_the_accepting_site_yields_a_taken_name(self):
        north_key, south_key, configs, _ = self._pair_rooms()
        with store.transaction("north") as tx:
            n_book = roster.Roster(tx, north_key.record()["pair"])
            n_book.hello(dict(HELLO, site_slug="south", label="South"))
            n_book.sync_local([self._entry(configs["north"], "n_scout", "south", "Scout")], pairing=north_key.record())
            n_stmt = n_book.statement()
        with store.transaction("south") as tx:
            s_book = roster.Roster(tx, south_key.record()["pair"])
            s_book.hello(dict(HELLO, site_slug="north", label="North desk"))
            s_book.sync_local([dict(member_id="pebble", role="operator")], pairing=south_key.record())
            before = s_book.statement()
            self.assertEqual(before["members"][0]["handle"], "south")
            s_book.receive(n_stmt, pairing=south_key.record())
            self.assertTrue(s_book.confirmed(n_stmt["members"][0]["id"]))
            s_stmt = s_book.statement()
            self.assertEqual(s_stmt["members"][0]["handle"], "south2")
        person = s_stmt["members"][0]["id"]
        with store.transaction("north") as tx:
            n_book = roster.Roster(tx, north_key.record()["pair"])
            for statement, admitted in ((before, False), (s_stmt, True)):
                n_book.receive(statement, pairing=north_key.record())
                self.assertEqual(n_book.confirmed(person), admitted)

    def test_rekey_preserves_acceptor_and_missing_field_reads_as_before(self):
        north_key, south_key, configs, _ = self._pair_rooms(handle="juniper", name="Juniper")
        # Rekey from the inviting side leaves `accepted` on South intact.
        south_key.accept(north_key.rekey())
        for key in (north_key, south_key):
            row = key.record()
            key.confirm(row["pair"], row["revision"], prev_last=0, settled=0, apply=lambda *_: None)
            key.switch(row["pair"], 2, 0, settled=0)
        self.assertTrue(south_key.record().get("accepted"))
        self.assertFalse(north_key.record().get("accepted"))
        # Both sites add "Kite" after rekey before seeing each other's roster: South yields.
        with store.transaction("north") as tx:
            n_book = roster.Roster(tx, north_key.record()["pair"])
            n_book.hello(dict(HELLO, site_slug="south", label="South"))
            n_book.sync_local([self._entry(configs["north"], "n_kite", "kite", "Kite")], pairing=north_key.record())
            n_stmt = n_book.statement()
        with store.transaction("south") as tx:
            s_book = roster.Roster(tx, south_key.record()["pair"])
            s_book.hello(dict(HELLO, site_slug="north", label="North desk"))
            s_book.sync_local([self._entry(configs["south"], "s_kite", "kite", "Kite")], pairing=south_key.record())
            s_book.receive(n_stmt, pairing=south_key.record())
            self.assertEqual(s_book.statement()["members"][0]["handle"], "kite2")
        # Legacy pairing file without `accepted` reads cleanly with no error.
        raw = json.loads(south_key.file.path.read_text())
        raw.pop("accepted", None)
        south_key.file.path.write_text(json.dumps(raw))
        self.assertIsNone(south_key.record().get("accepted"))
        # An old site keeping a taken name waits while the local member keeps its name; 20-char name gets bounded number.
        long_h = "a" * 20
        with store.transaction("north") as tx:
            n_book = roster.Roster(tx, north_key.record()["pair"])
            n_book.sync_local([
                self._entry(configs["north"], "n_kite", "kite", "Kite"),
            ], pairing=north_key.record())
            n_book.receive({
                "members": [dict(AGENT, id="a1" * 6, handle="kite", name="Kite"),
                            dict(AGENT, id="b2" * 6, handle=long_h, name="Scout")],
                "confirmed": [], "takes": None,
            }, pairing=north_key.record())
            self.assertEqual(n_book.resolve("@kite"), "n_kite")
            self.assertEqual(n_book.outside_blocks(n_book.members())["a1" * 6], "handle_taken")
            # Adding a new local agent whose 20-char handle is held by confirmed outside agent keeps length <= 20.
            self.assertTrue(n_book.confirmed("b2" * 6))
            n_book.sync_local([
                self._entry(configs["north"], "n_kite", "kite", "Kite"),
                self._entry(configs["north"], "n_extra", long_h, "Pebble"),
            ], pairing=north_key.record())
            assigned = next(m["handle"] for m in n_book.members() if m["member_id"] == "n_extra")
            self.assertEqual((len(assigned), assigned), (20, "a" * 19 + "2"))
