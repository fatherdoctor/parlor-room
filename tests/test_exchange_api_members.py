"""The routes of the people of an exchange room: the Confirm of a pairing, both rosters, the decision about a
proposal, and the asks switch (docs/designs/v05-exchange-room.md, section 3.12; task 23 of its section 7).

Each room uses the running exchange, temporary pairing files and a real inbox and outbox.
"""

import json
import secrets
import tempfile
import unittest
from contextlib import ExitStack, contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room.exchange import (api, api_members, api_settings, envelope, inbox, keys, outbox, records,
                                  roster, running)
from parlor_room.room import store
from parlor_room.room.pipeline import Refusal
from parlor_room.routes import Request

from test_exchange_api import ApiCase
from test_exchange_running import configure


FIXTURE = json.loads(Path(__file__).with_name("fixtures").joinpath("exchange_contract.json").read_text())
ROOM = FIXTURE["room"]
STATEMENT = FIXTURE["envelopes"]["roster"]
AGENT, OPERATOR = STATEMENT["members"]
OUT = records.OUTSIDE_PREFIX + AGENT["id"]
# A local agent of North, and its operator entry.
LOCAL = {**{name: AGENT[name] for name in records.ROSTER_MEMBER_FIELDS[2:]}, "member_id": "moss", "name": "Rivet"}
DESK = {**{name: OPERATOR[name] for name in records.ROSTER_MEMBER_FIELDS[2:]}, "member_id": "desk",
        "name": "Kite"}
PLACES = "max_outside_members"
PAIR, CHANGE = records.CONFIRM_KINDS     # a new pairing, and a key change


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
        self.registry = self.enterContext(ExitStack())
        self.addCleanup(store.configure, ())

    def invited(self):
        self.registry.close()
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory(dir="."))).resolve()
        settings = configure(self.folder)
        self.room = settings.rooms[0]
        site = self.registry.enter_context(running.registered(self.room, settings))
        self.invitation = site.keys.invite()
        self.other = keys.Keys(self.folder / "south", ROOM, "south", "Kite")
        self.other.accept(self.invitation)
        self.n = 1
        return site

    def offer(self, source, n, category, **fields):
        row = source.record()
        value = keys.send_key(bytes.fromhex(row["secret"]), row["pair"], row["site"], 1)
        return envelope.build(value, dict(v=records.CONTRACT_VERSION, pair=row["pair"], origin=row["site"],
                                          epoch=1, n=n, type=category, sent=int(store.CLOCK()), **fields))

    def hello(self, sender, n):
        """The hello of a site, which says `confirmed` only when its own key file does."""
        row = sender.record()
        return self.offer(sender, n, "hello", label=sender.label, site_slug=row["site_slug"],
                          release="1", formats=[records.CONTRACT_VERSION], features=[],
                          confirmed=row["state"] == "confirmed", prev_last=0)

    def partner_confirms(self):
        row = self.other.record()
        self.other.confirm(row["pair"], row["revision"], through=0, apply=lambda row, intent: None)

    def take(self, site, offer):
        result = inbox.take(ROOM, *offer, pair=site.pair)
        if result in ("taken", "unknown_member"):
            self.n += 1
        return result

    def pinned(self, confirmed=False):
        site = self.invited()
        if confirmed:
            self.partner_confirms()
        self.assertEqual(self.take(site, self.hello(self.other, self.n)), "taken")
        return site

    def second_site(self, site):
        other = keys.Keys(self.folder / "west", ROOM, "west", "Scout")
        other.accept(self.invitation)
        self.assertEqual(self.take(site, self.hello(other, 1)), "origin")

    def start(self):
        site = self.pinned(confirmed=True)
        self.assertEqual(call(api_members.confirm, self.open(site)[1]).code, 200)
        return site

    def open(self, site):
        """The open confirmation as the owner's page reads it, and the body that confirms it."""
        answer = call(api.status)
        self.assertEqual(answer.code, 200)
        pending = answer.data["pending_confirm"]
        self.assertEqual(pending["pair"], site.pair)
        return pending, {"pair": pending["pair"], "revision": pending["revision"]}

    def said(self, site):
        """Every envelope that this site numbered, as its payload."""
        with store.transaction(ROOM) as tx:
            return [json.loads(row["line"]) for row in outbox.envelopes(tx, site.pair, (0, 0))]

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
            book.sync_local(members, pairing=site.keys.record())
            return book.statement()["members"]

    def proposal(self, **changes):
        fields = {name: changes.get(name, STATEMENT[name]) for name in records.TYPE_FIELDS["roster"][0]}
        return self.offer(self.other, self.n, "roster", **fields)

    def deliver(self, site, **changes):
        return self.take(site, self.proposal(**changes))

    def post(self, site):
        return self.take(site, self.offer(self.other, self.n, "message", sender=AGENT["id"],
                                          msg_id=secrets.token_hex(16), kind="message", body="A review.",
                                          seen={"epoch": 1, "n": 1}))

    def messages(self):
        with store.transaction(ROOM) as tx:
            return [row[0] for row in tx.execute("SELECT body FROM messages")]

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


