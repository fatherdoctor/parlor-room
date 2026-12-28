"""A damaged access record refuses everyone, raises nothing, and is repaired by a global reset."""

import copy
import json
import tempfile
import time
import unittest
from pathlib import Path

from parlor_room.access import Access, digest, public_id


TOKEN = "T" * 43
KEY = "A" * 43


def row(**changes):
    return {"session": digest(TOKEN), "expires": time.time() + 600, **changes}


def damaged():
    """Each name with file bytes that must admit nobody."""
    whole = json.dumps({"sessions": [row()]}).encode()
    records = {
        "a list": [],
        "sessions is a number": {"sessions": 5},
        "sessions is null": {"sessions": None},
        "a session is a number": {"sessions": [5]},
        "a session digest is a number": {"sessions": [row(session=5)]},
        "a session digest is not ASCII": {"sessions": [row(session="\u00e9")]},
        "a session expiry is text": {"sessions": [row(expires="x")]},
        "a session expiry is true": {"sessions": [row(expires=True)]},
        "a session has no expiry": {"sessions": [{"session": digest(TOKEN)}]},
        "the enrollment digest is a number": {"enroll": 5, "expires": time.time() + 600},
        "the enrollment digest is not ASCII": {"enroll": "\u00e9", "expires": time.time() + 600},
        "the enrollment expiry is text": {"enroll": digest(KEY), "expires": "x"},
    }
    return {
        "empty": b"",
        "half of the JSON": whole[:len(whole) // 2],
        "not UTF-8": b'{"sessions": "\xff"}',
        "nested too deeply": b"[" * 200_000,
        **{name: json.dumps(record).encode() for name, record in records.items()},
    }


class AccessFileTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "access.json"

    def stored(self):
        return json.loads(self.path.read_text(encoding="utf-8"))

    def test_damaged_record_refuses_without_raising(self):
        for name, content in damaged().items():
            with self.subTest(name):
                self.path.write_bytes(content)
                access = Access(self.path)
                self.assertIs(access.allows(TOKEN), False)
                self.assertIsNone(access.redeem(KEY))
                self.assertEqual(self.path.read_bytes(), content)

    def test_new_link_repairs_a_damaged_record(self):
        for name, content in damaged().items():
            with self.subTest(name):
                self.path.write_bytes(content)
                access = Access(self.path)
                with self.assertRaises(ValueError):
                    access.issue()
                session = access.redeem(access.issue(reset=True))
                self.assertIsNotNone(session)
                self.assertTrue(access.allows(session))
                self.assertFalse(access.allows(TOKEN))

    def test_damage_anywhere_refuses_every_cookie_and_link(self):
        access = Access(self.path)
        value = access.redeem(access.issue())
        pending = access.issue()
        original = self.stored()
        for field, changes in (
                ("accounts", [{"id": []}, {"label": ""}, {"role": "unknown"}, {"revision": True},
                              {"mail": [None]}, {"enabled": 1}, {"role": "viewer"}]),
                ("devices", [{"revision": 2}, {"account": "moss"}, {"issued": False}, {"expires": float("inf")},
                             {"expires": original["devices"][0]["expires"] - 86400},
                             {"last_used_day": "2026-02-30"}, {"digest": "é"}, {"stray": [[]]},
                             {"seen": "Windows PC, of no list"}, {"seen": None}, {"seen": ["windows"]}]),
                ("invitations", [{"revision": 2}, {"account": "kite"}, {"expires": "x"},
                                 {"digest": 5}, {"digest": digest(value)}, {"purpose": "other"}, {"by": "moss"},
                                 {"failed": True}, {"seen": "windows"}])):
            for change in [*changes, None]:
                with self.subTest(field=field, changed=list(change) if change else "duplicate"):
                    record = copy.deepcopy(original)
                    if change:
                        record[field][0].update(change)
                    else:
                        record[field].append(record[field][0])
                    self.path.write_text(json.dumps(record))
                    self.assertFalse(access.allows(value))
                    self.assertIsNone(access.redeem(pending))
                    with self.assertRaises(ValueError):
                        access.issue()
                    with self.assertRaises(ValueError):
                        access.change(lambda data: None)
                    self.assertEqual(self.stored(), record)

    def test_old_or_unknown_file_requires_recovery(self):
        # The bare file of 0.3 is no unknown file now: it converts, as tests/test_update_from_03.py checks.
        access = Access(self.path)
        for fields in ({"schema": 1}, {"schema": 3}, {"version": 3}):
            with self.subTest(fields=fields):
                record = {**fields, "sessions": [row()], "enroll": digest(KEY), "expires": time.time() + 600}
                self.path.write_text(json.dumps(record))
                self.assertTrue(access.needs_recovery())
                self.assertFalse(access.allows(TOKEN))
                self.assertIsNone(access.redeem(KEY))
                with self.assertRaises(ValueError):
                    access.issue()
                self.assertEqual(self.stored(), record)
                value = access.redeem(access.issue(reset=True))
                self.assertFalse(access.needs_recovery())
                self.assertEqual(self.stored()["schema"], 3)
                self.assertEqual(access.principal(value).role, "owner")
                self.assertFalse(access.allows(TOKEN))
                self.assertIsNone(access.redeem(KEY))

    def test_a_file_of_0_4_0_loads_as_it_is_and_keeps_its_sign_in(self):
        issued = int(time.time())
        day = time.strftime("%Y-%m-%d", time.gmtime(issued))
        kite = {"id": "kite", "label": "Kite", "role": "owner", "enabled": True, "revision": 1, "mail": []}
        old = {"schema": 3, "sign_in": {"mode": "passkey", "changed": issued, "by": "terminal"}, "accounts": [kite],
               "invitations": [],
               "devices": [{"id": "d1", "account": "kite", "revision": 1, "digest": digest(TOKEN), "issued": issued,
                            "expires": issued + 30 * 86400, "last_used_day": day, "passkey": "cred-0"}],
               "passkeys": [{"id": "cred-0", "account": "kite", "revision": 1, "label": "Passkey", "algorithm": -7,
                             "key": {"x": "KEYX", "y": "KEYY"}, "count": 3, "backup_eligible": True,
                             "backed_up": True, "made": issued, "last_used_day": day, "by": "terminal"}],
               "acts": [], "reports": []}
        mac = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 Safari/605.1.15"
        # The file of 0.4.0, and the one of a build before the history, which has no acts and no reports.
        for name, record in (("0.4.0", old), ("before the history", {key: value for key, value in old.items()
                                                                     if key not in ("acts", "reports")})):
            with self.subTest(name):
                self.path.write_text(json.dumps(record))
                access = Access(self.path)
                self.assertTrue(access.allows(TOKEN))
                listing = access.accounts()
                self.assertEqual([(row["name"], row["kind"], row["passkey"]) for row in listing["devices"]],
                                 [(None, None, public_id("cred-0"))])
                self.assertEqual([(row["label"], row["kind"]) for row in listing["passkeys"]], [("Passkey", None)])
                self.assertEqual(self.stored(), record)  # A look writes nothing.

                with access.browser(mac):
                    cookie = access.store_sign_in(access.passkey("cred-0"), {"count": 4, "backed_up": True})
                self.assertTrue(access.allows(cookie))
                self.assertTrue(access.allows(TOKEN))
                after = self.stored()
                self.assertEqual((after["devices"][0], after["passkeys"][0]["label"]), (old["devices"][0], "Passkey"))
                self.assertEqual([row["name"] for row in access.accounts()["devices"]], [None, "Mac"])

    def test_reenrollment_replaces_presented_device(self):
        access = Access(self.path)
        value = None
        for _ in range(6):
            previous = value
            value = access.redeem(access.issue(), previous)
            self.assertIsNotNone(value)
            self.assertTrue(access.allows(value))
            if previous:
                self.assertFalse(access.allows(previous))
            self.assertEqual(len(self.stored()["devices"]), 1)
        for _ in range(3):
            self.assertIsNotNone(access.redeem(access.issue()))
        pending = access.issue()
        self.assertIsNone(access.redeem(pending))
        replacement = access.redeem(pending, value)
        self.assertIsNotNone(replacement)
        self.assertFalse(access.allows(value))
        self.assertTrue(access.allows(replacement))
        self.assertEqual(len(self.stored()["devices"]), 4)

    def test_link_at_the_path_is_still_an_error(self):
        target = self.path.with_name("other.json")
        target.write_text(json.dumps({"sessions": [row()]}), encoding="utf-8")
        self.path.symlink_to(target)
        access = Access(self.path)
        for call in (lambda: access.allows(TOKEN), lambda: access.redeem(KEY), access.issue):
            with self.assertRaises(OSError):
                call()


if __name__ == "__main__":
    unittest.main()
