"""Tests of the repository guard (guard/repo_guard.py) and of the copied push guard's wiring.

The real reader: git. The hook gets git's pre-push lines on standard input and reads the objects they name; what
the guard lets through ends up in the repository, where any person (or an agent) reads it as plain text.

CORPUS is the hostile-input table, written before the code. Each case: id, family, where (line, path, ref), the
input, and the expected kind (or None for allow). Families from the parser-or-guard recipe:
  - quotes, comments, separators, nesting, wrappers: no shell reads these lines; the guard reads plain text. The
    cases below put the shapes inside quotes, comments, URLs and code to show the wrapper does not hide them.
  - line ends, invisible characters, case and form, size and empty, git shapes, settings with many values: cases.
  - multiline: a commit message of several lines (the git tests).
  - time of check: the hook reads the commits by the ids git passed; nothing is re-read by name later.
  - template readers: n/a (no template engine reads these files).
Values that look like what the guard refuses are built here from pieces, so this file passes the guard.
"""
import os
import pathlib
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest


def rmtree_readonly(path):
    """Remove temporary git repositories that contain read-only object files on Windows."""
    def _clear_ro(func, target, _exc):
        os.chmod(target, stat.S_IWRITE)
        func(target)
    if sys.version_info < (3, 12):
        shutil.rmtree(path, onerror=_clear_ro)
    else:
        shutil.rmtree(path, onexc=_clear_ro)

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "guard"))
import repo_guard  # noqa: E402

ID = "AB" + "C-0" + "42"          # an invented work-item id
TERM = "Lanternfish"              # an invented listed word
TERMS = repo_guard.load_terms_lines([TERM, "back office  # a comment after a space", "", "# whole-line comment"])
NET10 = "10" + "."                # pieces of private addresses
LAN = "192" + ".168."
ULA = "fd" + "12:3456:789a"
LINK = "claude" + ".ai/code/" + "session_" + "x1"
NAME = "Bluequartz"               # an invented household name (guard/names.txt)
NAMES = [repo_guard.re.compile(r"(?<!\w)" + NAME + r"(?!\w)", repo_guard.re.I)]
TRAILER = "\n\nCo-Authored-By: Test Agent <agent@example.invalid>"