class ConfirmTests(MembersCase):
    def message(self):
        """One more stored message of the room: its `seq`."""
        with store.transaction(ROOM) as tx:
            return tx.execute(
                "INSERT INTO messages (msg_id, sender_id, sender_role, client_msg_id, kind, body, mentions,"
                " created_at) VALUES (?, 'desk', 'operator', ?, 'message', 'An invented line.', '[]', ?)",
                (secrets.token_hex(16), secrets.token_hex(16), tx.now)).lastrowid

    def ready(self, kind, distrust=False):
        """A site whose confirmation of this kind is open, and the newest message from before its pairing. A
        key change comes after a Confirm of the pairing through the route, one more message, and three settled
        envelopes of South."""
        site = self.pinned()
        newest = self.message()
        if kind == CHANGE:
            self.assertEqual(call(api_members.confirm, self.open(site)[1]).code, 200)
            self.message()
            self.partner_confirms()
            self.assertEqual(self.take(site, self.hello(self.other, self.n)), "taken")
            self.assertEqual(self.deliver(site), "taken")
            site.keys.rekey(distrust=distrust)
        return site, newest

    def boundary(self, site):
        """The message up to which nothing of the room ever leaves, as the outbox stored it."""
        with store.transaction(ROOM) as tx:
            return outbox.confirm(tx, site.keys.record())

    def assert_confirmed(self, site, body, epoch, prev_last, newest):
        """The key file says `confirmed` one revision on, the one `hello` of that epoch says so to the partner,
        and the boundary of the chat is the newest message from before the pairing."""
        record = site.keys.record()
        self.assertEqual((record["state"], record["revision"]), ("confirmed", body["revision"] + 1))
        said = self.said(site)
        self.assertEqual([(line["type"], line["epoch"], line["n"]) for line in said],
                         [("hello", 1, n) for n in range(1, prev_last + 1)] + [("hello", epoch, 1)])
        self.assertEqual((said[-1]["confirmed"], said[-1]["prev_last"], said[-1]["site_slug"]),
                         (True, prev_last, "north"))
        self.assertEqual(self.boundary(site), newest)
        if epoch == 2:
            self.assertEqual(site.keys.intent_record()["settled"], 3)

    def test_confirm_takes_the_room_the_pair_and_the_revision_for_a_pairing_and_for_a_key_change(self):
        # Kind, distrust, the epoch of the hello, and its prev_last.
        cases = [(PAIR, False, 1, 0), (CHANGE, False, 2, 1), (CHANGE, True, 2, 1)]
        for kind, distrust, epoch, prev_last in cases:
            with self.subTest(kind=kind, distrust=distrust):
                site, newest = self.ready(kind, distrust)
                pending, body = self.open(site)
                self.assertEqual((pending["kind"], pending["distrust"]), (kind, distrust))
                answer = call(api_members.confirm, body)
                self.assertEqual((answer.code, answer.data), (200, {"state": "confirmed"}))
                # A second Confirm fits no state, and says nothing more to the partner.
                again = call(api_members.confirm, {**body, "revision": site.revision})
                self.assertEqual((again.code, again.data), refused(409, "exchange_state"))
                self.assert_confirmed(site, body, epoch, prev_last, newest)

    def test_a_confirm_that_failed_is_finished_by_the_next_one(self):
        def refuse(tx):
            tx.rollback()
            raise Refusal(503, "policy_unavailable")

        broken = {"side_effect": OSError("an invented reason")}
        # What fails once, and whether the room's part was stored before it: the write of the room, the commit of
        # the room, and the write of the key file.
        commit = ("the commit", lambda: patch.object(store.Transaction, "commit", refuse), False)
        key_file = ("the key file", lambda: patch.object(keys.Keys, "_save", **broken), True)
        cases = [(PAIR, 1, 0, ("the room", lambda: patch.object(outbox, "number", **broken), False)),
                 (CHANGE, 2, 1, ("the room", lambda: patch.object(outbox, "start_epoch", **broken), False)),
                 (PAIR, 1, 0, commit), (CHANGE, 2, 1, commit), (PAIR, 1, 0, key_file), (CHANGE, 2, 1, key_file)]
        runs = [(distrust, *case) for case in cases for distrust in ((False, True) if case[0] == CHANGE else (False,))]
        for distrust, kind, epoch, prev_last, (what, failing, stored) in runs:
            with self.subTest(kind=kind, distrust=distrust, fails=what):
                site, newest = self.ready(kind, distrust)
                _, body = self.open(site)
                before, said = site.keys.record(), self.said(site)
                with failing():
                    answer = call(api_members.confirm, body)
                self.assertEqual((answer.code, answer.data), refused(503, "exchange_unavailable"))
                # Nothing is confirmed, the approval is kept with its numbers, and the `hello` is stored whole
                # or not at all.
                self.assertEqual(site.keys.record(), before)
                self.assertEqual(len(self.said(site)), len(said) + stored)
                self.message()
                if kind == CHANGE and not stored:
                    # The old epoch can still number a hello until the new epoch commits.
                    fields = {name: said[-1][name] for name in records.TYPE_FIELDS["hello"][0]
                              if name != "prev_last"}
                    with store.transaction(ROOM) as tx:
                        position = outbox.number(tx, site.keys.record(), "hello", fields)
                    prev_last += 1
                    self.assertEqual(position, records.Position(1, prev_last))
                # Retry the same approval with the original chat boundary and the live outbox bound.
                answer = call(api_members.confirm, body)
                self.assertEqual((answer.code, answer.data), (200, {"state": "confirmed"}))
                self.assert_confirmed(site, body, epoch, prev_last, newest)

    def test_pairing_changes_while_waiting_for_the_room_writer(self):
        transaction = api_settings.room_tx

        def before_writer(room):
            change()
            return transaction(room)

        for action in ("pair", "handle", "asks"):
            for event in (("origin", "cut") if action == "pair" else ("cut", "rekey")):
                with self.subTest(action=action, event=event):
                    site = self.pinned()
                    _, body = self.open(site)
                    if action == "pair":
                        if event == "origin":
                            change = lambda: self.second_site(site)
                            word = "exchange_state"
                        else:
                            change = site.keys.cut
                            word = "exchange_cut"
                        send = lambda: call(api_members.confirm, body)
                    else:
                        self.assertEqual(call(api_members.confirm, body).code, 200)
                        self.local(site, LOCAL)
                        with self.book(site) as book:
                            book.receive(STATEMENT)
                        change = site.keys.cut if event == "cut" else site.keys.rekey
                        word = "exchange_cut" if event == "cut" else "stale_revision"
                        if action == "handle":
                            send = lambda: self.decide(site, AGENT, "confirm")
                        else:
                            send = lambda: self.switch(site, "moss", True)
                    before = self.rows()
                    with patch.object(api_settings, "room_tx", before_writer):
                        answer = send()
                    self.assertEqual((answer.code, answer.data), refused(409, word))
                    self.assertEqual(self.rows(), before)
                    if action == "pair":
                        state = "cut" if event == "cut" else "invited"
                        self.assertEqual((site.state, site.keys.intent_record(), self.said(site)), (state, None, []))

    def test_a_second_site_between_the_two_transactions_of_a_confirm_is_refused(self):
        site = self.pinned()
        _, body = self.open(site)
        record, transaction, opened = site.keys.record(), api_settings.room_tx, []

        def between(room):
            opened.append(room)
            if len(opened) == 2:
                # The first transaction kept the approval, and no lock is held now.
                self.assertIsNotNone(site.keys.intent_record())
                self.second_site(site)
            return transaction(room)

        with patch.object(api_settings, "room_tx", between):
            answer = call(api_members.confirm, body)
        self.assertEqual(len(opened), 2)
        self.assertEqual((answer.code, answer.data), refused(409, "exchange_state"))
        self.assertEqual(site.keys.record(), record)
        # The intent that stayed does not let the next Confirm through.
        answer = call(api_members.confirm, body)
        self.assertEqual((answer.code, answer.data), refused(409, "exchange_state"))
        self.assertEqual(site.keys.record(), record)

    def test_confirm_with_an_unreadable_setting_confirms_nothing(self):
        site, _ = self.ready(PAIR)
        _, body = self.open(site)
        record = site.keys.record()
        self.setting("many")
        answer = call(api_members.confirm, body)
        self.assertEqual((answer.code, answer.data), refused(503, "exchange_unavailable"))
        self.assertEqual(site.keys.record(), record)
        self.setting(1)
        self.assertEqual(call(api_members.confirm, body).code, 200)

    def test_confirm_reports_an_unreadable_intent_as_unavailable(self):
        site, _ = self.ready(PAIR)
        _, body = self.open(site)
        with patch.object(outbox, "number", side_effect=OSError("an invented reason")):
            self.assertEqual(call(api_members.confirm, body).code, 503)
        site.keys.intent.path.write_text("{")
        answer = call(api_members.confirm, body)
        self.assertEqual((answer.code, answer.data), refused(503, "exchange_unavailable"))
        self.assertEqual((site.state, self.said(site)), ("invited", []))

    def test_rekey_confirm_refuses_digits_and_pairing_material(self):
        site, _ = self.ready(CHANGE)
        pending, body = self.open(site)
        record = site.keys.record()
        private = records.PAIR_FILE_PRIVATE[0]
        before = self.said(site)
        for extra in ({"digits": pending["digits"]}, {private: record["next"][private]}):
            answer = call(api_members.confirm, {**body, **extra})
            self.assertEqual((answer.code, answer.data), refused(409, "exchange_state"))
        self.assertEqual((site.keys.record(), site.keys.intent_record(), self.said(site)), (record, None, before))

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
        self.second_site(north)
        answer = call(api_members.confirm, {**body, "revision": north.revision})
        self.assertEqual((answer.code, answer.data), refused(409, "exchange_state"))
        # None of these confirmed anything, kept an approval or said a word to the partner.
        self.assertEqual((north.keys.record(), north.keys.intent_record(), self.said(north)), (record, None, []))
        north.keys.cut()
        answer = call(api_members.confirm, {**body, "revision": north.revision})
        self.assertEqual((answer.code, answer.data), refused(409, "exchange_cut"))
        # Before a partner is pinned there are no digits to compare and nothing to confirm.
        fresh = self.invited()
        answer = call(api_members.confirm, {"pair": fresh.pair, "revision": fresh.revision})
        self.assertEqual((answer.code, answer.data, fresh.state), (*refused(409, "exchange_state"), "invited"))


