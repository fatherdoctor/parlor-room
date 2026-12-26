"""The limit on how many registration files one grant folder can make the room read. Every value is invented."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room import registry
from parlor_room.registry import Grant, Registry


ROOT = os.geteuid() == 0
# As root the tests hand files to an invented owner; otherwise the test account is the owner.
OWNER = 4242 if ROOT else os.geteuid()
LIMIT = 64


def own(path):
    if ROOT:
        os.chown(path, OWNER, OWNER, follow_symlinks=False)


def make_session(row):
    return SimpleNamespace(id=row["id"], label=row["label"])


class FileLimitTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.root = self.make_folder("agents")
        self.folder = self.make_folder("links")
        self.transcript = self.root / "one.jsonl"
        self.transcript.write_text("")
        own(self.transcript)
        self.registry = self.make_registry(self.folder)

    def make_folder(self, name):
        path = self.base / name
        path.mkdir(mode=0o700)
        own(path)
        return path

    def make_registry(self, *folders, **grant):
        grants = tuple(Grant({"uid": OWNER, "dir": str(folder), "providers": ["claude"],
                              "roots": [str(self.root)], **grant}) for folder in folders)
        return Registry(grants, {}, make_session)

    def write(self, name, text, folder=None):
        path = (folder or self.folder) / name
        path.write_text(text)
        os.chmod(path, 0o640)
        own(path)
        return path

    def write_bad(self, count, folder=None, start=0):
        """Files that the room refuses, named so that they sort between "a.json" and "z.json"."""
        for number in range(start, start + count):
            self.write(f"m{number:03}.json", "{", folder)

    def write_good(self, name, identifier, folder=None):
        row = {"id": identifier, "provider": "claude", "transcript": str(self.transcript)}
        return self.write(name, json.dumps(row), folder)

    def scan(self, rooms=None):
        """Read the folders now; return the sessions and the results of the audit records it wrote."""
        rooms = rooms or self.registry
        rooms.scanned = None
        with patch.object(registry, "audit") as audit:
            sessions = rooms.current()
        self.assertTrue(all(call.args[0] == "register_agent" for call in audit.call_args_list))
        return sessions, [call.args[1] for call in audit.call_args_list]

    def test_a_scan_opens_only_the_first_files_in_name_order(self):
        self.write_bad(LIMIT + 1)
        with patch.object(registry, "read_file", wraps=registry.read_file) as read:
            self.scan()
        names = [os.path.basename(call.args[1]) for call in read.call_args_list]
        self.assertEqual(names, [f"m{number:03}.json" for number in range(LIMIT)])

    def test_a_full_folder_is_recorded_once_per_change(self):
        self.write_bad(LIMIT)
        self.assertEqual(self.scan()[1], ["refused"] * LIMIT)
        # The first 64 files are already reported, so each record from here on is the folder's own.
        self.write_bad(1, start=LIMIT)
        self.assertEqual(self.scan()[1], ["refused"])
        self.assertEqual(self.scan()[1], [])
        last = self.folder / f"m{LIMIT:03}.json"
        last.unlink()
        self.assertEqual(self.scan()[1], [], "a return within the limit is not a record")
        self.write_bad(1, start=LIMIT)
        self.assertEqual(self.scan()[1], ["refused"])
        self.assertEqual(self.scan()[1], [])

    def test_a_folder_at_the_limit_gives_no_folder_record(self):
        self.write_bad(LIMIT)
        self.assertEqual(self.scan()[1], ["refused"] * LIMIT, "one record per bad file and none for the folder")
        self.assertNotIn(("files", 0), self.registry.reported)
        self.assertEqual(self.scan()[1], [])

    def test_the_unsafe_folder_record_stays_apart(self):
        self.write_bad(LIMIT + 1)
        self.assertEqual(self.scan()[1], ["refused"] * (LIMIT + 1))
        os.chmod(self.folder, 0o770)
        self.assertEqual(self.scan()[1], ["refused"], "the full folder must not hide the unsafe folder")
        self.assertEqual(self.scan()[1], [])
        os.chmod(self.folder, 0o700)
        # The bad files are read again and reported again; neither folder record is repeated.
        self.assertEqual(self.scan()[1], ["refused"] * LIMIT)
        self.assertEqual(self.scan()[1], [])

    def test_a_session_within_the_limit_stays_when_more_files_arrive(self):
        self.write_good("a.json", "first")
        first = self.scan()[0]["first"]
        self.write_bad(100)
        sessions, _ = self.scan()
        self.assertEqual(list(sessions), ["first"])
        self.assertIs(sessions["first"], first)

    def test_a_file_past_the_limit_is_absent_until_an_earlier_one_goes(self):
        self.write_bad(LIMIT)
        self.write_good("z.json", "last")
        self.assertEqual(self.scan()[0], {})
        (self.folder / "m000.json").unlink()
        self.assertEqual(list(self.scan()[0]), ["last"])

    def test_a_listed_session_leaves_when_its_file_falls_past_the_limit(self):
        self.write_good("z.json", "last")
        self.assertEqual(list(self.scan()[0]), ["last"])
        self.write_bad(LIMIT)
        sessions, results = self.scan()
        self.assertEqual(sessions, {})
        self.assertEqual(results.count("removed"), 1)

    def test_a_new_link_takes_no_place_of_a_running_session(self):
        # The session count, the link that runs, the one that comes later and sorts first, and who is listed then.
        cases = [(1, "b", "a", ["b"]), (1, "gemini-2", "gemini-10", ["gemini-2"]),
                 # With a place for both the list is in the order of the names.
                 (2, "b", "a", ["a", "b"])]
        for number, (count, running, new, listed) in enumerate(cases):
            with self.subTest(count=count, running=running):
                folder = self.make_folder(f"count-{number}")
                rooms = self.make_registry(folder, max_sessions=count)
                held = self.write_good(f"{running}.json", running, folder)
                session = self.scan(rooms)[0][running]
                self.write_good(f"{new}.json", new, folder)
                for _ in range(2):
                    sessions, _ = self.scan(rooms)
                    self.assertEqual(list(sessions), listed)
                    self.assertIs(sessions[running], session)
                held.unlink()
                self.assertEqual(list(self.scan(rooms)[0]), [new])

    def test_a_full_folder_does_not_change_another_grant(self):
        other = self.make_folder("links-b")
        rooms = self.make_registry(self.folder, other)
        self.write_good("a.json", "helper", other)
        helper = self.scan(rooms)[0]["helper"]
        self.write_bad(LIMIT + 1)
        sessions, _ = self.scan(rooms)
        self.assertEqual(list(sessions), ["helper"])
        self.assertIs(sessions["helper"], helper)


if __name__ == "__main__":
    unittest.main()
