"""Local removal and its effect on the other site's copy."""

import secrets
from contextlib import contextmanager

import test_exchange_join as join
from parlor_room.exchange import api, records, retention
from parlor_room.room import store
from parlor_room.room.pipeline import Message


TEXT = "The draft is ready to review."
SECRET_SHAPE = records.INVITATION_PREFIX
FOLLOWING = "There is a newer draft."


class RemoveTests(join.JoinTests):
    test_two_sites_pair_talk_ask_change_keys_and_cut = None
    hold_south = False

    def carrier_pass(self, name):
        return not (self.hold_south and name == "south") and super().carrier_pass(name)

    def pair(self, waiting):
        self.start()
        self.invite()
        self.accept()
        self.settle()
        self.confirm("north")
        self.settle()
        self.confirm("south")
        if waiting:
            self.carrier_pass("south")
            self.carrier_pass("north")
            self.hold_south = True
        self.settle()
        if not waiting:
            self.admitted()

    def append(self, name, text):
        site = self.sites[name]
        with store.transaction(site.room.id) as tx:
            return store.append(tx, Message(site.account, "operator", secrets.token_hex(16),
                                            text, standing="shared")).seq

    def pass_north(self):
        api.running(self.sites["north"].room.id).need()

    def test_local_removal(self):
        for case, partner in (
            ("crossed", "asked"),
            ("closed epoch", "asked"),
            ("cleaned up", "here_only"),
            ("just written", "not_sent"),
            ("secret", "not_sent"),
            ("waiting", "not_sent"),
            ("partner's message", None),
        ):
            with self.subTest(case=case), self.isolated_pair(waiting=case == "waiting"):
                self.check_removal(case, partner)

    def setUp(self):
        # Each table row opens an independent pair.
        self.hold_south = False

    @contextmanager
    def isolated_pair(self, waiting):
        try:
            super().setUp()
            self.pair(waiting)
            yield
        finally:
            self.hold_south = False
            self.doCleanups()

    def check_removal(self, case, partner):
        if partner is None:
            self.append("south", TEXT)
            self.settle()
            seq = next(row["seq"] for row in self.messages("north") if row["body"] == TEXT)
            answer = self.call("north", api.delete, role="operator", seq=seq)
            self.assertEqual((answer.code, answer.data["error"]), (422, "not_own_message"))
            self.assertIn(TEXT, self.bodies("north"))
            return

        value = SECRET_SHAPE + "x" * 40 if case == "secret" else TEXT
        seq = self.append("north", value)
        if case in ("crossed", "closed epoch", "cleaned up"):
            self.settle()
            self.assertIn(value, self.bodies("south"))
        if case == "closed epoch":
            self.change_keys()
            self.settle()
        if case == "cleaned up":
            for day in range(17):
                self.ahead += 86400
                for name in join.SITES:
                    self.append(name, f"Checking in on day {day + 1}.")
                self.settle()
            self.assertIn(value, self.bodies("south"))
        if case in ("secret", "waiting"):
            self.pass_north()
            shown = self.page("north")["exchange"]["outbound"][str(seq)]
            if case == "secret":
                self.assertEqual(shown, {"state": "not_sent", "why": "secret"})
            else:
                self.assertEqual(shown["state"], "waiting")
                self.append("north", FOLLOWING)

        answer = self.call("north", api.delete, role="operator", seq=seq)
        self.assertEqual((answer.code, answer.data), (200, {"removed": True, "partner": partner}))
        self.pass_north()
        self.hold_south = False
        self.settle()
        body = next(row["body"] for row in self.messages("north") if row["seq"] == seq)
        self.assertTrue(body == retention.REMOVED)
        self.assertFalse(any(value.encode() in row["line"]
                             for row in self.rows("north", "SELECT line FROM exchange_outbox")))
        page = self.page("north")["exchange"]
        if partner == "asked":
            self.assertIn(seq, page["removed"])
        else:
            self.assertEqual(page["outbound"][str(seq)], {"state": "removed", "why": partner})
        if partner == "here_only":
            self.assertIn(value, self.bodies("south"))
        else:
            self.assertFalse(value in self.bodies("south"))
        if partner == "not_sent":
            self.assertFalse(any(retention.REMOVED in body for body in self.bodies("south")))
        if case == "waiting":
            self.assertIn(FOLLOWING, self.bodies("south"))

    def bodies(self, name):
        return [row["body"] for row in self.messages(name)]
