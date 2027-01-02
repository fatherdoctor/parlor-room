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
from parlor_room.onboard import attend, doctor, find, join, member_files, units, wizard
from parlor_room.onboard.paths import config_folder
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
        self.enterContext(patch.object(units, "on_wsl", return_value=False))  # Also when the tests run there.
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
                ("a user manager", {"user": True}, None, ["loginctl enable-linger\n"]),
                ("a user manager that lingers", {"user": True, "lingers": True}, None, []),
                ("no user manager", {"booted": True}, "nothing", ["loginctl enable-linger 'odd name'\n", "@reboot "]),
                ("no service manager", {}, "nothing", ["@reboot "])):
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
                if not shown:
                    self.assertEqual(out, "")
                for text in shown:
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

    def test_what_must_run_after_a_restart(self):
        """A line for cron needs cron, and on WSL nothing of it starts the distribution from Windows."""
        record = SimpleNamespace(id="claude-rivet", name="Rivet")
        for name, kind, lingers, asks_linger, names_cron in (
                ("a service with linger", units.USER, True, False, False),
                ("a service without linger", units.USER, False, True, False),
                ("an administrator is needed", units.ADMINISTRATOR, False, True, True),
                ("in the background", units.NO_MANAGER, False, False, True)):
            for wsl in (False, True):
                with self.subTest(name, wsl=wsl):
                    self.account(user=kind == units.USER, lingers=lingers)
                    with patch.object(units, "on_wsl", return_value=wsl):
                        lines = units.advice(kind, record)
                    text = "\n".join(lines)
                    self.assertEqual(
                        ("loginctl enable-linger" in text, "@reboot " in text, units.CRON_NOTE in lines,
                         units.WSL_NOTE in lines), (asks_linger, names_cron, names_cron, wsl), text)
                    # Linger starts nothing from Windows, so there this promise would be wrong.
                    self.assertEqual(say("no_linger", name="Rivet") in lines,
                                     kind == units.USER and asks_linger and not wsl)

    def test_what_setup_says_of_a_restart(self):
        """Each time that setup starts the server it says what must run after a restart, and on WSL the distribution."""
        for name, serves, old, service, lingers in (
                ("a service", False, False, True, False), ("a service with linger", False, False, True, True),
                ("in the background", False, False, False, False), ("a service made anew", True, True, True, False),
                ("a server that runs already", True, False, True, False)):
            for wsl in (False, True):
                with self.subTest(name, wsl=wsl):
                    self.account()
                    config_folder().mkdir(parents=True)
                    setup = wizard.Setup(SimpleNamespace(yes=True))
                    setup.settings = SimpleNamespace(port=8080)
                    linger = answer(out=f"Linger={'yes' if lingers else 'no'}\n")
                    out = io.StringIO()
                    with (patch.multiple(setup, serves=lambda: serves, holders=lambda: {doctor.FREE}, address=lambda: "x",
                                         service_is_old=lambda: old, start_service=lambda *_: service,
                                         wait_for_server=lambda _: None),
                          patch.object(units, "call", return_value=linger), patch.object(units, "on_wsl", return_value=wsl),
                          patch.object(wizard.subprocess, "Popen"), contextlib.redirect_stdout(out)):
                        self.assertTrue(setup.start())
                    text, started = out.getvalue(), old or not serves
                    self.assertEqual(
                        ("loginctl enable-linger" in text, "parlor-room serve" in text, units.WSL_NOTE in text),
                        (started and service and not lingers, not service, started and wsl), text)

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
        self.assertEqual((parents, len(helpers), self.mark(record), out), ([], 1, None, ""))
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


class WslTests(unittest.TestCase):
    def test_wsl_is_known_by_its_variable_or_its_kernel(self):
        kernel = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="units-"))) / "osrelease"
        for name, variable, release, expected in (
                ("both", "Juniper", "6.6.1-microsoft-standard-WSL2\n", True),
                ("a shell without the variable", None, "4.4.0-19041-Microsoft\n", True),
                ("a kernel of the person", "Juniper", "6.6.1-own\n", True),
                ("another Linux", None, "6.6.1-generic\n", False),
                ("no answer of the kernel", None, None, False)):
            with self.subTest(name), patch.object(units, "KERNEL", kernel), patch.dict(os.environ):
                os.environ.pop("WSL_DISTRO_NAME", None)
                if variable:
                    os.environ["WSL_DISTRO_NAME"] = variable
                kernel.unlink(missing_ok=True)
                if release:
                    kernel.write_text(release)
                self.assertIs(units.on_wsl(), expected)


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
