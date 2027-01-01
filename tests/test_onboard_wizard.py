"""`parlor-room setup` with its three questions: a person at a pseudo terminal, an invented home folder, stand-ins for the
agents and for `systemctl`, and the real server. Only processes with the home folder of the test are looked at."""

import contextlib
import io
import json
import os
import re
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import test_start_agent as base

from parlor_room.access import Access, digest
from parlor_room.first_setup import new_config
from parlor_room.onboard import attend, browser_place, doctor, join, units, wizard
from parlor_room.onboard.words import say
from parlor_room.site_config import NO_PASSKEY_NAME


QUESTION = re.compile(r"(\[[^\]\n]*\]:? |Enter here\. )$")
# A new site is fit for a passkey, so setup prints the link that turns passkeys on.
LINK = re.compile(r"http://parlor\.localhost:(\d+)/#passkey=(\S+)")
DESKTOP = {"DISPLAY": ":0"}
# A documentation address.
THROUGH_SSH = {"SSH_CONNECTION": "192.0.2.9 50000 192.0.2.7 2222"}
# The checkout that runs these tests, and that `setup` and `doctor` run from: the folder that holds the package.
CHECKOUT = str(base.FILE.parents[1])


def unit(mark, place):
    """A unit file as `setup` or `join` writes one: its first line, the command, and the folder of the package."""
    return (f"{mark}\n[Unit]\nDescription=Parlor Room\n\n[Service]\n"
            f"ExecStart=\"{sys.executable}\" \"-s\" \"-P\" \"-m\" \"parlor_room\" \"serve\" \"/none\"\n"
            f"Environment=\"PYTHONPATH={place}\"\n")


# It does what the unit file says, or fails the first call of a word it is told to, in the `fails` file. `enable` and
# `disable` keep the link at `default.target.wants`; `restart` starts the command of the unit and leaves it running;
# `disable --now` ends that process, as systemd ends the service.
SYSTEMCTL = r'''
import os, shlex, signal, subprocess, sys
from pathlib import Path

home, words = Path.home(), sys.argv[2:]
with open(home / "systemctl.log", "a") as log:
    log.write(" ".join(words) + "\n")
wants = home / ".config/systemd/user/default.target.wants/parlor-room.service"
pid = home / "started.pid"
fails = (home / "fails").read_text().split() if (home / "fails").exists() else []
if words[0] == "restart":
    unit = (home / ".config/systemd/user/parlor-room.service").read_text().splitlines()
    values = dict(line.split("=", 1) for line in unit if "=" in line)
    environ = {**os.environ, **dict([shlex.split(values["Environment"])[0].split("=", 1)])}
    started = subprocess.Popen(shlex.split(values["ExecStart"]), cwd="/", env=environ, start_new_session=True,
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    pid.write_text(str(started.pid))
if words[0] in fails:
    rest = fails[:]
    rest.remove(words[0])  # Only the first call of this word fails.
    (home / "fails").write_text(" ".join(rest))
    sys.exit(1)
if words[0] == "enable":
    wants.parent.mkdir(parents=True, exist_ok=True)
    wants.touch()
elif words[0] == "disable":
    wants.unlink(missing_ok=True)
    if pid.exists():
        try:
            os.kill(int(pid.read_text()), signal.SIGKILL)
        except ProcessLookupError:
            pass
        pid.unlink()
'''


@unittest.skipUnless(os.path.exists("/proc/self/stat") and hasattr(socket, "SO_PEERCRED") and os.geteuid(),
                     "requires a normal account, /proc and SO_PEERCRED")
