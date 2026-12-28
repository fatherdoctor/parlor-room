"""The routes of the people of an exchange room: the Confirm of a pairing, both rosters, the decision about a
proposal, and the asks switch (docs/designs/v05-exchange-room.md, section 3.12; task 23 of its section 7).

One table per promise, with the like cases together. The pairing of each test is the fake of
`tests/exchange_fakes.py`; the members stand in a real room database in a temporary folder and are reached
through the real roster. Every site, member and text is invented, every pairing value is made at run time, and
no request leaves this process.
"""

import json
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room.exchange import api, api_members, records, roster
from parlor_room.room import store
from parlor_room.routes import Request

import exchange_fakes as fakes
from exchange_fakes import ROOM


STATEMENT = fakes.FIXTURE["envelopes"]["roster"]
AGENT, OPERATOR = STATEMENT["members"]
OUT = records.OUTSIDE_PREFIX + AGENT["id"]
# A local agent of North, and its operator entry.
LOCAL = {**{name: AGENT[name] for name in records.ROSTER_MEMBER_FIELDS[2:]}, "member_id": "moss", "name": "Moss"}
DESK = {**{name: OPERATOR[name] for name in records.ROSTER_MEMBER_FIELDS[2:]}, "member_id": "desk",
        "name": "North desk"}
PLACES = "max_outside_members"


def call(handler, body=None, role="owner", room=ROOM):
    """One request to one handler, after the checks of `server.py`: the parsed body, the query of the URL, and
    the role the device holds."""
    body = {"room": room, **(body or {})}
    return handler(Request(settings=None, query={"room": [room]}, body=body, device=SimpleNamespace(role=role)))


def refused(code, word):
    return (code, {"error": word})


def outside(number, handle, name):
    """One more invented agent of South."""
    return {**AGENT, "id": f"{number:012x}", "handle": handle, "name": name}


class MembersCase(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="exchange-members-")))
        self.enterContext(patch.object(store, "CLOCK", lambda: fakes.NOW))
        self.addCleanup(store.configure, ())
        self.rooms = 0
        self.north = self.start(fakes.two_sites()[0])

    def start(self, site):
        """A new room database for one site, which the route table then finds as the running exchange of the
        fixture room. The inbox of the fake asks the real roster of the room who is confirmed."""
        self.rooms += 1
        store.configure((SimpleNamespace(id=ROOM, kind="shared",
                                         database=str(self.folder / f"{self.rooms}" / "exchange.sqlite3")),))
        table = records.TABLES["exchange_settings"]
        with store.transaction(ROOM) as tx:
            roster.ensure_schema(tx)
            tx.execute(f"CREATE TABLE exchange_settings ({', '.join(table.columns)},"
                       f" PRIMARY KEY ({', '.join(table.primary)}))")
        self.enterContext(patch.object(api, "running", lambda room_id: site if room_id == ROOM else None))
        site.roster = SimpleNamespace(confirmed=lambda crossing_id: self.asked(site, crossing_id))
        return site

    @contextmanager
    def book(self, site):
        with store.transaction(ROOM) as tx:
            yield roster.Roster(tx, site.pair)

    def asked(self, site, crossing_id):
        with self.book(site) as book:
            return book.confirmed(crossing_id)

    def local(self, site, *members):
        """The local members of the room block; returns the proposals as this site states them."""
        with self.book(site) as book:
            book.sync_local(list(members))
            return book.statement()["members"]

    def deliver(self, site, offer=None, **changes):
        """One roster statement of the partner through the inbox of the site. Only a taken one reaches the
        roster, as in the inbox transaction. Returns the verdict."""
        payload = {name: changes.get(name, STATEMENT[name]) for name in records.TYPE_FIELDS["roster"][0]}
        verdict = site.inbox.take(ROOM, *(offer or site.from_partner("roster", **payload)))
        if verdict == "taken":
            with self.book(site) as book:
                book.receive(payload)
        return verdict

    def post(self, site):
        """One message of the fixture's outside agent, as the carrier offers it: the verdict."""
        return site.inbox.take(ROOM, *site.from_partner("message"))

    def setting(self, value):
        with store.transaction(ROOM) as tx:
            tx.execute("INSERT OR REPLACE INTO exchange_settings (key, value) VALUES (?, ?)", (PLACES, value))

    def decide(self, site, member, decision, rev=None, **more):
        return call(api_members.handle, {"crossing_id": member["id"], "decision": decision,
                                         "rev": member["rev"] if rev is None else rev,
                                         "revision": site.revision, **more})

    def switch(self, site, member_id, on, **more):
        return call(api_members.asks, {"member_id": member_id, "on": on, "revision": site.revision, **more})

    def rows(self, where=None):
        """The rosters as the page reads them: by member ID, of one site or of both."""
        answer = call(api_members.members, role="viewer")
        self.assertEqual(answer.code, 200)
        return {row["member_id"]: row for name in records.MEMBER_SITES if where in (None, name)
                for row in answer.data[name]}

    def pinned(self):
        """North invited and South accepted, and North has taken the first `hello` of South."""
        north, south = fakes.invited_sites()
        self.start(north)
        self.assertEqual(north.inbox.take(ROOM, *south.outbox.offers()[0]), "taken")
        return north

    def open(self, site):
        """The body of the Confirm, from what the status shows to an owner."""
        pending = call(api.status).data["pending_confirm"]
        return pending, {"pair": pending["pair"], "revision": pending["revision"]}


