"""Version 3 of the access file: the mode of sign-in, passkeys and links with a purpose. All data is invented."""

import json
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from parlor_room.access import MAX_PASSKEYS, SESSION_SECONDS, Access, digest
from parlor_room.challenges import Pending


def judged(ident):
    """The record of a judged registration, in the form of `passkey.registration`."""
    return {"id": ident, "algorithm": -7, "key": {"x": "KEYX", "y": "KEYY"}, "count": 0,
            "backup_eligible": True, "backed_up": True}


class PasskeysTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "access.json"
        self.access = Access(self.path)
        self.cookie = self.access.redeem(self.access.issue())
        self.owner = self.access.principal(self.cookie).account_id

    def stored(self):
        return json.loads(self.path.read_text(encoding="utf-8"))

    def pending(self, link, ident):
        """The pending registration of this credential, as the proof holds it for this link."""
        row = next(row for row in self.stored()["invitations"] if row["digest"] == digest(link))
        return Pending(credential=ident, key=None, link=row["digest"], account=row["account"],
                       revision=row["revision"], purpose=row["purpose"], link_row=row)

    def register(self, link, ident, previous=None):
        return self.access.store_passkey(self.pending(link, ident), judged(ident), previous=previous)

    def turn_on(self):
        """The owner's first passkey with a `mode-change` link. Returns the cookie of its session."""
        return self.register(self.access.mode_change_link(), "cred-0")

    def add_moss(self):
        self.access.change(lambda data: data["accounts"].append({"id": "moss", "label": "Moss"}))

    def test_the_update_of_a_version_2_file_changes_no_sign_in(self):
        issued = int(time.time())
        token, key = "T" * 43, "K" * 43
        kite = {"id": "kite", "label": "Kite", "role": "owner", "enabled": True, "revision": 1, "mail": []}
        old = {"schema": 2, "accounts": [kite],
               "invitations": [{"account": "kite", "revision": 1, "digest": digest(key), "expires": issued + 600}],
               "devices": [{"id": "d1", "account": "kite", "revision": 1, "digest": digest(token), "issued": issued,
                            "expires": issued + SESSION_SECONDS,
                            "last_used_day": time.strftime("%Y-%m-%d", time.gmtime(issued))}]}
        self.path.write_text(json.dumps(old))
        self.assertEqual(self.access.principal(token).mode, "link")
        self.assertEqual(self.stored(), old)  # A look writes nothing.
        cookie = self.access.redeem(key)
        self.assertTrue(self.access.allows(cookie))
        self.assertTrue(self.access.allows(token))
        after = self.stored()
        self.assertEqual((after["schema"], after["sign_in"]["mode"], after["passkeys"]), (3, "link", []))
        self.assertEqual(after["accounts"], old["accounts"])

        for field, extra in (("invitations", {"purpose": "other"}), ("devices", {"passkey": "cred-0"})):
            with self.subTest(field=field):
                record = {**old, field: [{**old[field][0], **extra}]}
                self.path.write_text(json.dumps(record))
                self.assertFalse(self.access.allows(token))
                self.assertIsNone(self.access.redeem(key))
                self.assertTrue(self.access.needs_recovery())

    def test_the_mode_changes_only_with_the_proved_passkey_of_an_owner(self):
        self.add_moss()
        moss = self.access.redeem(self.access.issue(account="moss"))
        waiting = self.access.issue(account="moss")
        for purpose in ("mode-change", "passkey", "other", ""):
            with self.subTest(purpose=purpose), self.assertRaises(ValueError):
                self.access.issue(account=self.owner, purpose=purpose)
        with self.assertRaises(ValueError):
            self.access.mode_change_link(account="moss")
        for forged in (False, True):
            with self.subTest("no other link changes the mode", forged=forged):
                link = self.access.issue(account=self.owner)
                if forged:  # A `passkey` link that somebody wrote into a file in link mode.
                    record = self.stored()
                    record["invitations"][-1]["purpose"] = "passkey"
                    self.path.write_text(json.dumps(record))
                self.assertIsNone(self.register(link, "cred-9"))
                self.assertEqual((self.stored()["sign_in"]["mode"], self.stored()["passkeys"]), ("link", []))

        link = self.access.mode_change_link()
        with patch("parlor_room.access.os.replace", side_effect=OSError), self.assertRaises(OSError):
            self.register(link, "cred-0")
        self.assertEqual(self.access.principal(self.cookie).mode, "link")  # A stop in the middle leaves `link`.
        cookie = self.register(link, "cred-0")
        self.assertEqual(self.access.principal(cookie).mode, "passkey")
        self.assertFalse(self.access.allows(self.cookie))
        self.assertFalse(self.access.allows(moss))  # Another account's cookie from a link ends in that write too.
        # Used up, a `session` link, and a new `passkey` link.
        for dead in (link, waiting, self.access.issue(account=self.owner)):
            self.assertIsNone(self.access.redeem(dead))
        with self.assertRaises(ValueError):
            self.access.issue(account=self.owner, purpose="session")
        moss = self.register(self.access.issue(account="moss"), "cred-1")
        self.assertEqual(self.access.principal(moss).mode, "passkey")
        self.assertTrue(self.access.allows(cookie))

        good = self.stored()
        for change in ({"mode": "other"}, {"by": 5}):
            with self.subTest("an unknown value refuses the whole file", change=change):
                record = {**good, "sign_in": {**good["sign_in"], **change}}
                self.path.write_text(json.dumps(record))
                self.assertFalse(self.access.allows(cookie))
                self.assertFalse(self.access.allows(moss))
                self.assertTrue(self.access.needs_recovery())

    def test_registration_requires_the_pending_revision_and_purpose(self):
        link = self.access.mode_change_link()
        pending = self.pending(link, "cred-0")
        before = self.stored()
        for mismatch in ({"revision": pending.revision + 1}, {"purpose": "passkey"}):
            with self.subTest(mismatch=mismatch):
                self.assertIsNone(self.access.store_passkey(replace(pending, **mismatch), judged("cred-0")))
                self.assertEqual(self.stored(), before)
        cookie = self.access.store_passkey(pending, judged("cred-0"))
        self.assertEqual(self.access.principal(cookie).mode, "passkey")

    def test_two_registrations_with_one_link_have_one_winner(self):
        self.turn_on()
        link = self.access.issue()
        tries = [self.pending(link, ident) for ident in ("cred-1", "cred-2")]
        start = threading.Barrier(2)

        def store(pending):
            start.wait(timeout=5)
            return Access(self.path).store_passkey(pending, judged(pending.credential))

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(store, tries))
        self.assertEqual(results.count(None), 1)
        self.assertEqual(sum(map(self.access.allows, filter(None, results))), 1)
        self.assertEqual(len(self.access.accounts()["passkeys"]), 2)

    def test_two_sign_ins_with_one_counter_have_one_winner(self):
        self.assertIsNone(self.access.passkey("cred-0"))
        first = self.turn_on()
        seen = self.access.passkey("cred-0")
        self.assertEqual((seen["key"], seen["count"]), (judged("cred-0")["key"], 0))
        second = self.access.store_sign_in(seen, {"count": 1, "backed_up": False}, previous=first)
        self.assertIsNone(self.access.store_sign_in(seen, {"count": 2, "backed_up": False}))
        self.assertFalse(self.access.allows(first))  # The session that the request presented ended in that write.
        self.assertTrue(self.access.allows(second))

        listing = self.access.accounts()
        device, = listing["devices"]
        passkey, = listing["passkeys"]
        self.assertEqual(device["expires"], device["issued"] + 30 * 86400)
        self.assertEqual((passkey["account"], passkey["label"], passkey["backup_eligible"], passkey["backed_up"]),
                         (self.owner, "Passkey", True, False))
        self.assertEqual(device["passkey"], passkey["id"])
        for private in ("cred-0", "KEYX", "KEYY"):
            self.assertNotIn(private, json.dumps(listing))
        self.assertEqual(self.access.passkey("cred-0")["count"], 1)

        self.access.change(lambda data: data["passkeys"].clear())  # A removed passkey ends its devices.
        self.assertFalse(self.access.allows(second))

    def test_simultaneous_sign_ins_with_one_counter_have_one_winner(self):
        self.turn_on()
        seen = self.access.passkey("cred-0")
        start = threading.Barrier(2)

        def store(count):
            start.wait(timeout=5)
            cookie = Access(self.path).store_sign_in(seen, {"count": count, "backed_up": True})
            return count, cookie

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(store, (1, 2)))
        count, cookie = next((count, cookie) for count, cookie in results if cookie)
        self.assertEqual(sum(value is None for _, value in results), 1)
        self.assertTrue(self.access.allows(cookie))
        self.assertEqual(self.access.passkey("cred-0")["count"], count)

    def test_the_ninth_passkey_is_refused(self):
        cookie = self.turn_on()
        self.assertIsNone(self.register(self.access.issue(), "cred-0", previous=cookie))  # A known credential ID.
        for number in range(1, 8):
            cookie = self.register(self.access.issue(), f"cred-{number}", previous=cookie)
            self.assertTrue(self.access.allows(cookie))
        self.assertIsNone(self.register(self.access.issue(), "cred-8", previous=cookie))
        self.assertEqual(len(self.access.accounts()["passkeys"]), 8)
        self.assertTrue(self.access.allows(cookie))

    def test_mode_changes_require_an_enabled_owner_with_room(self):
        for full, other_owner in ((False, False), (True, True), (True, False)):
            with self.subTest(full=full, other_owner=other_owner):
                self.path = self.path.with_name(f"access-{full}-{other_owner}.json")
                self.access = Access(self.path)
                session = self.access.redeem(self.access.issue())
                self.owner = self.access.principal(session).account_id
                if other_owner:
                    self.access.change(lambda data: data["accounts"].append(
                        {"id": "moss", "label": "Moss", "role": "owner"}))
                value = self.access.mode_change_link(self.owner)
                session = self.register(value, "cred-0")
                if full:
                    for number in range(1, MAX_PASSKEYS):
                        session = self.register(self.access.issue(account=self.owner), f"cred-{number}")
                if full and not other_owner:
                    before = self.path.read_bytes()
                    with self.assertRaises(ValueError):
                        self.access.set_link_mode()
                    self.assertEqual(self.path.read_bytes(), before)
                    self.assertTrue(self.access.allows(session))
                    self.access.set_link_mode(emergency=True)
                else:
                    self.assertTrue(self.access.set_link_mode())

                chosen = self.owner
                if full:
                    before = self.path.read_bytes()
                    with self.assertRaises(ValueError):
                        self.access.mode_change_link(chosen)
                    self.assertEqual(self.path.read_bytes(), before)
                    if not other_owner:
                        continue
                    chosen = "moss"
                value = self.access.mode_change_link(chosen)
                session = self.register(value, "new-cred")
                self.assertEqual(self.access.principal(session).account_id, chosen)
                self.assertEqual(self.access.mode(), "passkey")

    def test_sign_in_preserves_a_different_accounts_session(self):
        self.add_moss()
        self.turn_on()
        other = self.register(self.access.issue(account="moss"), "cred-1")
        seen = self.access.passkey("cred-0")
        cookie = self.access.store_sign_in(seen, {"count": 1, "backed_up": False}, previous=other)
        self.assertEqual(self.access.principal(cookie).account_id, self.owner)
        self.assertTrue(self.access.allows(other))

    def test_the_first_passkey_of_an_account_ends_its_old_cookies(self):
        self.add_moss()
        old = self.access.redeem(self.access.issue(account="moss"))
        row = next(row for row in self.stored()["devices"] if row["account"] == "moss")
        owner = self.turn_on()
        self.assertFalse(self.access.allows(old))
        # A file can still hold such a row in passkey mode, as one written before 0.5 does: put it back.
        self.access.change(lambda data: data["devices"].append(row))
        self.assertTrue(self.access.allows(old))
        first = self.register(self.access.issue(account="moss"), "cred-1")
        self.assertFalse(self.access.allows(old))
        self.assertTrue(self.access.allows(first))
        self.assertTrue(self.access.allows(owner))
        self.assertTrue(self.access.allows(self.register(self.access.issue(account="moss"), "cred-2")))
        self.assertTrue(self.access.allows(first))  # Only the first passkey ends cookies.

    def test_a_sign_in_looks_again_before_it_is_stored(self):
        self.turn_on()
        self.add_moss()
        self.register(self.access.issue(account="moss"), "cred-1")
        seen, good = self.access.passkey("cred-1"), self.stored()
        # Isolate the algorithm comparison from the key comparison using a stale judged snapshot.
        self.assertIsNone(self.access.store_sign_in({**seen, "algorithm": -257}, {"count": 1, "backed_up": True}))
        self.assertEqual(self.stored(), good)
        for name, edit in (
                ("another key", lambda data: data["passkeys"][1].update(key={"x": "OTHER", "y": "KEYY"})),
                ("a removed passkey", lambda data: data["passkeys"].pop()),
                ("a new revision", lambda data: data["accounts"][1].update(role="operator")),
                ("a disabled account", lambda data: data["accounts"][1].update(enabled=False)),
                ("link mode", lambda data: data["sign_in"].update(mode="link"))):
            with self.subTest(name):
                self.path.write_text(json.dumps(good))
                self.access.change(edit)
                before = self.stored()
                self.assertIsNone(self.access.store_sign_in(seen, {"count": 1, "backed_up": True}))
                self.assertEqual(self.stored(), before)

    def test_a_proved_passkey_replaces_the_least_recently_used_session(self):
        self.add_moss()
        today = int(time.time()) // 86400 * 86400

        def sign_in(count):
            return self.access.store_sign_in(
                self.access.passkey("cred-0"), {"count": count, "backed_up": True})

        with patch("parlor_room.access.time.time", return_value=today + 1) as clock:
            sessions = [self.turn_on()]
            other = self.register(self.access.issue(account="moss"), "cred-2")
            for count in (1, 2, 3):
                clock.return_value += 1
                sessions.append(sign_in(count))
            self.assertTrue(all(self.access.allows(value) for value in sessions))

            for name, admit, ended, used_again in (
                    ("sign-in", lambda: sign_in(4), 0, None),
                    ("registration",
                     lambda: self.register(self.access.issue(account=self.owner), "cred-1"), 2, 1)):
                with self.subTest(name):
                    clock.return_value += 86400
                    if used_again is not None:
                        self.assertTrue(self.access.allows(sessions[used_again]))
                    new_session = admit()
                    self.assertTrue(self.access.allows(new_session))
                    self.assertFalse(self.access.allows(sessions[ended]))
                    sessions[ended] = new_session
                    self.assertTrue(all(self.access.allows(value) for value in sessions))
                    self.assertTrue(self.access.allows(other))

    def test_a_sign_in_is_named_after_the_device_that_the_browser_reports(self):
        webkit = "AppleWebKit/537.36 (KHTML, like Gecko)"
        safari = "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5"
        long_text = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) " + "Zebra9 " * 100
        cases = (
            (f"Mozilla/5.0 (Windows NT 10.0; Win64; x64) {webkit} Chrome/126.0.0.0 Safari/537.36",
             "Windows PC", "computer"),
            (f"Mozilla/5.0 (Windows NT 10.0; Win64; x64) {webkit} Chrome/126.0.0.0 Safari/537.36 Edg/126.0.0.0",
             "Windows PC", "computer"),
            ("Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:126.0) Gecko/20100101 Firefox/126.0",
             "Windows PC", "computer"),
            (f"Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) {safari} Safari/605.1.15", "Mac", "computer"),
            (f"Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) {webkit} Chrome/126.0.0.0 Safari/537.36",
             "Mac", "computer"),
            (f"Mozilla/5.0 (X11; Linux x86_64) {webkit} Chrome/126.0.0.0 Safari/537.36", "Linux computer", "computer"),
            ("Mozilla/5.0 (X11; Ubuntu; Linux x86_64; rv:126.0) Gecko/20100101 Firefox/126.0",
             "Linux computer", "computer"),
            (f"Mozilla/5.0 (Linux; Android 10; K) {webkit} Chrome/126.0.0.0 Mobile Safari/537.36",
             "Android phone", "phone"),
            ("Mozilla/5.0 (Android 14; Mobile; rv:126.0) Gecko/126.0 Firefox/126.0", "Android phone", "phone"),
            (f"Mozilla/5.0 (Linux; Android 10; K) {webkit} Chrome/126.0.0.0 Safari/537.36",
             "Android tablet", "tablet"),
            (f"Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) {safari} Mobile/15E148 Safari/604.1",
             "iPhone", "phone"),
            (f"Mozilla/5.0 (iPad; CPU OS 17_5 like Mac OS X) {safari} Mobile/15E148 Safari/604.1", "iPad", "tablet"),
            # A model in the brackets is not kept.
            (f"Mozilla/5.0 (Linux; Android 14; Zebra9 Build/UP1A) {webkit} Chrome/126.0.0.0 Mobile Safari/537.36",
             "Android phone", "phone"),
            # No known browser, and texts that try to be more than a name.
            ("Zebra9/1.0", None, None),
            ("Mozilla/5.0 (Windows NT 10.0) Zebra9/1.0", None, None),
            ('Mozilla/5.0 (iPhone; Zebra9"="owner) Safari/604.1', None, None),
            ("", None, None),
            (None, None, None),
            (7, None, None),
            (long_text, None, None),
            ("Mozilla/5.0 (Windows NT 10.0; iPhone; Zebra9) Safari", None, None),
            ("Mozilla/5.0 (Zebra9) Windows NT 10.0; Macintosh; iPad", None, None),
            ("Mozilla/5.0 (X11; CrOS x86_64 14541.0.0; Zebra9) Chrome/126.0.0.0", None, None),
            ("Mozilla/5.0 (Windows NT 10.0; Zebra9\u00e9) Chrome", None, None),
            ("Mozilla/5.0 (Windows NT 10.0; Zebra9\r\nmode: passkey) Chrome", None, None),
            ('Mozilla/5.0 (iPhoneZebra9", "role": "owner) Safari', None, None),
        )
        cookie = self.cookie
        for says, name, kind in cases:
            with self.subTest(says=says if isinstance(says, str) and len(says) < 200 else type(says)):
                with self.access.browser(says):
                    cookie = self.access.redeem(self.access.issue(), cookie)
                device, = self.access.accounts()["devices"]
                self.assertEqual((device["name"], device["kind"], device["passkey"]), (name, kind, None))
                kept = self.path.read_text(encoding="utf-8")
                for word in ("Zebra9", "Chrome", "Firefox", "Mozilla", "x86_64"):
                    self.assertNotIn(word, kept)
        # Outside of a sign-in of a browser nothing is named.
        cookie = self.access.redeem(self.access.issue(), cookie)
        self.assertEqual(self.access.accounts()["devices"][0]["name"], None)

    def test_a_passkey_is_named_after_the_device_that_made_it_until_it_is_renamed(self):
        iphone = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148 Safari/604.1"
        mac = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 Safari/605.1.15"
        with self.access.browser(iphone):
            first = self.turn_on()
        with self.access.browser(mac):
            second = self.access.store_sign_in(self.access.passkey("cred-0"), {"count": 1, "backed_up": True})
        listing = self.access.accounts()
        passkey, = listing["passkeys"]
        self.assertEqual((passkey["label"], passkey["kind"]), ("iPhone", "phone"))
        self.assertEqual({row["id"]: (row["name"], row["kind"], row["passkey"]) for row in listing["devices"]},
                         {self.access.principal(first).device_id: ("iPhone", "phone", passkey["id"]),
                          self.access.principal(second).device_id: ("Mac", "computer", passkey["id"])})

        self.access.change(lambda data: data["passkeys"][0].update(label="Kitchen"))
        with self.access.browser(mac):  # A later sign-in from another device leaves the passkey as it is.
            self.assertTrue(self.access.store_sign_in(self.access.passkey("cred-0"), {"count": 2, "backed_up": True}))
        passkey, = self.access.accounts()["passkeys"]
        self.assertEqual((passkey["label"], passkey["kind"]), ("Kitchen", "phone"))
        # A label that the caller gives, and a browser that is not known.
        with self.access.browser("Zebra9/1.0"):
            self.register(self.access.issue(), "cred-1")
        self.assertEqual([(row["label"], row["kind"]) for row in self.access.accounts()["passkeys"]],
                         [("Kitchen", "phone"), ("Passkey", None)])
        self.assertNotIn("Zebra9", self.path.read_text(encoding="utf-8"))

    def test_a_link_ends_when_its_by_is_gone(self):
        cookie = self.turn_on()
        self.add_moss()
        touch = {"account": self.owner, "session": self.access.principal(cookie).device_id, "passkey": "cred-0"}
        moss = self.register(self.access.issue(account="moss", by=touch), "cred-1")
        self.assertEqual(self.access.principal(moss).account_id, "moss")
        self.assertEqual(self.stored()["passkeys"][-1]["by"], touch)

        pending = self.pending(self.access.issue(account="moss", by=touch), "cred-2")
        self.access.sign_out(digest(cookie))
        self.assertIsNone(self.access.store_passkey(pending, judged("cred-2")))
        self.assertEqual(len(self.access.accounts()["passkeys"]), 2)
        with self.assertRaises(ValueError):
            self.access.issue(account="moss", by=touch)


if __name__ == "__main__":
    unittest.main()
