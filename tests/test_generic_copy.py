"""Keep the deployment vocabulary of the maintainer's own site out of the product.

The list of terms is site detail itself, so it never enters the repository: each checkout keeps it at the
git-ignored `guard/terms.txt`. Without it the scan fails, so a missing list is never read as a clean result. A run
that cannot have the list (a fresh clone in a sandbox) sets PARLOR_NO_TERMS=1 and says so; the release check unsets
that variable and supplies the list.
"""

import hashlib
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
TERMS = Path("guard") / "terms.txt"
# The private lists name the terms by design.
PRIVATE_LISTS = {TERMS.as_posix(), "guard/names.txt"}
MISSING = ("No deployment vocabulary list at guard/terms.txt. Ask the maintainer for the list and put it there "
           "(it is git-ignored), or set PARLOR_NO_TERMS=1 to skip this scan on purpose and say so in the pull request.")


class MissingTerms(Exception):
    pass


def load_terms(root, environ):
    """Return the terms, None when the caller opted out, or raise MissingTerms."""
    path = root / TERMS
    if path.is_file():
        terms = [line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        if terms:
            return terms
        raise MissingTerms("guard/terms.txt holds no terms. " + MISSING)
    if environ.get("PARLOR_NO_TERMS") == "1":
        return None
    raise MissingTerms(MISSING)


def scanned_files(root):
    """Tracked and new files of a git checkout; every file but .git anywhere else."""
    try:
        if not (root / ".git").exists():
            raise FileNotFoundError("not a git checkout")
        listing = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            capture_output=True, check=True, timeout=30,
        ).stdout.decode("utf-8", "surrogateescape")
        names = sorted({name for name in listing.split("\0") if name})
    except (OSError, subprocess.SubprocessError):
        names = sorted(path.relative_to(root).as_posix() for path in root.rglob("*")
                       if ".git" not in path.relative_to(root).parts)
    for name in names:
        if name in PRIVATE_LISTS:
            continue
        path = root / name
        if path.is_symlink() or not path.is_file():
            continue
        yield name, path


def copied_pins(root):
    """Read path and blob pairs from the File column of unchanged copies."""
    origins = root / "ORIGINS.md"
    if origins.is_symlink() or not origins.is_file():
        return {}
    pins = {}
    for line in origins.read_text(encoding="utf-8").splitlines():
        columns = line.split("|")
        if line.startswith("|") and len(columns) >= 4 and columns[2].strip().startswith("copied unchanged"):
            pins.update(re.findall(r"`([^`]+)` blob `([0-9a-f]{12,40})`", columns[1]))
    return pins


def find_terms(root, terms):
    pins = copied_pins(root)
    pattern = re.compile(r"(?<!\w)(?:" + "|".join(map(re.escape, terms)) + r")(?!\w)", re.IGNORECASE)
    matches = []
    for name, path in scanned_files(root):
        data = path.read_bytes()
        if name in pins:
            # Hash the bytes being scanned, since the index can still hold the original copy.
            header = f"blob {len(data)}\0".encode("ascii")
            if hashlib.sha1(header + data, usedforsecurity=False).hexdigest().startswith(pins[name]):
                continue
        try:
            contents = data.decode("utf-8")
        except UnicodeDecodeError:
            continue
        for number, line in enumerate(contents.splitlines(), 1):
            if pattern.search(line):
                matches.append(f"{name}:{number}")
    return matches


class GenericCopyTests(unittest.TestCase):
    def test_product_has_no_deployment_vocabulary(self):
        try:
            terms = load_terms(ROOT, os.environ)
        except MissingTerms as error:
            self.fail(str(error))
        if terms is None:
            self.skipTest("PARLOR_NO_TERMS=1: the deployment vocabulary scan did not run")
        self.assertEqual(find_terms(ROOT, terms), [])


class VocabularyScanTests(unittest.TestCase):
    """The scan itself, on a small invented checkout."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="vocabulary-test-")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def test_missing_list_fails_with_the_way_to_get_it(self):
        with self.assertRaises(MissingTerms) as caught:
            load_terms(self.root, {})
        self.assertIn("guard/terms.txt", str(caught.exception))
        self.assertIn("PARLOR_NO_TERMS=1", str(caught.exception))

    def test_only_the_exact_opt_out_skips(self):
        self.assertIsNone(load_terms(self.root, {"PARLOR_NO_TERMS": "1"}))
        for value in ("", "0", "yes", "true", " 1"):
            with self.subTest(value=value), self.assertRaises(MissingTerms):
                load_terms(self.root, {"PARLOR_NO_TERMS": value})

    def test_blank_list_fails_even_with_the_opt_out(self):
        self.write("guard/terms.txt", "\n  \n\t\n")
        for environ in ({}, {"PARLOR_NO_TERMS": "1"}):
            with self.subTest(environ=environ), self.assertRaises(MissingTerms):
                load_terms(self.root, environ)

    def test_present_list_wins_over_the_opt_out(self):
        self.write("guard/terms.txt", "Night Desk\n\n  quillfeather  \n")
        self.assertEqual(load_terms(self.root, {"PARLOR_NO_TERMS": "1"}), ["Night Desk", "quillfeather"])

    def test_finds_whole_words_in_any_case_outside_the_private_lists(self):
        self.write("guard/terms.txt", "quillfeather\nnight desk\n")
        self.write("guard/names.txt", "quillfeather\n")
        self.write("docs/a.md", "plain line\nSee QuillFeather here\n")
        self.write("b.py", "quillfeathers = 1\nx = 'Night Desk'\n")
        self.write(".git/config", "quillfeather\n")
        self.assertEqual(find_terms(self.root, ["quillfeather", "night desk"]), ["b.py:2", "docs/a.md:2"])

    def test_git_checkout_scans_new_files_and_skips_ignored_ones(self):
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.write(".gitignore", "guard/terms.txt\nlocal/\n")
        self.write("guard/terms.txt", "quillfeather\n")
        self.write("local/notes.txt", "quillfeather\n")
        self.write("new.txt", "quillfeather\n")
        self.assertEqual(find_terms(self.root, ["quillfeather"]), ["new.txt:1"])

    def test_only_the_pinned_path_with_unchanged_bytes_is_exempt(self):
        data = b"plain line\nquillfeather\n"
        blob = subprocess.check_output(["git", "hash-object", "--stdin"], input=data).decode().strip()
        name = "guard/names.example.txt"
        self.write("ORIGINS.md", f"| `{name}` blob `{blob[:12]}` | copied unchanged from a fixture | MIT |\n")
        path = self.root / name
        path.parent.mkdir()
        path.write_bytes(data)
        self.assertEqual(find_terms(self.root, ["quillfeather"]), [])

        other = self.root / "other/names.example.txt"
        other.parent.mkdir()
        other.write_bytes(data)
        self.assertEqual(find_terms(self.root, ["quillfeather"]), ["other/names.example.txt:2"])

        path.write_bytes(data.replace(b"\n", b"\r\n"))
        self.assertEqual(find_terms(self.root, ["quillfeather"]), [f"{name}:2", "other/names.example.txt:2"])


if __name__ == "__main__":
    unittest.main()