class ConfirmTests(MembersCase):
    def test_confirm_takes_the_room_the_pair_and_the_revision_for_a_pairing_and_for_a_key_change(self):
        def rekeyed(distrust):
            site = self.start(fakes.FakeSite("north", "south"))
            site.keys.rekey(distrust=distrust)
            return site

        cases = [("pair", False, self.pinned, 1), ("rekey", False, lambda: rekeyed(False), 2),
                 ("rekey", True, lambda: rekeyed(True), 2)]
        for kind, distrust, make, epoch in cases:
            with self.subTest(kind=kind, distrust=distrust):
                site = make()
                pending, body = self.open(site)
                self.assertEqual((pending["kind"], pending["distrust"]), (kind, distrust))
                answer = call(api_members.confirm, body)
                self.assertEqual((answer.code, answer.data), (200, {"state": "confirmed"}))
                self.assertEqual(site.state, "confirmed")
                # The Confirm is said to the partner by one `hello` of that epoch.
                said = site.outbox.rows[-1]
                self.assertEqual((said["type"], said["epoch"], json.loads(said["line"])["confirmed"]),
                                 ("hello", epoch, True))
                # A second Confirm fits no state.
                again = call(api_members.confirm, {**body, "revision": site.revision})
                self.assertEqual((again.code, again.data), refused(409, "exchange_state"))

    def test_confirm_refuses_digits_a_pairing_value_and_every_state_that_does_not_fit(self):
        north = self.pinned()
        pending, body = self.open(north)
        record = north.keys.record()
        private = records.PAIR_FILE_PRIVATE[0]
        cases = [("the digits in the body", {**body, "digits": pending["digits"]}, "owner", 409, "exchange_state"),
                 ("a pairing value in the body", {**body, private: record[private]}, "owner", 409, "exchange_state"),
                 ("another pair", {**body, "pair": "0" * 16}, "owner", 409, "exchange_state"),
                 ("no pair", {"revision": body["revision"]}, "owner", 409, "exchange_state"),
                 ("a revision the state moved past", {**body, "revision": body["revision"] - 1}, "owner", 409,
                  "stale_revision"),
                 ("a revision that is a flag", {**body, "revision": True}, "owner", 409, "stale_revision"),
                 ("a viewer", body, "viewer", 403, "exchange_not_owner"),
                 ("an operator", body, "operator", 403, "exchange_not_owner"),
                 ("a room with no exchange", {**body, "room": "nowhere"}, "owner", 404, "no_exchange")]
        for name, changed, role, code, word in cases:
            with self.subTest(name):
                answer = call(api_members.confirm, changed, role=role)
                self.assertEqual((answer.code, answer.data), refused(code, word))
                # No answer holds a pairing value, also not the one that the body carried.
                self.assertFalse([name for name in records.PAIR_FILE_PRIVATE
                                  if record[name] in json.dumps(answer.data)])
        with patch.object(north.keys, "record", side_effect=OSError("an invented reason")):
            answer = call(api_members.confirm, body)
        self.assertEqual((answer.code, answer.data), refused(503, "exchange_unavailable"))
        # A second site used the invitation: the owners cut and pair again, and this pairing is not confirmed.
        self.assertEqual(north.inbox.take(ROOM, *north.from_partner("hello", origin="7" * 16, n=1)), "origin")
        answer = call(api_members.confirm, {**body, "revision": north.revision})
        self.assertEqual((answer.code, answer.data), refused(409, "exchange_state"))
        self.assertEqual((north.state, len(north.outbox.rows)), ("invited", 1))
        north.keys.cut()
        answer = call(api_members.confirm, {**body, "revision": north.revision})
        self.assertEqual((answer.code, answer.data), refused(409, "exchange_cut"))
        # Before a partner is pinned there are no digits to compare and nothing to confirm.
        fresh = self.start(fakes.invited_sites()[0])
        answer = call(api_members.confirm, {"pair": fresh.pair, "revision": fresh.revision})
        self.assertEqual((answer.code, answer.data, fresh.state), (*refused(409, "exchange_state"), "invited"))


