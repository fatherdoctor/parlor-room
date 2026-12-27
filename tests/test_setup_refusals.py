"""Setup and check --restore stop, and write nothing, when they would not do what the owner asked."""

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from parlor_room import config_store
from parlor_room.main import main


def run(*argv):
    """Run the command line; return its exit code, standard output and standard error."""
    out, err = io.StringIO(), io.StringIO()
    code = 0
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            main(list(map(str, argv)))
        except SystemExit as exc:
            code = exc.code
    return code, out.getvalue(), err.getvalue()


class SetupRefusalTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.path = self.root / "config.json"
        self.backup = config_store.last_good_path(self.path)
        self.failed = config_store.failed_path(self.path)

    def setup_site(self, *argv):
        code, _, err = run("setup", self.path, *argv)
        self.assertEqual(code, 0, err)

    def assert_setup_refused(self, option, *argv):
        self.setup_site("--name", "First")
        before = self.path.read_bytes()
        code, out, err = run("setup", self.path, "--name", "Second", *argv)
        self.assertEqual(code, 1)
        self.assertIn(option, err)
        self.assertNotIn("Saved", out)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertFalse(self.backup.exists(), "a refused setup keeps no recovery copy")

    def test_setup_refuses_a_port_for_a_file_that_exists(self):
        self.assert_setup_refused("--port", "--port", 9000)

    def test_setup_refuses_the_default_port_when_it_is_given(self):
        self.assert_setup_refused("--port", "--port", 8447)

    def test_setup_refuses_an_access_file_for_a_file_that_exists(self):
        other = self.root / "other" / "access.json"
        self.assert_setup_refused("--access-file", "--access-file", other)
        self.assertFalse(other.parent.exists())

    def test_new_setup_uses_the_default_port(self):
        self.setup_site()
        config = json.loads(self.path.read_text())
        self.assertEqual((config["port"], config["hosts"]), (8447, ["127.0.0.1:8447", "parlor.localhost:8447"]))

    def test_new_setup_uses_the_port_and_access_file_given(self):
        access = self.root / "other" / "access.json"
        self.setup_site("--port", 9000, "--access-file", access)
        config = json.loads(self.path.read_text())
        self.assertEqual((config["port"], config["hosts"]), (9000, ["127.0.0.1:9000", "parlor.localhost:9000"]))
        self.assertEqual(config["access_file"], str(access))

    def test_restore_leaves_a_valid_file_alone(self):
        self.setup_site("--name", "First")
        self.setup_site("--name", "Second")
        before, kept = self.path.read_bytes(), self.backup.read_bytes()
        code, out, err = run("check", self.path, "--restore")
        self.assertEqual(code, 1)
        self.assertIn("The configuration is valid; nothing was restored", err)
        self.assertNotIn("Restored", out)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.backup.read_bytes(), kept)
        self.assertFalse(self.failed.exists())

    def test_restore_replaces_a_refused_file(self):
        self.setup_site("--name", "First")
        self.setup_site("--name", "Second")
        self.path.write_text("{ broken")
        code, out, _ = run("check", self.path, "--restore")
        self.assertEqual(code, 0)
        self.assertIn('Restored the last good copy: site "First"', out)
        self.assertEqual(json.loads(self.path.read_text())["site"]["name"], "First")
        self.assertEqual(self.failed.read_text(), "{ broken")

    def test_restore_replaces_a_missing_file(self):
        self.setup_site("--name", "First")
        self.setup_site("--name", "Second")
        self.path.unlink()
        self.assertEqual(run("check", self.path, "--restore")[0], 0)
        self.assertEqual(json.loads(self.path.read_text())["site"]["name"], "First")
        self.assertFalse(self.failed.exists())


if __name__ == "__main__":
    unittest.main()
