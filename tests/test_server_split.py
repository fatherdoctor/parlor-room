"""The split of server.py: each part is within the limit, and the old module still has every name."""

import subprocess
import sys
import unittest
from unittest.mock import patch
from types import SimpleNamespace
from pathlib import Path

from parlor_room import server, server_more, server_parts

LIMIT = 600
# The names that left server.py, and where each one is now.
MOVED = {
    "ANONYMOUS": lambda: server_more.ANONYMOUS,
    "place_taken": lambda: server_more.SignIn.place_taken,
    "browser": lambda: server_more.SignIn.browser,
    "ceremony": lambda: server_more.SignIn.ceremony,
    "enroll": lambda: server_more.SignIn.enroll,
}
# Names of the old module that the tests and main.py import or replace.
KEPT = ("Server", "Handler", "ClientSlots", "api_table", "close_quietly", "load_table", "nullcontext", "WEB",
        "REQUEST_READ_SECONDS", "UPLOAD_READ_SECONDS", "PER_CLIENT_CONNECTIONS", "STREAM_SECONDS",
        "STREAM_POLL_SECONDS", "STREAM_LOOK_SECONDS", "stream_closed", "UNAUTHORIZED", "HISTORY", "ANONYMOUS",
        "SignIn")


def working_lines(module):
    lines = Path(module.__file__).read_text(encoding="utf-8").splitlines()
    return sum(1 for line in lines if line.strip() and not line.strip().startswith("#"))


class ServerSplit(unittest.TestCase):
    def test_each_part_is_within_the_limit(self):
        for module in (server, server_more):
            with self.subTest(module=module.__name__):
                self.assertLessEqual(working_lines(module), LIMIT)

    def test_each_part_can_be_imported_first(self):
        # A new interpreter for each: here both are imported already, which hides a cycle.
        root = Path(server.__file__).parent.parent
        for module in (server, server_more):
            with self.subTest(module=module.__name__):
                done = subprocess.run([sys.executable, "-B", "-c", f"import {module.__name__}"], cwd=root,
                                      capture_output=True, text=True, timeout=60)
                self.assertEqual(done.returncode, 0, done.stderr)

    def test_the_old_module_still_has_every_name(self):
        for name in KEPT:
            with self.subTest(name=name):
                self.assertTrue(hasattr(server, name))

    def test_replaced_old_globals_reach_moved_methods(self):
        handler = object.__new__(server.Handler)
        handler.server = SimpleNamespace(settings=SimpleNamespace(access=SimpleNamespace()))
        value = object()
        with patch.object(server, "nullcontext", return_value=value) as replaced:
            self.assertIs(handler.browser(), value)
            replaced.assert_called_once_with()
        handler.body = lambda *args: {}
        handler.client_address = ("peer", 0)
        handler.place_taken = lambda peer: False
        with patch.object(server, "ANONYMOUS", value):
            handler.enroll()
            self.assertIs(handler.actor["actor_id"], value)
            handler.ceremony(None, SimpleNamespace(max_bytes=1))
            self.assertIs(handler.actor["actor_id"], value)

    def test_a_moved_name_is_the_same_object_from_the_old_module(self):
        for name, moved in MOVED.items():
            with self.subTest(name=name):
                old = getattr(server, name) if name == "ANONYMOUS" else getattr(server.Handler, name)
                self.assertIs(old, moved())

    def test_the_look_at_a_stream_is_the_same_object_from_both_modules(self):
        """`stream_closed` lives in `server_parts.py`, and the old module carries the name that its stream calls it
        by: one function, not a copy of it."""
        self.assertIs(server.stream_closed, server_parts.stream_closed)


if __name__ == "__main__":
    unittest.main()
