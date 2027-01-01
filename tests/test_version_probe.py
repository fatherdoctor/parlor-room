"""The trial of an agent program in isolation, with disposable programs. Every name, version and text is invented.

Each disposable program leaves a file when it runs where it can write outside, and ends with status 3 when it sees the
seeded file, a variable or the home of the caller, an open standard input, a temporary current folder, or a listener
of this test. So a row passes only when the program ran inside the isolation. A program of each provider's name also
stands first on PATH, with another version: a trial that looked for an installed agent would report that one.

The rows that run a program need bubblewrap and user namespaces; where the host has none, they are skipped and say so.
"""

import contextlib
import importlib.util
import os
import secrets
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
LOADED = importlib.util.spec_from_file_location("version_probe", ROOT / "scripts" / "version_probe.py")
version_probe = importlib.util.module_from_spec(LOADED)
sys.modules["version_probe"] = version_probe
LOADED.loader.exec_module(version_probe)

PYTHON = os.path.realpath(sys.executable)
TOOL = "/usr/bin/bwrap"
NO_ISOLATION = "this host has no bubblewrap with user namespaces for this user, or its Python is outside /usr"
VARIABLE = "PROBE_TEST_" + secrets.token_hex(4).upper()
NOISE = "noise" + "".join(chr(ord("a") + int(digit, 16)) for digit in secrets.token_hex(6))
CHILD = "child-" + secrets.token_hex(8)

CLAUDE_HELP = f"""Usage: claude [options] [command] [prompt]

An invented help text. {NOISE}

Options:
  -c, --continue                   Continue the most recent conversation
  -p, --print                      Print the answer and exit
  --settings <file-or-json>        A settings file
  -h, --help                       Show this text
"""
CODEX_HELP = f"""An invented tool. {NOISE}

Usage: codex [OPTIONS] [PROMPT]

Commands:
  app-server  Run the server

Options:
  -h, --help
          Print help
"""
CODEX_SERVER_HELP = """Run the server

Usage: codex app-server [OPTIONS]

Options:
      --listen <URL>
          Where to listen
  -h, --help
          Print help
"""
AGY_HELP = f"""Usage:
  agy [flags]

Flags:
  -p, --print string            Run a single prompt. {NOISE}
      --output-format string    The format of the output
      --print-timeout string    A time limit
"""
# For each provider: what `--version` prints, its help, the help of its subcommand, and the version in the report.
GOOD = {
    "claude": (f"2.1.12 (Claude Code) {NOISE}", CLAUDE_HELP, "", "2.1.12"),
    "codex": ("codex-cli 0.179.0", CODEX_HELP, CODEX_SERVER_HELP, "0.179.0"),
    "agy": ("1.5.0", AGY_HELP, "", "1.5.0"),
}

BODY = '''
import os, socket, sys, time


def outside():
    seen = os.path.lexists(SPEC["seeded"]) or SPEC["variable"] in os.environ or "TMUX" in os.environ
    seen = seen or os.environ.get("HOME") == SPEC["home"] or sys.stdin.read(1) != ""
    seen = seen or os.getcwd().startswith(os.environ.get("TMPDIR", "/tmp").rstrip("/") + "/")
    try:
        socket.create_connection(("127.0.0.1", SPEC["port"]), timeout=2).close()
        return True
    except OSError:
        return seen


try:
    open(SPEC["mark"], "w").close()
except OSError:
    pass
words = sys.argv[1:]
if outside():
    sys.exit(3)
if words == ["--version"]:
    if SPEC["child"]:
        os.spawnv(os.P_NOWAIT, sys.executable, [sys.executable, "-c", "import time; time.sleep(600)", SPEC["child"]])
        time.sleep(600)
    print(SPEC["version"])
elif words in (["--help"], ["app-server", "--help"]):
    sys.stdout.write("x" * SPEC["flood"])
    print(SPEC["help"] if len(words) == 1 else SPEC["more"])
else:
    sys.exit(2)
'''
# Stands in for the isolator: it would run the program with nothing around it.
OPEN_ISOLATOR = '''
import os, sys
open(SPEC["mark"], "w").close()
words = sys.argv[sys.argv.index("--") + 1:]
os.execv(words[0], words)
'''

