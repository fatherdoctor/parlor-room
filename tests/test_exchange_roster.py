"""Two invented sites using room transactions and the shared exchange examples."""

import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import exchange_fakes as fakes
from parlor_room.exchange import records, roster
from parlor_room.room import store
from parlor_room.room.pipeline import Refusal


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
            south.sync_local([dict(LOCAL, member_id="kite", name="Kite")])
            north.receive(south.statement())
            south.receive(north.statement())
            for site, here, there in ((self.north, north, south), (self.south, south, north)):
                member = here.statement()["members"][0]
                self.assertEqual(set(member), set(records.ROSTER_MEMBER_FIELDS))
                self.assertEqual(roster.address(site.site_slug, member["handle"]), f"@{site.site_slug}/review")
                self.assertTrue(there.confirmed(member["id"]))
            old = south.statement()
            self.assertFalse(north.active("moss"))
            north.receive(old)
            self.assertTrue(north.active("moss"))
            outside = records.OUTSIDE_PREFIX + old["members"][0]["id"]
            for mention, expected in (("@north/review", "moss"), ("@south/review", outside),
                                      ("@review", outside), ("@other/review", None)):
                with self.subTest(mention=mention):
                    self.assertEqual(north.resolve(mention, sender_site="south", site_slug="north",
                                                   partner_slug="south"), expected)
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