CORPUS = [
    # id shape
    ("id-plain", "shape", "line", f"Fixes {ID} in the queue.", "work-item id"),
    ("id-suffix", "shape", "line", f"see {ID}r for the review", "work-item id"),
    ("id-underscore", "shape", "line", f"card_{ID}", "work-item id"),
    ("id-dot-end", "shape", "line", f"done ({ID}.c)", "work-item id"),
    ("id-in-quotes", "quotes", "line", f'name = "{ID}"', "work-item id"),
    ("id-in-comment", "comments", "line", f"x = 1  # from {ID}", "work-item id"),
    ("id-in-url", "nesting", "line", f"https://example.invalid/cards/{ID}.md", "work-item id"),
    ("id-escaped", "case and form", "line", "\\u0041" + "B" + "C-0" + "42 in json", "work-item id"),
    ("id-zero-width", "invisible", "line", "AB\u200b" + "C-042", "work-item id"),
    ("id-long-line", "size", "line", "x" * 5000 + " " + ID, "work-item id"),
    ("id-cr-hides", "line ends", "line", "harmless text\r" + ID, "work-item id"),
    ("ok-sha256", "shape", "line", "a SHA-256 digest and ISO-8601 dates", None),
    ("ok-in-quotes", "quotes", "line", 'name = "ABC-12" and \'x-0042\'', None),
    ("ok-cr", "line ends", "line", "harmless text\rmore harmless text\r\n", None),
    ("ok-lower", "case and form", "line", 'href="/icon-192.png" turn-0001', None),
    ("ok-six-letters", "shape", "line", "ABCDEF-123 and A-1234 and AB-12 and AB-12345", None),
    ("ok-allow", "shape", "line", f"{ID}  # guard: allow invented example id", None),
    ("id-allow-bare", "shape", "line", f"{ID}  # guard: allow", "work-item id"),
    ("id-path", "git shapes", "path", f"docs/{ID}-notes.md", "work-item id in the path"),
    ("ok-path-lower", "git shapes", "path", "parlor_room/web/icon-192.png", None),
    # private host addresses
    ("ip-lan", "shape", "line", f"open http://{LAN}1.20:8447/", "private host address"),
    ("ip-ten", "shape", "line", f"host: {NET10}0.0.5", "private host address"),
    ("ip-172", "shape", "line", "172" + ".20.1.9", "private host address"),
    ("ip-cgnat", "shape", "line", "100" + ".101.7.3", "private host address"),
    ("ip-linklocal", "shape", "line", "169" + ".254.10.10", "private host address"),
    ("ip-host-prefix", "shape", "line", f"{LAN}1.20/24", "private host address"),
    ("ip-leading-zero", "case and form", "line", "192" + ".168.001.020", "private host address"),
    ("ip-mapped", "nesting", "line", "::ffff:" + LAN + "1.5", "private host address"),
    ("ip6-ula", "shape", "line", f"[{ULA}::1]:8447", "private host address"),
    ("ip6-ula-upper", "case and form", "line", ULA.upper() + "::1", "private host address"),
    ("ip6-linklocal", "shape", "line", "fe" + "80::1c2:3ff:fe45:6789%eth0", "private host address"),
    ("ip-in-comment", "comments", "line", f"# the box is at {LAN}4.2", "private host address"),
    ("ok-cidr", "shape", "line", '("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fd00::/8")', None),
    ("ok-range-base", "shape", "line", "the 10.0.0.0 and fd00:: ranges", None),
    ("ok-loopback", "shape", "line", "http://127.0.0.1:8447 and [::1]:8447", None),
    ("ok-docs", "shape", "line", "192.0.2.10, 198.51.100.7, 203.0.113.9, 2001:db8::5", None),
    ("ok-public", "shape", "line", "8.8.8.8 and 172.32.0.1 and 100.128.0.1", None),
    ("ok-version", "shape", "line", "version 1.10.0.5 and v10.0.0.5", None),
    ("ok-time", "shape", "line", "at 12:34:56 on fd:12", None),
    ("ok-not-ip", "shape", "line", "10.0.0 and 192.168.1 and 10.0.0.256", None),
    ("ip-path", "git shapes", "path", f"notes/{NET10}0.0.5.md", "private host address in the path"),
    ("ip6-path", "git shapes", "path", f"notes/{ULA}::1.md", "private host address in the path"),
    ("ok-path-version", "git shapes", "path", "docs/v10.0.0.5-notes.md", None),
    ("ip-allow", "shape", "line", f"{LAN}9.9  # guard: allow invented test address", None),
    # word list
    ("term-plain", "shape", "line", f"ask {TERM} to look", "listed word"),
    ("term-case", "case and form", "line", f"ask {TERM.upper()} to look", "listed word"),
    ("term-phrase", "settings", "line", "the Back   Office queue".replace("   ", " "), "listed word"),
    ("term-zero-width", "invisible", "line", "Lantern\u200bfish", "listed word"),
    ("term-allow-ignored", "shape", "line", f"{TERM}  # guard: allow it is fine", "listed word"),
    ("term-path", "git shapes", "path", f"docs/{TERM.lower()}.md", "listed word in the path"),
    ("ok-term-inside", "shape", "line", f"{TERM}s and pre{TERM}", None),
    ("ok-comment-not-term", "settings", "line", "a comment after a space", None),
    # session link
    ("link-plain", "shape", "line", f"https://{LINK}", "agent session link"),
    ("link-case", "case and form", "line", f"HTTPS://{LINK.upper()}", "agent session link"),
    ("link-allow-ignored", "shape", "line", f"{LINK}  # guard: allow reason here", "agent session link"),
    ("ok-link-other", "shape", "line", "https://claude.com/claude-code", None),
    # paths: license and the private lists
    ("ok-project-license", "git shapes", "path", "LICENSE", None),
    ("license-lower", "case and form", "path", "license", "license file"),
    ("license-docs", "git shapes", "path", "docs/LICENSE", "license file"),
    ("license-md", "case and form", "path", "license.md", "license file"),
    ("licence", "case and form", "path", "LICENCE.txt", "license file"),
    ("license-deep", "git shapes", "path", "parlor_room/web/vendor/LICENSE-MIT", "license file"),
    ("copying", "case and form", "path", "COPYING", "license file"),
    ("unlicense", "case and form", "path", "UNLICENSE", "license file"),
    ("ok-notice", "git shapes", "path", "NOTICE", None),
    ("ok-licensing-doc", "git shapes", "path", "docs/licensing-notes.md", None),
    ("terms-file", "git shapes", "path", "guard/terms.txt", "private list file"),
    ("names-file", "git shapes", "path", "guard/names.txt", "private list file"),
    ("terms-case", "case and form", "path", "guard/Terms.TXT", "private list file"),
    ("terms-backup", "case and form", "path", "guard/terms.txt.bak", "private list file"),
    ("terms-moved", "git shapes", "path", "docs/terms.txt", "private list file"),
    ("ok-example", "git shapes", "path", "guard/names.example.txt", None),
    ("ok-terms-example", "git shapes", "path", "guard/terms.example.txt", None),
    # refs
    ("ref-main", "git shapes", "ref", "refs/heads/main", "push to main"),
    ("ref-id-lower", "case and form", "ref", "refs/heads/builder/abc-042-guard", "work-item id in a ref name"),
    ("ref-term", "git shapes", "ref", f"refs/heads/fix/{TERM.lower()}", "listed word in a ref name"),
    ("ref-ip", "git shapes", "ref", f"refs/heads/notes/{NET10}0.0.5", "private host address in a ref name"),
    ("ref-name", "git shapes", "ref", f"refs/heads/{NAME.lower()}", "household name in a ref name"),
    ("ref-name-upper", "case and form", "ref", f"refs/heads/fix/{NAME.upper()}-page", "household name in a ref name"),
    ("ok-ref", "git shapes", "ref", "refs/heads/builder/repo-guard", None),
    ("ok-ref-mainline", "git shapes", "ref", "refs/heads/mainline", None),
    ("ok-tag", "git shapes", "ref", "refs/tags/v0.2.0", None),
    # empty
    ("ok-empty", "size", "line", "", None),
    ("ok-blank", "size", "line", " \t ", None),
]