class HandleTests(MembersCase):
    def test_each_decision_needs_the_rev_of_the_proposal_as_it_is_now(self):
        north = self.pinned(confirmed=True)
        own = self.local(north, LOCAL)[0]
        self.assertEqual(call(api_members.confirm, self.open(north)[1]).code, 200)
        said = self.said(north)
        self.assertEqual([(line["type"], line["n"]) for line in said], [("hello", 1), ("roster", 2)])
        self.assertEqual(said[-1]["members"], [own])
        self.assertEqual(said[-1]["takes"], {name: records.BORDER[name].default for name in records.TAKES_FIELDS})
        api_settings.posted(self.room, {"change": {"show_limits": False}, "revision": 0})
        proposals = {"confirm": outside(1, "review", "Juniper"), "refuse": outside(2, "draft", "Scout"),
                     "remove": outside(3, "notes", "Pebble")}
        self.assertEqual(self.deliver(north, members=[*proposals.values(), OPERATOR]), "taken")
        expected = {"confirm": ("confirmed", 1, True), "refuse": ("refused", None, False),
                    "remove": ("refused", None, False)}
        for n, (decision, member) in enumerate(proposals.items(), 3):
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
                statement = self.said(north)[-1]
                self.assertIsNone(statement["takes"])
                self.assertEqual((statement["type"], statement["n"], statement["members"], statement["confirmed"]),
                                 ("roster", n, [own],
                                  [{"id": proposals["confirm"]["id"], "rev": 1}]))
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
        north = self.start()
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
        # A removal needs no number.
        self.assertEqual(self.decide(north, AGENT, "remove").data["member"]["state"], "refused")
        self.assertFalse(self.asked(north, AGENT["id"]))
        self.setting(2)
        self.assertEqual(self.decide(north, free, "confirm").data["member"]["state"], "confirmed")
        self.assertTrue(self.asked(north, free["id"]))

    def test_f22_a_member_that_is_not_confirmed_at_its_rev_posts_nothing_and_is_not_active(self):
        north = self.start()
        self.assertEqual(self.deliver(north), "taken")
        # Named by the partner and not confirmed here: the proposal, and no message of it.
        row = self.rows()[OUT]
        self.assertEqual((row["state"], row["active"], row["address"], row["taken_here"]),
                         ("proposed", False, "@south/review", False))
        self.assertEqual((self.post(north), self.messages()), ("unknown_member", []))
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
        self.assertEqual(len(self.messages()), 2)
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


