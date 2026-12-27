"""Which acts ask for a touch, one "Allow" for several agents, and the history (docs/designs/sign-in.md, section 8)."""

import unittest
from unittest.mock import patch

from parlor_room import access_api, audit, challenges, registry
from parlor_room.onboard import powers
from passkey_fakes import text
from passkey_site import NAME, ORIGIN, PasskeySite, encode_touch, raw
from test_agent_tokens import TapCase, open_gate
from test_registry import OWNER, Room

ALLOW, POWERS, UPDATE = "/api/agents/allow", "/api/agents/powers", "/api/accounts/update"
REVOKE, ACCOUNTS = "/api/devices/revoke", "/api/accounts"
PAIRS = [{"id": "box-1", "label": "Garden"}, {"id": "box-2", "label": "Desk"}]
SIGNED_OUT = (401, {"error": "Open a one-time Parlor Room link"})


def agent(name, handle=None):
    return {"agent": name, "handle": handle or name, "write": True, "wake": True}


class TouchActTests(PasskeySite):
    link = TapCase.link

    def config(self, folder):
        self.room = Room(send=True, max_sessions=8)
        self.addCleanup(self.room.temp.cleanup)
        return {**super().config(folder), "schema": 1, "registrations": [self.room.grant]}

    def setUp(self):
        for owner, name, value in ((powers, "own_account", lambda: OWNER), (powers, "CHECK_SECONDS", 0),
                                   (registry, "SCAN_SECONDS", 0), (audit, "_STRICT_FIELDS", True),
                                   (access_api, "mail_pairs", lambda settings: PAIRS),
                                   (challenges, "PEER_LIMIT", 1000)):  # Some are asked for and never answered.
            self.enterContext(patch.object(owner, name, value))
        super().setUp()
        open_gate(self, self.room)
        for name in ("rivet", "scout"):
            self.link(name)

    def send(self, path, data, who, touched=True):
        """Send as `who`, a list of device and cookie; answer the touch that the site asks for, when `touched`."""
        status, body, fresh, _ = self.call(path, data, cookie=who[1])
        asked = body.get("error") == "touch_needed"
        if asked and touched:
            assertion = who[0].assertion(raw(body["publicKey"]["challenge"]), ORIGIN, NAME)
            status, body, fresh, _ = self.call(path, data, cookie=who[1], touch=encode_touch(assertion))
        who[1] = fresh or who[1]
        return asked, status, body

    def update(self, account="moss", **changes):
        found = next((row for row in self.access.read()["accounts"] if row["id"] == account), {"revision": 1})
        return {"account": account, "revision": found["revision"], **changes}

    def device_of(self, who):
        return self.access.principal(who[1]).device_id

    def agents(self):
        return {name: (tap.state, tap.write, tap.wake) for name, tap in self.settings.powers.look().taps.items()}

    def state(self):
        record = self.access.read()
        return record["accounts"], [row["id"] for row in record["devices"]], self.agents()

    def acts(self):
        """The rows of the table: the request, whether it asks for a touch, and the answer."""
        spare, u = self.access.principal(self.spare).device_id, self.update
        return ((ALLOW, lambda: agent("rivet"), True, 200),
                (POWERS, lambda: {"agent": "rivet", "write": False}, False, 200),
                (POWERS, lambda: {"agent": "rivet", "write": True}, True, 200),
                ("/api/agents/take-back", lambda: {"agent": "rivet"}, False, 200),
                ("/api/agents/not-now", lambda: {"agent": "scout"}, False, 200),
                (UPDATE, lambda: u(label="Juniper"), False, 200), (UPDATE, lambda: u(role="operator"), True, 200),
                (UPDATE, lambda: u(mail=["box-1"]), True, 200), (UPDATE, lambda: u(mail=[]), False, 200),
                (UPDATE, lambda: u(enabled=False), False, 200), (UPDATE, lambda: u(enabled=True), True, 200),
                (UPDATE, lambda: u("nobody", label="Kite"), True, 404), (ACCOUNTS, dict, True, 503),
                (REVOKE, lambda: {"device": spare}, False, 200),
                (REVOKE, lambda: {"device": self.device_of(self.pebble)}, True, 200))

    def people(self):
        self.owner_who = list(self.turn_on())
        self.spare = self.sign_in(self.owner_who[0])
        self.moss = list(self.add_person("moss", "viewer", 2, second_key=True))
        self.pebble = list(self.add_person("pebble", "viewer", 3))  # Nobody changes this account.

    def test_what_gives_asks_for_a_touch_and_what_takes_away_does_not(self):
        self.people()
        # For everybody but an owner another person's device is as unknown as none, with no touch asked.
        for wanted in (self.device_of(self.owner_who), "0" * 12):
            self.assertEqual(self.send(REVOKE, {"device": wanted}, self.moss), (False, 404, {"error": "unknown_device"}))
        for path, data, asks, status in self.acts():
            with self.subTest(path=path, data=data()):
                before, body = self.state(), data()
                asked, found, answer = self.send(path, body, self.owner_who, touched=False)
                self.assertEqual(asked, asks)
                if asked:
                    self.assertEqual(self.state(), before)
                    found = self.send(path, body, self.owner_who)[1]
                self.assertEqual(found, status)
                self.assertEqual(self.state() != before, status == 200)

    def test_a_touch_for_one_agent_or_role_does_nothing_for_another(self):
        self.people()
        for path, touched, sent in ((ALLOW, agent("rivet"), agent("scout")),
                                    (UPDATE, self.update(role="operator"), self.update(role="owner"))):
            with self.subTest(path=path):
                before = self.state()
                _, proof = self.touch_for(path, touched, self.owner_who[1], self.owner_who[0])
                self.assertEqual(self.call(path, sent, cookie=self.owner_who[1], touch=proof)[0], 401)
                self.assertEqual(self.state(), before)

    def test_one_touch_allows_several_agents_or_none(self):
        self.people()
        before = self.agents()
        for entries, error, about in (
                ([agent("rivet"), agent("nobody")], "unknown_agent", None),
                ([agent("rivet"), agent("scout", "rivet")], "handle_taken", "scout"),
                ([agent("rivet"), agent("rivet", "kite")], "invalid_setting", "rivet"),
                ([], "invalid_setting", None)):
            with self.subTest(error=error, entries=len(entries)):
                body = self.send(ALLOW, {"agents": entries}, self.owner_who)[2]
                self.assertEqual((body["error"], body.get("refused"), self.agents()), (error, about, before))
        both = {"agents": [agent("rivet"), agent("scout")]}
        # The store fails after it took both rows, before its commit.
        with patch.object(self.settings.powers, "read", side_effect=ValueError("invented")):
            self.assertEqual(self.send(ALLOW, both, self.owner_who)[1], 503)
        self.settings.powers.rows = None  # Read the file again: nothing of the two is in it.
        self.assertEqual(self.agents(), before)

        asked, status, body = self.send(ALLOW, both, self.owner_who)
        self.assertEqual((asked, status, [row["id"] for row in body["agents"]]), (True, 200, ["rivet", "scout"]))
        self.assertEqual(self.agents(), {name: ("allowed", True, True) for name in ("rivet", "scout")})
        self.assertEqual([(r["member_id"], r["result"], r["actor_id"]) for r in self.records()[-2:]],
                         [(name, "accepted", self.owner) for name in ("rivet", "scout")])

    def test_turning_passkeys_on_ends_every_sign_in_that_has_no_passkey(self):
        """The write that turns passkeys on ends every sign-in that has no passkey, of every account. A session that
        a passkey made is its own, and it stays."""
        # Juniper signs in with a link, as people did before passkeys were on.
        other = [None, self.add_person("juniper", "viewer", 4, make_passkey=False)[1]]
        self.people()  # The owner's first passkey turns passkeys on.
        for name, cookie, stays in (("the owner's own, from a link", self.old, False),
                                    ("another person's, from a link", other, False),
                                    ("one that a passkey made", self.owner_who[1], True)):
            with self.subTest(name):
                self.assertEqual(self.access.allows(cookie), stays)
        for path, data, _, _ in self.acts():
            with self.subTest(path=path):
                self.assertEqual(self.send(path, data(), other), (False, *SIGNED_OUT))

    def test_an_old_cookie_takes_away_and_gives_nothing(self):
        # A session whose row holds no passkey, as one written before 0.4 does. No link can make one now and the write
        # that turns passkeys on ends them, so the row is written here, after that write.
        self.people()
        old = [None, self.add_person("juniper", "owner", 4, make_passkey=False)[1]]
        self.access.change(lambda data: data["accounts"][1].update(mail=["box-1"]))
        self.assertEqual(self.send(UPDATE, self.update(mail=[]), old)[:2], (False, 200))
        for path, data in ((ALLOW, agent("rivet")), (POWERS, {"agent": "rivet", "wake": True}), (ACCOUNTS, {}),
                           (UPDATE, self.update(role="operator")), (UPDATE, self.update(mail=["box-2"])),
                           (REVOKE, {"device": self.device_of(self.pebble)})):
            with self.subTest(path=path, data=data):
                self.assertEqual(self.send(path, data, old), (False, 403, {"error": "passkey_needed"}))
        self.assertEqual(self.send(REVOKE, {"device": self.device_of(old)}, old)[:2], (False, 200))

    def test_turning_passkeys_on_again_ends_only_what_has_no_passkey(self):
        """The write that turns passkeys on again ends the sign-ins that have no passkey and keeps the ones a passkey
        made, of every account. The first write keeps none, since no passkey is stored yet."""
        self.people()  # Passkeys are on: the owner, moss and pebble each hold a passkey and a session.
        self.access.set_link_mode()  # `parlor-room passkeys off` keeps the passkeys and the sessions.
        none = [None, self.add_person("juniper", "viewer", 4, make_passkey=False)[1]]  # A sign-in with no passkey.
        device = self.device(number=5)  # A new credential ID: the site keeps the passkeys.
        status, _, cookie, _ = self.enroll_with_link(self.access.mode_change_link(), device)
        self.assertEqual(status, 200)
        for name, who, stays in (("the owner's own", self.owner_who[1], True),
                                 ("another person's", self.moss[1], True),
                                 ("one that has no passkey", none[1], False)):
            with self.subTest(name):
                self.assertEqual(self.access.allows(who), stays)
        self.assertTrue(self.access.allows(cookie))

    def test_link_mode_asks_for_nothing_and_leaves_no_act(self):
        self.people()
        self.access.set_link_mode()
        for path, data, _, status in self.acts():
            with self.subTest(path=path):
                self.assertEqual(self.send(path, data(), self.owner_who, touched=False)[:2], (False, status))
        self.assertEqual(self.access.read()["acts"], [])

    def test_a_changed_account_is_in_the_history_with_the_passkey_that_did_it(self):
        self.people()
        second = self.device(account=self.owner, number=4)
        other = [second, self.enroll_with_link(self.access.issue(account=self.owner), second)[2]]
        self.send(UPDATE, self.update(role="operator", mail=["box-2"]), self.owner_who)
        self.send(UPDATE, self.update(label="Juniper", mail=[]), other)
        self.send(UPDATE, self.update(enabled=False), other)
        self.send(UPDATE, self.update(enabled=True), other)
        acts = self.access.read()["acts"]
        self.assertEqual([(a["kind"], a["by"]["passkey"], a["account"], a["change"]) for a in acts], [
            ("account", text(self.owner_who[0].ident), "moss", {"role": ["viewer", "operator"], "mail": ["box-2"]}),
            ("account", text(second.ident), "moss", {"enabled": True})])
        with self.assertRaises(ValueError):  # An act of an account says what it gave.
            self.access.change(lambda data: data["acts"][0].update(change={}))


if __name__ == "__main__":
    unittest.main()