def judge(where, text):
    if where == "line":
        return repo_guard.line_findings(text, TERMS)
    if where == "path":
        return repo_guard.path_findings(text, TERMS)
    return repo_guard.ref_findings(text, TERMS, NAMES)


class Corpus(unittest.TestCase):
    def test_corpus(self):
        failed = []
        for case_id, _family, where, text, expected in CORPUS:
            kinds = judge(where, text)
            if (expected is None and kinds) or (expected is not None and expected not in kinds):
                failed.append(f"{case_id}: expected {expected}, got {kinds}")
        self.assertEqual(failed, [], "failing corpus cases:\n" + "\n".join(failed))

    def test_every_family_has_an_allow_and_a_refuse(self):
        kinds = {(c[1], c[4] is None) for c in CORPUS}
        for family in {c[1] for c in CORPUS}:
            if family in ("nesting", "comments", "invisible", "settings"):
                continue  # these families only wrap a refused shape; the allow cases sit in "shape"
            self.assertIn((family, True), kinds, family)
            self.assertIn((family, False), kinds, family)

    def test_terms_reader(self):
        self.assertEqual(len(TERMS), 2)  # comments and blank lines dropped
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "terms.txt")
            pathlib.Path(path).write_text("\ufeffBack office\n\n# x\n", encoding="utf-8")
            self.assertTrue(repo_guard.line_findings("the back office", repo_guard.load_terms(path)))

    def test_unusable_terms_list_is_refused(self):
        # Fails closed: each of these would turn the word-list check off without a sign.
        with tempfile.TemporaryDirectory() as tmp:
            cases = {"missing": None, "blank": b"\n  \n# only a comment\n", "not-utf8": b"\xff\xfeword\x80\n"}
            for label, data in cases.items():
                path = os.path.join(tmp, label + ".txt")
                if data is not None:
                    pathlib.Path(path).write_bytes(data)
                with self.subTest(label), self.assertRaises(repo_guard.ListError):
                    repo_guard.load_terms(path)
            with self.subTest("unreadable"), self.assertRaises(repo_guard.ListError):
                repo_guard.load_terms(tmp)  # a folder: open() raises an OSError, as an unreadable file does


