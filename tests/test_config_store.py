import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from parlor_room import config_store
from parlor_room.config_store import ConfigError, restore_last_good, save_config


def accept(config):
    return config


def refuse(config):
    raise ValueError("refused by the test")


def mode_of(path):
    return stat.S_IMODE(path.stat().st_mode)


class ConfigStoreTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.links, self.files = root / "links", root / "files"
        self.links.mkdir()
        self.files.mkdir()
        self.link = self.links / "config.json"
        self.real = self.files / "real.json"
        self.backup = config_store.last_good_path(self.link)
        self.failed = config_store.failed_path(self.link)

    def linked(self, text='{"value": "old"}', mode=0o640):
        self.real.write_text(text)
        self.real.chmod(mode)
        self.link.symlink_to(self.real)

    def names(self):
        return sorted(path.name for folder in (self.links, self.files) for path in folder.iterdir())

    def assert_still_linked(self):
        self.assertTrue(self.link.is_symlink())
        self.assertEqual(os.readlink(self.link), str(self.real))

    @unittest.skipUnless(os.name == "posix", "needs file modes")
    def test_a_file_that_every_account_can_write_is_refused(self):
        self.linked(mode=0o666)
        with self.assertRaisesRegex(ConfigError, "Every account can write the configuration: run chmod o-w"):
            config_store.read_served_config(self.link)
        self.real.chmod(0o664)
        self.assertEqual(config_store.read_served_config(self.link), {"value": "old"})

    def test_save_through_a_link_writes_the_real_file(self):
        self.linked()
        save_config(self.link, {"value": "new"}, accept)
        self.assert_still_linked()
        self.assertEqual(json.loads(self.real.read_text()), {"value": "new"})
        self.assertEqual(json.loads(self.backup.read_text()), {"value": "old"})
        self.assertEqual((mode_of(self.real), mode_of(self.backup)), (0o640, 0o640))
        self.assertEqual(self.names(), ["config.json", "config.json.last-good", "real.json"])

    def test_save_through_a_relative_chain_of_links(self):
        self.real.write_text('{"value": "old"}')
        middle = self.files / "middle.json"
        middle.symlink_to("real.json")
        self.link.symlink_to("../files/middle.json")
        save_config(self.link, {"value": "new"}, accept)
        self.assertTrue(self.link.is_symlink() and middle.is_symlink())
        self.assertEqual(json.loads(self.real.read_text()), {"value": "new"})

    def test_restore_through_a_link_writes_the_real_file(self):
        self.linked("{ broken")
        self.backup.write_text('{"value": "good"}')
        self.assertEqual(restore_last_good(self.link, accept), {"value": "good"})
        self.assert_still_linked()
        self.assertEqual(json.loads(self.real.read_text()), {"value": "good"})
        self.assertEqual(self.failed.read_text(), "{ broken")
        self.assertEqual((mode_of(self.real), mode_of(self.failed)), (0o640, 0o640))
        self.assertEqual(self.names(), ["config.json", "config.json.failed", "config.json.last-good", "real.json"])

    def test_a_save_keeps_only_the_allowed_mode_bits(self):
        for before, after in ((0o640, 0o640), (0o600, 0o600), (0o666, 0o640), (0o755, 0o640)):
            with self.subTest(before=oct(before)):
                self.real.write_text('{"value": "old"}')
                self.real.chmod(before)
                save_config(self.real, {"value": "new"}, accept)
                self.assertEqual(mode_of(self.real), after)
                self.assertEqual(mode_of(config_store.last_good_path(self.real)), after)

    def test_a_restore_keeps_only_the_allowed_mode_bits(self):
        for before, after in ((0o640, 0o640), (0o600, 0o600), (0o666, 0o640)):
            with self.subTest(before=oct(before)):
                self.real.write_text("{ broken")
                self.real.chmod(before)
                config_store.last_good_path(self.real).write_text('{"value": "good"}')
                restore_last_good(self.real, accept)
                self.assertEqual(mode_of(self.real), after)
                self.assertEqual(mode_of(config_store.failed_path(self.real)), after)

    def test_a_new_file_is_private(self):
        save_config(self.real, {"value": "new"}, accept)
        self.assertEqual(mode_of(self.real), 0o600)
        self.assertEqual(self.names(), ["real.json"])

    def test_restore_with_no_current_file_is_private(self):
        backup = config_store.last_good_path(self.real)
        backup.write_text('{"value": "good"}')
        backup.chmod(0o644)
        restore_last_good(self.real, accept)
        self.assertEqual(mode_of(self.real), 0o600)
        self.assertFalse(config_store.failed_path(self.real).exists())

    def test_write_atomic_is_private_unless_told_otherwise(self):
        self.real.write_text("old")
        self.real.chmod(0o640)
        config_store.write_atomic(self.real, "new")
        self.assertEqual(mode_of(self.real), 0o600)
        config_store.write_atomic(self.real, "new", mode=0o640)
        self.assertEqual(mode_of(self.real), 0o640)

    def test_the_mode_is_set_before_the_text_is_written(self):
        sizes = []
        fchmod = os.fchmod

        def recorded(descriptor, mode):
            sizes.append(os.fstat(descriptor).st_size)
            fchmod(descriptor, mode)

        # Longer than any write buffer, so text written first would already be in the file.
        with mock.patch.object(config_store.os, "fchmod", recorded):
            config_store.write_atomic(self.real, "x" * 1_000_000, mode=0o640)
        self.assertEqual(sizes, [0])

    def test_a_refused_configuration_changes_nothing(self):
        self.linked()
        self.backup.write_text('{"value": "older"}')
        with self.assertRaises(ConfigError):
            save_config(self.link, {"value": "new"}, refuse)
        self.assert_still_linked()
        self.assertEqual(self.real.read_text(), '{"value": "old"}')
        self.assertEqual(mode_of(self.real), 0o640)
        self.assertEqual(self.backup.read_text(), '{"value": "older"}')
        self.assertEqual(self.names(), ["config.json", "config.json.last-good", "real.json"])

    def test_a_failed_rename_leaves_the_old_file_and_no_temporary_file(self):
        self.linked()
        self.backup.write_text('{"value": "older"}')
        replace = os.replace

        def fail_always(source, target):
            raise OSError("no rename")

        def fail_on_the_real_file(source, target):
            if Path(target).name == self.real.name:
                raise OSError("no rename")
            replace(source, target)

        for action in (lambda: save_config(self.link, {"value": "new"}, accept),
                       lambda: restore_last_good(self.link, accept)):
            for failure in (fail_always, fail_on_the_real_file):
                with self.subTest(failure=failure.__name__):
                    with mock.patch.object(config_store.os, "replace", failure):
                        with self.assertRaisesRegex(OSError, "no rename"):
                            action()
                    self.assert_still_linked()
                    self.assertEqual(self.real.read_text(), '{"value": "old"}')
                    self.assertEqual(mode_of(self.real), 0o640)
                    self.assertEqual([name for name in self.names() if name.startswith(".")], [])

    def test_a_dangling_link_is_a_new_configuration(self):
        self.link.symlink_to(self.real)
        save_config(self.link, {"value": "new"}, accept)
        self.assert_still_linked()
        self.assertEqual(json.loads(self.real.read_text()), {"value": "new"})
        self.assertEqual(mode_of(self.real), 0o600)
        self.assertEqual(self.names(), ["config.json", "real.json"])

    def test_restore_through_a_dangling_link_makes_the_target(self):
        self.link.symlink_to(self.real)
        self.backup.write_text('{"value": "good"}')
        restore_last_good(self.link, accept)
        self.assert_still_linked()
        self.assertEqual(json.loads(self.real.read_text()), {"value": "good"})
        self.assertEqual(mode_of(self.real), 0o600)
        self.assertFalse(self.failed.exists())

    def test_a_link_loop_is_refused(self):
        other = self.links / "other.json"
        self.link.symlink_to(other)
        other.symlink_to(self.link)
        self.backup.write_text('{"value": "good"}')
        before = self.names()
        with self.assertRaisesRegex(ConfigError, "loop"):
            save_config(self.link, {"value": "new"}, accept)
        with self.assertRaisesRegex(ConfigError, "loop"):
            restore_last_good(self.link, accept)
        self.assertTrue(self.link.is_symlink() and other.is_symlink())
        self.assertEqual(self.names(), before)


if __name__ == "__main__":
    unittest.main()