class SetupTests(unittest.TestCase):
    def setUp(self):
        self.new_home()

    def new_home(self, name="home"):
        """An account with nothing in it. A second call in one test gives another one."""
        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="wizard-"))).resolve()
        self.home, self.bin = root / name, root / "bin"
        self.names = self.home / "bin"  # in the home folder and on the PATH
        for folder in (self.home, self.bin, self.names):
            folder.mkdir(mode=0o700)
        base.put_program(self.bin / "claude", base.CLAUDE)
        shell = self.bin / "shell"
        shell.write_text(f"#!/bin/sh\necho {self.names}/parlor-room\n")
        shell.chmod(0o700)
        # Nothing of this computer is on the PATH, so there is no tmux and no systemctl.
        environ = {key: value for key, value in os.environ.items() if key not in base.OWN_VARIABLES}
        environ.update(HOME=str(self.home), PATH=f"{self.bin}:{self.names}", SHELL=str(shell), TMUX_TMPDIR=str(root),
                       PYTHONPATH=str(base.FILE.parents[1]), PYTHONDONTWRITEBYTECODE="1")
        self.enterContext(patch.dict(os.environ, environ, clear=True))
        self.addCleanup(base.end_all)
        self.folder = self.home / ".config" / "parlor-room"
        self.site, self.links = self.folder / "site.json", self.folder / "links"
        self.unit = self.home / ".config" / "systemd" / "user" / "parlor-room.service"

    def agent(self, name):
        """A stand-in agent with no terminal of its own, in a folder with this name."""
        work = self.home / name
        work.mkdir()
        process = subprocess.Popen([self.bin / "claude"], cwd=work, start_new_session=True, stdin=subprocess.DEVNULL)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        record = self.home / ".claude" / "sessions" / f"{process.pid}.json"
        deadline = time.monotonic() + base.WAIT
        while not record.exists():
            self.assertLess(time.monotonic(), deadline, "the agent did not start")
            time.sleep(0.02)
        return process

    def person(self, *answers, words=(), **variables):
        """Answer the questions one by one, and end the input at the first one that has no answer."""
        terminal = base.Terminal(base.command("setup", *words), self.home, **variables)
        self.addCleanup(terminal.process.kill)
        answers, seen, deadline = list(answers), 0, time.monotonic() + 90
        while terminal.process.poll() is None:
            self.assertLess(time.monotonic(), deadline, terminal.text)
            if QUESTION.search(terminal.text[seen:]):
                seen = len(terminal.text)
                terminal.send(f"{answers.pop(0)}\n" if answers else "\x04")
            time.sleep(0.02)
        code = terminal.end()
        self.assertEqual(answers, [], f"not every question came: {terminal.text}")
        return code, terminal.text.replace("\r\n", "\n")

    def script(self, *words, **variables):
        done = subprocess.run(base.command("setup", *words), cwd=self.home, stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, timeout=90, env={**os.environ, **variables})
        return done.returncode, done.stdout + done.stderr

    def config(self):
        return json.loads(self.site.read_text())

    def linked(self):
        return sorted(json.loads(path.read_text())["label"] for path in self.links.glob("*.json"))

    def assert_link_works(self, text):
        port, value = LINK.search(text).groups()
        self.assertEqual(int(port), self.config()["port"])
        row, = Access(self.folder / "access" / "access.json").read()["invitations"]
        self.assertEqual((row["digest"], row["purpose"]), (digest(value), "mode-change"))

    # The tests.

    def test_all_enter_at_this_computer_and_a_second_run(self):
        self.agent("rivet")
        code, text = self.person("", "", "", **DESKTOP)
        self.assertEqual(code, 0, text)
        config = self.config()
        self.assertEqual((config["site"]["name"], config["binds"], config["clients"]),
                         ("Parlor Room", ["127.0.0.1"], ["127.0.0.1/32"]))
        grant, = config["registrations"]
        self.assertEqual((grant["uid"], grant["dir"]), (os.geteuid(), str(self.links)))
        self.assertEqual((config["room_data"], config["agent_socket"]),
                         (str(self.folder / "access" / "rooms"), str(self.folder / "access" / "agents.sock")))
        self.assertIn(wizard.WORDS["one_waits"], text)
        self.assertIn(browser_place.WORDS["here"], text)
        self.assertNotIn("ssh -N", text)
        self.assertEqual(self.linked(), ["Rivet"])
        self.assert_link_works(text)
        # The name works, though the script of a clone cannot be linked to.
        self.assertEqual(subprocess.run([self.names / "parlor-room", "--version"], capture_output=True).returncode, 0)

        # The server runs and Rivet is linked, so only the name is asked for, and only the name changes.
        before = self.site.read_bytes()
        self.assertEqual(self.person("", **DESKTOP)[0], 0)
        self.assertEqual(self.site.read_bytes(), before)
        self.assertEqual(self.person("Pebble", **DESKTOP)[0], 0)
        self.assertEqual(self.config(), {**config, "site": {**config["site"], "name": "Pebble"}})

    def test_through_ssh_the_line_comes_before_the_link(self):
        self.agent("rivet")
        code, text = self.person("Juniper", "y", "Moss", "", **DESKTOP, **THROUGH_SSH)
        self.assertEqual(code, 0, text)
        self.assertEqual((self.config()["site"]["name"], self.linked()), ("Juniper", ["Moss"]))
        port = self.config()["port"]
        line = re.search(rf"ssh -N -o ExitOnForwardFailure=yes -p 2222 -L {port}:127\.0\.0\.1:{port} \S+@192\.0\.2\.7",
                         text)
        self.assertIsNotNone(line, text)
        self.assertLess(line.end(), LINK.search(text).start())
        self.assert_link_works(text)

    def test_the_line_ends_when_the_forward_cannot_be_set_on_the_other_computer(self):
        """The command on the other computer asks SSH to end at once when the port there is taken, and setup says to
        free the port and run it again; it names the Enter only when it asks for one. A run at this computer prints
        neither."""
        port = 8447
        for name, environ, wait, ssh, enters in (
                ("the browser on another computer", THROUGH_SSH, True, True, True),
                ("the browser on another computer, with no question", THROUGH_SSH, False, True, False),
                ("the browser here", DESKTOP, False, False, False)):
            with self.subTest(name), patch.dict(os.environ, environ, clear=True):
                made, pressed = [], []

                def make_link():
                    made.append((said.getvalue(), len(pressed)))  # What was said and asked before the link is made.
                    return "the link"

                def ask(prompt):
                    pressed.append(prompt)
                    return ""

                said = io.StringIO()
                with contextlib.redirect_stdout(said), patch("builtins.input", ask):
                    browser_place.show_link(port, make_link, wait=wait)
                text, prompted = said.getvalue(), "".join(pressed)
                self.assertEqual(("ssh -N" in text, "ExitOnForwardFailure=yes" in text,
                                  f"port {port} is taken" in text, "press Enter" in text + prompted),
                                 (ssh, ssh, ssh, enters), text + prompted)
                self.assertEqual(pressed, [browser_place.WORDS["enter"]] if enters else [], text)
                (before, asked), = made
                self.assertIn("run it again" if ssh else browser_place.WORDS["here"], before)
                self.assertEqual(asked, len(pressed), text)

    def test_two_agents_in_one_run_get_two_names(self):
        for name, answers, expected in (
                ("the name of the next one", ("Moss", ""), ["Moss", "Moss 2"]),
                ("the same name typed twice", ("Kite", "kite"), ["Kite", "kite 2"]),
                ("each has the name of the other", ("Moss", "Rivet"), ["Moss", "Rivet"])):
            with self.subTest(name):
                self.new_home()
                self.agent("rivet")
                self.agent("moss")
                code, text = self.person("", "n", *answers)
                self.assertEqual((code, self.linked()), (0, expected), text)
                if answers[1] == "":
                    self.assertIn(f'"{expected[1]}"', text)  # Enter takes the name that the question shows.

    def test_yes_does_not_give_the_name_of_an_agent_that_ended(self):
        ended = self.agent("rivet")
        code, text = self.person("", "n", "Moss")
        self.assertEqual((code, self.linked()), (0, ["Moss"]), text)
        ended.kill()
        ended.wait()
        self.agent("moss")
        code, text = self.script("--yes")
        self.assertEqual(code, 0, text)
        self.assertIn("Moss 2", self.linked())

    def test_each_no(self):
        self.agent("rivet")
        base.put_program(self.bin / "systemctl", SYSTEMCTL)
        code, text = self.person("", "n", "n", **DESKTOP)
        self.assertEqual(code, 0, text)
        self.assertEqual((self.linked(), self.unit.exists(), (self.home / "systemctl.log").exists()), ([], False, False))
        self.assertIsNone(LINK.search(text))
        self.assertIn("parlor-room serve", text)
        self.assertNotIn(wizard.WORDS["one_waits"], text)

    def test_yes_asks_nothing_and_an_agent_gets_no_link(self):
        for name, run in (("an agent with a terminal", lambda: self.person(words=["--yes"], **DESKTOP, **{base.AGENT_VARIABLE: "1"})),
                          ("no terminal", lambda: self.script("--yes", **DESKTOP))):
            with self.subTest(name):
                self.new_home()
                self.agent("rivet")
                code, text = run()
                self.assertEqual((code, self.linked()), (0, ["Rivet"]), text)
                self.assertIsNone(LINK.search(text))
                self.assertIn("Run: parlor-room key", text)
                self.assertFalse((self.folder / "access" / "access.json").exists(), "a link was made")
        self.new_home()
        code, text = self.script()
        self.assertEqual((code, "setup --yes" in text, self.site.exists()), (1, True, False), text)

    def test_no_agent_and_more_than_eight(self):
        code, text = self.script("--yes")
        self.assertEqual(code, 0, text)
        self.assertIn("parlor-room start-agent claude", text)
        self.assertNotIn("press Allow", text)
        for number in range(9):
            self.agent(f"kite-{number}")
        code, text = self.script("--yes")
        self.assertEqual((code, len(self.linked())), (0, 8), text)
        self.assertIn(wizard.WORDS["wait"].format(count=8), text)
        self.assertIn(wizard.WORDS["more"].format(count=1), text)

    def test_a_home_too_long_for_the_member_socket(self):
        """Setup finishes in both homes, also when the server runs already. Only the long one has something to say."""
        for name, folder, missing in (("short", "home", False), ("long", "h" * join.MAX_SOCKET, True)):
            self.new_home(folder)
            self.agent("rivet")
            for run in ("first", "second"):
                with self.subTest(name, run=run):
                    code, text = self.script("--yes")
                    self.assertEqual((code, self.linked()), (0, ["Rivet"]), text)
                    place = self.folder / "access" / "rooms" / "agents.sock"
                    self.assertEqual(wizard.WORDS["no_door"].format(path=place) in text, missing, text)

    def test_a_run_goes_on_after_one_that_broke_off(self):
        self.agent("scout")
        for answers, site in (((), False), (("",), True), (("", ""), True)):
            with self.subTest(answered=len(answers)):
                code, text = self.person(*answers, **DESKTOP)
                self.assertEqual((code, self.site.exists(), self.linked()), (1, site, []), text)
                self.assertIn("parlor-room setup", text)
        before = self.site.read_bytes()
        # The server runs since the last time.
        code, text = self.person("", "", **DESKTOP)
        self.assertEqual((code, self.linked(), self.site.read_bytes()), (0, ["Scout"], before), text)
        self.assert_link_works(text)

    def test_a_site_of_before_stays_as_it_is(self):
        # The name that the scripts of before gave it, with a form of its own.
        path = self.folder / "config.json"
        (self.folder / "access").mkdir(mode=0o700, parents=True)
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            config = new_config(path, free.getsockname()[1], None)
        del config["sign_in"]
        path.write_text(json.dumps({**config, "site": {"name": "Workshop"}}, indent=7))
        before = path.read_bytes()
        code, text = self.person("", "", **DESKTOP)
        self.assertEqual((code, path.read_bytes(), self.site.exists()), (0, before, False), text)
        # The site of before has no name for a passkey: the link of before, and one sentence that says why.
        self.assertIn(f"127.0.0.1:{config['port']}/#key=", text)
        self.assertIn(NO_PASSKEY_NAME, text)

    def test_a_taken_port_and_a_full_range(self):
        held = contextlib.ExitStack()
        self.addCleanup(held.close)

        def hold(port):
            channel = held.enter_context(socket.socket())
            # A server of an earlier test can have left ended connections there.
            channel.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            with contextlib.suppress(OSError):  # Another program of this computer has it, which is as good.
                channel.bind(("127.0.0.1", port))
                channel.listen()

        hold(wizard.DEFAULT_PORT)
        code, text = self.person("", "n")
        self.assertEqual(code, 0, text)
        self.assertIn(self.config()["port"], range(wizard.DEFAULT_PORT + 1, wizard.LAST_PORT + 1))
        self.new_home()
        for port in range(wizard.DEFAULT_PORT + 1, wizard.LAST_PORT + 1):
            hold(port)
        code, text = self.person("")
        self.assertEqual((code, self.site.exists()), (1, False), text)
        self.assertIn("setup --yes --port", text)

    def test_an_unverified_listener_is_a_taken_port_and_no_running_room(self):
        """Setup reports no running room for a port whose listener it cannot verify; it says how to check it."""
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            port = free.getsockname()[1]
        held = contextlib.ExitStack()
        self.addCleanup(held.close)
        channel = held.enter_context(socket.socket())
        channel.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        channel.bind(("127.0.0.1", port))
        channel.listen()
        # A site whose clients do not reach the listener at the port, so the listener stays unverified.
        self.folder.mkdir(mode=0o700, parents=True)
        (self.folder / "access").mkdir(mode=0o700)
        config = new_config(self.site, port, None)
        del config["sign_in"]
        config["clients"] = ["10.0.0.0/8"]
        self.site.write_text(json.dumps(config))
        code, text = self.script("--yes")
        self.assertEqual(code, 1, text)
        self.assertIn(doctor.UNCHECKED_PORT.format(port=port), text)
        self.assertNotIn("Parlor Room runs at", text)

    def test_setup_and_doctor_recognize_the_site_outside_its_client_networks(self):
        for service in (False, True):
            with self.subTest(service=service):
                self.new_home()
                if service:
                    base.put_program(self.bin / "systemctl", SYSTEMCTL)
                self.folder.mkdir(mode=0o700, parents=True)
                (self.folder / "access").mkdir(mode=0o700)
                with socket.socket() as free:
                    free.bind(("127.0.0.1", 0))
                    config = new_config(self.site, free.getsockname()[1], None)
                del config["sign_in"]
                config["clients"] = ["10.0.0.0/8"]
                self.site.write_text(json.dumps(config))

                code, output = self.script("--yes")
                self.assertEqual(code, 0, output)
                Access(config["access_file"]).redeem(Access(config["access_file"]).issue())
                result = subprocess.run(base.command("doctor", self.site), cwd=self.home, capture_output=True,
                                        text=True, timeout=10)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_a_mixed_set_of_holders_is_not_a_running_room(self):
        """Setup takes a set that holds a verified and an unverified bind, or a free and an unverified one, as a held
        port: it explains how to check the port and reports no running room."""
        setup = wizard.Setup(SimpleNamespace(yes=True))
        setup.settings = SimpleNamespace(port=4321)
        for holders in ({doctor.FREE, doctor.UNVERIFIED}, {doctor.OURS, doctor.UNVERIFIED},
                        {doctor.OTHER, doctor.UNVERIFIED}):
            with self.subTest(holders=sorted(holders)), patch.object(setup, "holders", return_value=holders):
                with self.assertRaises(join.Stop) as stopped:
                    setup.start()
                self.assertEqual(str(stopped.exception), doctor.UNCHECKED_PORT.format(port=4321))

    def test_a_unit_that_runs_another_folder(self):
        """Before setup takes a running server for done, it compares the folder that each unit names with this
        checkout, and says the cure when the unit runs another folder or one that is gone. A unit that Parlor did not
        make stays as it is."""
        cases = (  # the name, which folder the units name, whether Parlor made them, whether each gets a line
            ("the same folder", "here", True, False),
            ("another folder that exists", "other", True, True),
            ("another folder that is gone", "gone", True, True),
            ("a unit that Parlor did not make", "other", False, False),
        )
        for name, which, ours, told in cases:
            with self.subTest(name):
                self.new_home()
                other = self.home / "another"
                other.mkdir(mode=0o700)
                place = {"here": CHECKOUT, "other": str(other), "gone": str(self.home / "gone")}[which]
                places = (self.unit, units.user_file())
                wrote = {path: unit(mark if ours else "# Another program.", place)
                         for path, mark in zip(places, doctor.UNIT_MARKS)}
                for path, text in wrote.items():
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(text)
                setup = wizard.Setup(SimpleNamespace(yes=True))
                setup.config, setup.settings = {"hosts": ["127.0.0.1"]}, SimpleNamespace(
                    port=8080, scheme="http", site=SimpleNamespace(sign_in=None))
                said = io.StringIO()
                with patch.object(setup, "serves", return_value=True), contextlib.redirect_stdout(said):
                    self.assertTrue(setup.start())
                *lines, last = said.getvalue().splitlines()
                self.assertIn("http://127.0.0.1", last)
                self.assertEqual(len(lines), 2 if told else 0, lines)
                for path, line in zip(places, lines):
                    for part in (str(path), place, "./parlor-room setup", "./parlor-room join"):
                        self.assertIn(part, line)
                # No systemctl answers here, so nothing is changed.
                self.assertEqual({path: path.read_text() for path in places}, wrote)

    def test_a_helper_that_still_runs_from_the_old_folder(self):
        """`join` can make the unit anew while the helper goes on as it began. Setup then names the restart, and not
        before the unit is right."""
        old, other_python = str(self.home / "old"), str(self.home / "python")
        cases = (  # the name, the folder of the unit, the folder and the Python of the helper, whether a unit keeps it,
                   # whether the restart is named
            ("all of this folder", CHECKOUT, CHECKOUT, sys.executable, True, False),
            ("the helper of the old folder", CHECKOUT, old, sys.executable, True, True),
            ("the helper of another Python", CHECKOUT, CHECKOUT, other_python, True, True),
            ("the unit is old too", old, old, sys.executable, True, False),
            ("no unit keeps the helper", CHECKOUT, old, sys.executable, False, False),
        )
        path = units.user_file()
        path.parent.mkdir(parents=True)
        setup = wizard.Setup(SimpleNamespace(yes=True))
        setup.settings = SimpleNamespace(port=8080)
        for name, made, folder, python, kept, told in cases:
            path.write_text(unit(doctor.UNIT_MARKS[1], made))
            said = io.StringIO()
            with (self.subTest(name), patch.object(setup, "serves", return_value=True),
                  patch.object(setup, "address", return_value="x"), patch.object(units, "is_enabled", return_value=kept),
                  patch.object(doctor.member_files, "records", return_value=[SimpleNamespace(id="claude-rivet")]),
                  patch.object(join, "helpers", return_value=[SimpleNamespace(pid=20, argv=(python,))]),
                  patch.object(doctor.find, "environment", return_value={"PYTHONPATH": folder}),
                  contextlib.redirect_stdout(said)):
                self.assertTrue(setup.start())
                restart = f"systemctl --user restart {units.instance('claude-rivet')}"
                self.assertEqual(restart in said.getvalue(), told, said.getvalue())

    def test_setup_renews_the_old_server_unit(self):
        for serving, status, restarted in ((True, 0, True), (True, 3, False), (False, 3, True)):
            with self.subTest(serving=serving, status=status):
                self.new_home()
                base.put_program(self.bin / "systemctl", "import os, sys\nopen(os.environ['HOME'] + '/calls', 'a')"
                                 f".write(sys.argv[2])\nsys.exit({status} if 'is-active' in sys.argv else 0)\n")
                self.unit.parent.mkdir(parents=True)
                old = self.home / "gone"
                self.unit.write_text(unit(wizard.MARK, old))
                setup = wizard.Setup(SimpleNamespace(yes=True))
                said = io.StringIO()
                with (patch.object(setup, "serves", side_effect=[serving, True]),
                      patch.object(setup, "holders", return_value={doctor.FREE}),
                      patch.object(setup, "address", return_value="x"), contextlib.redirect_stdout(said)):
                    self.assertTrue(setup.start())
                for folder in (str(old), CHECKOUT):
                    self.assertEqual(said.getvalue().count(folder), int(restarted), said.getvalue())
                self.assertEqual(doctor.unit_lines(), [])
                self.assertIs("restart" in (self.home / "calls").read_text(), restarted)

    def test_the_unit_after_a_failed_update(self):
        """A unit that cannot start is taken back: the text it had, and whether it started at the sign-in before, stay;
        a start that failed is ended, so the process in the background can take the port; and a taking back that
        itself fails is said."""
        old = "old text\n"
        # A start that runs long enough to show whether it was ended.
        text = wizard.service_text(["/bin/sleep", "60"], {"PYTHONPATH": "/nowhere"})
        cases = (  # the name, the unit before, whether it started at the sign-in before, the word that fails,
                   # the unit after, whether it starts at the sign-in after, whether the start still runs after,
                   # whether setup says the taking back failed
            ("a new unit, when the reload fails", None, False, "daemon-reload", None, False, False, False),
            ("a unit that starts at the sign-in, when the reload fails", old, True, "daemon-reload", old, True, False,
             False),
            ("a unit that stays off, when the reload fails", old, False, "daemon-reload", old, False, False, False),
            ("a new unit, when the enable fails", None, False, "enable", None, False, False, False),
            ("a unit that starts at the sign-in, when the enable fails", old, True, "enable", old, True, False, False),
            ("a unit that stays off, when the enable fails", old, False, "enable", old, False, False, False),
            ("a new unit, when the start fails", None, False, "restart", None, False, False, False),
            ("a unit that starts at the sign-in, when the start fails", old, True, "restart", old, True, False, False),
            ("a unit that stays off, when the start fails", old, False, "restart", old, False, False, False),
            ("the same text, when the start fails", text, False, "restart", text, False, False, False),
            ("an update that starts", old, False, None, text, True, True, False),
            ("a taking back that cannot end the start", old, True, "restart disable", old, True, True, True),
            ("a taking back that cannot start it again", old, True, "enable enable", old, False, False, True),
            ("a taking back whose last reload fails", None, False, "daemon-reload daemon-reload", None, False, False,
             True),
        )
        for name, before, was_enabled, failing, after, enabled, still, says in cases:
            with self.subTest(name):
                self.new_home()
                base.put_program(self.bin / "systemctl", SYSTEMCTL)
                if failing:
                    (self.home / "fails").write_text(failing)
                if before is not None:
                    self.unit.parent.mkdir(parents=True)
                    self.unit.write_text(before)
                link = self.home / ".config" / "systemd" / "user" / "default.target.wants" / "parlor-room.service"
                if was_enabled:
                    link.parent.mkdir(parents=True)
                    link.touch()
                pid = self.home / "started.pid"

                def running():
                    """Whether the start of the unit still runs, which would hold the port from the background
                    process. An ended process that init has not taken yet does not run."""
                    try:
                        state = Path(f"/proc/{int(pid.read_text())}/stat").read_text().rsplit(") ", 1)[1][0]
                    except (FileNotFoundError, ValueError, IndexError):
                        return False
                    return state != "Z"

                said = io.StringIO()
                with contextlib.redirect_stderr(said):
                    started = wizard.Setup.start_service(self.unit, text)
                self.assertIs(started, failing is None)
                self.assertEqual(self.unit.read_text() if self.unit.exists() else None, after)
                self.assertEqual(link.exists(), enabled)
                self.assertEqual(running(), still)
                # A taking back that cannot end the start, or cannot start the unit again, is said.
                if says:
                    self.assertIn(wizard.WORDS["rollback_failed"], said.getvalue())
                else:
                    self.assertEqual(said.getvalue(), "")
                words = failing.split() if failing else []
                # The log keeps every call, also the one that fails.
                expected = ["show-environment", "daemon-reload"]
                if "daemon-reload" not in words:
                    expected += ["enable parlor-room"]
                    if "enable" not in words:
                        expected += ["restart parlor-room"]
                if words:
                    expected += ["disable --now parlor-room"] + (["enable parlor-room"] if was_enabled else [])
                    expected += ["daemon-reload"]
                self.assertEqual((self.home / "systemctl.log").read_text().splitlines(), expected)
                if still:
                    os.kill(int(pid.read_text()), signal.SIGKILL)  # Else it outlives this test.

    def test_a_taking_back_that_cannot_write_the_text_back(self):
        """When the old text cannot be written back, the new text stays and setup says the taking back failed."""
        base.put_program(self.bin / "systemctl", SYSTEMCTL)
        (self.home / "fails").write_text("restart")
        self.unit.parent.mkdir(parents=True)
        self.unit.write_text("old text\n")
        text = wizard.service_text(["/bin/sleep", "60"], {"PYTHONPATH": "/nowhere"})
        real, calls = wizard.write_atomic, []

        def refuse_the_second(path, content, **kwargs):
            calls.append(path)
            if len(calls) == 2:
                raise OSError("the folder is read-only")
            return real(path, content, **kwargs)

        said = io.StringIO()
        with patch.object(wizard, "write_atomic", refuse_the_second), contextlib.redirect_stderr(said):
            self.assertFalse(wizard.Setup.start_service(self.unit, text))
        self.assertEqual(self.unit.read_text(), text)  # The old text could not come back.
        self.assertIn(wizard.WORDS["rollback_failed"], said.getvalue())

    def test_a_foreign_file_with_the_name_stays(self):
        target = self.names / "parlor-room"
        other = self.home / "other"
        for name, make in (("a file", lambda: target.write_text("mine")), ("a link", lambda: target.symlink_to(other))):
            with self.subTest(name):
                target.unlink(missing_ok=True)
                make()
                before = os.lstat(target)
                code, text = self.person("", "n")
                self.assertEqual(code, 0, text)
                self.assertEqual((os.lstat(target).st_ino, os.lstat(target).st_mtime_ns), (before.st_ino, before.st_mtime_ns))
                # What we name works all the same.
                self.assertIn(f"{self.folder / 'bin' / 'parlor-room'} serve", text)

    def test_the_user_service(self):
        # `failing` is the word of systemctl that fails, or None when every word succeeds.
        for name, there, failing, foreign, lingers in (
                ("there", True, None, False, "no"), ("there, and the account lingers", True, None, False, "yes"),
                ("missing", False, None, False, "no"), ("failing", True, "enable", False, "no"),
                ("failing at the start", True, "restart", False, "no"),
                ("a file of the person", True, None, True, "no")):
            with self.subTest(name):
                self.new_home()
                base.put_program(self.bin / "loginctl", f"print('Linger={lingers}')\n")
                if there:
                    base.put_program(self.bin / "systemctl", SYSTEMCTL)
                if failing:
                    (self.home / "fails").write_text(failing)
                if foreign:
                    self.unit.parent.mkdir(parents=True)
                    self.unit.write_text("mine")
                code, text = self.person("", "", **DESKTOP)
                self.assertEqual(code, 0, text)
                # The page runs in each case: when the service fails, the process in the background takes the port,
                # also when the failed start had begun and `disable --now` had to end it.
                self.assert_link_works(text)
                made = there and failing is None and not foreign
                self.assertEqual((self.unit.exists(), "systemctl --user disable" in text), (made or foreign, made))
                self.assertEqual("parlor-room serve" in text, not made)
                warns = made and lingers == "no"
                self.assertEqual("signs out of the last session" in text, warns)
                self.assertEqual("loginctl enable-linger" in text, warns)
                if foreign:
                    self.assertEqual(self.unit.read_text(), "mine")

    def test_a_shell_that_does_not_name_the_runtime_folder(self):
        """The user manager answers only where its folder is named, and setup names it when it is there."""
        runtime, isdir = f"/run/user/{os.geteuid()}", os.path.isdir
        base.put_program(self.bin / "systemctl",
                         f"import os, sys\nsys.exit(os.environ.get('XDG_RUNTIME_DIR') != {runtime!r})\n")
        self.assertNotIn("XDG_RUNTIME_DIR", os.environ)
        for there in (False, True):
            with (self.subTest(there=there),
                  patch.object(os.path, "isdir", lambda path: there if path == runtime else isdir(path))):
                self.assertIs(wizard.Setup.start_service(self.unit, "text"), there)
                self.assertIs(self.unit.exists(), there)

    def test_the_log_of_a_server_in_the_background(self):
        for name, before, kept in (("new", b"", True), ("small", b"old\n", True),
                                   ("too long", b"old\n" * (attend.MAX_LOG // 4 + 1), False)):
            with self.subTest(name):
                self.new_home()
                log = self.folder / "server.log"
                if before:
                    self.folder.mkdir(mode=0o700, parents=True)
                    log.write_bytes(before)
                code, text = self.script("--yes")
                self.assertEqual(code, 0, text)
                self.assertEqual(log.read_bytes().startswith(before), kept)
                self.assertLessEqual(log.stat().st_size, attend.MAX_LOG)
                if not before:
                    self.assertEqual(stat.S_IMODE(log.stat().st_mode), 0o600)

    def test_a_second_copy_leaves_the_service_and_the_name_alone(self):
        base.put_program(self.bin / "systemctl", SYSTEMCTL)
        second = self.home / "second"
        code, text = self.script("--yes", PARLOR_ROOM_HOME=str(second))
        self.assertEqual(code, 0, text)
        self.assertIn(f"parlor-room serve {second / 'site.json'}", text)
        self.assertTrue((second / "server.log").exists())
        for path in (self.unit, self.home / "systemctl.log", self.names / "parlor-room", self.site):
            self.assertFalse(path.exists(), path)

    def test_root_is_refused_before_anything_is_made(self):
        args = SimpleNamespace(**{**dict.fromkeys(wizard.OPTIONS), "yes": True})
        errors = io.StringIO()
        with patch.object(os, "geteuid", return_value=0), contextlib.redirect_stderr(errors):
            self.assertEqual(wizard.run(args), 1)
        self.assertIn(wizard.WORDS["root"], errors.getvalue())
        self.assertFalse((self.home / ".config").exists())

    def test_a_cure_gets_the_full_path_where_the_name_does_not_work(self):
        setup = wizard.Setup(SimpleNamespace(yes=True))
        setup.command = "/full/parlor-room"
        for words in ("passkeys off", "key", "serve"):
            with self.subTest(words):
                self.assertEqual(setup.named(f"Run: parlor-room {words}."), f"Run: /full/parlor-room {words}.")

    def test_the_lines_at_the_end(self):
        def answer(state):
            return {"answer": state, "write": False, "wake": False}

        for name, answers, expected in (
                ("none", [], []),
                ("no server", [("Rivet", None)], []),
                ("one", [("Rivet", answer("asks"))], [wizard.WORDS["one_waits"]]),
                ("each state", [("Rivet", answer("asks")), ("Moss", answer("not_now")), ("Kite", answer("taken_back")),
                                ("Scout", answer("asks")), ("Pebble", answer("allowed"))],
                 [say("join_not_now", name="Moss"), say("join_taken_back", name="Kite"), say("join_allowed", name="Pebble"),
                  wizard.WORDS["wait"].format(count=2)])):
            with self.subTest(name):
                self.assertEqual(wizard.end_lines(answers), expected)


if __name__ == "__main__":
    unittest.main()
