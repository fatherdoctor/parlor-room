"""The two ceremonies of a passkey, row by row of the table in docs/designs/sign-in.md, section 7.

The answers come from the fake authenticator of tests/passkey_fakes.py, and "sign" and "verify" are a fake pair with
no real key. Every account, ID, key and challenge is invented.
"""

import hashlib
import unittest

from parlor_room import passkey
from parlor_room.passkey import Refused
from passkey_fakes import ACCOUNT, AT, BE, BS, ED, ES256_KEY, UP, UV, X, Y, Authenticator, cbor, text


CHALLENGE = bytes(range(32))
ORIGIN = "http://parlor.localhost:8447"
RP = "parlor.localhost"
OTHER_ACCOUNT = "b7e1c0ffee00"
NUMBERS = {"x": text(X), "y": text(Y)}
MODULUS = b"\xc1" + bytes(254) + b"\x01"
RS256_KEY = {1: 3, 3: -257, -1: MODULUS, -2: b"\x01\x00\x01"}


def sign(data):
    return hashlib.sha256(b"an invented pair of sign and verify" + data).digest()


def verify(algorithm, key, data, signature):
    return algorithm == -7 and key == NUMBERS and signature == sign(data)


def shared_rows(other_type, flags):
    """A change of the answer for each row that the two ceremonies share. `flags` are the good ones."""
    return [
        ("the ID is not rawId", {"raw_id": text(b"another ID")}),
        ("the type", {"client": {"type": other_type}}),
        ("the challenge", {"client": {"challenge": text(bytes(32))}}),
        ("an origin with another port", {"client": {"origin": "http://parlor.localhost:8448"}}),
        ("an origin with another scheme", {"client": {"origin": "https://parlor.localhost:8447"}}),
        ("an origin with another host", {"client": {"origin": "http://localhost:8447"}}),
        ("a framed page, crossOrigin", {"client": {"crossOrigin": True}}),
        ("a framed page, topOrigin", {"client": {"topOrigin": ORIGIN}}),
        ("the RP ID", {"hashed_rp": "localhost"}),
        ("no UP", {"flags": flags & ~UP}),
        ("no UV", {"flags": flags & ~UV}),
        ("BS without BE", {"flags": flags | BS}),
        ("ED", {"flags": flags | ED}),
    ]


REGISTRATION_ROWS = shared_rows("webauthn.get", UP | UV | AT) + [
    ("no AT", {"flags": UP | UV}),
    ("another ID inside", {"inner_id": bytes(16)}),
    ("an empty ID", {"ident": b"", "inner_id": b""}),
    ("an ID of 1024 bytes", {"ident": bytes(1024), "inner_id": bytes(1024)}),
    ("another fmt", {"statement": {"fmt": "packed"}}),
    ("an attStmt that is not empty", {"statement": {"attStmt": {"alg": -7}}}),
    ("one more member in the attestation object", {"statement": {"other": 1}}),
    ("a byte after the attestation object", {"after": b"\x00"}),
    ("a key cut short", {"key": cbor(ES256_KEY)[:-1]}),
    ("a byte after the key", {"key": cbor(ES256_KEY) + b"\x00"}),
    ("a coordinate cut short", {"key": cbor({**ES256_KEY, -3: Y[:-1]})}),
    ("a point off the curve", {"key": cbor({**ES256_KEY, -3: Y[:-1] + b"\x00"})}),
    ("another curve", {"key": cbor({**ES256_KEY, -1: 2})}),
    ("another algorithm", {"key": cbor({**ES256_KEY, 3: -8})}),
    ("one more member in the key", {"key": cbor({**ES256_KEY, 4: 1})}),
    ("a small modulus", {"key": cbor({**RS256_KEY, -1: MODULUS[:1] + MODULUS[2:]})}),
    ("a modulus with a zero in front", {"key": cbor({**RS256_KEY, -1: b"\x00" + MODULUS})}),
    ("an even exponent", {"key": cbor({**RS256_KEY, -2: b"\x01\x00\x00"})}),
]