def git(repo, *args, check=True, env=None, **kw):
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                           "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false", *args],
                          check=check, capture_output=True, text=True, env=env, **kw)


class Pushes(unittest.TestCase):
    """Real pushes through hooks/pre-push into a scratch bare repository."""

    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(rmtree_readonly, self.tmp)
        self.bare = self.tmp / "remote.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.bare)], check=True)
        self.work = self.tmp / "work"
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.work)], check=True)
        shutil.copytree(ROOT / "guard", self.work / "guard",
                        ignore=shutil.ignore_patterns("names.txt", "terms.txt", "__pycache__"))
        shutil.copytree(ROOT / "hooks", self.work / "hooks")
        (self.work / "guard/terms.txt").write_text(TERM + "\n", encoding="utf-8")
        (self.work / ".gitignore").write_text("guard/names.txt\nguard/terms.txt\n__pycache__/\n")
        git(self.work, "add", "-A")
        git(self.work, "commit", "-qm", "start")
        git(self.work, "remote", "add", "origin", str(self.bare))
        # The first main goes up without the hook: the hook refuses every push to main.
        git(self.work, "push", "-q", "--no-verify", "origin", "main")
        git(self.work, "config", "core.hooksPath", "hooks")
        git(self.work, "checkout", "-q", "-b", "work")

    def commit(self, path, text, message="change", trailer=TRAILER):
        target = self.work / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text + "\n", encoding="utf-8")
        git(self.work, "add", "-f", path)
        git(self.work, "commit", "-q", "--cleanup=verbatim", "-m", message + trailer)

    def push(self, *refs, env=None):
        r = git(self.work, "push", "origin", *refs, check=False, env=env)
        return r.returncode, r.stdout + r.stderr

    def assert_refused(self, kind, *refs, env=None):
        rc, out = self.push(*refs or ("work",), env=env)
        self.assertNotEqual(rc, 0, out)
        self.assertIn(kind, out)

    def test_clean_push(self):
        self.commit("docs/a.md", "plain text")
        rc, out = self.push("work")
        self.assertEqual(rc, 0, out)
        self.assertIn("repo_guard: clean", out)

    def test_id_in_message_of_an_earlier_commit(self):
        self.commit("docs/a.md", "one", f"start {ID}\n\nmore lines")
        self.commit("docs/b.md", "two")
        self.assert_refused("work-item id")

    def test_license_added_then_removed(self):
        self.commit("COPYING", "text")
        git(self.work, "rm", "-q", "COPYING")
        git(self.work, "commit", "-qm", "remove" + TRAILER)
        self.assert_refused("license file")

    def test_terms_file_committed(self):
        git(self.work, "add", "-f", "guard/terms.txt")
        git(self.work, "commit", "-qm", "oops" + TRAILER)
        self.assert_refused("private list file")

    def test_listed_word_in_a_file(self):
        self.commit("docs/a.md", f"ask {TERM.lower()}")
        self.assert_refused("listed word")

    def test_merge_commit_adds_an_address(self):
        self.commit("docs/a.md", "one")
        git(self.work, "checkout", "-q", "-b", "side", "main")
        self.commit("docs/b.md", "two")
        git(self.work, "checkout", "-q", "work")
        git(self.work, "merge", "-q", "--no-commit", "side")
        (self.work / "docs/c.md").write_text(f"{LAN}3.3\n")
        git(self.work, "add", "docs/c.md")
        git(self.work, "commit", "-qm", "merge" + TRAILER)
        self.assert_refused("private host address")

    def test_tag_message(self):
        self.commit("docs/a.md", "one")
        git(self.work, "tag", "-a", "v9", "-m", f"release {ID}")
        self.assert_refused("work-item id", "v9")

    def test_push_to_main(self):
        self.commit("docs/a.md", "one")
        self.assert_refused("push to main", "work:main")

    def test_id_in_branch_name(self):
        self.commit("docs/a.md", "one")
        self.assert_refused("work-item id in a ref name", "work:builder/abc-042")

    def test_copied_guard_still_runs(self):
        self.commit("docs/a.md", "call 555" + "-201-" + "4477")
        self.assert_refused("ABORT phone")

    def assert_list_refused(self, message, *, env=None):
        self.commit("docs/a.md", "plain")
        rc, out = self.push("work", env=env)
        self.assertNotEqual(rc, 0, out)
        self.assertIn(message, out)
        self.assertNotIn("Traceback", out)

    def test_no_terms_file_is_refused(self):
        (self.work / "guard/terms.txt").unlink()
        env = {k: v for k, v in os.environ.items() if k != "PARLOR_NO_TERMS"}
        self.assert_list_refused("no word list", env=env)

    def test_contributor_mode_allows_clean_push_and_still_refuses_violations(self):
        (self.work / "guard/terms.txt").unlink()
        env = {**os.environ, "PARLOR_NO_TERMS": "1"}
        self.commit("docs/a.md", "plain text")
        rc, out = self.push("work", env=env)
        self.assertEqual(rc, 0, out)
        self.assertIn("PARLOR_NO_TERMS=1", out)
        self.assertIn("repo_guard: clean", out)

        cases = [
            ("secret-phone", "docs/p.md", "call 555" + "-201-" + "4477", "ABORT phone", ("work",)),
            ("work-item-id", "docs/id.md", f"see {ID}", "work-item id", ("work",)),
            ("private-ip", "docs/ip.md", f"host {LAN}1.20", "private host address", ("work",)),
            ("main-ref", "docs/m.md", "plain", "push to main", ("work:main",)),
        ]
        for label, path, content, expected, refs in cases:
            with self.subTest(label):
                git(self.work, "checkout", "-q", "-B", f"work-{label}", "origin/main")
                self.commit(path, content)
                push_refs = (f"work-{label}:main",) if refs == ("work:main",) else (f"work-{label}",)
                self.assert_refused(expected, *push_refs, env=env)

    def test_contributor_mode_refuses_blank_terms_file(self):
        (self.work / "guard/terms.txt").write_text("# nothing yet\n", encoding="utf-8")
        env = {**os.environ, "PARLOR_NO_TERMS": "1"}
        self.assert_list_refused("has no entry", env=env)

    def test_contributor_mode_rejects_explicit_missing_terms_path(self):
        env = {**os.environ, "PARLOR_NO_TERMS": "1"}
        r = subprocess.run([sys.executable, "guard/repo_guard.py", "--repo", ".", "--remote", "origin",
                            "--terms", str(self.tmp / "explicit-missing.txt"), "--range", "origin/main..main"],
                           cwd=self.work, capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("no word list", r.stderr)

    def test_blank_terms_file_is_refused(self):
        (self.work / "guard/terms.txt").write_text("# nothing yet\n", encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if k != "PARLOR_NO_TERMS"}
        self.assert_list_refused("has no entry", env=env)

    def test_terms_file_not_utf8_is_refused(self):
        (self.work / "guard/terms.txt").write_bytes(b"\xff\xfe\x80word\n")
        env = {k: v for k, v in os.environ.items() if k != "PARLOR_NO_TERMS"}
        self.assert_list_refused("not UTF-8", env=env)

    def test_household_name_in_branch_name(self):
        (self.work / "guard/names.txt").write_text(NAME + "\n", encoding="utf-8")
        self.commit("docs/a.md", "one")
        self.assert_refused("household name in a ref name", f"work:{NAME.lower()}")

    def test_address_in_a_path(self):
        self.commit(f"notes/{NET10}0.0.5.md", "one")
        self.assert_refused("private host address in the path")

    def test_address_in_branch_name(self):
        self.commit("docs/a.md", "one")
        self.assert_refused("private host address in a ref name", f"work:notes/{NET10}0.0.5")

    def test_commit_without_trailer(self):
        self.commit("docs/a.md", "one", "Update\n", trailer="")
        self.commit("docs/b.md", "two")
        self.assert_refused("no Co-Authored-By line")

    def test_trailer_not_last_is_refused(self):
        self.commit("docs/a.md", "one", "Update" + TRAILER + "\n\nmore text after it", trailer="")
        self.assert_refused("no Co-Authored-By line")

    def test_copied_guard_file_edited(self):
        self.commit("guard/names.example.txt", "Another Name")
        self.assert_refused("copied guard file changed")

    def test_word_list_still_reads_other_files(self):
        self.commit("guard/names.example.md", TERM)
        self.assert_refused("listed word")

    def test_bad_hook_input_is_an_error(self):
        r = subprocess.run([sys.executable, "guard/repo_guard.py", "--repo", ".", "--remote", "origin",
                            "--pushed-refs"], cwd=self.work, input="not four fields\n", capture_output=True,
                           text=True)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)


