"""Naming and removing a passkey, and an owner's sign-in link for a person (docs/designs/sign-in.md, sections 3, 4)."""

import functools
import unittest
from unittest.mock import patch

from parlor_room.access import public_id, seen_from
from parlor_room.passkey_api import challenges_of
from parlor_room.routes import ENROLL
from passkey_fakes import text
from passkey_site import NAME, OPTIONS, ORIGIN, REGISTER, SIGN_IN, PasskeySite, raw

LABEL, REMOVE, LINK = "/api/passkeys/label", "/api/passkeys/remove", "/api/accounts/link"
LOST, CLEAN = "/api/passkeys/lost", "/api/passkeys/lost/clean"
# What three browsers say of themselves, and one text that no browser sends.
LINUX = "Mozilla/5.0 (X11; Linux x86_64; rv:126.0) Gecko/20100101 Firefox/126.0"
IPAD = ("Mozilla/5.0 (iPad; CPU OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 "
        "Mobile/15E148 Safari/604.1")
WINDOWS = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 "
           "Safari/537.36")
HOSTILE = "Mozilla/5.0 (Windows NT 10.0) " + "Zebra9 " * 200
# How a site that was opened from a home screen ends: it names no browser.
HOME_SCREEN = " AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148"


def short(device):
    return public_id(text(device.ident))


