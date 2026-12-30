"""The three routes of the passkey ceremonies, over the real server, the real access file and the real signature
check (docs/designs/sign-in.md, sections 2 and 7). The authenticator is the fake of tests/passkey_fakes.py with a key
of tests/passkey_keys.py. All people, devices and values are invented."""

import base64
import contextlib
import dataclasses
import http.client
import io
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from parlor_room import enroll_limit
from parlor_room.access import COOKIE, SESSION_SECONDS, digest, public_id
from parlor_room.passkey_verify import ES256, verification_slot
from parlor_room.routes import CEREMONIES, PASSKEY_CEREMONIES, Response
from parlor_room.server import Server
from parlor_room.sessions import Settings
from passkey_fakes import Authenticator, text
from passkey_keys import generate_key, openssl_of_root, sign

NAME = "parlor.localhost"
HOST = f"{NAME}:8447"
ALIAS = "127.0.0.1:8447"  # An allowed address of the same site, where no passkey can be.
ORIGIN = f"http://{HOST}"
OPTIONS, REGISTER, SIGN_IN = PASSKEY_CEREMONIES
UNKNOWN = "k" * 43
FIELD = "key"  # The member of a request that holds the value of a link.


def raw(value):
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


class SignInApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.private, public = generate_key(ES256)
        cls.cose = {1: 2, 3: ES256, -1: 1, -2: public["x"], -3: public["y"]}

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.settings = Settings({"bind": "127.0.0.1", "port": 0, "hosts": [HOST, ALIAS], "clients": ["127.0.0.1/32"],
                                  "sign_in": {"name": NAME}, "sessions": [],
                                  "access_file": str(Path(folder.name) / "access.json")})
        self.access = self.settings.access
        # A session of link mode, from before the site had passkeys.
        self.old = self.access.redeem(self.access.issue())
        self.owner = self.access.principal(self.old).account_id
        # A refusal keeps its place in the throttles; only the test of the throttle wants them full.
        for limit in ("PEER_PLACES", "SITE_PLACES"):
            self.enterContext(patch.object(enroll_limit, limit, 1000))
        self.enterContext(openssl_of_root())
        self.log = self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.server = Server(self.settings)
        self.addCleanup(self.server.server_close)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(self.server.shutdown)

    def call(self, path, data, cookie=None, host=HOST, headers=None):
        """The status, the body and the value of a new cookie, or None."""
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=20)
        self.addCleanup(connection.close)
        head = {"Host": host, "Origin": f"http://{host}", "Content-Type": "application/json", **(headers or {})}
        if cookie:
            head["Cookie"] = f"{COOKIE}={cookie}"
        connection.request("POST", path, json.dumps(data),
                           {name: value for name, value in head.items() if value is not None})
        response = connection.getresponse()
        body, fresh = json.loads(response.read()), response.getheader("Set-Cookie")
        return response.status, body, fresh and fresh.partition(";")[0].partition("=")[2]

    def records(self):
        """The audit records of the ceremonies."""
        rows = [json.loads(line) for line in self.log.getvalue().splitlines() if line.startswith("{")]
        return [row for row in rows if row["action"] in ("passkey_options", "passkey_register", "passkey_sign_in",
                                             "connect_start", "connect_poll", "connect_cancel")]

    def device(self, number=1):
        return Authenticator(lambda data: sign(self.private, data), account=self.owner, ident=bytes([number]) * 16,
                             key=self.cose)

    def make(self, link, device, **fault):
        """The first two steps behind a link: the answer of `register`."""
        offer = self.call(OPTIONS, {"key": link})[1]
        made = device.registration(raw(offer["publicKey"]["challenge"]), ORIGIN, NAME, **fault)
        return self.call(REGISTER, {"key": link, "credential": made})

    def prove(self, link, device, proof, cookie=None):
        answer = device.assertion(raw(proof["publicKey"]["challenge"]), ORIGIN, NAME)
        return self.call(SIGN_IN, {"key": link, "credential": answer}, cookie)

    def sign_in(self, device, cookie=None, **fault):
        offer = self.call(OPTIONS, {})[1]
        answer = device.assertion(raw(offer["publicKey"]["challenge"]), ORIGIN, NAME, **fault)
        return self.call(SIGN_IN, {"credential": answer}, cookie)

    def turn_on(self, device):
        """The owner's first passkey with the link of `passkeys on`. Returns the cookie of its session."""
        link = self.access.mode_change_link()
        return self.prove(link, device, self.make(link, device)[1])[2]

    def lives(self, link):
        return any(row["digest"] == digest(link) for row in self.access.read()["invitations"])

    def refused(self, answer):
        """Every refusal is the one answer of an unknown key, and it sets no cookie."""
        self.assertEqual(answer, self.call(OPTIONS, {"key": UNKNOWN}))
        self.assertEqual((answer[0], answer[2]), (401, None))

    def test_a_link_makes_a_passkey_that_is_proved_and_signs_in(self):
        device, link = self.device(), self.access.mode_change_link()
        ident = text(device.ident)
        # On the alias the page only learns where the site is: the options name the configured origin and name.
        status, offer, _ = self.call(OPTIONS, {"key": link}, host=ALIAS)
        public = offer["publicKey"]
        self.assertEqual((status, offer["purpose"], offer["canonical_origin"], public["rp"]["id"]),
                         (200, "register", ORIGIN, NAME))
        self.assertEqual((public["authenticatorSelection"]["residentKey"],
                          public["authenticatorSelection"]["userVerification"], public["attestation"],
                          raw(public["user"]["id"]), public["excludeCredentials"]),
                         ("required", "required", "none", self.owner.encode(), []))

        before = self.access.path.read_bytes()
        made = device.registration(raw(public["challenge"]), ORIGIN, NAME)
        status, proof, cookie = self.call(REGISTER, {"key": link, "credential": made})
        self.assertEqual((status, proof["purpose"], cookie), (200, "prove", None))
        self.assertEqual((proof["publicKey"]["rpId"], proof["publicKey"]["allowCredentials"]),
                         (NAME, [{"type": "public-key", "id": ident}]))
        # Nothing is written, and the link still lives.
        self.assertEqual(self.access.path.read_bytes(), before)

        status, body, first = self.prove(link, device, proof, cookie=self.old)
        self.assertEqual((status, body), (200, {"ok": True}))
        # The write of the proof stored the passkey, changed the mode, used the link and ended the old cookie.
        principal = self.access.principal(first)
        self.assertEqual((principal.account_id, principal.mode), (self.owner, "passkey"))
        self.assertEqual(self.access.passkey(ident)["by"], "terminal")
        self.assertFalse(self.access.allows(self.old))
        self.refused(self.call(OPTIONS, {"key": link}))
        # The next link of the account names its passkey as excluded.
        offer = self.call(OPTIONS, {"key": self.access.issue()})[1]
        self.assertEqual(offer["publicKey"]["excludeCredentials"], [{"type": "public-key", "id": ident}])

        # Signing in again asks for any passkey, ends the presented session and starts a new term of 30 days.
        status, offer, _ = self.call(OPTIONS, {})
        self.assertEqual((status, offer["purpose"], offer["canonical_origin"], offer["publicKey"]["rpId"],
                          offer["publicKey"].get("allowCredentials", [])), (200, "sign-in", ORIGIN, NAME, []))
        started = time.time()
        answer = device.assertion(raw(offer["publicKey"]["challenge"]), ORIGIN, NAME)
        status, body, second = self.call(SIGN_IN, {"credential": answer}, first)
        self.assertEqual((status, body), (200, {"ok": True}))
        self.assertEqual((self.access.allows(first), self.access.allows(second)), (False, True))
        session, = self.access.accounts()["devices"]
        self.assertGreaterEqual(session["issued"], started)
        self.assertEqual((session["expires"] - session["issued"], session["passkey"]),
                         (SESSION_SECONDS, public_id(ident)))

        # Each success left one record. It names the passkey by its short ID, and nothing private.
        self.assertEqual([(row["action"], row["result"]) for row in self.records() if row["result"] != "unauthorized"],
                         [("passkey_options", "accepted"), ("passkey_register", "accepted"),
                          ("passkey_sign_in", "accepted"), ("passkey_options", "accepted"),
                          ("passkey_options", "accepted"), ("passkey_sign_in", "accepted")])
        last = self.records()[-1]
        self.assertEqual((last["passkey"], last["actor_id"], last["device_id"]),
                         (public_id(ident), self.owner, session["id"]))
        for private in (link, self.old, first, second, ident, text(self.cose[-2])):
            self.assertNotIn(private, self.log.getvalue())

    def test_on_again_does_not_exclude_the_kept_passkey(self):
        first, second = self.device(), self.device(2)  # The new passkey of the same device has an ID of its own.
        self.turn_on(first)
        self.access.set_link_mode()
        link = self.access.mode_change_link()
        offer = self.call(OPTIONS, {FIELD: link})[1]
        self.assertEqual(offer["publicKey"]["excludeCredentials"], [])
        status, _, cookie = self.prove(link, second, self.make(link, second)[1])
        self.assertEqual((status, self.access.principal(cookie).mode), (200, "passkey"))
        # The kept passkey stays in the list, and a link that only adds a passkey still excludes both.
        offer = self.call(OPTIONS, {FIELD: self.access.issue()})[1]
        self.assertEqual({row["id"] for row in offer["publicKey"]["excludeCredentials"]},
                         {text(first.ident), text(second.ident)})

    def test_registration_with_an_older_cookie_does_not_write_before_proof(self):
        link = self.access.mode_change_link()
        offer = self.call(OPTIONS, {"key": link})[1]
        made = self.device().registration(raw(offer["publicKey"]["challenge"]), ORIGIN, NAME)

        def age_cookie(record):
            record["devices"][0]["last_used_day"] = "2000-01-01"

        self.access.change(age_cookie)
        before = self.access.path.read_bytes()
        status, proof, cookie = self.call(REGISTER, {"key": link, "credential": made}, self.old)
        self.assertEqual((status, proof["purpose"], cookie), (200, "prove", None))
        self.assertEqual(self.access.path.read_bytes(), before)

    def test_each_route_answers_the_same_signed_out_and_signed_in_in_each_mode(self):
        for mode in ("link", "passkey"):
            cookie = self.old if mode == "link" else self.turn_on(self.device())
            for who in (None, cookie):
                with self.subTest(mode=mode, signed_in=who is not None):
                    status, body, fresh = self.call(OPTIONS, {}, who)
                    if mode == "link":
                        self.assertEqual((status, body, fresh), (409, {"error": "link_mode"}, None))
                    else:
                        self.assertEqual((status, body["purpose"], fresh), (200, "sign-in", None))
                    made = self.device(7).registration(bytes(32), ORIGIN, NAME)
                    self.refused(self.call(REGISTER, {"key": UNKNOWN, "credential": made}, who))
                    answer = self.device(7).assertion(bytes(32), ORIGIN, NAME)
                    self.refused(self.call(SIGN_IN, {"credential": answer}, who))
                    self.refused(self.call(SIGN_IN, {"key": UNKNOWN, "credential": answer}, who))
            # No refusal ended the session that came with it.
            self.assertEqual(self.access.principal(cookie).mode, mode)

    def test_a_link_of_another_purpose_or_mode_makes_no_passkey(self):
        made = self.device(2).registration(bytes(32), ORIGIN, NAME)
        session_link = self.access.issue()
        self.refused(self.call(OPTIONS, {"key": session_link}))
        self.refused(self.call(REGISTER, {"key": session_link, "credential": made}))
        self.assertTrue(self.lives(session_link))  # It still does its own work.

        self.turn_on(self.device())
        passkey_link = self.access.issue()
        self.assertEqual(self.call(OPTIONS, {"key": passkey_link})[0], 200)
        self.access.set_link_mode()
        self.refused(self.call(OPTIONS, {"key": passkey_link}))
        self.refused(self.call(REGISTER, {"key": passkey_link, "credential": made}))
        self.assertEqual(len(self.access.accounts()["passkeys"]), 1)

    def test_two_browsers_with_one_link_have_one_winner(self):
        self.turn_on(self.device())
        link = self.access.issue()
        first, second = self.device(2), self.device(3)
        proofs = [self.make(link, first)[1], self.make(link, second)[1]]
        status, _, cookie = self.prove(link, first, proofs[0])
        self.assertEqual((status, self.access.allows(cookie)), (200, True))
        self.refused(self.prove(link, second, proofs[1]))
        self.assertEqual(len(self.access.accounts()["passkeys"]), 2)
        self.assertIsNone(self.access.passkey(text(second.ident)))

    def test_a_failed_try_leaves_the_link_and_the_fifth_ends_it(self):
        self.turn_on(self.device())
        link = self.access.issue()
        # The first failed try is a proof that comes from another credential than the pending one.
        self.refused(self.prove(link, self.device(3), self.make(link, self.device(2))[1]))
        self.assertTrue(self.lives(link))
        for number in range(2, 6):
            with self.subTest(number=number):
                self.refused(self.make(link, self.device(2), hashed_rp="other.localhost"))
                self.assertIs(self.lives(link), number < 5)
        self.refused(self.call(OPTIONS, {"key": link}))
        self.assertEqual(len(self.access.accounts()["passkeys"]), 1)

    def test_a_refused_sign_in_gives_no_session_and_leaves_its_reason(self):
        device = self.device()
        cookie = self.turn_on(device)
        for name, fault, device_of_try, code in (
                ("a counter that went back", {"count": 1}, device, "counter"),
                ("the address of the alias", {"client": {"origin": f"http://{ALIAS}"}}, device, "origin"),
                ("a signature over other data", {"signature": sign(self.private, b"other")}, device, "verification"),
                ("a signature that is none", {"signature": b"none"}, device, "signature_format"),
                ("a passkey that the site does not have", {}, self.device(9), "passkey")):
            with self.subTest(name):
                before = len(self.log.getvalue())
                answer = self.sign_in(device_of_try, cookie, **fault)
                # Of all actions, not only of the three routes: the options left one record, and the refusal one.
                actions = [json.loads(line)["action"] for line in self.log.getvalue()[before:].splitlines()]
                self.assertEqual(actions, ["passkey_options", "passkey_sign_in"])
                record = self.records()[-1]
                self.refused(answer)
                self.assertEqual((record["action"], record["result"], record["code"], record["actor_id"]),
                                 ("passkey_sign_in", "unauthorized", code, "anonymous"))
                # The record names a passkey that the site has, by its short ID.
                self.assertEqual(record.get("passkey"),
                                 public_id(text(device.ident)) if device_of_try is device else None)
                self.assertTrue(self.access.allows(cookie))
        # The true passkey still signs in, and its counter is the one of its last good use.
        self.assertEqual(self.sign_in(device, cookie)[0], 200)

    def test_the_limits_answer_429_and_spend_nothing(self):
        device = self.device()
        self.turn_on(device)
        # Four checks of a signature run: a fifth has to come again, and its challenge is still there.
        offer = self.call(OPTIONS, {})[1]
        answer = device.assertion(raw(offer["publicKey"]["challenge"]), ORIGIN, NAME)
        taken, done = threading.Barrier(5), threading.Event()

        def check():
            with verification_slot():
                taken.wait(timeout=10)
                done.wait(timeout=30)

        checks = [threading.Thread(target=check, daemon=True) for _ in range(4)]
        for thread in checks:
            thread.start()
        try:
            taken.wait(timeout=10)
            self.assertEqual(self.call(SIGN_IN, {"credential": answer})[::2], (429, None))
        finally:
            done.set()
            for thread in checks:
                thread.join(timeout=10)
        self.assertEqual(self.call(SIGN_IN, {"credential": answer})[0], 200)

        # Four sign-in challenges wait for one address. A fifth is given too, and the oldest one gives way.
        offers = [self.call(OPTIONS, {}) for _ in range(5)]
        self.assertEqual([offer[0] for offer in offers], [200] * 5)
        answer = device.assertion(raw(offers[-1][1]["publicKey"]["challenge"]), ORIGIN, NAME)
        self.assertEqual(self.call(SIGN_IN, {"credential": answer})[0], 200)

        # Four challenges of a link wait for one address, and a fifth is refused.
        link = self.access.issue()
        self.assertEqual([self.call(OPTIONS, {"key": link})[0] for _ in range(5)], [200] * 4 + [429])

        # The throttle of the sign-in keys: a refusal keeps its place, and then every try has to wait.
        with patch.object(enroll_limit, "PEER_PLACES", 2):
            self.assertEqual([self.call(OPTIONS, {"key": UNKNOWN})[0] for _ in range(2)], [401, 401])
            for path in CEREMONIES:
                status, body, cookie = self.call(path, {})
                self.assertEqual((status, cookie), (429, None))
                self.assertIn(body["retry_after"], range(1, enroll_limit.WINDOW_SECONDS + 1))
        # Each of the eight answers 429 left its record.
        self.assertEqual([row["result"] for row in self.records()].count("throttled"), 8)

    def test_the_checks_of_a_changing_request_come_before_the_ceremony(self):
        handler = Mock(return_value=Response(200, {"ok": True}))
        self.server.routes = {key: dataclasses.replace(route, handler=handler)
                              for key, route in self.server.routes.items()}
        before = self.access.path.read_bytes()
        for path in CEREMONIES:
            for name, headers, data, status in (
                    ("no Origin", {"Origin": None}, {}, 403),
                    ("a foreign Origin", {"Origin": "http://unrelated.test"}, {}, 403),
                    ("a request from another site", {"Sec-Fetch-Site": "cross-site"}, {}, 403),
                    ("a request from a sister site", {"Sec-Fetch-Site": "same-site"}, {}, 403),
                    ("no JSON", {"Content-Type": "text/plain"}, {}, 409),
                    ("a body over 16 KiB", {}, {"key": "k" * 16 * 1024}, 409)):
                with self.subTest(path=path, name=name):
                    self.assertEqual(self.call(path, data, headers=headers)[::2], (status, None))
                    handler.assert_not_called()
            with self.subTest(path=path, name="the page's own request"):
                self.assertEqual(self.call(path, {}, headers={"Sec-Fetch-Site": "same-origin"})[0], 200)
                handler.assert_called_once()
                handler.reset_mock()
        self.assertEqual(self.access.path.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