class HandleTests(MembersCase):
    def test_each_decision_needs_the_rev_of_the_proposal_as_it_is_now(self):
        north = self.north
        own = self.local(north, LOCAL)[0]
        proposals = {"confirm": outside(1, "review", "Juniper"), "refuse": outside(2, "draft", "Scout"),
                     "remove": outside(3, "notes", "Pebble")}
        self.assertEqual(self.deliver(north, members=[*proposals.values(), OPERATOR]), "taken")
        expected = {"confirm": ("confirmed", 1, True), "refuse": ("refused", None, False),
                    "remove": ("refused", None, False)}
        for decision, member in proposals.items():
            member_id = records.OUTSIDE_PREFIX + member["id"]
            for name, rev in (("a later rev", 2), ("no rev", None), ("a rev as text", "1"), ("a flag", True),
                              ("the rev 0", 0)):
                with self.subTest(decision=decision, rev=name):
                    answer = call(api_members.handle, {"crossing_id": member["id"], "decision": decision,
                                                       "rev": rev, "revision": north.revision})
                    self.assertEqual((answer.code, answer.data), refused(409, "exchange_state"))
                    self.assertEqual(self.rows()[member_id]["state"], "proposed")
            with self.subTest(decision=decision):
                answer = self.decide(north, member, decision)
                self.assertEqual(answer.code, 200)
                row = answer.data["member"]
                self.assertEqual((row["state"], row["confirmed_rev"], row["active"]), expected[decision])
                self.assertEqual((row["crossing_id"], row["rev"], row["address"]),
                                 (member["id"], 1, f"@south/{member['handle']}"))
                self.assertEqual(self.rows()[member_id], row)
        # What is no decision about a proposal of the partner.
        others = [("a word that is no decision", {"crossing_id": OPERATOR["id"], "decision": "approve"}),
                  ("a member that the partner did not propose", {"crossing_id": "9" * 12}),
                  ("an ID of another shape", {"crossing_id": OUT}),
                  ("a member of this site", {"crossing_id": own["id"]})]
        for name, changed in others:
            with self.subTest(name):
                answer = call(api_members.handle, {"decision": "confirm", "rev": 1, "revision": north.revision,
                                                   **changed})
                self.assertEqual((answer.code, answer.data), refused(409, "exchange_state"))
        self.assertFalse(self.rows("local")["moss"]["active"])

    def test_a_clash_is_taken_here_and_a_full_room_has_no_free_place(self):
        north = self.north
        clashes = [outside(1, "review", "Scout"), outside(2, "draft", AGENT["name"].upper())]
        free = outside(3, "notes", "Pebble")
        self.assertEqual(self.deliver(north, members=[AGENT, *clashes, free, OPERATOR]), "taken")
        self.setting(1)
        self.assertEqual(self.decide(north, AGENT, "confirm").code, 200)
        for member in clashes:
            with self.subTest(handle=member["handle"], name=member["name"]):
                member_id = records.OUTSIDE_PREFIX + member["id"]
                self.assertTrue(self.rows()[member_id]["taken_here"])
                answer = self.decide(north, member, "confirm")
                self.assertEqual((answer.code, answer.data), refused(409, "handle_taken"))
                self.assertEqual(self.rows()[member_id]["state"], "proposed")
        free_id = records.OUTSIDE_PREFIX + free["id"]
        self.assertFalse(self.rows()[free_id]["taken_here"])
        answer = self.decide(north, free, "confirm")
        self.assertEqual((answer.code, answer.data), refused(409, "no_free_place"))
        # A number that cannot be read admits nobody: it is never "no limit".
        self.setting("many")
        answer = self.decide(north, free, "confirm")
        self.assertEqual((answer.code, answer.data), refused(503, "exchange_unavailable"))
        self.assertFalse(self.asked(north, free["id"]))
        self.setting(2)
        self.assertEqual(self.decide(north, free, "confirm").data["member"]["state"], "confirmed")
        self.assertTrue(self.asked(north, free["id"]))

    def test_f22_a_member_that_is_not_confirmed_at_its_rev_posts_nothing_and_is_not_active(self):
        north = self.north
        self.assertEqual(self.deliver(north), "taken")
        # Named by the partner and not confirmed here: the proposal, and no message of it.
        row = self.rows()[OUT]
        self.assertEqual((row["state"], row["active"], row["address"], row["taken_here"]),
                         ("proposed", False, "@south/review", False))
        self.assertEqual((self.post(north), north.messages), ("unknown_member", []))
        self.assertEqual(self.decide(north, AGENT, "confirm").code, 200)
        self.assertEqual(self.post(north), "taken")
        # The partner renames the handle: a new `rev`, which the confirmation of the old one does not cover.
        renamed = {**AGENT, "rev": 2, "handle": "draft"}
        self.assertEqual(self.deliver(north, members=[renamed, OPERATOR]), "taken")
        row = self.rows()[OUT]
        self.assertEqual((row["state"], row["rev"], row["confirmed_rev"], row["active"], row["address"]),
                         ("proposed", 2, None, False, "@south/draft"))
        self.assertEqual(self.post(north), "unknown_member")
        answer = self.decide(north, AGENT, "confirm")          # the page still holds `rev` 1
        self.assertEqual((answer.code, answer.data), refused(409, "exchange_state"))
        self.assertEqual(self.post(north), "unknown_member")
        self.assertEqual(self.decide(north, renamed, "confirm").data["member"]["active"], True)
        self.assertEqual(self.post(north), "taken")
        self.assertEqual(len(north.messages), 2)
        # The same for a member of this site: the partner's confirmation names `(id, rev)`.
        first = self.local(north, LOCAL)[0]
        said = [{"id": first["id"], "rev": first["rev"]}]
        self.assertFalse(self.rows()["moss"]["active"])
        self.assertEqual(self.deliver(north, members=[renamed, OPERATOR], confirmed=said), "taken")
        row = self.rows()["moss"]
        self.assertEqual((row["state"], row["confirmed_rev"], row["active"], row["address"]),
                         ("confirmed", 1, True, "@north/review"))
        second = self.local(north, {**LOCAL, "handle": "notes"})[0]
        self.assertEqual((second["id"], second["rev"]), (first["id"], 2))
        self.assertEqual(self.deliver(north, members=[renamed, OPERATOR], confirmed=said), "taken")
        row = self.rows()["moss"]
        self.assertEqual((row["state"], row["rev"], row["confirmed_rev"], row["active"], row["address"]),
                         ("proposed", 2, None, False, "@north/notes"))

    def test_f17_a_held_stream_changes_no_roster_until_the_owner_fetches_again(self):
        changed = [AGENT, outside(1, "draft", "Scout"), OPERATOR]
        for why in ("bad_mac", "too_large"):
            with self.subTest(why=why):
                north = self.start(fakes.two_sites()[0])
                self.assertEqual(self.deliver(north), "taken")
                before = self.rows()
                damaged = (north.from_partner("roster", size=records.MAX_LINE + 1) if why == "too_large"
                           else north.from_partner("roster", members=changed)._replace(mac="0" * records.MAC_HEX))
                self.assertEqual(self.deliver(north, damaged, members=changed), why)
                # What the page sees: the hold with its reason and its number, and the rosters as they were.
                shown = call(api.status, role="viewer").data["exchange"]
                self.assertEqual((shown["link"], shown["held"]),
                                 ("held", {"origin": north.partner, "epoch": 1, "n": 2, "why": why}))
                # Nothing after it is taken, and nothing skips by itself.
                self.assertEqual(self.deliver(north, members=changed), "held")
                self.assertEqual(self.rows(), before)
                # A proposal that the owner saw before the hold can still be decided.
                self.assertEqual(self.decide(north, AGENT, "confirm").code, 200)
                answer = call(api.hold, {"pair": north.pair, "origin": north.partner, "epoch": 1, "held_n": 2,
                                         "action": "again", "revision": north.revision})
                self.assertEqual(answer.code, 200)
                self.assertEqual(self.deliver(north, members=changed), "taken")
                self.assertEqual(len(self.rows("outside")), len(before) + 1)


