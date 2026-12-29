"""The split of server.py: each part is within the limit, and the old module still has every name."""

import unittest
from pathlib import Path

from parlor_room import server, server_more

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
        "STREAM_POLL_SECONDS", "STREAM_LOOK_SECONDS", "UNAUTHORIZED", "HISTORY", "ANONYMOUS", "SignIn")


def working_lines(module):
    lines = Path(module.__file__).read_text(encoding="utf-8").splitlines()
    return sum(1 for line in lines if line.strip() and not line.strip().startswith("#"))


class ServerSplit(unittest.TestCase):
    def test_each_part_is_within_the_limit(self):
        for module in (server, server_more):
            with self.subTest(module=module.__name__):
                self.assertLessEqual(working_lines(module), LIMIT)

    def test_the_old_module_still_has_every_name(self):
        for name in KEPT:
            with self.subTest(name=name):
                self.assertTrue(hasattr(server, name))

    def test_a_moved_name_is_the_same_object_from_the_old_module(self):
        for name, moved in MOVED.items():
            with self.subTest(name=name):
                old = getattr(server, name) if name == "ANONYMOUS" else getattr(server.Handler, name)
                self.assertIs(old, moved())


if __name__ == "__main__":
    unittest.main()
