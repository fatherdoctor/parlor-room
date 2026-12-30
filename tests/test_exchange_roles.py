"""Who may do what in an exchange room, which act waits for a passkey, and under which ID a person crosses
(docs/designs/v05-exchange-room.md, sections 3.2, 3.12 and C4.2; task 33 of its section 7).

The routes are asked through a real server on this computer, with real accounts of each role. Where a route needs
a running exchange, it uses a temporary pairing file. The crossing IDs are read from the envelopes of the
real outbox. Every site, account and text is invented, and every private value is made at run time.
"""

import hmac
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode

from parlor_room import routes
from parlor_room.exchange import api, api_members, border, keys, outbox, records, roster, running
from parlor_room.room import store
from parlor_room.server import api_table

import exchange_fakes as fakes
from exchange_fakes import ROOM
from passkey_site import PasskeySite
from test_exchange_outbox import MARK, OutboxCase
from test_exchange_running import configure


ROLES = ("viewer", "operator", "owner")
# The invented accounts below the owner, by role.
PEOPLE = {"viewer": "moss", "operator": "kite"}
STATUS, CONFIRM, ASKS, CUT = (f"/api/exchange/{name}" for name in ("status", "confirm", "asks", "cut"))
# The field of the key file under which an account is keyed. It is named by the record and never written here.
LOCAL = records.PAIR_FILE_PRIVATE[1]


class SiteCase(PasskeySite):
    def accepted(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory(dir="."))).resolve()
        settings = configure(folder)
        self.addCleanup(store.configure, ())
        site = self.enterContext(running.registered(settings.rooms[0], settings))
        site.keys.accept(keys.Keys(folder / "other", ROOM, "south", "Kite").invite())
        return site

    def ask(self, method, path, cookie, **fields):
        """One request: the status and the answer. A read names its room in the query, a write in the body."""
        if method == "GET":
            return self.call(f"{path}?{urlencode(fields)}", method="GET", cookie=cookie)[:2]
        return self.call(path, fields, cookie=cookie)[:2]


class RoleTests(SiteCase):
    def setUp(self):
        super().setUp()
        self.cookies = {None: None, "owner": self.old}
        for role, account in PEOPLE.items():
            self.access.change(lambda data: data["accounts"].append({
                "id": account, "label": account.title(), "role": role, "enabled": True, "mail": [], "revision": 1}))
            self.cookies[role] = self.access.redeem(self.access.issue(account=account))

    def test_every_route_answers_each_role_and_nobody_without_a_session(self):
        for method, path, minimum in records.ROUTES:
            for who in (None, *ROLES):
                with self.subTest(method=method, path=path, who=who):
                    status, answer = self.ask(method, path, self.cookies[who], room="nowhere")
                    if who is None:
                        self.assertEqual(status, 401)
                    elif routes.permitted(who, minimum):
                        # The role is enough, so the handler answers: this site has no such exchange.
                        self.assertEqual((status, answer["error"]), (404, "no_exchange"))
                    else:
                        self.assertEqual((status, answer["error"]), (403, "not_allowed"))

    def test_the_status_keeps_the_revision_and_the_open_confirmation_for_the_owner(self):
        site = self.accepted()
        digits = api.pending_confirm(site.keys.record())["digits"]
        self.assertTrue(digits)
        for who in ROLES:
            with self.subTest(who=who):
                status, answer = self.ask("GET", STATUS, self.cookies[who], room=ROOM)
                self.assertEqual(status, 200)
                owner = who == "owner"
                self.assertEqual(("revision" in answer, "pending_confirm" in answer), (owner, owner))
                self.assertEqual(digits in json.dumps(answer), owner)
                self.assertIn("exchange", answer)


class TouchTests(SiteCase):
    def test_in_passkey_mode_the_cut_waits_for_nothing_and_what_gives_waits_for_a_touch(self):
        device, cookie = self.turn_on()
        site = self.accepted()
        with site._writer() as (tx, row):
            site.keys.confirm(row["pair"], row["revision"], through=0, apply=api_members.room_part(tx, site))
        site.keys.rekey()
        before = site.keys.record()
        shown = site.revision
        confirm = {"room": ROOM, "pair": site.pair, "revision": shown}
        # (the route, its body, what answers without a touch). A switch that is turned off reaches its handler,
        # which refuses the revision that no page read.
        table = ((CONFIRM, confirm, (401, "touch_needed")),
                 (ASKS, {"room": ROOM, "member_id": "juniper", "on": True, "revision": shown}, (401, "touch_needed")),
                 (ASKS, {"room": ROOM, "member_id": "juniper", "on": False, "revision": shown + 1},
                  (409, "stale_revision")))
        for path, body, expected in table:
            with self.subTest(path=path, on=body.get("on")):
                status, answer = self.ask("POST", path, cookie, **body)
                self.assertEqual((status, answer["error"]), expected)
        # Nothing was confirmed, and nothing else moved.
        self.assertEqual(site.keys.record(), before)
        self.assertEqual((site.state, site.revision, site.keys.intent_record()), ("confirmed", shown, None))

        self.assertEqual(self.ask("POST", CUT, cookie, room=ROOM, revision=shown), (200, {"state": "cut"}))
        self.assertEqual(site.state, "cut")

        # With its touch the Confirm reaches the handler, and the cut holds there.
        proof = self.touch_for(CONFIRM, confirm, cookie, device)[1]
        status, answer, fresh, _ = self.call(CONFIRM, confirm, cookie=cookie, touch=proof)
        self.assertEqual((status, answer["error"]), (409, "exchange_cut"))
        self.assertTrue(fresh)
        self.assertEqual(site.state, "cut")


