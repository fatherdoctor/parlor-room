"""What a site from 0.3 needs after the update: a new link once, and a name before it can have passkeys."""

import json
import tempfile
import unittest
from pathlib import Path

from parlor_room.access import Access
from parlor_room.sessions import Settings


NAME, PORT = "parlor.localhost", 8447
PLAIN, NAMED = f"127.0.0.1:{PORT}", f"{NAME}:{PORT}"


class UpdateFrom03Tests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="update-test-")
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "access.json"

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


if __name__ == "__main__":
    unittest.main()
