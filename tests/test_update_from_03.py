"""What a site from 0.3 keeps after the update: each sign-in that has not expired. A file of no such form still needs
one new link, and a name stands before passkeys. Every value here is invented and made at run time."""

import json
import secrets
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from parlor_room.access import SESSION_SECONDS, Access, digest
from parlor_room.sessions import Settings


NAME, PORT = "parlor.localhost", 8447
PLAIN, NAMED = f"127.0.0.1:{PORT}", f"{NAME}:{PORT}"


def session(value, ends):
    """One row as 0.3.1 writes it: the digest of the cookie value and the time the sign-in ends."""
    return {"session": digest(value), "expires": ends}


class UpdateFrom03Tests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="update-test-")
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "access.json"

    def stored(self):
        return json.loads(self.path.read_text(encoding="utf-8"))

    def test_the_lines_that_give_a_site_a_name(self):
        block, refused = {"sign_in": {"name": NAME}}, ValueError
        for case, added, wanted in (
                ("nothing added", {}, None),
                ("the block and the host", {**block, "hosts": [PLAIN, NAMED]}, f"http://{NAMED}"),
                ("the block alone", block, refused),
                ("an address that is not loopback", {**block, "hosts": [PLAIN, NAMED], "clients": ["10.0.0.0/8"]}, refused)):
            config = {"schema": 1, "binds": ["127.0.0.1"], "port": PORT, "clients": ["127.0.0.1/32"], "hosts": [PLAIN],
                      "access_file": str(self.path), "sessions": [], **added}
            with self.subTest(case):
                if wanted is refused:
                    with self.assertRaises(refused):
                        Settings(config)
                else:
                    sign_in = Settings(config).site.sign_in
                    self.assertEqual(sign_in and sign_in.origin, wanted)

    def test_an_access_file_without_accounts_needs_one_new_link(self):
        self.path.write_text(json.dumps({"invitation": None, "sessions": []}))
        self.path.chmod(0o600)
        access = Access(self.path)
        self.assertTrue(access.needs_recovery())
        with self.assertRaises(ValueError):
            access.issue()
        cookie = access.redeem(access.issue(reset=True))
        self.assertTrue(access.allows(cookie))
        self.assertEqual([row["role"] for row in access.read()["accounts"]], ["owner"])

    def test_each_sign_in_of_03_1_goes_on(self):
        now = time.time()
        first, second = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        self.path.write_text(json.dumps({"sessions": [session(first, now + 3600), session(second, now + 7200.5)]}))
        self.path.chmod(0o600)
        access = Access(self.path)
        # Both cookies are let in as the owner, before the first write.
        for value in (first, second):
            self.assertEqual(access.principal(value).role, "owner")
        # The id of a device is the same at each read, and its times are exact.
        ids = [[row["id"] for row in access.read()["devices"]] for _ in range(2)]
        self.assertEqual(ids[0], ids[1])
        for row in access.read()["devices"]:
            self.assertEqual(row["expires"], row["issued"] + SESSION_SECONDS)
        # The first write stores version 3, and both cookies are let in after it too.
        cookie = access.redeem(access.issue())
        self.assertEqual(self.stored()["schema"], 3)
        for value in (first, second, cookie):
            self.assertTrue(access.allows(value))
        # The owner is the one `parlor-room key` makes for a file without accounts: no passkey with it.
        owner = self.stored()["accounts"][0]
        self.assertRegex(owner["id"], r"^[0-9a-f]{12}$")
        self.assertEqual((owner["label"], owner["role"], owner["mail"], owner["enabled"], owner["revision"]),
                         ("Owner", "owner", [], True, 1))
        self.assertEqual(self.stored()["sign_in"]["mode"], "link")
        self.assertEqual(self.stored()["passkeys"], [])
        self.assertEqual({row["account"] for row in self.stored()["devices"]}, {owner["id"]})
        self.assertEqual(access.principal(first).account_id, owner["id"])

    def test_the_owner_is_the_same_at_each_read(self):
        now, day = time.time(), 24 * 60 * 60
        value, short = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        self.path.write_text(json.dumps({"sessions": [session(value, now + 9 * day), session(short, now + 3600)]}))
        self.path.chmod(0o600)
        before = self.path.read_bytes()
        access = Access(self.path)
        first = access.principal(value)
        # The next day the cached day is old, so each look reads the file anew; one session has expired by then.
        with mock.patch("parlor_room.access.time.time", return_value=now + day):
            self.assertEqual([access.principal(value) for _ in range(2)], [first, first])
            self.assertIsNone(access.principal(short))
        self.assertEqual(self.path.read_bytes(), before)
        # `parlor-room passkeys on` takes the owner of one read to the next one.
        self.assertTrue(access.mode_change_link(access.try_way_back()))
        self.assertEqual(self.stored()["accounts"][0]["id"], first.account_id)
        self.assertTrue(access.allows(value))

    def test_a_signed_out_session_stays_out(self):
        now = time.time()
        first, second = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        self.path.write_text(json.dumps({"sessions": [session(first, now + 3600), session(second, now + 7200)]}))
        self.path.chmod(0o600)
        access = Access(self.path)
        self.assertTrue(access.allows(second))
        access.sign_out(digest(second))
        self.assertFalse(access.allows(second))
        self.assertTrue(access.allows(first))

    def test_an_expired_session_stays_out(self):
        now = time.time()
        live, ended = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        self.path.write_text(json.dumps({"sessions": [session(live, now + 3600), session(ended, now - 1)]}))
        self.path.chmod(0o600)
        access = Access(self.path)
        self.assertTrue(access.allows(live))
        self.assertFalse(access.allows(ended))
        self.assertEqual([row["digest"] for row in access.read()["devices"]], [digest(live)])

    def test_of_five_sessions_the_four_that_end_last_stay(self):
        now = time.time()
        values = [secrets.token_urlsafe(32) for _ in range(5)]
        rows = [session(value, now + 600 * (index + 1)) for index, value in enumerate(values)]
        self.path.write_text(json.dumps({"sessions": rows}))
        self.path.chmod(0o600)
        access = Access(self.path)
        self.assertEqual(len(access.read()["devices"]), 4)
        self.assertFalse(access.allows(values[0]))  # The one that ends first is left out.
        for value in values[1:]:
            self.assertTrue(access.allows(value))

    def test_only_the_exact_form_of_03_is_let_in(self):
        now = time.time()
        value = secrets.token_urlsafe(32)
        row = session(value, now + 3600)
        link = secrets.token_urlsafe(32)
        cases = (
            ("the file of 0.3.1", {"sessions": [row], "enroll": digest(link), "expires": now + 600}, True),
            ("the sessions alone", {"sessions": [row]}, True),
            ("a time with a fraction", {"sessions": [session(value, now + 3600.5)]}, True),
            ("a damaged row is left out", {"sessions": [row, session(secrets.token_urlsafe(32), "x")]}, True),
            ("an unknown field", {"sessions": [row], "other": 1}, False),
            ("a field that names a version", {"schema": 2, "sessions": [row]}, False),
            ("a version of its own", {"version": 3, "sessions": [row]}, False),
            ("sessions is a number", {"sessions": 5}, False),
            ("sessions is null", {"sessions": None}, False),
            ("a row is not an object", {"sessions": [5]}, False),
            ("a row digest is not hex", {"sessions": [{"session": "z" * 64, "expires": now + 3600}]}, False),
            ("a row expiry is text", {"sessions": [session(value, "x")]}, False),
            ("a row expiry is true", {"sessions": [{"session": digest(value), "expires": True}]}, False),
            ("a row has no expiry", {"sessions": [{"session": digest(value)}]}, False),
            ("an enroll is not hex", {"sessions": [row], "enroll": 5, "expires": now + 600}, False),
            ("an expiry without the link", {"sessions": [row], "expires": now + 600}, False),
            ("no session at all", {"sessions": []}, False),
            ("only an expired session", {"sessions": [session(value, now - 1)]}, False),
        )
        for name, record, trusted in cases:
            with self.subTest(name):
                self.path.write_text(json.dumps(record))
                self.path.chmod(0o600)
                before = self.path.read_bytes()
                access = Access(self.path)
                self.assertEqual(access.read() is not None, trusted, name)
                self.assertEqual(access.allows(value), trusted, name)
                self.assertEqual(access.needs_recovery(), not trusted, name)
                if trusted:
                    self.assertEqual(access.read()["invitations"], [], name)  # The open link is dropped.
                if not trusted:
                    with self.assertRaises(ValueError):
                        access.issue()
                    self.assertIsNone(access.redeem(secrets.token_urlsafe(32)))
                self.assertEqual(self.path.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