class ExplicitNames(unittest.TestCase):
    """A names list given with --names, kept outside the clone and with no guard/names.txt, covers files, paths,
    commit messages and ref names: the copied scanner gets the same list as the repository rules. No hook runs here;
    the guard is called the way a person checks a branch by hand."""

    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(rmtree_readonly, self.tmp)
        self.bare = self.tmp / "remote.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.bare)], check=True)
        self.work = self.tmp / "work"
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.work)], check=True)
        shutil.copytree(ROOT / "guard", self.work / "guard",
                        ignore=shutil.ignore_patterns("names.txt", "terms.txt", "__pycache__"))
        (self.work / ".gitignore").write_text("guard/names.txt\nguard/terms.txt\n__pycache__/\n")
        git(self.work, "add", "-A")
        git(self.work, "commit", "-qm", "start" + TRAILER)
        git(self.work, "remote", "add", "origin", str(self.bare))
        git(self.work, "push", "-q", "origin", "main")  # no hook is installed in this clone
        git(self.work, "checkout", "-q", "-b", "work")
        self.terms = self.tmp / "terms.txt"
        self.terms.write_text(TERM + "\n", encoding="utf-8")
        self.names = self.tmp / "names.txt"
        self.names.write_text(NAME + "\n", encoding="utf-8")

    def commit(self, path, text, message="change"):
        target = self.work / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text + "\n", encoding="utf-8")
        git(self.work, "add", "-f", path)
        git(self.work, "commit", "-q", "--cleanup=verbatim", "-m", message + TRAILER)

    def guard(self, *extra, stdin=""):
        r = subprocess.run([sys.executable, "guard/repo_guard.py", "--repo", ".", "--remote", "origin",
                            "--terms", str(self.terms), "--names", str(self.names), *extra],
                           cwd=self.work, input=stdin, capture_output=True, text=True)
        return r.returncode, r.stdout + r.stderr

    def check_range(self):
        return self.guard("--range", "origin/main..work")

    def assert_refused(self, rc, out, kind):
        self.assertEqual(rc, 1, out)
        self.assertIn(kind, out)
        self.assertNotIn("household-names check is off", out)

    def test_clean_control(self):
        self.commit("docs/a.md", "plain text")
        rc, out = self.check_range()
        self.assertEqual(rc, 0, out)
        self.assertIn("repo_guard: clean", out)
        self.assertNotIn("household-names check is off", out)

    def test_name_in_a_file(self):
        self.commit("docs/a.md", f"ask {NAME}")
        self.assert_refused(*self.check_range(), "household name")

    def test_name_in_a_path(self):
        self.commit(f"notes/{NAME}.md", "plain")
        self.assert_refused(*self.check_range(), "household name")

    def test_name_in_a_commit_message(self):
        self.commit("docs/a.md", "plain", f"Update {NAME}")
        self.assert_refused(*self.check_range(), "household name")

    def test_name_in_a_ref_name(self):
        self.commit("docs/a.md", "plain")
        sha = git(self.work, "rev-parse", "HEAD").stdout.strip()
        line = f"refs/heads/work {sha} refs/heads/{NAME.lower()} {'0' * 40}\n"
        self.assert_refused(*self.guard("--pushed-refs", stdin=line), "household name in a ref name")