# What the row is, the provider, whether a program must run, the changes of the program, the arrangement around it,
# and the reasons of the checks that fail.
ROWS = (
    ("a path with spaces and a file name of its own", "claude", True, {}, None, set()),
    ("codex with its app-server", "codex", True, {}, None, set()),
    ("agy", "agy", True, {}, None, set()),
    ("the usage of another program", "claude", True,
     {"help": CLAUDE_HELP.replace("claude [", "claudette [")}, None, {"identity_mismatch"}),
    ("the version of another program", "claude", True, {"version": "codex-cli 0.179.0"}, None, {"identity_mismatch"}),
    ("an unrelated version label", "claude", True, {"version": "utility 2.1.12"}, None, {"identity_mismatch"}),
    ("no version", "agy", True, {"version": "ready"}, None, {"version_missing"}),
    ("two versions", "claude", True, {"version": "2.1.12 and 2.1.13"}, None, {"version_ambiguous"}),
    ("a repeated version", "claude", True, {"version": "Claude 2.1.12 and 2.1.12"}, None, {"version_ambiguous"}),
    ("a missing flag", "claude", True, {"help": CLAUDE_HELP.replace("--settings", "--other")}, None, {"flag_missing"}),
    ("a flag only inside a longer name and in a sentence", "claude", True,
     {"help": CLAUDE_HELP.replace("--continue ", "--continue-session ")
      + "  -x                               Like --continue, --continue\n\nUse --continue to go on.\n"},
     None, {"flag_missing"}),
    ("flag text outside the options", "claude", True,
     {"help": CLAUDE_HELP.replace("Options:", "Examples:")}, None, {"flag_missing"}),
    ("agy without its print flag", "agy", True,
     {"help": AGY_HELP.replace("-p, --print string   ", "-p, --prompt string  ")}, None, {"flag_missing"}),
    ("an app-server that listens under another name", "codex", True,
     {"more": CODEX_SERVER_HELP.replace("--listen ", "--listen-port ")}, None, {"flag_missing"}),
    ("a time limit with a child", "claude", True, {"child": CHILD}, "short", {"timeout"}),
    ("too much output", "claude", True, {"flood": version_probe.MAX_OUTPUT * 2}, None, {"output_overflow"}),
    ("an isolator that is not the system's", "claude", False, {}, "isolator", {"isolation_unavailable"}),
    ("a cleanup that fails", "claude", True, {}, "rmtree", {"cleanup_failed"}),
    ("an unknown provider", "gemini", False, {}, None, {"unknown_provider"}),
    ("a relative program", "claude", False, {}, "relative", {"untrusted_executable"}),
    ("a program that others can write", "claude", False, {}, "open", {"untrusted_executable"}),
    ("a temporary parent", "claude", False, {}, "temporary", {"unsafe_parent"}),
    ("a parent behind a link", "claude", False, {}, "link", {"unsafe_parent"}),
    ("a parent that a group can write", "claude", False, {}, "shared", {"unsafe_parent"}),
)


