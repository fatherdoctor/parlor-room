""""This device is lost": the report, its list and the clean-up (docs/designs/sign-in.md, section 4)."""

import unittest
from unittest.mock import patch

from parlor_room import access_history
from parlor_room.passkey_api import challenges_of
from passkey_fakes import text
from passkey_site import OPTIONS, PasskeySite
import test_devices_api as api  # Its class is not imported, so its tests run once.
from test_devices_api import CLEAN, LINK, LOST, short

DAY = 24 * 3600


def by(passkey, account="ann"):
    return {"account": account, "session": "s", "passkey": passkey}


def link(maker, account, passkey, now):
    return access_history.link_act(maker, account, passkey, now, maker["passkey"])


def changed(maker, account, change, now):
    return access_history.account_act(maker, account, change, now, maker["passkey"])


class EntryRuleTests(unittest.TestCase):
    def test_the_list_follows_the_chain_and_taking_back_gives_nothing(self):
        now = 100 * DAY
        acts = [link(by("lost"), "bo", "second", now - DAY), link(by("second"), "ann", "third", now),
                link(by("third"), "ann", "second", now),  # A loop.
                changed(by("third"), "bo", {"role": ["viewer", "owner"]}, now),
                changed(by("lost"), "ann", {"role": ["owner", "viewer"], "enabled": True}, now),
                changed(by("other"), "bo", {"enabled": True}, now), link(by("lost"), "bo", "old", now - 31 * DAY)]
        ann = {"id": "ann", "label": "Ann", "role": "owner", "enabled": True, "mail": []}
        record = {"accounts": [ann, {**ann, "id": "bo", "role": "viewer"}], "acts": acts,
                  # The middle one of the chain is gone.
                  "passkeys": [{"id": name, "label": name, "account": "ann"} for name in ("third", "spare")]}
        report = access_history.new_report("ann", "lost", "Lost", now)

        def listed():
            return access_history.entries(record, report, "ann", "third", str)

        self.assertEqual([(row["id"], row["removable"], row["this"]) for row in listed()], [
            (act["id"], removable, this) for act, removable, this in zip(
                acts, (False, True, False, False, True), (False, True, False, False, False))])
        ann["role"] = "viewer"  # Nothing to take back from the role, and no access of another account.
        self.assertEqual([row["id"] for row in listed()], [acts[number]["id"] for number in (1, 2, 4)])
        self.assertEqual(access_history.taken_back(ann, [acts[4]["change"]]),
                         {"role": "viewer", "enabled": False, "mail": []})
        # A living report keeps what it reaches, also when that is more than 30 days old by now.
        record.update(acts=acts[:1], reports=[report])
        self.assertEqual(len(access_history.added(record, acts[1], now + 29 * DAY)), 2)

    def test_the_history_is_bounded_for_each_account_and_drops_only_what_has_nothing_to_take_back(self):
        account = {"id": "ann", "role": "owner", "enabled": True, "mail": []}
        for covered in (True, False):  # The same two passkeys each time, so the newest covers the rest; or all differ.
            other, *own, new = [changed(by("p" if covered else f"p{at}", who), "ann", {"enabled": True}, at)
                                for at, who in enumerate(["bo", *["ann"] * 101])]
            record = {"accounts": [account], "passkeys": [], "reports": [], "acts": [other, *own]}
            if covered:
                self.assertEqual(access_history.added(record, new, 101), [other, *own[1:], new])
            else:
                with self.assertRaises(access_history.Full):
                    access_history.added(record, new, 101)
            self.assertEqual([access_history.valid(rows, {"ann", "bo"}) for rows in (record["acts"], [*own, new])],
                             [True, False])
        for count, good in ((16, True), (17, False)):
            rows = [access_history.new_report("ann", "p", "Lost", at) for at in range(count)]
            self.assertEqual(access_history.valid_reports(rows, {"ann"}), good)
        self.assertEqual(access_history.reported(rows[:16], rows[16], 16), rows[1:])


