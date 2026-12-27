import copy
import sys
import threading
import unittest

from parlor_room import challenges
from parlor_room.challenges import Challenges, Full


PEER = "192.0.2.7"
NOW = 1790000000
TOUCH = {"account": "a1", "session": "d1", "passkey": "p1"}


def record(mode="passkey", links=()):
    return {
        "invitations": list(links),
        "accounts": [{"id": "a1", "role": "owner", "enabled": True, "revision": 4},
                     {"id": "a2", "role": "viewer", "enabled": True, "revision": 1}],
        "devices": [{"id": "d1", "account": "a1", "revision": 4, "passkey": "p1", "expires": NOW + 86400}],
        "passkeys": [{"id": "p1", "account": "a1"}],
        "sign_in": {"mode": mode},
    }


def link(purpose="passkey", by=TOUCH, account="a2", revision=1):
    return challenges.new_link("digest-1", account, revision, purpose, by, NOW)


class ChallengeTests(unittest.TestCase):
    def setUp(self):
        self.now = 500.0
        self.store = Challenges(clock=lambda: self.now)

    def act(self, session="d1", act="allow:body-hash", peer=PEER):
        return self.store.for_act(peer, session=session, passkey="p1", account="a1", revision=4, act=act)

    def test_a_challenge_has_its_owner_and_is_taken_once(self):
        made = self.act()
        self.assertEqual(len(made.value), 32)
        self.assertNotEqual(made.value, self.act().value)
        taken = self.store.take(made.value, "authorize")
        self.assertEqual((taken.session, taken.account, taken.revision, taken.act),
                         ("d1", "a1", 4, "allow:body-hash"))
        self.assertIsNone(self.store.take(made.value, "authorize"))

    def test_two_answers_at_once_have_one_winner(self):
        # Switch threads as often as possible, so that a missing lock shows.
        self.addCleanup(sys.setswitchinterval, sys.getswitchinterval())
        sys.setswitchinterval(1e-6)
        for _ in range(50):
            value = self.store.for_sign_in(PEER).value
            start = threading.Barrier(2)
            answers = []

            def answer():
                start.wait()
                answers.append(self.store.take(value, "sign-in"))

            threads = [threading.Thread(target=answer) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            self.assertEqual(sum(1 for item in answers if item is not None), 1)

    def test_one_purpose_is_nothing_for_another(self):
        makers = {
            "register": lambda: self.store.for_link(PEER, link()),
            "prove": lambda: self.store.for_proof(PEER, link(), "cred-1", {"x": "1", "y": "2"}),
            "sign-in": lambda: self.store.for_sign_in(PEER),
            "authorize": self.act,
        }
        for made_for, make in makers.items():
            for asked in makers:
                with self.subTest(made_for=made_for, asked=asked):
                    taken = self.store.take(make().value, asked)
                    self.assertEqual(taken is not None, made_for == asked)
        self.assertIsNone(self.store.take("not bytes", "sign-in"))

    def test_it_ends_after_two_minutes(self):
        early = self.store.for_sign_in(PEER)
        late = self.store.for_proof(PEER, link(), "cred-1", "key")
        self.now += 119
        self.assertIsNotNone(self.store.take(early.value, "sign-in"))
        self.now += 1
        self.assertIsNone(self.store.take(late.value, "prove"))

    def test_the_limit_of_an_address_and_of_the_site(self):
        mapped = "::ffff:" + PEER
        makers = {
            "register": lambda peer: self.store.for_link(peer, link()),
            "prove": lambda peer: self.store.for_proof(peer, link(), "cred-1", "key"),
            "authorize": lambda peer: self.act(peer=peer),
        }
        for purpose, make in makers.items():
            with self.subTest(purpose=purpose):
                self.store = Challenges(clock=lambda: self.now)
                first = [self.act(peer=peer) for peer in (PEER, mapped, PEER, mapped)]
                with self.assertRaises(Full):
                    make(PEER)
                # A taken challenge waits no more, and so does one that has ended.
                self.assertIsNotNone(self.store.take(first[0].value, "authorize"))
                make(PEER)
                with self.assertRaises(Full):
                    make(PEER)
                self.now += 120
                for number in range(64):
                    make(f"198.51.100.{number}")
                with self.assertRaises(Full):
                    make(PEER)
                self.now += 120
                make(PEER)

    def test_a_look_keeps_no_touch_and_no_later_look_out(self):
        mapped = "::ffff:" + PEER
        cases = {
            "address": [PEER, mapped, PEER, mapped],
            "site": [f"198.51.100.{number}" for number in range(64)],
        }
        for name, peers in cases.items():
            with self.subTest(limit=name):
                self.store = Challenges(clock=lambda: self.now)
                other = self.store.for_sign_in("192.0.2.8") if name == "address" else None
                looks = [self.store.for_sign_in(peer) for peer in peers]
                acts = [self.act() for _ in range(4)]
                looks.append(self.store.for_sign_in(PEER))
                # Only the oldest look of the full address or site gave way. No touch did.
                self.assertEqual([self.store.take(item.value, "sign-in") for item in looks], [None] + looks[1:])
                self.assertEqual([self.store.take(item.value, "authorize") for item in acts], acts)
                if other:
                    self.assertEqual(self.store.take(other.value, "sign-in"), other)

    def test_touches_keep_no_look_out(self):
        for number in range(64):
            self.act(peer=f"198.51.100.{number // 4}")
        with self.assertRaises(Full):
            self.act()
        look = self.store.for_sign_in("198.51.100.0")
        self.assertEqual(self.store.take(look.value, "sign-in"), look)

    def test_a_pending_registration_rides_on_its_proof(self):
        made = self.store.for_proof(PEER, link("mode-change", "terminal", "a1", 4), "cred-1", {"n": "7"})
        pending = self.store.take(made.value, "prove").pending
        self.assertEqual((pending.credential, pending.key, pending.link, pending.account, pending.revision,
                          pending.purpose), ("cred-1", {"n": "7"}, "digest-1", "a1", 4, "mode-change"))
        self.assertIsNone(self.store.take(made.value, "prove"))

    def test_a_session_link_cannot_start_enrollment(self):
        row = link("session", "terminal")
        with self.assertRaises(ValueError):
            self.store.for_link(PEER, row)
        with self.assertRaises(ValueError):
            self.store.for_proof(PEER, row, "cred-1", "key")

    def test_one_call_ends_what_a_session_or_a_passkey_made(self):
        for name, value in (("session", "d1"), ("passkey", "p1"), ("account", "a2"), ("link", "digest-1")):
            with self.subTest(name=name):
                store = Challenges(clock=lambda: self.now)
                theirs = [store.for_link(PEER, link()), store.for_proof(PEER, link(), "cred-1", "key")]
                if name in ("session", "passkey"):
                    theirs.append(store.for_act(PEER, session="d1", passkey="p1", account="a1", revision=4, act="x"))
                others = [store.for_sign_in("192.0.2.8"),
                          store.for_link("192.0.2.8", {**link(by="terminal"), "digest": "digest-2", "account": "a1"}),
                          store.for_act("192.0.2.8", session="d2", passkey="p2", account="a1", revision=4, act="x")]
                self.assertEqual(store.end(**{name: value}), len(theirs))
                self.assertEqual([store.take(item.value, item.purpose) for item in theirs], [None] * len(theirs))
                self.assertNotIn(None, [store.take(item.value, item.purpose) for item in others])


class LinkTests(unittest.TestCase):
    def ended(self, change, purpose="passkey", by=TOUCH, mode="passkey", now=NOW + 1):
        row = link(purpose, by, "a1", 4) if purpose == "mode-change" else link(purpose, by)
        site = record(mode, [row])
        change(site, row)
        return challenges.link_ended(row, site, now)

    def test_a_new_link_lives_ten_minutes(self):
        self.assertIsNone(self.ended(lambda site, row: None, now=NOW + 599))
        self.assertTrue(self.ended(lambda site, row: None, now=NOW + 600))

    def test_what_ends_a_link(self):
        def gone(name):
            return lambda site, row: site[name].clear()

        def account(index, **change):
            return lambda site, row: site["accounts"][index].update(change)

        cases = {
            "a changed revision": account(1, revision=2),
            "a disabled account": account(1, enabled=False),
            "an account that is gone": lambda site, row: site["accounts"].pop(1),
            "the session of its by is gone": gone("devices"),
            "the session of its by has ended": lambda site, row: site["devices"][0].update(expires=NOW),
            "the passkey of its by is gone": gone("passkeys"),
            "the session is of another passkey": lambda site, row: site["devices"][0].update(passkey="p2"),
            "the maker is disabled": account(0, enabled=False),
            "the session is from before a change of the maker": account(0, revision=5),
            "the session has no revision": lambda site, row: site["devices"][0].pop("revision"),
            "a by of no known form": lambda site, row: row.update(by={"account": "a1"}),
            "an unknown purpose": lambda site, row: row.update(purpose="anything"),
            "a damaged count of tries": lambda site, row: row.update(failed="0"),
            "a damaged record": lambda site, row: site.update(accounts=None),
        }
        for name, change in cases.items():
            with self.subTest(name):
                self.assertTrue(self.ended(change))
        self.assertIsNone(self.ended(gone("devices"), by="terminal"))

    def test_the_second_look_wants_the_same_link_in_the_file(self):
        seen = link()
        made = Challenges(clock=lambda: 500.0).for_proof(PEER, seen, "cred-1", "key")
        looks = {"link": lambda site: challenges.link_ended(seen, site, NOW + 1),
                 "pending": lambda site: challenges.pending_ended(made.pending, site, NOW + 1)}
        # Each changed row is a good link by itself, so only the comparison can refuse it.
        cases = {
            "the same": ([link()], ()),
            "a failed try since then": ([{**link(), "failed": 1}], ()),
            "used or removed": ([], ("link", "pending")),
            "another link of the account": ([{**link(), "digest": "digest-2"}], ("link", "pending")),
            "another account": ([link(account="a1", revision=4)], ("link", "pending")),
            "another maker": ([link(by="terminal")], ("link", "pending")),
            "another end time": ([{**link(), "expires": NOW + 601}], ("link", "pending")),
            "two rows": ([link(), link()], ("link", "pending")),
            "five failed tries since then": ([{**link(), "failed": 5}], ("link", "pending")),
        }
        for name, (rows, refused) in cases.items():
            for look, ended in looks.items():
                with self.subTest(name, look=look):
                    self.assertEqual(ended(record(links=rows)) is not None, look in refused)
        # The account and its link both moved on; the site changed its mode and the link its purpose.
        moved = record(links=[link(revision=2)])
        moved["accounts"][1]["revision"] = 2
        for site in (moved, record("link", [link("mode-change", "terminal")]), None):
            for look, ended in looks.items():
                with self.subTest(look=look, site=site):
                    self.assertTrue(ended(site))

    def test_five_failed_tries_end_it_and_fewer_do_not(self):
        row = link()
        for _ in range(4):
            row = challenges.link_failed(row)
            self.assertIsNone(challenges.link_ended(row, record(links=[row]), NOW + 1))
        row = challenges.link_failed(row)
        self.assertTrue(challenges.link_ended(row, record(links=[row]), NOW + 1))

    def test_no_purpose_does_the_work_of_another(self):
        modes = {"session": "link", "passkey": "passkey", "mode-change": "link"}
        for made_for, mode in modes.items():
            row = link(made_for, "terminal", "a1", 4)
            site = record(mode, [row])
            before = copy.deepcopy((site, row))
            for work in modes:
                with self.subTest(made_for=made_for, work=work):
                    self.assertEqual(challenges.link_serves(row, site, NOW + 1, work), made_for == work)
            self.assertEqual((site, row), before)

    def test_a_purpose_fits_its_mode_and_its_maker(self):
        cases = [("session", "terminal", "passkey"), ("passkey", "terminal", "link"),
                 ("mode-change", "terminal", "passkey"), ("session", TOUCH, "link"), ("mode-change", TOUCH, "link")]
        for purpose, by, mode in cases:
            with self.subTest(purpose=purpose, by=by, mode=mode):
                self.assertTrue(self.ended(lambda site, row: None, purpose=purpose, by=by, mode=mode))
        # A record from before the modes is in link mode.
        self.assertIsNone(self.ended(lambda site, row: site.pop("sign_in"), purpose="session", by="terminal"))
        with self.assertRaises(ValueError):
            link("anything")

    def test_a_mode_change_link_needs_an_owner(self):
        row = link("mode-change", "terminal")
        self.assertFalse(challenges.link_serves(row, record("link", [row]), NOW + 1, "mode-change"))


if __name__ == "__main__":
    unittest.main()
