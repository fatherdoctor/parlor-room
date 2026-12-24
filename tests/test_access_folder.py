"""An access folder or record that another account can change signs nobody in."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from parlor_room.access import Access


OTHER_UID = 4242
REFUSAL = "The access folder must belong to this account and not be writable by others"


class AccessFolderTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.folder = self.root / "access"
        self.folder.mkdir(mode=0o700)
        self.path = self.folder / "access.json"
        self.access = Access(self.path)
        self.token = self.access.redeem(self.access.issue())
        self.key = self.access.issue()
        self.assertTrue(self.access.allows(self.token))

    def assert_refused(self, access=None):
        access = access or self.access
        before = self.path.read_bytes()
        self.assertIs(access.private(), False)
        self.assertIs(access.allows(self.token), False)
        self.assertIsNone(access.redeem(self.key))
        for call in (access.issue, lambda: access.issue(reset=True)):
            with self.assertRaises(ValueError) as caught:
                call()
            self.assertEqual(str(caught.exception), REFUSAL)
        self.assertEqual(self.path.read_bytes(), before)

    def assert_works(self):
        self.assertIs(self.access.private(), True)
        self.assertTrue(self.access.allows(self.token))
        session = self.access.redeem(self.access.issue())
        self.assertIsNotNone(session)
        self.assertTrue(self.access.allows(session))
        self.assertTrue(self.access.allows(self.token))

    def test_folder_that_others_can_write_is_refused(self):
        for mode in (0o777, 0o1777, 0o770, 0o720, 0o702):
            with self.subTest(mode=oct(mode)):
                self.folder.chmod(mode)
                self.assert_refused()

    def test_folder_that_others_can_only_read_works(self):
        for mode in (0o700, 0o750, 0o755):
            with self.subTest(mode=oct(mode)):
                self.folder.chmod(mode)
                self.assert_works()

    def test_record_that_others_can_write_is_refused(self):
        for mode in (0o666, 0o660, 0o602):
            with self.subTest(mode=oct(mode)):
                self.path.chmod(mode)
                self.assert_refused()  # The record was cached as good before the mode changed.
                self.assert_refused(Access(self.path))
        self.path.chmod(0o600)
        self.assert_works()

    def test_folder_that_is_a_link_is_refused(self):
        link = self.root / "link"
        link.symlink_to(self.folder, target_is_directory=True)
        self.assert_refused(Access(link / "access.json"))
        self.assert_works()

    def test_record_that_is_not_a_file_is_refused(self):
        self.path.unlink()
        self.path.mkdir(mode=0o700)
        self.assertIs(self.access.private(), False)
        self.assertIs(self.access.allows(self.token), False)
        self.assertIsNone(self.access.redeem(self.key))
        with self.assertRaises(ValueError):
            self.access.issue()

    def test_missing_folder_is_refused_and_a_missing_record_is_not(self):
        self.path.unlink()
        self.assertIs(self.access.private(), True)
        self.assertIs(self.access.allows(self.token), False)
        missing = Access(self.root / "missing" / "access.json")
        self.assertIs(missing.private(), False)
        self.assertIs(missing.allows(self.token), False)
        with self.assertRaises(ValueError):
            missing.issue()

    def test_folder_made_private_again_accepts_the_same_token(self):
        self.folder.chmod(0o777)
        self.assertIs(self.access.allows(self.token), False)
        self.folder.chmod(0o700)
        self.assertTrue(self.access.allows(self.token))
        self.assertIsNotNone(self.access.redeem(self.key))

    def test_another_effective_user_is_refused(self):
        with patch("parlor_room.access.os.geteuid", return_value=os.geteuid() + 1):
            self.assert_refused()
        self.assert_works()

    @unittest.skipUnless(os.geteuid() == 0, "only root can give a file to another account")
    def test_folder_or_record_of_another_account_is_refused(self):
        for path in (self.folder, self.path):
            with self.subTest(path=path.name):
                os.chown(path, OTHER_UID, OTHER_UID)
                self.assert_refused()
                os.chown(path, os.geteuid(), os.getegid())
        self.assert_works()


if __name__ == "__main__":
    unittest.main()