class LostDeviceTests(PasskeySite):
    act, another = api.DevicesApiTests.act, api.DevicesApiTests.another

    def people(self):
        """The owner, moss, and a second passkey of the owner: the one that will be lost."""
        owner = list(self.turn_on())
        moss = list(self.add_person("moss", "viewer", 2, second_key=True))
        return owner, moss, self.another(self.owner, 3)

    def linked(self, account, number, who):
        """`who` makes a link for the account, and a new passkey is made with it."""
        link = self.act(LINK, {"account": account}, who)[1]["link"].partition("=")[2]
        device = self.device(account=account, number=number)
        return [device, self.enroll_with_link(link, device)[2]]

    def role(self, account, role, who):
        row = next(row for row in self.access.read()["accounts"] if row["id"] == account)
        body = {"account": account, "revision": row["revision"], "role": role}
        self.assertEqual(self.act("/api/accounts/update", body, who)[0], 200)

    def stored(self):
        record = self.access.read()
        ids = [row["id"] for row in record["passkeys"]]  # A touch counts up the passkey that is used.
        return record["accounts"], ids, record["acts"], record["reports"]

    def test_the_report_ends_what_was_lost_and_the_clean_up_removes_what_is_named(self):
        owner, moss, thief = self.people()
        self.add_person("kite", "viewer", 4, make_passkey=False)
        self.role("moss", "operator", thief)
        made = self.linked("moss", 5, thief)
        only = self.linked("kite", 6, thief)
        pending = self.act(LINK, {"account": "moss"}, thief)[1]["link"].partition("=")[2]
        self.touch_for(LINK, {"account": "moss"}, thief[1], thief[0])  # A challenge that waits.

        status, report = self.act(LOST, {"passkey": short(thief[0])}, owner)
        self.assertEqual(status, 200)
        self.assertEqual(challenges_of(self.access).end(passkey=text(thief[0].ident)), 0)
        self.assertEqual((self.access.allows(thief[1]), self.access.allows(owner[1])), (False, True))
        self.assertEqual((self.records()[-1]["action"], self.records()[-1]["passkey"]),
                         ("passkey_lost", short(thief[0])))
        self.assertEqual(self.call(OPTIONS, {"key": pending})[0], 401)
        moss[1] = self.sign_in(moss[0])  # The new role ended the old session.
        mine, others = [self.call("/api/me", cookie=who[1], method="GET")[1]["lost"] for who in (owner, moss)]
        self.assertEqual(([(row["passkey"], row["label"]) for row in mine], others),
                         ([(short(thief[0]), "Passkey")], []))
        raised, by_moss, by_kite = report["entries"]
        self.assertEqual((raised["change"], by_moss["passkey"], by_kite["passkey"]),
                         ({"role": ["viewer", "operator"]}, short(made[0]), short(only[0])))

        self.role("moss", "owner", owner)  # Raised further, later.
        before = self.stored()
        for wanted, error in (([raised["id"], by_kite["id"]], "last_passkey"), ([raised["id"], "0" * 12], "stale")):
            body = {"report": report["report"], "remove": wanted}
            self.assertEqual(self.act(CLEAN, body, owner), (409, {"error": error}))
            self.assertEqual(self.stored(), before)
        body = {"report": report["report"], "remove": [raised["id"], by_moss["id"]]}
        status, after = self.act(CLEAN, body, owner)
        self.assertEqual((status, [(row["removable"], row.get("only")) for row in after["entries"]]),
                         (200, [(False, None), (False, False), (False, True)]))  # Kite has one passkey: it stays.
        self.assertEqual((self.access.read()["accounts"][1]["role"], self.records()[-1]["count"]), ("viewer", 2))
        self.assertEqual([row["account"] for row in self.access.read()["passkeys"]], [self.owner, "moss", "kite"])
        self.assertEqual(len(self.access.read()["acts"]), len(before[2]))  # The clean-up is no act.
        self.assertEqual(self.act(CLEAN, body, owner), (409, {"error": "stale"}))

        before = self.stored()
        self.assertEqual(self.act(LOST, {"passkey": short(thief[0])}, owner), (200, {
            "report": report["report"], "entries": after["entries"]}))
        self.assertEqual(self.stored(), before)
        with self.assertRaises(ValueError):  # A report names a known account.
            self.access.change(lambda data: data["reports"][0].update(account="nobody"))

    def test_an_act_names_the_passkey_that_touched_and_either_one_lists_it(self):
        owner, _, other = self.people()
        who = [other[0], owner[1]]  # The session of the first passkey, the touch of another one.
        made = self.linked("moss", 5, who)
        act = self.access.read()["acts"][-1]
        self.assertEqual(act["by"]["passkey"], text(other[0].ident))
        self.assertEqual(act["session_passkey"], text(owner[0].ident))
        session = [owner[0], who[1]]
        # The loss of the one that touched, and after it that of the one of the session, asked from a new session.
        for lost, asking in ((other, session), (owner, None)):
            asking = asking or self.another(self.owner, 7)
            report = self.act(LOST, {"passkey": short(lost[0])}, asking)[1]
            self.assertIn(short(made[0]), [row.get("passkey") for row in report["entries"]])

    def test_the_default_ticks_keep_one_passkey_of_a_person_and_go_through(self):
        owner, _, thief = self.people()
        self.add_person("kite", "viewer", 4, make_passkey=False)
        made = [self.linked("kite", number, thief) for number in (5, 6)]
        report = self.act(LOST, {"passkey": short(thief[0])}, owner)[1]
        rows = report["entries"]
        self.assertEqual([(row["removable"], row["only"]) for row in rows], [(True, True), (True, False)])
        ticked = [row["id"] for row in rows if not row["only"]]
        status, after = self.act(CLEAN, {"report": report["report"], "remove": ticked}, owner)
        self.assertEqual((status, [(row["removable"], row["only"]) for row in after["entries"]]),
                         (200, [(False, True), (False, False)]))
        self.assertIn(text(made[0][0].ident), [row["id"] for row in self.access.read()["passkeys"]])

    def flip(self, account, who, times=6):
        for number in range(times):
            self.role(account, ("operator", "viewer")[number % 2], who)

    def test_changes_of_a_role_push_no_passkey_and_no_role_out_of_the_list(self):
        owner, _, thief = self.people()
        self.add_person("kite", "viewer", 4, make_passkey=False)
        with patch.object(access_history, "MAX_ACTS", 4):  # The rule at a small history: a touch for each change.
            made = self.linked("moss", 5, thief)
            self.role("moss", "operator", thief)
            self.flip("kite", thief)
            report = self.act(LOST, {"passkey": short(thief[0])}, owner)[1]
        rows = [row for row in report["entries"] if row["removable"]]
        self.assertEqual([(row["account"], row["kind"]) for row in rows], [("moss", "passkey"), ("moss", "account")])
        body = {"report": report["report"], "remove": [row["id"] for row in rows]}
        self.assertEqual(self.act(CLEAN, body, owner)[0], 200)
        self.assertNotIn(text(made[0].ident), [row["id"] for row in self.access.read()["passkeys"]])
        self.assertEqual(self.access.read()["accounts"][1]["role"], "viewer")

    def test_at_a_full_history_a_right_is_taken_away_and_nothing_is_given(self):
        owner, _, _ = self.people()
        maker = by(text(owner[0].ident), self.owner)
        self.access.change(lambda data: (data["accounts"][1].update(role="operator"), data["acts"].extend(
            access_history.account_act(maker, "moss", {"enabled": True}, data["sign_in"]["changed"], f"s{number}")
            for number in range(access_history.MAX_ACTS))))
        acts = self.access.read()["acts"]
        self.role("moss", "viewer", owner)
        self.assertEqual((self.access.read()["accounts"][1]["role"], self.access.read()["acts"]), ("viewer", acts))
        before = self.stored()
        row = self.access.read()["accounts"][1]
        body = {"account": "moss", "revision": row["revision"], "role": "operator"}
        for path, data in (("/api/accounts/update", body), (LINK, {"account": "moss"})):
            self.assertEqual(self.act(path, data, owner), (409, {"error": "history_full"}))
        self.assertEqual((self.stored(), self.access.read()["invitations"]), (before, []))

    def test_who_is_no_owner_any_more_sees_and_removes_the_own_account_only(self):
        owner, moss, _ = self.people()
        lost = self.another("moss", 7)
        maker = by(text(lost[0].ident), "moss")
        self.access.change(lambda data: data["accounts"][1].update(role="owner"))
        self.access.change(lambda data: data["acts"].extend(
            changed(maker, account, {"role": ["viewer", "owner"]}, data["sign_in"]["changed"])
            for account in ("moss", self.owner)))
        moss[1] = self.sign_in(moss[0])
        status, report = self.act(LOST, {"passkey": short(lost[0])}, moss)
        self.assertEqual((status, [row["account"] for row in report["entries"]]), (200, ["moss", self.owner]))
        own, others = [{"report": report["report"], "remove": [row["id"]]} for row in report["entries"]]

        self.access.change(lambda data: data["accounts"][0].update(role="viewer"))
        self.assertEqual(self.act(CLEAN, own, moss), (409, {"error": "last_owner"}))
        self.access.change(lambda data: (data["accounts"][0].update(role="owner"),
                                         data["accounts"][1].update(role="operator")))
        moss[1] = self.sign_in(moss[0])
        self.assertEqual(self.act(CLEAN, others, moss), (409, {"error": "stale"}))
        status, after = self.act(CLEAN, own, moss)
        self.assertEqual((status, [row["account"] for row in after["entries"]]), (200, ["moss"]))


if __name__ == "__main__":
    unittest.main()