class AsksTests(MembersCase):
    def test_asks_is_a_switch_of_a_local_agent_only(self):
        north = self.north
        self.local(north, LOCAL, DESK)
        self.assertEqual(self.deliver(north), "taken")
        self.assertEqual(self.decide(north, AGENT, "confirm").code, 200)
        self.assertFalse([row for row in self.rows().values() if row["asks"]])     # off for every member
        cases = [("the partner's agent", OUT, True), ("a member that is not there", "kite", True),
                 ("the local operator", "desk", True), ("no member", None, True),
                 ("a word for the switch", "moss", "yes"), ("a number for the switch", "moss", 1),
                 ("no value for the switch", "moss", None)]
        for name, member_id, on in cases:
            with self.subTest(name):
                answer = self.switch(north, member_id, on)
                self.assertEqual((answer.code, answer.data), refused(422, "invalid_setting"))
        self.assertFalse([row for row in self.rows().values() if row["asks"]])
        for on in (True, False):
            with self.subTest(on=on):
                answer = self.switch(north, "moss", on)
                self.assertEqual((answer.code, answer.data["member"]["asks"]), (200, on))
                self.assertEqual({member_id: row["asks"] for member_id, row in self.rows().items()},
                                 {"moss": on, "desk": False, OUT: False,
                                  records.OUTSIDE_PREFIX + OPERATOR["id"]: False})


