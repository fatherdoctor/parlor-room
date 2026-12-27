"""Sharing needs a session that a passkey made, and workers need a site that is ready. All data is invented."""

import json
import secrets
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room.access import SESSION_SECONDS, Access, digest
from parlor_room.challenges import Pending
from parlor_room.outside_access import (NAME_NEEDED, OWNER_PASSKEY_NEEDED, PASSKEYS_OFF, SIGN_IN_AGAIN, SIGNED_OUT,
                                        UNAVAILABLE, share_session, site_missing)
from parlor_room.site_config import SignIn
from test_access_passkeys import judged


SITE = SimpleNamespace(sign_in=SignIn("parlor.localhost", "http://parlor.localhost:8447"))


class OutsideAccessTest(unittest.TestCase):
    def setUp(self):
        """A version-2 file, as an update finds it: an owner and an operator, each signed in with a link."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "access.json"
        self.access = Access(self.path)
        self.kite, self.moss = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        issued = int(time.time())
        self.path.write_text(json.dumps({
            "schema": 2, "invitations": [],
            "accounts": [{"id": who, "label": who.title(), "role": role, "enabled": True, "revision": 1, "mail": []}
                         for who, role in (("kite", "owner"), ("moss", "operator"))],
            "devices": [{"id": f"device-{who}", "account": who, "revision": 1, "digest": digest(cookie),
                         "issued": issued, "expires": issued + SESSION_SECONDS,
                         "last_used_day": time.strftime("%Y-%m-%d", time.gmtime(issued))}
                        for who, cookie in (("kite", self.kite), ("moss", self.moss))]}), encoding="utf-8")

    def prove(self, link, ident):
        """Make and prove a passkey with this link. Returns the cookie of its session."""
        rows = json.loads(self.path.read_text(encoding="utf-8"))["invitations"]
        row = next(row for row in rows if row["digest"] == digest(link))
        pending = Pending(credential=ident, key=None, link=row["digest"], account=row["account"],
                          revision=row["revision"], purpose=row["purpose"], link_row=row)
        return self.access.store_passkey(pending, judged(ident))

    def check(self, step, site, *cookies):
        """What a worker is told, and for each cookie the account that may share or the word of the refusal."""
        with self.subTest(step):
            self.assertEqual(site_missing(self.access, SITE), site)
            for cookie, expected in cookies:
                who, word = share_session(self.access, cookie)
                self.assertEqual(who.account_id if who else word, expected)
                self.assertNotEqual(who is None, word is None)

    def test_from_the_update_to_the_recovery(self):
        kite, moss = self.kite, self.moss
        self.check("migration", PASSKEYS_OFF, (kite, PASSKEYS_OFF), (moss, PASSKEYS_OFF))
        link = self.access.mode_change_link()
        self.check("incomplete setup", PASSKEYS_OFF, (kite, PASSKEYS_OFF), (moss, PASSKEYS_OFF))

        row = next(row for row in self.access.read()["devices"] if row["account"] == "moss")
        owner = self.prove(link, "cred-0")
        self.check("the owner's proof", None, (owner, "kite"), (kite, SIGNED_OUT), (moss, SIGNED_OUT))
        self.assertFalse(self.access.allows(moss))

        # A file can still hold a session from a link in passkey mode, as one written before 0.5 does: put it back.
        self.access.change(lambda data: data["devices"].append(row))
        self.check("a session from a link", None, (owner, "kite"), (moss, SIGN_IN_AGAIN))
        self.assertTrue(self.access.allows(moss))  # It counts for everything but sharing.

        proved = self.prove(self.access.issue(account="moss"), "cred-1")
        self.check("the operator's proof", None, (owner, "kite"), (proved, "moss"), (moss, SIGNED_OUT))
        self.access.change(lambda data: data["passkeys"].pop())
        self.check("a removed passkey", None, (owner, "kite"), (proved, SIGNED_OUT))

        self.access.set_link_mode()
        local = self.access.redeem(self.access.issue(account="kite"))
        self.check("a downgrade", PASSKEYS_OFF, (owner, PASSKEYS_OFF), (local, PASSKEYS_OFF))
        self.assertTrue(self.access.allows(owner) and self.access.allows(local))

        owner = self.prove(self.access.mode_change_link(), "cred-2")
        self.check("passkeys on again", None, (owner, "kite"), (local, SIGNED_OUT))
        link = self.access.reset_passkeys("kite")
        self.check("recovery at the terminal", OWNER_PASSKEY_NEEDED, (owner, SIGNED_OUT))
        self.check("after the recovery", None, (self.prove(link, "cred-3"), "kite"))

    def test_every_doubt_refuses(self):
        owner = self.prove(self.access.mode_change_link(), "cred-0")
        good = self.path.read_bytes()

        def new_owner(data):
            data["accounts"][0]["enabled"], data["accounts"][1]["role"] = False, "owner"

        for step, spoil, site, expected in (
                ("a damaged file", lambda: self.path.write_text("{"), UNAVAILABLE, UNAVAILABLE),
                ("no file", self.path.unlink, UNAVAILABLE, UNAVAILABLE),
                ("a folder that others can write", lambda: self.path.parent.chmod(0o777), UNAVAILABLE, UNAVAILABLE),
                ("a disabled owner", lambda: self.access.change(new_owner), OWNER_PASSKEY_NEEDED, SIGNED_OUT)):
            self.path.parent.chmod(0o700)
            self.path.write_bytes(good)
            self.check("before " + step, None, (owner, "kite"))
            spoil()
            self.check(step, site, (owner, expected))

        self.path.write_bytes(good)
        self.check("no such session", None, *((cookie, SIGNED_OUT) for cookie in (
            None, "", "é" * 43, secrets.token_urlsafe(32))))
        with patch("parlor_room.access.time.time", return_value=time.time() + SESSION_SECONDS + 1):
            self.check("an expired session", None, (owner, SIGNED_OUT))
        for sign_in in (None, SignIn("parlor.example", "http://parlor.example")):
            with self.subTest("no name for a passkey", sign_in=sign_in):
                self.assertEqual(site_missing(self.access, SimpleNamespace(sign_in=sign_in)), NAME_NEEDED)

    def test_a_check_waits_for_a_writer_and_sees_what_it_wrote(self):
        owner = self.prove(self.access.mode_change_link(), "cred-0")
        other = Access(self.path)  # As another process has it.
        with ThreadPoolExecutor(2) as pool:
            with other.locked():
                waiting = [pool.submit(share_session, self.access, owner), pool.submit(site_missing, self.access, SITE)]
                with self.assertRaises(TimeoutError):
                    waiting[0].result(timeout=0.2)
                self.assertFalse(waiting[1].done())
                other.set_link_mode()
            self.assertEqual([answer.result(timeout=5) for answer in waiting], [(None, PASSKEYS_OFF), PASSKEYS_OFF])


if __name__ == "__main__":
    unittest.main()