ASSERTION_ROWS = shared_rows("webauthn.create", UP | UV) + [
    ("AT", {"flags": UP | UV | AT}),
    ("a byte after the authenticator data", {"tail": b"\x00"}),
    ("an ID that is not the stored one", {"ident": bytes(16)}),
    ("BE that changes", {"flags": UP | UV | BE}),
    ("a handle of another account", {"handle": OTHER_ACCOUNT.encode()}),
    ("an empty handle", {"handle": b""}),
    ("a signature of something else", {"signature": sign(b"something else")}),
]

# RFC 8949, appendix A, table 6 (https://www.rfc-editor.org/rfc/rfc8949.txt, read on 2026-12-24; IETF Trust, Simplified
# BSD License for code components). First the examples that the reader gives, then those that it refuses: a tag, a
# float, a simple value, an array or an indefinite length. A long example stands in pieces, with the same bytes.
CBOR_READ = [
    ("00", 0), ("01", 1), ("0a", 10), ("17", 23), ("1818", 24), ("1819", 25), ("1864", 100), ("1903e8", 1000),
    ("1a000f4240", 1000000), ("1b000000e8d4a51000", 1000000000000), ("1bffffffffffffffff", 18446744073709551615),
    ("3bffffffffffffffff", -18446744073709551616), ("20", -1), ("29", -10), ("3863", -100), ("3903e7", -1000),
    ("40", b""), ("4401020304", b"\x01\x02\x03\x04"), ("60", ""), ("6161", "a"), ("6449455446", "IETF"),
    ("62225c", "\"\\"), ("62c3bc", "\u00fc"), ("63e6b0b4", "\u6c34"), ("64f0908591", "\U00010151"),
    ("a0", {}), ("a201020304", {1: 2, 3: 4}),
    ("a5" "61616141" "61626142" "61636143" "61646144" "61656145", {"a": "A", "b": "B", "c": "C", "d": "D", "e": "E"}),
]
CBOR_REFUSED = [
    "c249010000000000000000", "c349010000000000000000", "f90000", "fb3ff199999999999a", "f4", "f5", "f6", "f7",
    "f0", "f8ff", "c074" + b"2013-03-21T20:04:00Z".hex(), "c11a514b67b0", "80", "83010203", "a26161016162820203",
    "826161a161626163", "5f42010243030405ff", "7f65" + b"strea".hex() + "64" + b"ming".hex() + "ff", "9fff",
    "9f018202039f0405ffff", "83019f0203ff820405", "bf61610161629f0203ffff", "826161bf61626163ff",
    "bf6346756ef563416d7421ff",
    # Ours: nothing, a byte after the end, a number and a text cut short, a longer form, a key twice, text that is
    # not UTF-8, and a map that says more pairs than it has.
    "", "0000", "1903", "6261", "1800", "190017", "a201020103", "61ff", "a30102",
]