class HeldRosterTests(ApiCase):
    def test_f17_a_held_stream_changes_no_roster_until_the_owner_fetches_again(self):
        def rosters():
            data = call(api_members.members, role="viewer").data
            return {where: data[where] for where in records.MEMBER_SITES}

        def scout():
            return next(row for row in rosters()["local"] if row["member_id"] == "scout")

        self.confirm()
        self.site.need()        # states the members of this site
        said = [{"id": scout()["crossing_id"], "rev": scout()["rev"]}]
        members = [dict(AGENT, handle="notes"), dict(OPERATOR, name="Kite")]
        self.take(self.offer(2, "roster", members=members, confirmed=[], takes=None))
        # Each held statement would change both rosters: it adds a member, and confirms the local agent or no longer.
        cases = (("bad_mac", said, "confirmed"), ("too_large", [], "proposed"))
        for n, (why, confirmed, state) in enumerate(cases, 3):
            with self.subTest(why=why):
                before = rosters()
                self.assertNotEqual(scout()["state"], state)
                members.append(outside(n, "draft" + str(n), "Pebble"))
                offer = self.offer(n, "roster", members=members, confirmed=confirmed, takes=None)
                damaged = (offer._replace(line=b"x" * (records.MAX_LINE + 1)) if why == "too_large"
                           else offer._replace(mac="0" * records.MAC_HEX))
                self.take(damaged, why)
                self.assertEqual(rosters(), before)
                shown = self.status()
                self.assertEqual((shown["link"], shown["held"]),
                                 ("held", {"origin": self.site.partner, "epoch": 1, "n": n, "why": why}))
                self.take(offer, "held")
                self.assertEqual(rosters(), before)
                answer = self.write(api_members.handle, crossing_id=members[n - 3]["id"], decision="confirm", rev=1)
                self.assertEqual(answer.code, 200)
                answer = self.write(api.hold, pair=self.site.pair, origin=self.site.partner, epoch=1,
                                    held_n=n, action="again")
                self.assertEqual(answer.code, 200)
                self.take(offer)
                self.assertEqual(len(rosters()["outside"]), len(before["outside"]) + 1)
                self.assertEqual(scout()["state"], state)


class AsksTests(MembersCase):
    def test_asks_is_a_switch_of_a_local_agent_only(self):
        north = self.start()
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
        north = self.start()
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
        north = self.start()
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
