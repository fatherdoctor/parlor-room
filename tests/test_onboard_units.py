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
import threading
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
SILENT = "silent"  # While this file is in the home folder, a helper that starts opens no socket.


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
        self.installed = False  # the unit of the administrator; None: `systemctl` gives no answer
        self.calls = []

    def __call__(self, program, *words):
        self.calls.append((program, *words))
        if program == "loginctl":
            return answer(out=f"Linger={'yes' if self.lingers else 'no'}\n")
        if words[0] == "cat":
            return {True: answer(), False: answer(1, err=f"No files found for {words[1]}.\n"), None: None}[self.installed]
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

    def command(self, *words):
        """`(exit code, standard output)` of a command in this process."""
        out, code = io.StringIO(), 0
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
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

    def test_the_text_of_both_units(self):
        self.account()
        os.environ["LANG"] = "50% of it"
        record, _ = self.join(self.agent())
        code, system = self.command("unit", record.id, "--system")
        self.assertEqual(code, 0)
        for name, text, identifier in (("user", units.unit_text(units.ANY), units.ANY), ("system", system, record.id)):
            with self.subTest(name):
                rows = [line.partition("=")[::2] for line in text.splitlines() if "=" in line]
                values = dict(rows)
                self.assertEqual([values[key] for key in ("Restart", "RestartSec", "StartLimitBurst", "StartLimitIntervalSec",
                                                          "WantedBy")], ["always", "5", "5", "300", "default.target"])
                self.assertEqual(shlex.split(values["ExecStart"]), join.helper_command(identifier))
                environ = [shlex.split(value)[0].replace("%%", "%").split("=", 1) for key, value in rows if key == "Environment"]
                self.assertEqual(dict(environ), join.helper_environment())
                log = f"append:{member_files.agents_folder()}/{identifier}/helper.log"
                self.assertEqual((values["StandardOutput"], values["StandardError"]), (log, log))
                if name == "user":
                    self.assertTrue({"User", "ExecStartPre"}.isdisjoint(values))
                else:
                    self.assertEqual((values["User"], shlex.split(values["ExecStartPre"])[-3:]),
                                     (units.account(), ["unit", record.id, "--take-over"]))

    def test_each_kind_of_computer(self):
        for name, computer, mark, shown in (
                ("a user manager", {"user": True}, None, "loginctl enable-linger"),
                ("a user manager that lingers", {"user": True, "lingers": True}, None, None),
                ("no user manager", {"booted": True}, "nothing", " --system > "),
                ("no service manager", {}, "nothing", "@reboot ")):
            with self.subTest(name):
                self.account(**computer)
                agent = self.agent()
                record, out = self.join(agent)
                identifier = record.id
                kept = self.running(identifier)
                user = mark is None
                self.assertEqual((self.mark(record), [len(found) for found in kept]), (mark, [0 if user else 1, 1]))
                self.assertEqual((units.user_file().exists(), units.is_enabled(identifier)), (user, user))
                self.assertEqual(say("nothing_keeps") in out, name == "no service manager")
                if shown is None:
                    self.assertEqual(out, "")
                else:
                    self.assertIn(shown, out)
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
        self.account()
        agent = self.agent()
        record, _ = self.join(agent)
        self.computer.user = True
        self.join(agent)
        parents, helpers = self.running(record.id)
        self.assertEqual((parents, len(helpers), self.mark(record)), ([], 1, None))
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

    def test_take_over_and_the_joins_after_it(self):
        self.account(booted=True)
        agent = self.agent()
        record, _ = self.join(agent)
        other, _ = self.join(self.agent("moss"))
        others = self.running(other.id)
        self.assertEqual(self.command("unit", record.id, "--take-over"), (0, ""))
        self.assertEqual((self.running(record.id), self.running(other.id)), ([[], []], others))
        self.assertEqual((self.mark(record), self.mark(other)), ("system", "nothing"))
        before = self.files(record)
        # `join` holds the lock while it waits for the unit that runs this.
        with member_files.locked():
            done = subprocess.run([sys.executable, "-B", str(FILE), "--run", "unit", record.id, "--take-over"],
                                  capture_output=True, text=True, timeout=WAIT)
        self.assertEqual((done.returncode, self.files(record)), (0, before), done.stderr)

        self.computer.installed = True
        unit = start_as_unit(record.id)
        self.addCleanup(unit.wait)
        self.addCleanup(unit.kill)
        for name, installed in (("the unit is there", True), ("no answer", None)):
            with self.subTest(name):
                self.computer.installed = installed
                self.join(agent)
                self.assertEqual((self.files(record), self.running(record.id)), (before, [[], [unit.pid]]))
        self.computer.installed = False
        self.join(agent)
        self.assertEqual((self.mark(record), [len(found) for found in self.running(record.id)]), ("nothing", [1, 1]))

        self.assertEqual(self.command("leave", record.id)[0], 0)
        self.assertEqual(self.command("unit", record.id, "--take-over")[0], 1)
        self.assertFalse(record.path("helper.json").exists(), "a mark alone is no linked agent")

    def test_join_waits_for_the_unit_of_the_administrator(self):
        self.account(booted=True)
        agent = self.agent()
        record, _ = self.join(agent)
        self.command("unit", record.id, "--take-over")
        self.computer.installed = True
        first, started = start_as_unit(record.id), []

        def start_again():
            first.wait()
            time.sleep(1)  # In this time there is no helper at all.
            started.append(start_as_unit(record.id))

        unit = threading.Thread(target=start_again)
        unit.start()
        self.join(agent, session="two")
        unit.join()
        self.assertEqual((self.running(record.id), self.mark(record)), ([[], [started[0].pid]], "system"))

        # The next one never opens its sockets: `join` says so, and lets the unit go on.
        started[0].kill()
        started[0].wait()
        (self.home / SILENT).touch()
        silent = start_as_unit(record.id)
        self.addCleanup(silent.wait)
        self.addCleanup(silent.kill)
        with (patch.object(units, "RESTART_SECONDS", 1), patch.object(join, "HELPER_SECONDS", 1),
              self.assertRaises(join.Stop) as caught):
            self.join(agent, session="two")
        for text in ("helper.log", "systemctl reset-failed", "systemctl restart"):
            self.assertIn(text, str(caught.exception))
        self.assertEqual(self.running(record.id), [[], [silent.pid]])

        code, out = self.command("leave", record.id)
        self.assertEqual((code, self.running(record.id), record.path("helper.json").exists()), (0, [[], []], False))
        for text in ("systemctl disable --now", "rm "):
            self.assertIn(text, out)
        self.assertEqual(self.computer.verbs().count("stop"), 0)


def serve(identifier):
    try:
        lock = attend.Helper(identifier).take_lock()
    except attend.Refused as refused:
        print(refused, file=sys.stderr)
        sys.exit(1)
    try:
        while (Path.home() / SILENT).exists():
            time.sleep(0.05)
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
