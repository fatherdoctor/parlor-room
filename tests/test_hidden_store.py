import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from parlor_room.settings_api import MAX_CHATS, MAX_SESSION_ID, beside, read_hidden, write_hidden


class HiddenStoreTests(unittest.TestCase):
    def test_missing_and_invalid_files_hide_nobody(self):
        with tempfile.TemporaryDirectory() as folder:
            access = SimpleNamespace(path=Path(folder) / "access")
            path = beside(access, "hidden")
            self.assertEqual(read_hidden(None), [])
            self.assertEqual(read_hidden(access), [])
            for data in (b"{", b"\xff", b"[]", b'{"hidden": null}', b'{"hidden": {}}'):
                with self.subTest(data=data):
                    path.write_bytes(data)
                    self.assertEqual(read_hidden(access), [])
            path.write_text('{"hidden": ["first"]}' + " " * (MAX_CHATS * (12 * MAX_SESSION_ID + 4)) + "x")
            self.assertEqual(read_hidden(access), [])

    def test_filter_expire_and_replace(self):
        with tempfile.TemporaryDirectory() as folder:
            access = SimpleNamespace(path=Path(folder) / "access")
            path = beside(access, "hidden")
            values = ["first", None, "", "x\n", "x" * (MAX_SESSION_ID + 1), "first", "last"]
            path.write_text(json.dumps({"hidden": values}), encoding="utf-8")
            self.assertEqual(read_hidden(access), ["first", "last"])
            values = [str(i) for i in range(MAX_CHATS + 2)]
            path.write_text(json.dumps({"hidden": values}), encoding="utf-8")
            self.assertEqual(read_hidden(access), values[-MAX_CHATS:])
            write_hidden(access, values + [values[-1], None])
            self.assertEqual(read_hidden(access), values[-MAX_CHATS:])
            if os.name == "posix":
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_maximum_escaped_unicode_round_trip(self):
        with tempfile.TemporaryDirectory() as folder:
            access = SimpleNamespace(path=Path(folder) / "access")
            values = ["".join("😀😁"[(i >> bit) & 1] for bit in range(MAX_SESSION_ID))
                      for i in range(MAX_CHATS)]
            write_hidden(access, values)
            self.assertEqual(read_hidden(access), values)
