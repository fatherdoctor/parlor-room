"""The room lists the admitted agents of the other site, and only local agents that the partner confirmed can act.

The store and the exchange roster are the real modules, on a database and a key file in a temporary folder. The pairing
and the statements of the partner come from the fakes. All sites, members and values are invented."""

import hashlib
import json
import secrets
import socket
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from exchange_fakes import FIXTURE, two_sites

from parlor_room.exchange import border, records, roster
from parlor_room.room import members, store
from parlor_room.room.pipeline import Refusal
from parlor_room.site_config import RoomConfig, RoomExchange, RoomMember

STATEMENT = FIXTURE["envelopes"]["roster"]
AGENT, OPERATOR = STATEMENT["members"]
LOCAL = "rivet"
OUTSIDE = records.OUTSIDE_PREFIX + AGENT["id"]


class OutsideMembers(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.site, _ = two_sites()
        self.value = secrets.token_hex(16)
        self.digest = hashlib.sha256(self.value.encode("ascii")).hexdigest()
        # A runner is active without a session, so only the exchange decides here.
        self.local = RoomMember(None, LOCAL, self.digest, member_id=LOCAL, kind="runner", uid=1234)
        self.pair_file = folder / "exchange.pair.json"
        self.room = RoomConfig(
            self.site.room, "North and South", str(folder / "room.sqlite3"), str(folder / "member.sock"),
            (self.local,), kind="shared", exchange=RoomExchange(
                self.site.site_slug, self.site.repository, str(self.pair_file), str(folder / "carrier.sock"),
                4250, "North desk"))
        self.write_pairing()
        store.configure((self.room,))
        self.addCleanup(store.configure, ())
        # Both sites confirmed the pairing: before that no statement of the partner is taken.
        self.book(lambda book: book.hello(FIXTURE["envelopes"]["hello"]))
        self.propose("Rivet")

    def write_pairing(self):
        self.pair_file.write_text(json.dumps(self.site.keys.record()), encoding="utf-8")
        self.pair_file.chmod(records.PAIR_FILE_MODE)

    def cut(self):
        self.site.keys.cut()
        self.write_pairing()

    def book(self, call):
        with store.transaction(self.room.id) as tx:
            return call(roster.Roster(tx, self.site.pair))

    def propose(self, name):
        """This site states its agent; another name is a new `rev`."""
        self.book(lambda book: book.sync_local([{**AGENT, "member_id": LOCAL, "handle": LOCAL, "name": name}]))

    def partner_confirms(self, *revisions):
        def receive(book):
            own, = book.statement()["members"]
            book.receive({**STATEMENT, "confirmed": [{"id": own["id"], "rev": rev} for rev in revisions]})
        self.book(receive)

    def partner_states(self, rev, name):
        self.book(lambda book: book.receive({**STATEMENT, "members": [{**AGENT, "rev": rev, "name": name}, OPERATOR]}))

    def places(self, number):
        """The owner's number of places for outside agents."""
        with store.transaction(self.room.id) as tx:
            border.ensure_schema(tx)
            tx.execute("INSERT OR REPLACE INTO exchange_settings (key, value) VALUES ('max_outside_members', ?)",
                       (number,))

    def listed(self):
        with store.transaction(self.room.id) as tx:
            return {member.member_id: member for member in members.roster(tx)}

    def test_a_local_member_is_active_only_while_the_partner_confirms_its_current_revision(self):
        for name, step, active in (
                ("proposed", lambda: None, False),
                ("confirmed", lambda: self.partner_confirms(1), True),
                ("renamed", lambda: self.propose("Moss"), False),
                ("an older statement again", lambda: self.partner_confirms(1), False),
                ("the new revision confirmed", lambda: self.partner_confirms(2), True),
                ("the confirmation taken back", self.partner_confirms, False),
                # The local agents go on among themselves.
                ("cut", self.cut, True)):
            with self.subTest(name):
                step()
                self.assertIn(LOCAL, self.listed())
                with store.transaction(self.room.id) as tx:
                    self.assertIs(members.active(tx, LOCAL), active)

    def assert_listed(self, present):
        listed = self.listed()
        self.assertEqual(set(listed), {LOCAL, OUTSIDE} if present else {LOCAL})
        with store.transaction(self.room.id) as tx:
            self.assertIs(members.active(tx, OUTSIDE), False)
            sites = {row["id"]: (row["site"], row["session"]) for row in members.summary(tx)}
        if present:
            outside = listed[OUTSIDE]
            self.assertEqual((outside.site, outside.handle), ("outside", AGENT["handle"]))
            self.assertEqual((outside.session, outside.token_sha256, outside.wake_socket), (None, None, None))
            self.assertEqual(sites[OUTSIDE], ("outside", None))

    def test_an_outside_agent_is_in_the_roster_only_while_it_is_admitted_here(self):
        for name, step, present in (
                ("no free place", lambda: (self.places(0), self.partner_states(1, "Juniper")), False),
                ("a place is free", lambda: (self.places(1), self.partner_states(1, "Juniper")), True),
                ("renamed", lambda: self.partner_states(2, "Kite"), True),
                ("cut", self.cut, False)):
            with self.subTest(name):
                step()
                self.assert_listed(present)
        # The operator of the other site is admitted too, and is no agent of the room.
        self.assertTrue(self.book(lambda book: book.confirmed(OPERATOR["id"])))

    def test_an_outside_agent_that_left_their_roster_stays_out(self):
        for name, step, present in (
                ("admitted", lambda: self.partner_states(1, "Juniper"), True),
                ("the same revision with another name", lambda: self.partner_states(1, "Kite"), False),
                ("a higher revision after that", lambda: self.partner_states(2, "Kite"), False)):
            with self.subTest(name):
                step()
                self.assert_listed(present)

    def test_an_outside_agent_is_never_a_caller_of_the_member_socket(self):
        self.partner_states(1, "Juniper")
        outside = self.listed()[OUTSIDE]
        server, client = socket.socketpair()
        with server, client, patch.object(members, "peer_identity", return_value=(1235, self.local.uid)):
            self.assertEqual(members.Connection(server, self.room).known, (self.local,))
            # Even with the account and the value of a real caller, the site alone bars it.
            known = replace(outside, kind="runner", uid=self.local.uid, token_sha256=self.digest)
            for site, admitted in (("local", True), ("outside", False)):
                with self.subTest(site=site):
                    connection = members.Connection(server, self.room, known=(replace(known, site=site),))
                    connection.token, connection.verb = self.value, "idle"
                    if admitted:
                        self.assertEqual(members.principal(connection).member_id, OUTSIDE)
                    else:
                        with self.assertRaises(Refusal) as caught:
                            members.principal(connection)
                        self.assertEqual(caught.exception.code, 403)


if __name__ == "__main__":
    unittest.main()
