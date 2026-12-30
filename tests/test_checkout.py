"""A checkout has the same bytes on every system."""

import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def git(*args):
    return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, check=True, text=True).stdout


@unittest.skipUnless((ROOT / ".git").exists(), "this copy has no git data")
class LineEndTests(unittest.TestCase):
    def test_text_files_have_unix_line_ends_and_pictures_and_fonts_are_left_alone(self):
        rows = [line.split("\t", 1) for line in git("ls-files", "--eol").splitlines()]
        self.assertTrue(rows)
        for state, path in rows:
            with self.subTest(path):
                stored, _, rule = state.split(maxsplit=2)
                if path.endswith((".png", ".woff2")):
                    self.assertEqual((stored, rule.strip()), ("i/-text", "attr/-text"))
                else:
                    self.assertIn(stored, ("i/lf", "i/none"))
                    self.assertEqual(rule.strip(), "attr/text=auto eol=lf")


if __name__ == "__main__":
    unittest.main()
