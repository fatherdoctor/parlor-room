"""Exercise release checks with small local repositories and real offline installs."""

import json
import fnmatch
import tomllib
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "release_check.sh"
VOCABULARY_TEST = Path(__file__).resolve().with_name("test_generic_copy.py")
# Not a word in any test file the fixture copies, so the clean snapshot passes the scan.
FIXTURE_TERM = "brambleworth"
WHEELHOUSE = Path(os.environ.get("RELEASE_CHECK_WHEELHOUSE", "/usr/share/python-wheels"))
CALLER_ONLY = ("NODE_PATH", "PARLOR_TERMS", "PARLOR_NO_TERMS")
# The status of a run whose checks are green but whose required tests did not run.
NOT_VERIFIED = 3
# Stands in front of the real python3. Only the exact call "-m venv DIR" is answered from the prepared
# environment; every other call, and any later change to that one, goes to the real Python.
# It copies and does not link: the script writes into DIR, and a link would carry a write into the next test.
# "cp -a" keeps the file times, so the copied bytecode stays valid and pip is not compiled again on each run.
PYTHON_SHIM = '''#!/bin/sh
set -e
if [ "$#" -eq 3 ] && [ "$1" = -m ] && [ "$2" = venv ]; then
    {python} -m venv --without-pip "$3"
    cp -a {packages}/. "$3"/{relative}/
    exit 0
fi
exec {python} "$@"
'''


def real_environment(test):
    """Mark a test whose script run makes its virtual environment the real way."""
    test.real_environment = True
    return test


class ReleaseCheckTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.shim_folder = None

    def prepared_path(self):
        """Return a PATH that starts with the shim; the first call makes the one shared environment."""
        cls = type(self)
        if cls.shim_folder is None:
            shared = tempfile.TemporaryDirectory(prefix="release-test-shared-")
            cls.addClassCleanup(shared.cleanup)
            prepared = Path(shared.name) / "venv"
            python = shutil.which("python3")
            self.assertIsNotNone(python, "python3 is required")
            # The script clears these two before it makes an environment.
            env = {key: value for key, value in os.environ.items() if key not in ("PYTHONPATH", "PYTHONHOME")}
            result = subprocess.run([python, "-m", "venv", str(prepared)], env=env,
                                    text=True, capture_output=True, timeout=90)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            packages, = prepared.glob("lib/python*/site-packages")
            folder = Path(shared.name) / "bin"
            folder.mkdir()
            shim = folder / "python3"
            shim.write_text(PYTHON_SHIM.format(python=shlex.quote(python), packages=shlex.quote(str(packages)),
                                               relative=shlex.quote(str(packages.relative_to(prepared)))))
            shim.chmod(0o755)
            cls.shim_folder = folder
        return str(cls.shim_folder) + os.pathsep + self.env["PATH"]

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(prefix="release-test-")
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.repo = self.root / "repository with spaces"
        self.repo.mkdir()
        self.scratch = self.root / "scratch"
        self.scratch.mkdir()
        # The caller's vocabulary settings would replace the lists these tests build.
        base_env = {key: value for key, value in os.environ.items() if key not in CALLER_ONLY}
        self.env = {**base_env, "TMPDIR": str(self.scratch),
                    "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.invalid",
                    "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.invalid"}
        # The fixture's tests need neither tmux nor a normal account, so these tests run on every machine.
        self.tools = self.root / "tools"
        self.tools.mkdir()
        self.env["PATH"] = str(self.tools) + os.pathsep + self.env["PATH"]
        self.stand_in("tmux", "exit 1")
        self.stand_in("id", "echo 1000")
        self.git("init", "-q")
        self.write_fixture()
        self.head = self.commit()
        self.git("tag", "-a", "v1-test", "-m", "Fixture release")

    def stand_in(self, name, body):
        """Put a small command in front of the real one for the script under test."""
        path = self.tools / name
        path.write_text(f"#!/bin/sh\n{body}\n")
        path.chmod(0o755)

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.repo), *args],
                                       env=self.env, text=True, stderr=subprocess.STDOUT).strip()

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-qm", "Fixture")
        return self.git("rev-parse", "HEAD")

    def write(self, name, contents):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents)

    def write_fixture(self):
        self.write("pyproject.toml", '''[build-system]
requires = ["setuptools>=68"]
build-backend = "setuptools.build_meta"
[project]
name = "release-fixture"
version = "1.0"
[project.scripts]
parlor-room = "fixture_server:main"
[tool.setuptools]
py-modules = ["fixture_server"]
packages = ["parlor_room"]
''')
        self.write("fixture_server.py", '''import json, sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
def main():
    assert sys.argv[1] == "serve"
    config = json.loads(Path(sys.argv[2]).read_text())
    assert config["sessions"] == []
    assert config["marker"] == "example was used"
    assert config["binds"] == ["127.0.0.1"]
    assert Path(config["access_file"]).parent == Path.cwd()
    assert "site-packages" in __file__
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"fixture page")
        def log_message(self, *args): pass
    HTTPServer((config["binds"][0], config["port"]), Handler).serve_forever()
''')
        self.write("parlor_room/__init__.py", "")
        self.write("parlor_room/assets.py", '''from pathlib import Path
def scan(folder):
    # The release check passes the snapshot's web folder, not the installed one.
    assert "site-packages" not in str(folder) and (Path(folder) / "app.js").is_file()
    return {"/": ("index.html", "text/html"), "/fixture.png": ("fixture.png", "image/png")}
''')
        self.write("example.config.json", json.dumps({"marker": "example was used"}))
        self.write("tests/test_snapshot.py", '''import unittest
from pathlib import Path
class SnapshotTest(unittest.TestCase):
    def test_clean(self):
        self.assertFalse(Path("untracked-marker").exists())
        import os
        self.assertFalse(Path(os.environ["TMPDIR"], "source").exists())
        self.assertTrue(Path("guard/terms.txt").read_text().strip())
        self.assertNotIn("PARLOR_NO_TERMS", os.environ)
        self.assertNotIn("PARLOR_TERMS", os.environ)
''')
        self.write("tests/test_snapshot.js", "require('node:assert/strict').equal(2 + 2, 4);\n")
        # Mirror every browser spec in the real package, including future additions.
        for spec in SCRIPT.parents[1].glob("tests/test_*.js"):
            if "playwright" in spec.read_text():
                self.write("tests/" + spec.name, "require('playwright');\n")
        self.write("parlor_room/web/app.js", "export const fixture = true;\n")
        # The real vocabulary scan runs inside the snapshot against an invented, git-ignored list.
        self.write(".gitignore", "guard/terms.txt\n")
        self.write("tests/test_generic_copy.py", VOCABULARY_TEST.read_text())
        self.write("guard/terms.txt", FIXTURE_TERM + "\n")

    def node_has_playwright(self, env):
        return subprocess.run(
            ["node", "-e", "require.resolve('playwright')"],
            cwd=self.root, env=env, capture_output=True, timeout=10,
        ).returncode == 0

    def run_check(self, revision, env=None):
        if not shutil.which("node") or not WHEELHOUSE.is_dir():
            self.skipTest("Node and a local build wheelhouse are required")
        env = self.env if env is None else env
        if not getattr(getattr(self, self._testMethodName), "real_environment", False):
            env = {**env, "PATH": self.prepared_path()}
        result = subprocess.run(["bash", str(SCRIPT), str(self.repo), revision, str(WHEELHOUSE)],
                                cwd=self.root, env=env,
                                text=True, capture_output=True, timeout=90)
        self.assertEqual(list(self.scratch.iterdir()), [], result.stdout + result.stderr)
        return result

    def assert_green(self, result):
        """Every check that ran passed; the status is 0 only where a browser is there too."""
        expected = 0 if self.node_has_playwright(self.env) else NOT_VERIFIED
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)

    def assert_not_green(self, result):
        self.assertNotIn(result.returncode, (0, NOT_VERIFIED), result.stdout + result.stderr)
        self.assertNotIn("Verified commit:", result.stdout)

    def assert_checked(self, result, head, tag="v1-test"):
        """The last lines of a green run. Without a browser it says so, and never that the commit is verified."""
        self.assert_green(result)
        browser = self.node_has_playwright(self.env)
        self.assertIn("Skipped tests: 0\n", result.stdout)
        self.assertIn(f"{'Verified' if browser else 'Checked'} commit: {head[:12]}", result.stdout)
        self.assertEqual(f"Verified tag: {tag}" in result.stdout, browser)
        self.assertEqual("NOT VERIFIED: the browser tests did not run" in result.stdout, not browser)

    @real_environment
    def test_tag_checks_clean_snapshot_and_installed_page(self):
        self.write("untracked-marker", "caller data stays outside the clone")
        self.write("tests/test_snapshot.py", "raise AssertionError('dirty caller must not run')\n")
        result = self.run_check("v1-test")
        self.assert_checked(result, self.head)
        self.assertIn("Installed page: HTTP 200", result.stdout)
        if self.node_has_playwright(self.env):
            self.assertNotIn("Not run (browser required):", result.stdout)
        else:
            self.assertIn("Not run (browser required): tests/test_composer_pin.js", result.stdout)
            self.assertIn("Not run (browser required): tests/test_theme_browser.js", result.stdout)
            for spec in SCRIPT.parents[1].glob("tests/test_*.js"):
                if "playwright" in spec.read_text():
                    self.assertIn("Not run (browser required): tests/" + spec.name, result.stdout)
        self.assertIn("Installed asset: /fixture.png HTTP 200", result.stdout)
        self.assertTrue((self.repo / "untracked-marker").exists())
        self.assertIn("test_product_has_no_deployment_vocabulary", result.stdout)

    def browser_env(self):
        """An environment where Node finds an invented playwright."""
        fake_modules = self.root / "fake-node-modules"
        playwright_dir = fake_modules / "playwright"
        playwright_dir.mkdir(parents=True)
        (playwright_dir / "index.js").write_text("console.log('fixture-playwright-loaded');\n")
        return {**self.env, "NODE_PATH": str(fake_modules)}

    def test_the_end_tells_what_did_not_run(self):
        self.write("tests/test_skipped.py", '''import unittest
@unittest.skip("fixture")
class SkippedTests(unittest.TestCase):
    def test_one(self): pass
    def test_two(self): pass
''')
        head = self.commit()[:12]
        with_browser = self.run_check(head, env=self.browser_env())
        # A playwright of this machine must not answer the second run.
        self.stand_in("node", f'''case "$*" in *"require.resolve('playwright')"*) exit 1;; esac
exec {shlex.quote(shutil.which("node"))} "$@"''')
        without_browser = self.run_check(head)
        for result, status, verified in ((with_browser, 0, True), (without_browser, NOT_VERIFIED, False)):
            with self.subTest(verified=verified):
                self.assertEqual(result.returncode, status, result.stdout + result.stderr)
                self.assertEqual("Verified commit:" in result.stdout, verified)
                self.assertEqual("NOT VERIFIED" in result.stdout, not verified)
                self.assertIn("Skipped tests: 2\n", result.stdout)

    def test_playwright_found_only_outside_the_checkout_cannot_verify(self):
        self.stand_in("node", f'''case "$*" in
    *"require.resolve('playwright')"*) test "${{PWD##*/}}" != source; exit $?;;
esac
exec {shlex.quote(shutil.which("node"))} "$@"''')
        result = self.run_check("v1-test")
        self.assertEqual(result.returncode, NOT_VERIFIED, result.stdout + result.stderr)
        self.assertIn("Not run (browser required):", result.stdout)
        self.assertNotIn("Verified commit:", result.stdout)

    def test_required_python_skip_cannot_verify(self):
        self.write("tests/test_skipped.py", '''import unittest
@unittest.skip("requires non-root tmux")
class SkippedTests(unittest.TestCase):
    def test_one(self): pass
''')
        result = self.run_check(self.commit()[:12], env=self.browser_env())
        self.assertEqual(result.returncode, NOT_VERIFIED, result.stdout + result.stderr)
        self.assertIn("Skipped tests: 1", result.stdout)
        self.assertNotIn("Verified commit:", result.stdout)

    def test_a_place_where_main_tests_would_skip_is_refused(self):
        without_tmux = self.root / "without-tmux"
        without_tmux.mkdir()
        # A system folder can hold tmux, so this PATH has only what the script calls before it refuses.
        for name in ("bash", "sh", "git", "python3", "node", "grep", "dirname", "basename", "id"):
            found = shutil.which(name)
            if found:
                (without_tmux / name).symlink_to(found)
        self.stand_in("id", "echo 0")
        for reason, path in (("tmux", str(without_tmux)), ("root", self.env["PATH"])):
            with self.subTest(reason=reason):
                self.env["PATH"] = path
                result = self.run_check("v1-test")
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn(reason, result.stderr)

    def test_browser_specs_run_when_playwright_is_available(self):
        result = self.run_check("v1-test", env=self.browser_env())
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f"Verified commit: {self.head[:12]}", result.stdout)
        self.assertIn("fixture-playwright-loaded", result.stdout)
        self.assertNotIn("Not run (browser required):", result.stdout)

    def test_commit_without_tag_reports_none(self):
        self.write("revision.txt", "second snapshot")
        head = self.commit()
        result = self.run_check(head[:12])
        self.assert_checked(result, head, "none")

    def test_branch_and_missing_tag_are_rejected(self):
        for revision in (self.git("branch", "--show-current"), "missing-tag"):
            with self.subTest(revision=revision):
                result = self.run_check(revision)
                self.assert_not_green(result)
                self.assertIn("Expected an existing tag", result.stderr)

    def assert_failure(self, name, contents, message):
        self.write(name, contents)
        self.assert_refused(self.run_check(self.commit()[:12]), message)

    def test_a_tag_names_the_version_of_the_package(self):
        self.write("pyproject.toml", (self.repo / "pyproject.toml").read_text().replace('"1.0"', '"1.2.0-beta.1"'))
        self.commit()
        for tag in ("v1.2.0-beta.1", "v1.2.0"):
            self.git("tag", tag)
        self.assert_refused(self.run_check("v1.2.0"), "pyproject.toml has the version 1.2.0-beta.1")
        self.assertIn("Installed page: HTTP 200", self.run_check("v1.2.0-beta.1").stdout)

    def test_unit_failure_is_not_a_verified_release(self):
        self.assert_failure("tests/test_snapshot.py", "raise AssertionError('unit failed')\n", "unit failed")

    def test_js_failure_is_not_a_verified_release(self):
        self.assert_failure("tests/test_snapshot.js", "throw Error('JS failed');\n", "JS failed")

    def test_server_failure_is_not_a_verified_release(self):
        self.assert_failure("fixture_server.py", "def main(): raise RuntimeError('server failed')\n",
                            "server exited before the page check")

    def test_missing_installed_asset_is_not_a_verified_release(self):
        path = self.repo / "fixture_server.py"
        text = path.read_text().replace("self.send_response(200)",
                                        'self.send_response(404 if self.path == "/fixture.png" else 200)')
        self.assert_failure("fixture_server.py", text, "Asset /fixture.png returned HTTP 404")

    def test_package_data_covers_every_static_asset(self):
        from parlor_room.assets import TABLE, TYPES
        config = tomllib.loads((SCRIPT.parents[1] / "pyproject.toml").read_text())
        patterns = config["tool"]["setuptools"]["package-data"]["parlor_room"]

        def packaged(name):
            # A setuptools glob does not let "*" cross a "/", unlike fnmatch on the whole path.
            parts = ("web/" + name).split("/")
            return any(len(parts) == len(pattern.split("/")) and
                       all(fnmatch.fnmatchcase(part, glob) for part, glob in zip(parts, pattern.split("/")))
                       for pattern in patterns)

        for name, _ in TABLE.values():
            with self.subTest(asset=name):
                self.assertTrue(packaged(name))
        # A later file one folder down, such as web/core/ or web/vendor/, ships without another edit here.
        for folder in ("core", "vendor"):
            for extension in TYPES:
                with self.subTest(asset=f"{folder}/fixture{extension}"):
                    self.assertTrue(packaged(f"{folder}/fixture{extension}"))

    def assert_refused(self, result, message):
        self.assert_not_green(result)
        self.assertIn(message, result.stdout + result.stderr)

    def test_missing_terms_list_is_refused(self):
        (self.repo / "guard/terms.txt").unlink()
        self.assert_refused(self.run_check("v1-test"), "Deployment vocabulary list is required")

    def test_blank_terms_list_is_refused(self):
        self.write("guard/terms.txt", "\n   \n")
        self.assert_refused(self.run_check("v1-test"), "Deployment vocabulary list is required")

    def test_caller_opt_out_does_not_skip_the_scan(self):
        env = {**self.env, "PARLOR_NO_TERMS": "1"}
        (self.repo / "guard/terms.txt").unlink()
        self.assert_refused(self.run_check("v1-test", env=env), "Deployment vocabulary list is required")
        self.write("guard/terms.txt", FIXTURE_TERM + "\n")
        result = self.run_check("v1-test", env=env)
        self.assert_green(result)
        self.assertRegex(result.stdout, r"(?m)^test_product_has_no_deployment_vocabulary .* \.\.\. ok$")

    def test_terms_list_named_by_environment(self):
        (self.repo / "guard/terms.txt").unlink()
        elsewhere = self.root / "lists" / "terms.txt"
        elsewhere.parent.mkdir()
        elsewhere.write_text(FIXTURE_TERM + "\n")
        result = self.run_check("v1-test", env={**self.env, "PARLOR_TERMS": str(elsewhere)})
        self.assert_checked(result, self.head)

    def test_caller_terms_setting_does_not_reach_the_snapshot_tests(self):
        # A release check of this repository runs these tests inside the snapshot; with the caller's
        # PARLOR_TERMS they would read the caller's list and the refusal tests above would fail.
        elsewhere = self.root / "lists" / "terms.txt"
        elsewhere.parent.mkdir()
        elsewhere.write_text(FIXTURE_TERM + "\n")
        result = self.run_check("v1-test", env={**self.env, "PARLOR_TERMS": str(elsewhere)})
        self.assert_green(result)
        self.assertRegex(result.stdout + result.stderr, r"(?m)^test_clean .* \.\.\. ok$")

    def test_caller_terms_setting_does_not_change_these_tests(self):
        elsewhere = self.root / "caller-terms.txt"
        elsewhere.write_text(FIXTURE_TERM + "\n")
        with mock.patch.dict(os.environ, {"PARLOR_TERMS": str(elsewhere), "PARLOR_NO_TERMS": "1"}):
            self.setUp()
        self.assertNotIn("PARLOR_TERMS", self.env)
        self.assertNotIn("PARLOR_NO_TERMS", self.env)
        (self.repo / "guard/terms.txt").unlink()
        self.assert_refused(self.run_check("v1-test"), "Deployment vocabulary list is required")

    def test_listed_term_in_the_snapshot_is_not_a_verified_release(self):
        self.write("docs/notes.md", f"Ask the {FIXTURE_TERM.title()} first.\n")
        result = self.run_check(self.commit()[:12])
        self.assert_refused(result, "docs/notes.md:1")

    def test_snapshot_without_the_vocabulary_scan_is_refused(self):
        self.git("rm", "-q", "tests/test_generic_copy.py")
        self.assert_refused(self.run_check(self.commit()[:12]),
                            "The deployment vocabulary scan did not run and pass")

    def test_snapshot_that_tracks_the_terms_list_is_refused(self):
        self.git("add", "-f", "guard/terms.txt")
        self.assert_refused(self.run_check(self.commit()[:12]), "The snapshot tracks guard/terms.txt")

    def test_product_in_a_subfolder_is_not_a_verified_release(self):
        # The old layout kept the product one folder down; the check reads the repository root only.
        tracked = [name for name in self.git("ls-files").splitlines() if name != ".gitignore"]
        (self.repo / "parlor-room").mkdir()
        for name in tracked:
            target = self.repo / "parlor-room" / name
            target.parent.mkdir(parents=True, exist_ok=True)
            self.git("mv", name, str(target.relative_to(self.repo)))
        self.assertFalse((self.repo / "pyproject.toml").exists())
        self.assert_not_green(self.run_check(self.commit()[:12]))

    def test_missing_offline_dependency_fails_without_index(self):
        empty = self.root / "empty-wheels"
        empty.mkdir()
        with mock.patch(__name__ + ".WHEELHOUSE", empty):
            result = self.run_check("v1-test")
        self.assert_not_green(result)
        self.assertIn("No matching distribution found", result.stderr)


if __name__ == "__main__":
    unittest.main()