class EveryRouteTests(MembersCase):
    def test_the_writes_refuse_a_lower_role_a_stale_revision_a_cut_and_a_room_with_none(self):
        north = self.north
        self.local(north, LOCAL)
        self.assertEqual(self.deliver(north), "taken")
        self.assertEqual(self.decide(north, AGENT, "confirm").code, 200)
        self.assertTrue(self.rows()[OUT]["active"])
        writes = {"handle": lambda **more: self.decide(north, AGENT, "remove", **more),
                  "asks": lambda **more: self.switch(north, "moss", True, **more)}

        def check(code, word, **more):
            for name, write in writes.items():
                with self.subTest(name, **more):
                    answer = write(**more)
                    self.assertEqual((answer.code, answer.data), refused(code, word))

        for role in ("viewer", "operator"):
            for name, handler in (("handle", api_members.handle), ("asks", api_members.asks)):
                with self.subTest(name, role=role):
                    answer = call(handler, {"revision": north.revision}, role=role)
                    self.assertEqual((answer.code, answer.data), refused(403, "exchange_not_owner"))
        check(409, "stale_revision", revision=north.revision + 1)
        check(409, "stale_revision", revision=True)
        check(404, "no_exchange", room="nowhere")
        answer = call(api_members.members, role="viewer", room="nowhere")
        self.assertEqual((answer.code, answer.data), refused(404, "no_exchange"))
        north.keys.cut()
        check(409, "exchange_cut")
        # The room stays readable after the cut, nothing was changed, and no outside member is active.
        row = self.rows()[OUT]
        self.assertEqual((row["state"], row["active"], self.rows()["moss"]["asks"]), ("confirmed", False, False))

    def test_a_table_that_cannot_be_read_refuses(self):
        north = self.north
        self.local(north, LOCAL)
        self.assertEqual(self.deliver(north), "taken")
        with store.transaction(ROOM) as tx:
            tx.execute("ALTER TABLE exchange_members RENAME TO elsewhere")
        for name, answer in (("members", call(api_members.members, role="viewer")),
                             ("handle", self.decide(north, AGENT, "refuse")),
                             ("asks", self.switch(north, "moss", True))):
            with self.subTest(name):
                self.assertEqual((answer.code, answer.data), refused(503, "exchange_unavailable"))


if __name__ == "__main__":
    unittest.main()
