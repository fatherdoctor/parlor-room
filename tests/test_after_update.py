"""The check after an update, with an invented checker in the place of the screen check and no real program."""

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from probes import after_update, screen_check


def line(name, version, failed=()):
    """The line of the real report, so a change of its form is found here."""
    return screen_check.Report(name, version, ("trust", "ready", "menu"), False, passed={"ready"},
                               failed=dict(failed), untried={"trust": "no question came"}).line()


class AfterUpdate(unittest.TestCase):
    def setUp(self):
        place = tempfile.TemporaryDirectory()
        self.addCleanup(place.cleanup)
        self.state = Path(place.name) / "new" / "state.json"
        self.finding = Path(place.name) / "new" / "finding.json"
        self.calls = []

    def run_once(self, installed, answers=None):
        """Run the command. `installed`: name to version or to an error; `answers`: name to exit code and line."""
        self.calls = []

        def version_of(name):
            version = installed.get(name)
            if isinstance(version, Exception):
                raise version
            return version

        def check(arguments):
            self.calls.append(arguments)
            code, text = (answers or {}).get(arguments[0], (0, line(arguments[0], installed[arguments[0]])))
            print(text)
            return code

        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return after_update.main([str(self.state), str(self.finding)], version_of, check)

    def read(self, path):
        return json.loads(path.read_text(encoding="utf-8"))

    def test_only_a_changed_program_is_checked(self):
        self.assertEqual(self.run_once({"claude": "1.0", "agy": "1.0", "codex": "1.0"}), 0)
        self.assertEqual(self.calls, [["claude"], ["agy"], ["codex"]])
        before = self.finding.read_bytes()
        self.assertEqual(self.run_once({"claude": "1.0", "agy": "1.0", "codex": "1.0"}), 0)
        self.assertEqual((self.calls, self.finding.read_bytes()), ([], before))
        self.assertEqual(self.run_once({"claude": "1.0", "agy": "1.1", "codex": "1.0"}), 0)
        # The name alone: no --turn.
        self.assertEqual(self.calls, [["agy"]])

    def test_the_finding_and_the_kept_version(self):
        broken = {"menu": "read as empty"}
        # name, what is installed, the checker's answer, exit code, new version, result, failing steps, kept version.
        cases = (
            ("known", "1.1", (0, line("agy", "1.1")), 0, "1.1", "pass", {}, "1.1"),
            ("not known", "1.1", (2, line("agy", "1.1")), 0, "1.1", "pass", {}, "1.1"),
            ("a wrong reading", "1.1", (1, line("agy", "1.1", broken)), 1, "1.1", "fail", broken, "1.1"),
            ("not tried", "1.1", (3, "agy 1.1: not tried, no tmux"), 3, "1.1", "could not run", {}, "1.0"),
            ("stopped", "1.1", (130, ""), 130, "1.1", "could not run", {}, "1.0"),
            ("no version", screen_check.NotTried("no answer"), None, 3, None, "could not run", {}, "1.0"),
            ("gone", None, None, 3, None, "could not run", {}, "1.0"),
        )
        for name, version, answer, code, new, result, failing, kept in cases:
            with self.subTest(name):
                self.finding.unlink(missing_ok=True)
                self.state.parent.mkdir(exist_ok=True)
                self.state.write_text(json.dumps({"agy": "1.0"}), encoding="utf-8")
                self.assertEqual(self.run_once({"agy": version}, {"agy": answer}), code)
                found = self.read(self.finding)["agy"]
                self.assertEqual((found["program"], found["old_version"], found["new_version"], found["result"],
                                  found["failing_steps"]), ("agy", "1.0", new, result, failing))
                self.assertEqual(self.read(self.state), {"agy": kept})

    def test_a_check_that_could_not_run_runs_again(self):
        self.run_once({"agy": "1.0"})
        # The version stays unreadable for one run and is then the old one again.
        for first in ("1.1", screen_check.NotTried("no answer")):
            second = first if isinstance(first, str) else "1.1"
            with self.subTest(first=first):
                self.assertEqual(self.run_once({"agy": first}, {"agy": (3, "agy: not tried, no tmux")}), 3)
                self.assertEqual(self.run_once({"agy": second}), 0)
                self.assertEqual(self.calls, [["agy"]])
                self.assertEqual(self.read(self.finding)["agy"]["result"], "pass")

    def test_a_later_update_keeps_the_failure_of_another_program(self):
        failure = {"claude": (1, line("claude", "1.0", {"menu": "read as empty"}))}
        self.assertEqual(self.run_once({"claude": "1.0", "agy": "1.0"}, failure), 1)
        self.assertEqual(self.run_once({"claude": "1.0", "agy": "1.1"}), 0)
        found = self.read(self.finding)
        self.assertEqual((found["claude"]["result"], found["agy"]["new_version"]), ("fail", "1.1"))

    def test_a_file_of_another_kind_is_refused_and_not_replaced(self):
        self.state.parent.mkdir()
        for path in (self.state, self.finding):
            for text in ("no JSON", '{"port": 1}'):
                with self.subTest(file=path.name, text=text):
                    path.write_text(text, encoding="utf-8")
                    with self.assertRaises(SystemExit):
                        self.run_once({"agy": "1.0"})
                    self.assertEqual((self.calls, path.read_text(encoding="utf-8")), ([], text))
            path.unlink()


if __name__ == "__main__":
    unittest.main()