class Files(unittest.TestCase):
    def test_copied_guard_is_unchanged(self):
        origins = (ROOT / "ORIGINS.md").read_text(encoding="utf-8")
        for path, blob in repo_guard.COPIED.items():
            r = subprocess.run(["git", "hash-object", str(ROOT / path)], capture_output=True, text=True, check=True)
            self.assertTrue(r.stdout.startswith(blob), path)
            self.assertIn(f"`{path}` blob `{blob}`", origins)

    def test_gitignore_keeps_the_lists_out(self):
        lines = (ROOT / ".gitignore").read_text(encoding="utf-8").split()
        for entry in ("guard/names.txt", "guard/terms.txt", "__pycache__/"):
            self.assertIn(entry, lines)

    def test_hook_runs_the_repo_guard(self):
        hook = ROOT / "hooks/pre-push"
        self.assertTrue(os.access(hook, os.X_OK))
        self.assertIn("guard/repo_guard.py", hook.read_text(encoding="utf-8"))

    def test_pre_push_hook_skips_broken_python3_and_fails_cleanly_when_none_work(self):
        sh = shutil.which("sh")
        if not sh and os.name == "nt":
            git_exe = shutil.which("git")
            if git_exe:
                cand = pathlib.Path(git_exe).resolve().parent.parent / "bin" / "sh.exe"
                if cand.is_file():
                    sh = str(cand)
        if not sh:
            self.skipTest("requires POSIX sh")

        tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(rmtree_readonly, tmp)
        fake_bin = tmp / "fake_bin"
        fake_bin.mkdir()
        stub_py3 = fake_bin / "python3"
        stub_py3.write_text("#!/bin/sh\necho 'Python was not found' >&2\nexit 90\n", encoding="utf-8")
        os.chmod(stub_py3, 0o755)

        empty_bin = tmp / "no_py_bin"
        empty_bin.mkdir()
        for name in ("python3", "python", "py"):
            p = empty_bin / name
            p.write_text("#!/bin/sh\nexit 90\n", encoding="utf-8")
            os.chmod(p, 0o755)

        sh_dir = str(pathlib.Path(sh).parent)
        fail_env = {"PATH": f"{empty_bin}{os.pathsep}{sh_dir}", "SYSTEMROOT": os.environ.get("SYSTEMROOT", "")}
        res_fail = subprocess.run([sh, str(ROOT / "hooks/pre-push"), "origin"], cwd=ROOT,
                                  input="", capture_output=True, text=True, env=fail_env)
        self.assertEqual(res_fail.returncode, 2, res_fail.stdout + res_fail.stderr)
        self.assertIn("no working Python interpreter", res_fail.stderr)

        py_shim = fake_bin / "python"
        real_py = pathlib.Path(sys.executable).as_posix()
        py_shim.write_text(f"#!/bin/sh\nexec '{real_py}' \"$@\"\n", encoding="utf-8")
        os.chmod(py_shim, 0o755)

        work = tmp / "work"
        bare = tmp / "bare.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
        subprocess.run(["git", "init", "-q", "-b", "main", str(work)], check=True)
        shutil.copytree(ROOT / "guard", work / "guard", ignore=shutil.ignore_patterns("names.txt", "terms.txt", "__pycache__"))
        shutil.copytree(ROOT / "hooks", work / "hooks")
        (work / ".gitignore").write_text("guard/names.txt\nguard/terms.txt\n__pycache__/\n", encoding="utf-8")
        git(work, "add", "-A")
        git(work, "commit", "-qm", "start" + TRAILER)
        git(work, "remote", "add", "origin", str(bare))
        git(work, "push", "-q", "--no-verify", "origin", "main")
        git(work, "checkout", "-q", "-b", "work")
        (work / "docs").mkdir()
        (work / "docs" / "a.md").write_text("plain text\n", encoding="utf-8")
        git(work, "add", "docs/a.md")
        git(work, "commit", "-qm", "Add plain doc" + TRAILER)

        git_dir = str(pathlib.Path(shutil.which("git")).parent)
        ok_env = {
            **os.environ,
            "PATH": os.pathsep.join([str(fake_bin), git_dir, sh_dir]),
            "PARLOR_NO_TERMS": "1",
        }
        sha_work = git(work, "rev-parse", "HEAD").stdout.strip()
        hook_in = f"refs/heads/work {sha_work} refs/heads/work {'0' * 40}\n"
        res_ok = subprocess.run([sh, "hooks/pre-push", "origin"], cwd=work,
                                input=hook_in, capture_output=True, text=True, env=ok_env)
        self.assertEqual(res_ok.returncode, 0, res_ok.stdout + res_ok.stderr)
        self.assertIn("repo_guard: clean", res_ok.stdout)


if __name__ == "__main__":
    unittest.main()