class DevicesApiTests(PasskeySite):
    def act(self, path, data, who):
        """Send as `who`, a list of device and cookie, with the touch where the route asks for one."""
        device, cookie = who
        touch = None if path == LABEL else self.touch_for(path, data, cookie, device)[1]
        status, body, fresh, _ = self.call(path, data, cookie=cookie, touch=touch)
        who[1] = fresh or cookie
        return status, body

    def another(self, account, number):
        device = self.device(account=account, number=number)
        return [device, self.enroll_with_link(self.access.issue(account=account), device)[2]]

    def browser(self, says):
        """While it is open, every request of this test comes from a browser that says this of itself."""
        return patch.object(self, "call", functools.partial(self.call, headers={"User-Agent": says}))

    def me(self, cookie):
        return self.call("/api/me", cookie=cookie, method="GET")[1]

    def test_a_passkey_and_a_sign_in_are_named_by_the_browser_and_a_rename_wins(self):
        with self.browser(LINUX):
            status, _, linked, _ = self.call(ENROLL, {"key": self.access.issue()})
            self.assertEqual(status, 200)
            named = {row["id"]: (row["name"], row["kind"], row["passkey"]) for row in self.me(linked)["devices"]}
        # The sign-in of setUp came from no browser, as one from before the names did.
        self.assertEqual(named, {self.access.principal(linked).device_id: ("Linux computer", "computer", None),
                                 self.access.principal(self.old).device_id: (None, None, None)})

        with self.browser(IPAD):
            device, first = self.turn_on()
        with self.browser(WINDOWS):
            second = self.sign_in(device)
        with self.browser(HOSTILE):
            third = self.sign_in(device)
        who = [device, first]
        answer = self.me(first)
        self.assertEqual([(row["label"], row["kind"]) for row in answer["passkeys"]], [("iPad", "tablet")])
        ids = {cookie: self.access.principal(cookie).device_id for cookie in (first, second, third)}
        self.assertEqual({row["id"]: (row["name"], row["kind"], row["passkey"]) for row in answer["devices"]},
                         {ids[first]: ("iPad", "tablet", short(device)),
                          ids[second]: ("Windows PC", "computer", short(device)),
                          ids[third]: (None, None, short(device))})

        self.assertEqual(self.act(LABEL, {"passkey": short(device), "label": "Kitchen"}, who)[0], 200)
        self.assertEqual([(row["label"], row["kind"]) for row in self.me(first)["passkeys"]], [("Kitchen", "tablet")])
        # Nothing else of what the browsers said is in the file or in the log.
        for kept in (self.access.path.read_text(encoding="utf-8"), self.log.getvalue()):
            for word in ("Zebra9", "Chrome", "Firefox", "Mozilla"):
                self.assertNotIn(word, kept)

    def test_a_site_from_the_home_screen_is_named_on_an_iphone_and_an_ipad_only(self):
        for name, says, key in (
                ("iPhone home screen", "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X)" + HOME_SCREEN, "iphone"),
                ("iPad home screen", "Mozilla/5.0 (iPad; CPU OS 17_5 like Mac OS X)" + HOME_SCREEN, "ipad"),
                ("Android with that ending", "Mozilla/5.0 (Linux; Android 10; K)" + HOME_SCREEN, None),
                ("Mac with that ending", "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)" + HOME_SCREEN, None),
                ("Windows with that ending", "Mozilla/5.0 (Windows NT 10.0; Win64; x64)" + HOME_SCREEN, None),
                ("iPhone with more behind it", "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X)" + HOME_SCREEN
                 + " Zebra9/1.0", None),
                ("iPad in the browser", IPAD, "ipad"),
                ("Linux", LINUX, "linux"),
                ("Windows", WINDOWS, "windows"),
                ("no browser", HOSTILE, None)):
            with self.subTest(name):
                self.assertEqual(seen_from(says), key)

    def test_a_passkey_is_named_after_the_browser_that_made_it_and_not_after_that_of_the_proof(self):
        for number, (made_by, proved_by, passkey, session) in enumerate((
                (IPAD, WINDOWS, ("iPad", "tablet"), ("Windows PC", "computer")),
                (HOSTILE, LINUX, ("Passkey", None), ("Linux computer", "computer")),
                (WINDOWS, HOSTILE, ("Windows PC", "computer"), (None, None))), 1):
            with self.subTest(made=passkey, session=session):
                link = self.access.mode_change_link() if number == 1 else self.access.issue()
                device = self.device(number=number)
                with self.browser(made_by):
                    offer = self.call(OPTIONS, {"key": link})[1]
                    made = device.registration(raw(offer["publicKey"]["challenge"]), ORIGIN, NAME)
                    proof = self.call(REGISTER, {"key": link, "credential": made})[1]
                with self.browser(proved_by):
                    answer = device.assertion(raw(proof["publicKey"]["challenge"]), ORIGIN, NAME)
                    status, _, cookie, _ = self.call(SIGN_IN, {"key": link, "credential": answer})
                self.assertEqual(status, 200)
                shown = self.me(cookie)
                self.assertEqual([(row["label"], row["kind"]) for row in shown["passkeys"] if row["this"]], [passkey])
                self.assertEqual([(row["name"], row["kind"], row["passkey"]) for row in shown["devices"] if row["this"]],
                                 [(*session, short(device))])

    def test_each_refusal_of_the_routes(self):
        for path in (LABEL, REMOVE, LINK, LOST, CLEAN):
            self.assertEqual(self.call(path, {}, cookie=self.old)[:2], (409, {"error": "link_mode"}))
        owner = list(self.turn_on())
        moss = list(self.add_person("moss", "viewer", 2, second_key=True))
        self.add_person("pebble", "viewer", 3, make_passkey=False)
        self.access.change(lambda data: data["accounts"][2].update(enabled=False))
        for path in (LABEL, REMOVE, LINK, LOST, CLEAN):
            self.assertEqual(self.call(path, {})[0], 401)
        self.assertEqual(self.call(LINK, {"account": "moss"}, cookie=moss[1])[0], 403)
        own, other = short(owner[0]), short(moss[0])
        for who, path, body, status, error in (
                (moss, LABEL, {"passkey": own, "label": "Mine"}, 404, "unknown_passkey"),
                (moss, LABEL, {"passkey": "0" * 12, "label": "Mine"}, 404, "unknown_passkey"),
                (owner, LABEL, {"passkey": other, "label": "Mine"}, 404, "unknown_passkey"),
                (moss, REMOVE, {"passkey": own}, 404, "unknown_passkey"),
                (moss, REMOVE, {"passkey": "0" * 12}, 404, "unknown_passkey"),
                (moss, REMOVE, {"passkey": other}, 409, "last_passkey"),
                (owner, REMOVE, {"passkey": other}, 409, "last_passkey"),
                (moss, LOST, {"passkey": own}, 404, "unknown_passkey"),
                (owner, LOST, {"passkey": other}, 404, "unknown_passkey"),
                (moss, LOST, {"passkey": other}, 409, "last_passkey"),
                (owner, LOST, {}, 422, "invalid_key"),
                (owner, CLEAN, {"report": "0" * 12, "remove": ["a"]}, 404, "unknown_report"),
                (owner, CLEAN, {"report": 1, "remove": ["a"]}, 422, "invalid_report"),
                (owner, CLEAN, {"report": "0" * 12, "remove": []}, 422, "invalid_remove"),
                (owner, CLEAN, {"report": "0" * 12, "remove": ["a", "a"]}, 422, "invalid_remove"),
                (owner, LINK, {"account": "pebble"}, 409, "account_off"),
                (owner, LINK, {"account": "nobody"}, 404, "unknown_account"),
                (owner, LINK, {"account": 1}, 422, "invalid_account"),
                (owner, REMOVE, {"passkey": [own]}, 422, "invalid_passkey"),
                (owner, LABEL, {"passkey": own, "label": " "}, 422, "invalid_label"),
                (owner, LABEL, {"passkey": own, "label": "Phone", "account": "moss"}, 422, "invalid_key")):
            with self.subTest(path=path, body=body):
                self.assertEqual(self.act(path, body, who), (status, {"error": error}))

    def test_a_removed_passkey_takes_its_sessions_and_links_with_it(self):
        owner = list(self.turn_on())
        first = list(self.add_person("moss", "viewer", 2, second_key=True))
        second, third = self.another("moss", 3), self.another("moss", 4)
        self.assertEqual(self.act(LABEL, {"passkey": short(second[0]), "label": "Old phone"}, first)[0], 200)
        self.assertIn("Old phone", [row["label"] for row in self.access.accounts()["passkeys"]])
        link = self.act("/api/devices/link", {}, second)[1]["link"].partition("=")[2]
        self.touch_for(REMOVE, {}, second[1], second[0])  # A challenge that waits.

        self.assertEqual(self.act(REMOVE, {"passkey": short(second[0])}, owner)[0], 200)

        record = self.records()[-1]
        self.assertEqual((record["action"], record["passkey"], record["subject_id"]),
                         ("passkey_remove", short(second[0]), "moss"))
        self.assertNotIn("Old phone", self.log.getvalue())
        self.assertEqual(challenges_of(self.access).end(passkey=text(second[0].ident)), 0)
        self.assertEqual((self.access.allows(second[1]), self.access.allows(first[1])), (False, True))
        self.assertEqual(self.call(OPTIONS, {"key": link})[0], 401)
        # The passkey of the session that asks: the act is done, and its new session is dead.
        self.assertEqual(self.act(REMOVE, {"passkey": short(third[0])}, third)[0], 200)
        self.assertFalse(self.access.allows(third[1]))

    def test_a_link_of_a_touch_stays_in_the_history_and_ends_with_its_maker(self):
        owner = list(self.turn_on())
        spare = self.another(self.owner, 5)
        self.add_person("moss", "viewer", 2, second_key=True)
        self.assertEqual(self.access.read()["acts"], [])  # A link of the terminal is no act.
        by = self.access.principal(owner[1]).device_id
        link = self.act(LINK, {"account": "moss"}, owner)[1]["link"].partition("=")[2]
        self.assertEqual((self.records()[-1]["action"], self.records()[-1]["subject_id"]), ("account_link", "moss"))
        self.assertNotIn(link, self.log.getvalue())
        made = self.device(account="moss", number=6)
        self.assertEqual(self.enroll_with_link(link, made)[0], 200)
        acts = self.access.read()["acts"]
        self.assertEqual([(row["kind"], row["by"], row["account"], row["passkey"]) for row in acts], [
            ("link", {"account": self.owner, "session": by, "passkey": text(owner[0].ident)}, "moss", text(made.ident))])
        self.assertEqual(self.act(REMOVE, {"passkey": short(made)}, owner)[0], 200)
        self.assertEqual(self.access.read()["acts"], acts)
        with self.assertRaises(ValueError):  # The terminal is the maker of no act.
            self.access.change(lambda data: data["acts"][0].update(by="terminal"))

        # An act older than 30 days goes when the next one is added.
        self.access.change(lambda data: data["acts"][0].update(at=0))
        link = self.act(LINK, {"account": "moss"}, owner)[1]["link"].partition("=")[2]
        self.enroll_with_link(link, self.device(account="moss", number=7))
        self.assertEqual(len(self.access.read()["acts"]), 1)

        link = self.act(LINK, {"account": "moss"}, owner)[1]["link"].partition("=")[2]
        self.assertEqual(self.act(REMOVE, {"passkey": short(owner[0])}, spare)[0], 200)
        self.assertEqual(self.call(OPTIONS, {"key": link})[0], 401)


if __name__ == "__main__":
    unittest.main()
