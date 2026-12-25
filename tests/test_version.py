"""The version stands in one place, and a tag and Python can both read it."""

import re
import subprocess
import sys
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class VersionTests(unittest.TestCase):
    def test_the_command_says_the_version_of_the_project(self):
        version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
        self.assertRegex(version, re.compile(r"\d+\.\d+\.\d+(-beta\.[1-9]\d*)?\Z"))
        done = subprocess.run([sys.executable, "-m", "parlor_room", "--version"], cwd=ROOT, capture_output=True, text=True, timeout=30)
        self.assertEqual((done.returncode, done.stdout), (0, f"Parlor Room {version}\n"))