class TableTests(unittest.TestCase):
    def test_a_table_with_another_touch_of_the_exchange_does_not_start(self):
        table = api_table()
        routes.check_permissions(table)
        confirm, asks, cut = (("POST", path) for path in (CONFIRM, ASKS, CUT))
        passing = replace(table[confirm], touch=lambda request: False)
        # (the case, the table, the rows that differ, the route that the error names)
        cases = (("the cut waits for a touch", table, {cut: ("owner", "touch")}, CUT),
                 ("a Confirm without a touch", table, {confirm: "owner"}, CONFIRM),
                 ("the asks switch without a touch", table, {asks: "owner"}, ASKS),
                 ("a rule that lets a Confirm pass", {**table, confirm: passing}, {}, CONFIRM))
        for name, routes_of_case, rows, named in cases:
            with (self.subTest(name), patch.dict(routes.PERMISSIONS, rows),
                  self.assertRaisesRegex(ValueError, f"POST {named} ")):
                routes.check_permissions(routes_of_case)


class CrossingTests(OutboxCase):
    def test_each_account_crosses_under_its_own_keyed_id_and_nothing_else_of_it(self):
        self.confirm()
        self.partner()
        with self.tx() as tx:
            border.ensure_schema(tx)    # the numbers that an admission reads
        record = self.north.keys.record()
        rivet, moss, kite, scout = (f"{MARK}-account-{name}" for name in ("rivet", "moss", "kite", "scout"))
        operator = records.MEMBER_ROLES[1]
        profiles = [{"member_id": account, "role": operator, "name": f"{account} label"}
                    for account in (rivet, moss)]
        with self.tx() as tx:
            local = roster.Roster(tx, record["pair"])
            local.sync_local(profiles, pairing=record)
            statement = local.statement()
            outbox.number(tx, record, "roster", statement)
            accepted = [{field: proposal[field] for field in records.ROSTER_CONFIRMED_FIELDS}
                        for proposal in statement["members"]]
            confirmation = self.north.from_partner("roster", confirmed=accepted)
            local.receive(json.loads(confirmation.line))
        self.member(kite, crossing_id="0" * 12)     # an entry under an ID that is not the keyed one
        for body, account in (("One.", rivet), ("Two.", moss), ("Three.", rivet), ("Four.", kite), ("Five.", scout)):
            self.post(body, account, role="operator")
        self.assertEqual(len(self.export()), 3)
        rows = self.rows()
        statement, *messages = self.payloads()
        sent = {payload["body"]: payload["sender"] for payload in messages}
        # What the roster does not state under the keyed ID stays, and no other ID stands in for it.
        self.assertEqual(set(sent), {"One.", "Two.", "Three."})
        self.assertEqual(len(self.outbound()), 3)

        def keyed(pairing, account):
            return hmac.new(bytes.fromhex(pairing[LOCAL]), account.encode("utf-8"), "sha256").hexdigest()[:12]

        self.assertEqual((sent["One."], sent["Two."], sent["Three."]),
                         (keyed(record, rivet), keyed(record, moss), keyed(record, rivet)))
        self.assertNotEqual(sent["One."], sent["Two."])
        for sender in sent.values():
            self.assertTrue(records.CROSSING_ID.fullmatch(sender))
        # Another pairing has another local value, so the same account is another ID there.
        other = fakes.two_sites()[0].keys.record()
        self.assertNotEqual(outbox.account_crossing_id(other, rivet), sent["One."])
        # No account ID and no label: every name of this site that the room knows carries the mark.
        for row in rows:
            self.assertNotIn(MARK.encode(), row["line"])
            self.assertNotIn(record[LOCAL].encode(), row["line"])
        # South takes them from the two operator entries that it confirmed.
        self.assertEqual({proposal["id"] for proposal in statement["members"]}, set(sent.values()))
        for proposal in statement["members"]:
            self.assertEqual(proposal["name"], self.room.exchange.operator_name)
            self.south.roster.rows.append({**proposal, "site": records.MEMBER_SITES[1],
                                           "crossing_id": proposal["id"], "confirmed_rev": proposal["rev"],
                                           "state": records.MEMBER_STATES[1]})
        self.assert_south_takes(rows)


if __name__ == "__main__":
    unittest.main()
