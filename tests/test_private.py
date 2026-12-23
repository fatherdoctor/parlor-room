"""Owner-only files and folders."""

import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from parlor_room import private


@unittest.skipUnless(hasattr(os, "geteuid"), "Requires Unix ownership")
class PrivateTests(unittest.TestCase):
    def test_file_and_folder(self):
        uid = os.geteuid()
        cases = [
            # Mode, owner, accepted as a file, accepted as a folder
            (stat.S_IFREG | 0o600, uid + 1, False, False),
            (stat.S_IFDIR | 0o700, uid + 1, False, False),
            (stat.S_IFLNK | 0o600, uid, False, False),
            (stat.S_IFIFO | 0o600, uid, False, False),
        ]
        for mode, regular, directory in (
            (0o400, False, True),
            (0o500, False, True),
            (0o600, True, True),
            (0o640, False, False),
            (0o660, False, False),
            (0o700, False, True),
            (0o750, False, False),
            (0o755, False, False),
            (0o777, False, False),
            (0o1600, False, True),
        ):
            cases.append((stat.S_IFREG | mode, uid, regular, False))
            cases.append((stat.S_IFDIR | mode, uid, False, directory))

        for mode, owner, regular, directory in cases:
            with self.subTest(mode=oct(mode), owner=owner):
                info = os.stat_result((mode, 0, 0, 1, owner, 0, 0, 0, 0, 0))
                self.assertIs(private.file(info), regular)
                self.assertIs(private.folder(info), directory)

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "The runner refuses root")
    def test_runner_reports_a_write_failure_in_a_read_only_state_folder(self):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root).resolve()
            state = folder / "state"
            state.mkdir(mode=0o500)
            config = folder / "runner.json"
            config.write_text(json.dumps({
                "member_file": str(folder / "member.json"), "endpoint": str(folder / "runner.sock"),
                "enable_file": str(folder / "enabled"), "state_dir": str(state),
                "caller_uid": os.geteuid(), "provider": "codex", "command": str(folder / "agent"),
            }), encoding="utf-8")
            config.chmod(0o600)
            result = subprocess.run(
                [sys.executable, "-B", "-m", "parlor_room.room.runner", str(config)],
                capture_output=True, text=True, timeout=10)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(str(state) + os.sep, result.stderr)
            self.assertNotIn("Traceback", result.stderr)
