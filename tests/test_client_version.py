"""Check that the Codex app-server is told the installed Parlor Room version."""

import re
import unittest
from importlib.metadata import PackageNotFoundError
from pathlib import Path
from unittest.mock import patch

from parlor_room.codex_adapter import CodexAdapter
from test_codex_adapter import MOCK_SOCKET, THREAD, ScriptedWebSocket


PACKAGE = Path(__file__).resolve().parent.parent / "parlor_room"
# The word version, then only punctuation or spaces, then a quoted digits.digits.digits.
HARD_CODED = re.compile(r"""version\w*[^\w\n]*["']\d+\.\d+\.\d+[^"'\n]*["']""", re.IGNORECASE)


class ClientVersionTests(unittest.TestCase):
    def setUp(self):
        self.socket = ScriptedWebSocket("/unused")
        replace = patch("parlor_room.codex_adapter.UnixWebSocket", return_value=self.socket)
        replace.start()
        self.addCleanup(replace.stop)
        self.adapter = CodexAdapter(MOCK_SOCKET, THREAD)
        self.addCleanup(self.adapter.close)

    def initialize_messages(self):
        return [message["params"] for message in self.socket.writes if message.get("method") == "initialize"]

    def test_initialize_carries_the_installed_version(self):
        with patch("importlib.metadata.version", return_value="9.8.7") as version:
            self.adapter.snapshot()
            self.adapter.snapshot()
            version.assert_called_once_with("parlor-room")
        self.assertEqual(self.initialize_messages(), [{
            "clientInfo": {"name": "parlor-room", "title": "Parlor Room", "version": "9.8.7"},
            "capabilities": {"experimentalApi": True},
        }])

    def test_each_connection_reads_the_version_again(self):
        with patch("importlib.metadata.version", side_effect=["9.8.7", "9.8.8"]):
            self.adapter.snapshot()
            self.adapter.close()
            self.adapter.snapshot()
        self.assertEqual([params["clientInfo"]["version"] for params in self.initialize_messages()],
                         ["9.8.7", "9.8.8"])

    def test_checkout_without_metadata_still_connects(self):
        with patch("importlib.metadata.version", side_effect=PackageNotFoundError("parlor-room")):
            view = self.adapter.snapshot()
        self.assertEqual(self.initialize_messages()[0]["clientInfo"]["version"], "unknown")
        self.assertIn({"method": "initialized"}, self.socket.writes)
        self.assertEqual(view["status"], "Working")

    def test_no_version_number_is_hard_coded(self):
        self.assertRegex('"version": "0.1.0"', HARD_CODED)
        self.assertRegex("__version__ = '0.1.0'", HARD_CODED)
        files = sorted(PACKAGE.glob("*.py"))
        self.assertTrue(files)
        for path in files:
            with self.subTest(path=path.name):
                self.assertIsNone(HARD_CODED.search(path.read_text(encoding="utf-8")))


if __name__ == "__main__":
    unittest.main()