class PasskeyTests(unittest.TestCase):
    def register(self, device, known=(), **change):
        answer = device.registration(CHALLENGE, ORIGIN, RP, **change)
        record = passkey.registration(answer, challenge=CHALLENGE, origin=ORIGIN, rp_id=RP, known=known)
        return dict(record, account=device.account)

    def use(self, device, record, purpose="sign-in", check=verify, **change):
        session = change.pop("session", device.account if purpose == "authorize" else None)
        answer = device.assertion(CHALLENGE, ORIGIN, RP, **change)
        return passkey.assertion(answer, challenge=CHALLENGE, origin=ORIGIN, rp_id=RP, passkey=record,
                                 purpose=purpose, verify=check, account=session)

    def refused(self, call, *args, **kwargs):
        with self.assertRaises(Refused):
            call(*args, **kwargs)

    def test_good_answers_give_the_judged_record(self):
        device = Authenticator(sign)
        # A member that we do not know stays in the client data: its hash is over the bytes that came.
        record = self.register(device, client={"other": {"b": 1, "a": [2]}})
        self.assertEqual(record, {"id": text(device.ident), "algorithm": -7, "key": NUMBERS, "count": 0,
                                  "backup_eligible": False, "backed_up": False, "account": ACCOUNT})
        for count, purpose in enumerate(passkey.PURPOSES, 1):
            with self.subTest(purpose=purpose):
                result = self.use(device, record, purpose, client={"other": {"b": 1, "a": [2]}})
                self.assertEqual(result, {"count": count, "backed_up": False, "user_handle": ACCOUNT})
        record = self.register(Authenticator(sign, key=RS256_KEY))
        self.assertEqual((record["algorithm"], record["key"]), (-257, {"n": text(MODULUS), "e": "AQAB"}))

    def test_each_row_fails_alone(self):
        for name, change in REGISTRATION_ROWS:
            with self.subTest(ceremony="registration", row=name):
                self.refused(self.register, Authenticator(sign), **change)
        device = Authenticator(sign)
        self.refused(self.register, device, known=[text(device.ident)])
        record = self.register(device)
        for purpose in passkey.PURPOSES:
            for name, change in ASSERTION_ROWS:
                with self.subTest(ceremony=purpose, row=name):
                    self.refused(self.use, device, record, purpose, **change)
            for answer in (False, None, 1, "Verified OK"):
                with self.subTest(ceremony=purpose, verify=answer):
                    self.refused(self.use, device, record, purpose, check=lambda *args, answer=answer: answer)
            self.refused(self.use, device, record, purpose, check=lambda *args: 1 // 0)
            self.refused(self.use, device, None, purpose)
        self.refused(self.use, device, record, "register")
        # The same device and record still pass: each refusal above came from its one change.
        self.assertEqual(self.use(device, record)["user_handle"], ACCOUNT)

    def test_who(self):
        device = Authenticator(sign)
        record = self.register(device)
        for purpose in ("sign-in", "prove"):
            with self.subTest(purpose=purpose):
                self.refused(self.use, device, record, purpose, handle=None)
                self.refused(self.use, device, record, purpose, session=OTHER_ACCOUNT)
        # A touch needs no handle, but the passkey's account must be the session's own.
        self.assertIsNone(self.use(device, record, "authorize", handle=None)["user_handle"])
        self.refused(self.use, device, record, "authorize", session=OTHER_ACCOUNT)
        self.refused(self.use, device, record, "authorize", session=None)
        self.refused(self.use, device, dict(record, account=OTHER_ACCOUNT), "authorize", session=OTHER_ACCOUNT)

    def test_a_synced_passkey_and_the_counter(self):
        synced = Authenticator(sign, synced=True)
        record = self.register(synced)
        self.assertEqual((record["backup_eligible"], record["backed_up"], record["count"]), (True, True, 0))
        for _ in range(3):
            self.assertEqual(self.use(synced, record), {"count": 0, "backed_up": True, "user_handle": ACCOUNT})
        self.refused(self.use, synced, record, flags=UP | UV)
        self.assertFalse(self.use(synced, record, flags=UP | UV | BE)["backed_up"])
        device = Authenticator(sign, count=5)
        record = self.register(device)
        self.assertEqual(record["count"], 5)
        for count in (5, 4, 0):
            with self.subTest(count=count):
                self.refused(self.use, device, record, count=count)
        self.assertEqual(self.use(device, record, count=6)["count"], 6)

    def test_cbor_reader_with_the_examples_of_rfc_8949(self):
        for encoded, value in CBOR_READ:
            with self.subTest(encoded=encoded):
                read = passkey.cbor(bytes.fromhex(encoded))
                self.assertEqual((type(read), read), (type(value), value))
        for encoded in CBOR_REFUSED:
            with self.subTest(encoded=encoded):
                self.refused(passkey.cbor, bytes.fromhex(encoded))


if __name__ == "__main__":
    unittest.main()
