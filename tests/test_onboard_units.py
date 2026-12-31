"""What keeps the helper of an agent (`parlor_room/onboard/units.py`), with invented answers of `systemctl` and `loginctl`.

The files, the small parent and the stand-in for the helper are real. An agent is only a process that sleeps, and nothing
asks tmux. Every name is invented.

This file is also the program of the helper (`--helper ID`) and of a command outside this process (`--run ...`).
"""

import contextlib
import io
import os
import shlex
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import test_onboard_join as join_tests

from parlor_room.main import main
from parlor_room.onboard import attend, find, join, member_files, units
from parlor_room.onboard.words import say


FILE = Path(__file__).resolve()
WAIT = 20


def commands():
    """The stand-ins for the two commands that `join` starts."""
    stack = contextlib.ExitStack()
    stack.enter_context(patch.object(join, "helper_command", lambda identifier: [
        sys.executable, "-B", str(FILE), "--helper", identifier]))
    stack.enter_context(patch.object(units, "parent_command", lambda identifier: [
        sys.executable, "-B", str(FILE), "--run", "unit", identifier, "--keep"]))
    return stack


def answer(code=0, out="", err=""):
    return SimpleNamespace(returncode=code, stdout=out, stderr=err)


class Computer:
    """In the place of `units.call`. Its user manager keeps the stand-in for the helper."""

    def __init__(self, user=False, lingers=False):
        self.user, self.lingers = user, lingers
        self.starts = True  # whether a unit of the account starts
        self.calls = []

    def __call__(self, program, *words):
        self.calls.append((program, *words))
        if program == "loginctl":
            return answer(out=f"Linger={'yes' if self.lingers else 'no'}\n")
        if not self.user:
            return answer(1, err="Failed to connect to bus\n")
        verb, identifier = words[1], words[-1].partition("@")[2].removesuffix(".service")
        if verb == "is-active":
            return answer(0 if join.helpers(identifier) else 3)
        if verb == "enable":
            if not self.starts:
                return answer(1)
            link = units.enabled_link(identifier)
            link.parent.mkdir(exist_ok=True)
            if not link.is_symlink():
                link.symlink_to(units.user_file())
            start_as_unit(identifier)
        if verb in ("stop", "disable"):
            join.end_running(identifier)
        if verb == "disable":
            units.enabled_link(identifier).unlink(missing_ok=True)
        return answer()

    def verbs(self):
        return [words[2] for words in self.calls if words[1] == "--user"]


def check_join_restart(test, folder, user, lingers, details):
    """Run the join CLI with the selected service manager and check its restart instructions."""
    test.agent(folder)
    kind = units.USER if user else units.NO_MANAGER
    with (patch.object(units, "kind", return_value=kind),
          patch.object(units, "call", Computer(user=user, lingers=lingers))):
        lines = test.join(folder, identifier=f"claude-{folder}", name=folder.capitalize())
    out = "\n".join(lines)
    for detail in (*details, "same WSL distribution", "Windows sign-in", "distribution running",
                   "parlor-room doctor", "service or foreground command"):
        test.assertIn(detail, out)
    test.assertEqual("loginctl enable-linger" in out, user and not lingers)
    test.assertEqual("@reboot" in out, not user)


