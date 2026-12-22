"""A damaged access record refuses everyone, raises nothing, and is repaired by a new sign-in link."""

import json
import tempfile
import time
import unittest
from pathlib import Path

from parlor_room.access import Access, digest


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
                session = access.redeem(access.issue())
                self.assertIsNotNone(session)
                self.assertTrue(access.allows(session))
                self.assertFalse(access.allows(TOKEN))

    def test_good_session_survives_a_malformed_one(self):
        good = row()
        for bad in (5, row(session=5), row(expires="x")):
            with self.subTest(bad=bad):
                self.path.write_text(json.dumps({"sessions": [bad, good]}), encoding="utf-8")
                access = Access(self.path)
                self.assertTrue(access.allows(TOKEN))
                access.issue()
                self.assertEqual(self.stored()["sessions"], [good])
                self.assertTrue(access.allows(TOKEN))

    def test_new_link_keeps_only_the_known_fields_of_a_session(self):
        good = row()
        self.path.write_text(json.dumps({"sessions": [{**good, "stray": [[]]}]}), encoding="utf-8")
        access = Access(self.path)
        access.issue()
        self.assertEqual(self.stored()["sessions"], [good])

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