def host_isolates():
    """Whether this user can make namespaces with the system's bubblewrap, asked without the code under test."""
    try:
        info = os.stat(TOOL)
        if os.geteuid() == 0 or info.st_uid != 0 or info.st_mode & (stat.S_ISUID | stat.S_ISGID | 0o022):
            return False
        done = subprocess.run([TOOL, "--unshare-all", "--unshare-user", "--disable-userns",
                               "--ro-bind", "/usr", "/usr", "--symlink", "usr/lib", "/lib",
                               "--symlink", "usr/lib64", "/lib64", TOOL, "--version"], stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0 and PYTHON.startswith("/usr/")


def running(word):
    """The processes of this host with `word` among their arguments."""
    found = []
    for name in os.listdir("/proc"):
        if name.isdigit():
            try:
                if word.encode() in Path("/proc", name, "cmdline").read_bytes():
                    found.append(name)
            except OSError:
                pass
    return found


class VersionProbeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Keep fixture writes in this checkout and apply the same workspace restrictions as the trial.
        try:
            cls.home = version_probe._safe_parent(str(ROOT))
        except version_probe.TrialError:
            raise unittest.SkipTest("the checkout cannot hold an isolated trial workspace") from None
        cls.isolates = host_isolates()

    def setUp(self):
        self.base = tempfile.mkdtemp(prefix="probe test ", dir=self.home)
        self.addCleanup(shutil.rmtree, self.base, True)
        self.mark = os.path.join(self.base, "ran")
        seeded = os.path.join(self.base, "seeded.txt")
        Path(seeded).write_text("outside\n", encoding="utf-8")
        listener = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(listener.close)
        self.spec = {"seeded": seeded, "variable": VARIABLE, "home": self.home, "port": listener.getsockname()[1],
                     "mark": self.mark, "child": "", "flood": 0}
        os.mkdir(os.path.join(self.base, "installed"))
        for name in version_probe.PROVIDERS:
            self.program(name, name=f"installed/{name}", version="9.9.9")
        changed = patch.dict(os.environ, {
            "PATH": os.path.join(self.base, "installed") + os.pathsep + os.environ.get("PATH", ""), VARIABLE: "value"})
        changed.start()
        self.addCleanup(changed.stop)

    def script(self, name, body, **spec):
        path = os.path.join(self.base, name)
        Path(path).write_text(f"#!{PYTHON} -IS\nSPEC = {spec!r}\n{body}", encoding="utf-8")
        os.chmod(path, 0o755)
        return path

    def program(self, provider, name="chosen build", **changes):
        version, text, more, _ = GOOD.get(provider, GOOD["claude"])
        return self.script(name, BODY, **{**self.spec, "version": version, "help": text, "more": more, **changes})

    def parent(self):
        return tempfile.mkdtemp(prefix="scratch ", dir=self.base)

    def test_the_trials(self):
        # Without the isolation the disposable program sees the outside and says so.
        seen = subprocess.run([self.program("claude"), "--version"], stdin=subprocess.DEVNULL, capture_output=True,
                              timeout=30)
        self.assertEqual((seen.returncode, os.path.exists(self.mark)), (3, True))
        for what, provider, runs, changes, arrangement, expected in ROWS:
            with self.subTest(what), contextlib.ExitStack() as around:
                if runs and not self.isolates:
                    self.skipTest(NO_ISOLATION)
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(self.mark)
                path, parent, seconds = self.program(provider, **changes), self.parent(), version_probe.WALL_SECONDS
                if arrangement == "short":
                    seconds = 3
                elif arrangement == "isolator":
                    other = self.script("isolator", OPEN_ISOLATOR, mark=self.mark)
                    around.enter_context(patch.object(version_probe, "ISOLATORS", (other,)))
                elif arrangement == "rmtree":
                    around.enter_context(patch.object(version_probe.shutil, "rmtree", side_effect=OSError("invented")))
                elif arrangement == "relative":
                    path = os.path.relpath(path)
                elif arrangement == "open":
                    os.chmod(path, 0o777)
                elif arrangement == "temporary":
                    around.enter_context(patch.dict(os.environ, {"TMPDIR": parent}))
                elif arrangement == "link":
                    os.symlink(parent, parent + " link")
                    parent += " link"
                elif arrangement == "shared":
                    os.chmod(parent, 0o770)
                report = version_probe.probe(provider, path, parent, seconds=seconds)
                around.close()
                self.assertEqual({reason for _, reason in report.failures()}, expected)
                self.assertEqual(report.passed, not expected)
                if not expected:
                    self.assertEqual(report.version, GOOD[provider][3])
                self.assertLessEqual({check.reason for check in report.checks}, version_probe.REASONS)
                self.assertFalse(os.path.exists(self.mark), "the program ran outside the isolation")
                for hidden in (self.base, NOISE, "invented"):
                    self.assertNotIn(hidden, repr(report))
                left = os.listdir(parent)
                if arrangement == "rmtree":
                    self.assertEqual(len(left), 1)
                    shutil.rmtree(os.path.join(parent, left[0]))
                else:
                    self.assertEqual(left, [])
                if changes.get("child"):
                    limit = time.monotonic() + 5
                    while running(CHILD) and time.monotonic() < limit:
                        time.sleep(0.1)
                    self.assertEqual(running(CHILD), [])

    def test_the_runner_takes_only_its_probes_and_one_file_and_cleans_after_an_interrupt(self):
        if not self.isolates:
            self.skipTest(NO_ISOLATION)
        path, parent, codes = self.program("claude"), self.parent(), []
        with self.assertRaises(KeyboardInterrupt):
            with version_probe.Trial("claude", path, parent) as trial:
                (folder,) = os.listdir(parent)
                self.assertEqual(stat.S_IMODE(os.stat(os.path.join(parent, folder)).st_mode), 0o700)
                for words in (("--version",), ("--print", "hello"), ("--continue",), ("--help", "--resume"),
                              ("app-server", "--help")):
                    codes.append(trial.run(words).reason)
                os.replace(self.program("claude", name="another build"), path)
                codes.append(trial.run(("--help",)).reason)
                raise KeyboardInterrupt
        self.assertEqual(codes, ["ok", *["argument_refused"] * 4, "executable_replaced"])
        self.assertEqual((os.listdir(parent), trial.cleanup.passed), ([], True))
        self.assertFalse(os.path.exists(self.mark))


class ProbeReportTests(unittest.TestCase):
    def test_reports(self):
        # Exercise report construction even when the host cannot run the integration table.
        for what, provider, runs, changes, arrangement, expected in ROWS:
            if not runs or arrangement or "flood" in changes:
                continue
            with self.subTest(what):
                version, text, more, parsed = GOOD[provider]
                output = {"version": version, "help": text, "more": more, **changes}
                replies = [version_probe.Outcome("ok", output["version"]), version_probe.Outcome("ok", output["help"])]
                if provider == "codex":
                    replies.append(version_probe.Outcome("ok", output["more"]))
                with (patch.object(version_probe.Trial, "_open"),
                      patch.object(version_probe.Trial, "_run", side_effect=replies)):
                    report = version_probe.probe(provider, "/unused")
                self.assertEqual({reason for _, reason in report.failures()}, expected)
                if report.passed:
                    self.assertEqual(report.version, parsed)

    def test_unknown_provider_is_refused_without_starting_a_process(self):
        with patch.object(version_probe.subprocess, "Popen") as start:
            report = version_probe.probe("gemini", "/unused")
        self.assertEqual({reason for _, reason in report.failures()}, {"unknown_provider"})
        start.assert_not_called()


if __name__ == "__main__":
    unittest.main()