def start_as_unit(identifier):
    return subprocess.Popen(join.helper_command(identifier), cwd="/", env=join.helper_environment(), stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


@unittest.skipUnless(os.path.exists("/proc/self/stat") and hasattr(socket, "AF_UNIX") and hasattr(os, "geteuid"),
                     "requires /proc and Unix sockets")
class UnitTests(unittest.TestCase):
    def account(self, booted=False, **computer):
        """An account with nothing in it, on a computer of its own. A second call in one test gives another one."""
        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="units-"))).resolve()
        self.home, self.links = root / "home", root / "links"
        for folder in (self.home, self.links):
            folder.mkdir(mode=0o700)
        environ = {key: value for key, value in os.environ.items() if key not in join_tests.OWN_VARIABLES}
        environ.update(HOME=str(self.home), PYTHONPATH=str(FILE.parents[1]), PYTHONDONTWRITEBYTECODE="1")
        self.enterContext(patch.dict(os.environ, environ, clear=True))
        self.enterContext(commands())
        self.enterContext(patch.object(join, "under_agent", return_value=False))
        self.enterContext(patch.object(units, "BOOTED", self.home if booted else self.home / "missing"))
        self.computer = Computer(**computer)
        self.enterContext(patch.object(units, "call", self.computer))
        self.addCleanup(lambda: [join.end_running(record.id) for record in member_files.records()])

    def agent(self, name="rivet"):
        process = subprocess.Popen(["sleep", "600"], stdin=subprocess.DEVNULL)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        return find.Agent("claude", process.pid, member_files.read_stat(process.pid)[1], str(self.home / name),
                          name.capitalize(), str(self.home / f"{name}.jsonl"), None, None, "%1", "/nonexistent", True)

    def join(self, agent, session="one"):
        """`join` with no page: every step but the link. `(record, what it printed)`."""
        def terminal(step):
            return {"provider": "claude", "owner_process": member_files.process_of(agent), "session_name": session,
                    "gate_socket": step.sockets["write"], "transcript": agent.conversation}

        out = io.StringIO()
        place = join.Place(self.links, str(self.links / "door"), os.geteuid())
        with (contextlib.redirect_stdout(out), patch.object(join.Join, "terminal", terminal),
              patch.object(join.Join, "STEPS", join.Join.STEPS[:-1])):
            record = join.Join(agent, [agent], place).run()
        return record, out.getvalue()

    def command(self, *words, stderr=None):
        """`(exit code, standard output)` of a command in this process."""
        out, code = io.StringIO(), 0
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(stderr if stderr is not None else io.StringIO()):
            try:
                main(list(words))
            except SystemExit as end:
                code = end.code
        return code, out.getvalue()

    def running(self, identifier):
        return [[process.pid for process in look(identifier)] for look in (join.parents, join.helpers)]

    def files(self, record):
        paths = [*record.folder.iterdir(), units.user_file()]
        return {path: (path.stat().st_ino, path.stat().st_mtime_ns) for path in paths if path.exists()}

    def mark(self, record):
        return record.read("helper.json").get("kept_by")

    # The tests.

    def test_the_text_of_the_unit(self):
        self.account()
        os.environ["LANG"] = "50% of it"
        text, identifier = units.unit_text(units.ANY), units.ANY
        rows = [line.partition("=")[::2] for line in text.splitlines() if "=" in line]
        values = dict(rows)
        self.assertEqual([values[key] for key in ("Restart", "RestartSec", "StartLimitBurst", "StartLimitIntervalSec",
                                                  "WantedBy")], ["always", "5", "5", "300", "default.target"])
        self.assertEqual(shlex.split(values["ExecStart"]), join.helper_command(identifier))
        environ = [shlex.split(value)[0].replace("%%", "%").split("=", 1) for key, value in rows if key == "Environment"]
        self.assertEqual(dict(environ), join.helper_environment())
        log = f"append:{member_files.agents_folder()}/{identifier}/helper.log"
        self.assertEqual((values["StandardOutput"], values["StandardError"]), (log, log))
        self.assertTrue({"User", "ExecStartPre"}.isdisjoint(values))

    def test_each_kind_of_computer(self):
        for name, computer, mark, shown in (
                ("a user manager", {"user": True}, None, ["loginctl enable-linger\n", "first Linux session", "last Linux session"]),
                ("a user manager that lingers", {"user": True, "lingers": True}, None, ["Linux boots", "Linux sign-out"]),
                ("no user manager", {"booted": True}, "nothing", ["loginctl enable-linger 'odd name'\n", "@reboot ",
                                                                  "cron is installed", "at boot", "parlor-room join"]),
                ("no service manager", {}, "nothing", ["@reboot ", "cron is installed", "at boot", "parlor-room join"])):
            with self.subTest(name), patch.object(units, "account", return_value="odd name"):
                self.account(**computer)
                agent = self.agent()
                record, out = self.join(agent)
                identifier = record.id
                kept = self.running(identifier)
                user = mark is None
                self.assertEqual((self.mark(record), [len(found) for found in kept]), (mark, [0 if user else 1, 1]))
                self.assertEqual((units.user_file().exists(), units.is_enabled(identifier)), (user, user))
                self.assertEqual(say("nothing_keeps") in out, name == "no service manager")
                self.assertEqual("@reboot " in out, not user)
                for text in (*shown, "same WSL distribution", "parlor-room doctor"):
                    self.assertIn(text, out)
                # Nothing that it prints goes into a folder of the computer, and no one is told to become the account.
                for text in ("/etc/", "runuser", "--system", "systemctl "):
                    self.assertNotIn(text, out)
                if user:
                    verbs = self.computer.verbs()
                    self.assertLess(verbs.index("daemon-reload"), verbs.index("enable"))
                    self.assertLess(verbs.index("reset-failed"), verbs.index("enable"))

                before = self.files(record)
                self.join(agent)
                self.assertEqual((self.files(record), self.running(identifier)), (before, kept))
                # Another registration needs another helper, and one alone.
                self.join(agent, session="two")
                parents, helpers = self.running(identifier)
                self.assertEqual((len(parents), len(helpers)), (len(kept[0]), 1))
                self.assertNotEqual(helpers, kept[1])

                self.assertEqual(self.command("leave", identifier)[0], 0)
                self.assertEqual(self.running(identifier), [[], []])
                self.assertEqual((record.path("helper.json").exists(), units.is_enabled(identifier)), (False, False))
                self.assertEqual("disable" in self.computer.verbs(), user)

    def test_a_helper_that_no_unit_keeps_goes_to_the_unit(self):
        self.account(booted=True)
        agent = self.agent()
        record, _ = self.join(agent)
        first = self.running(record.id)
        self.assertEqual(([len(found) for found in first], self.mark(record)), ([1, 1], "nothing"))
        # The administrator let the account linger: it has a user manager now.
        self.computer.user = self.computer.lingers = True
        _, out = self.join(agent)
        parents, helpers = self.running(record.id)
        self.assertEqual((parents, len(helpers), self.mark(record)), ([], 1, None))
        self.assertIn("Linux boots", out)
        self.assertIn("same WSL distribution", out)
        self.assertNotIn("@reboot", out)
        self.assertNotIn("loginctl enable-linger", out)
        self.assertNotEqual(helpers, first[1])
        self.assertTrue(units.is_enabled(record.id))
        # As an earlier version left it: the files are right, and no unit has the helper.
        units.enabled_link(record.id).unlink()
        self.join(agent)
        self.assertTrue(units.is_enabled(record.id))
        self.assertNotEqual(self.running(record.id)[1], helpers)

    def test_a_user_unit_that_does_not_start(self):
        self.account(user=True)
        self.computer.starts = False
        with self.assertRaises(join.Stop) as caught:
            self.join(self.agent())
        record, = member_files.records()
        self.assertEqual(str(caught.exception),
                         say("helper_failed", name=record.name, log=record.path("helper.log")))
        self.assertEqual(self.running(record.id), [[], []])

    def test_the_small_parent_starts_it_again_and_gives_up(self):
        self.account()
        record, _ = self.join(self.agent())
        parent, (helper,) = self.running(record.id)
        os.kill(helper, signal.SIGKILL)
        deadline = time.monotonic() + WAIT
        while self.running(record.id)[1] in ([], [helper]):
            self.assertLess(time.monotonic(), deadline, "the helper was not started again")
            time.sleep(0.05)
        now = self.running(record.id)
        self.assertEqual((now[0], len(now[1])), (parent, 1))

        starts = self.home / "starts"
        program = f"open({str(starts)!r}, 'a').write('x')"
        with (patch.object(units, "RESTART_SECONDS", 0),
              patch.object(join, "helper_command", lambda identifier: [sys.executable, "-c", program])):
            self.assertEqual(self.command("unit", record.id, "--keep")[0], 1)
        self.assertEqual(starts.read_text(), "x" * 5)

    def test_a_second_parent_starts_no_second_helper(self):
        self.account()
        record, _ = self.join(self.agent())
        before = self.running(record.id)
        with patch.object(units, "RESTART_SECONDS", 0):
            self.assertEqual(self.command("unit", record.id, "--keep")[0], 1)
        self.assertEqual(self.running(record.id), before)
        self.assertTrue(join.listens(record.read("session.json")["gate_socket"]))
        self.assertEqual(record.path("helper.log").read_text(encoding="utf-8").count(attend.SECOND.format(id=record.id)),
                         units.STARTS)

    def test_the_commands_for_a_unit_of_the_computer_are_unknown(self):
        self.account(booted=True)
        record, _ = self.join(self.agent())
        before = self.files(record), self.running(record.id)
        for words in (["--system"], ["--take-over"], ["--keep", "--system"], ["--keep", "--take-over"]):
            err = io.StringIO()
            with self.subTest(words=words):
                self.assertEqual(self.command("unit", record.id, *words, stderr=err), (2, ""))
                self.assertIn(f"unrecognized arguments: {words[-1]}", err.getvalue())
                self.assertEqual((self.files(record), self.running(record.id)), before)


def serve(identifier):
    try:
        lock = attend.Helper(identifier).take_lock()
    except attend.Refused as refused:
        print(refused, file=sys.stderr)
        sys.exit(1)
    try:
        join_tests.serve_as_helper(identifier)
    finally:
        os.close(lock)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--helper"]:
        serve(sys.argv[2])
    elif sys.argv[1:2] == ["--run"]:
        with commands():
            main(sys.argv[2:])
    else:
        unittest.main()
