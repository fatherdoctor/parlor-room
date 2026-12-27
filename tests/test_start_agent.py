"""`parlor-room start-agent` with a real tmux server of the test, the real rooms service, and stand-ins for the programs of
the agents. A person sits at a pseudo terminal. Every name is invented, and only processes with the home folder of the test
are looked at.

This file is also the program of a command outside this process (`--run ...`).
"""

import contextlib
import fcntl
import io
import json
import os
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import test_onboard_join as join_tests

from parlor_room import registry
from parlor_room.first_setup import new_config
from parlor_room.main import main
from parlor_room.onboard import allow_api, attend, find, join, member_files, paths, person, start_agent, wizard
from parlor_room.onboard.words import say
from parlor_room.room import service, store
from parlor_room.routes import Request
from parlor_room.sessions import Settings
from passkey_keys import openssl_of_another, openssl_of_root


FILE = Path(__file__).resolve()
WAIT = 40
# Set: an agent runs the command.
AGENT_VARIABLE = "PARLOR_TEST_AGENT"
OWN_VARIABLES = (*join_tests.OWN_VARIABLES, AGENT_VARIABLE, "SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY", "DISPLAY",
                 "WAYLAND_DISPLAY")
# It keeps the record of its session as Claude Code does, and has no transcript before its first message.
CLAUDE = r'''
import json, os, sys, time
from pathlib import Path

if "--end" in sys.argv:
    sys.exit(1)
home = Path.home()
while "--late" in sys.argv and not (home / "answered").exists():
    time.sleep(0.05)
ticks = Path("/proc/self/stat").read_bytes().rsplit(b")", 1)[1].split()[19].decode()
folder = home / ".claude" / "sessions"
folder.mkdir(parents=True, exist_ok=True)
new = folder / f"{os.getpid()}.new"
new.write_text(json.dumps({"procStart": ticks, "sessionId": f"session-{os.getpid()}", "cwd": os.getcwd()}))
new.rename(folder / f"{os.getpid()}.json")
while True:
    time.sleep(1)
'''
# Its app-server only takes a connection and ends it.
CODEX = r'''
import json, os, socket, sys, time
from pathlib import Path

with open(Path.home() / "codex.log", "a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\n")
if sys.argv[1:] == ["app-server", "daemon", "start"]:
    if os.fork():
        sys.exit(0)
    os.setsid()
    for number in range(3):
        os.close(number)
    place = Path.home() / ".codex" / "app-server-control" / "app-server-control.sock"
    place.parent.mkdir(parents=True)
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(str(place))
        server.listen()
        while True:
            server.accept()[0].close()
while True:
    time.sleep(1)
'''


def put_program(path, text):
    path.write_text(f"#!{sys.executable}\n{text}")
    path.chmod(0o700)


def end_all():
    """End every process that has the home folder of the test."""
    def others():
        return [pid for pid in join_tests.own_processes("/proc") if pid != os.getpid()]

    deadline = time.monotonic() + WAIT
    while (running := others()) and time.monotonic() < deadline:
        for pid in running:
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)
        time.sleep(0.05)


def command(*words):
    return [sys.executable, "-B", str(FILE), "--run", *map(str, words)]


class Terminal:
    """A command at a pseudo terminal. `text` is all that it showed."""

    def __init__(self, words, cwd=None, **variables):
        self.main, side = os.openpty()
        fcntl.ioctl(side, termios.TIOCSWINSZ, struct.pack("4H", 40, 160, 0, 0))
        self.process = subprocess.Popen(words, stdin=side, stdout=side, stderr=side, cwd=cwd, start_new_session=True,
                                        env={**os.environ, "TERM": "xterm", **variables})
        os.close(side)
        self.text = ""
        self.reader = threading.Thread(target=self.read, daemon=True)
        self.reader.start()

    def read(self):
        while True:
            try:
                part = os.read(self.main, 4096)
            except OSError:  # The other side is closed and all is read.
                return
            if not part:
                return
            self.text += part.decode("utf-8", "replace")

    def send(self, text):
        os.write(self.main, text.encode())

    def end(self):
        code = self.process.wait(WAIT)
        self.reader.join(WAIT)
        os.close(self.main)
        return code


@unittest.skipUnless(shutil.which("tmux") and os.path.exists("/proc/self/stat") and hasattr(socket, "SO_PEERCRED")
                     and os.geteuid(), "requires non-root tmux, /proc and SO_PEERCRED")
class StartAgentTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="start-"))).resolve()
        self.home, self.bin, self.garden = self.root / "home", self.root / "bin", self.root / "home" / "garden"
        for folder in (self.home, self.bin, self.garden):
            folder.mkdir(mode=0o700)
        put_program(self.bin / "claude", CLAUDE)
        put_program(self.bin / "codex", CODEX)
        environ = {key: value for key, value in os.environ.items() if key not in OWN_VARIABLES}
        environ.update(HOME=str(self.home), TMUX_TMPDIR=str(self.root), SHELL="/bin/sh", PYTHONPATH=str(FILE.parents[1]),
                       PYTHONDONTWRITEBYTECODE="1", PATH=f"{self.bin}:{os.environ['PATH']}")
        self.enterContext(patch.dict(os.environ, environ, clear=True))
        self.enterContext(join_tests.prepared())
        self.enterContext(patch.object(registry, "SCAN_SECONDS", 0))
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.addCleanup(end_all)

        path = paths.site_file()
        (path.parent / "access").mkdir(mode=0o700, parents=True)
        self.links = paths.link_folder()
        self.links.mkdir(mode=0o700)
        config = {**new_config(path, 8447, None), "registrations": [wizard.own_grant()]}
        path.write_text(json.dumps(config))
        path.chmod(0o600)
        self.addCleanup(store.configure, ())
        self.settings = Settings(config)
        self.enterContext(service.running(self.settings))

    # The person, the tmux server and the page.

    def until(self, look, what):
        deadline = time.monotonic() + WAIT
        while not (found := look()):
            self.assertLess(time.monotonic(), deadline, what)
            time.sleep(0.02)
        return found

    def person(self, *words, cwd=None, **variables):
        terminal = Terminal(command("start-agent", *words), cwd or self.garden, **variables)
        self.addCleanup(terminal.process.kill)
        return terminal

    def quiet(self, *words, cwd=None, **variables):
        """Run it with no terminal, as a script does. `(exit code, the lines, the errors)`."""
        done = subprocess.run(command("start-agent", *words), cwd=cwd or self.garden, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=WAIT, env={**os.environ, **variables})
        return done.returncode, done.stdout.splitlines(), done.stderr

    def tmux(self, *words):
        return subprocess.run(["tmux", *words], capture_output=True, text=True, timeout=10).stdout.splitlines()

    def clients(self):
        return self.tmux("list-clients", "-F", "#{session_name}")

    def panes(self):
        return self.tmux("list-panes", "-a", "-F", "#{session_name} #{window_name}")

    def leave(self, terminal):
        self.until(self.clients, "the agent was not opened")
        self.tmux("detach-client", "-s", self.clients()[0])
        self.assertEqual(terminal.end(), 0, terminal.text)

    def tap(self, identifier="claude-garden"):
        tap = self.settings.powers.look().taps.get(identifier)
        return None if tap is None else (tap.state, tap.write, tap.wake)

    def allow(self):
        fields = {"agent": "claude-garden", "handle": "garden", "write": True, "wake": True}
        answer = allow_api.ROUTES["POST", "/api/agents/allow"].handler(
            Request(self.settings, {}, fields, SimpleNamespace(allowed=lambda: True)))
        self.assertEqual(answer.code, 200, answer.data)

    # The tests.

    def test_the_first_call_the_second_and_a_new_start(self):
        first = self.person("claude")
        self.until(lambda: start_agent.WORDS["enter"] in first.text, "no question for Enter")
        # The card is there before Enter and before any message, and nothing was opened yet.
        self.assertEqual((self.tap(), self.clients()), (("asks", False, False), []))
        self.assertEqual(list(self.home.rglob("*.jsonl")), [])
        for key in ("inside", "leave", "waits"):
            self.assertIn(start_agent.WORDS[key], first.text)
        agent, = find.agents()
        self.assertTrue(agent.has_command, "the agent finds our command")
        first.send("\n")
        self.leave(first)

        second = self.person("claude")
        self.leave(second)
        self.assertNotIn(start_agent.WORDS["enter"], second.text)
        self.assertEqual(([found.pid for found in find.agents()], len(self.panes())), ([agent.pid], 1))

        self.allow()
        os.kill(agent.pid, signal.SIGKILL)
        self.until(lambda: not find.agents(), "the agent did not end")
        code, lines, err = self.quiet("claude")
        self.assertEqual((code, lines[-1]), (0, say("join_allowed", name="Garden")), err)
        self.assertEqual(lines[-4], start_agent.WORDS["inside"])
        self.assertEqual((self.tap(), len(member_files.records())), (("allowed", True, True), 1))

    def test_after_leave_start_agent_and_setup_ask_anew(self):
        def new_start():
            os.kill(find.agents()[0].pid, signal.SIGKILL)
            self.until(lambda: not find.agents(), "the agent did not end")
            start()

        def start():
            code, lines, err = self.quiet("claude")
            self.assertEqual((code, lines[-1:]), (0, [start_agent.WORDS["waits"]]), err)

        def setup():
            record, = wizard.Setup(SimpleNamespace(yes=True)).link_agents()
            self.assertEqual(record.name, "Garden")

        start()
        # The new start comes last: it can get another ID than the agent that left.
        for name, link in (("start-agent, it still runs", start), ("setup", setup), ("start-agent, a new start", new_start)):
            with self.subTest(name):
                self.allow()
                self.assertEqual(self.tap(), ("allowed", True, True))
                done = subprocess.run(command("leave", "garden"), cwd=self.garden, stdin=subprocess.DEVNULL,
                                      capture_output=True, text=True, timeout=WAIT)
                self.assertEqual((done.returncode, list(self.links.iterdir())), (0, []), done.stderr)
                with contextlib.redirect_stdout(io.StringIO()):
                    link()
                linked, = self.links.glob("*.json")
                self.assertEqual(self.tap(linked.stem), ("asks", False, False))

    def test_an_agent_that_asks_first_is_linked_after_its_questions(self):
        terminal = self.person("claude", "--", "--late")
        self.until(lambda: start_agent.WORDS["enter"] in terminal.text, "no question for Enter")
        self.assertIn(start_agent.WORDS["first"], terminal.text)
        self.assertIsNone(self.tap())
        terminal.send("\n")
        self.until(self.clients, "the agent was not opened")
        (self.home / "answered").touch()
        self.until(self.tap, "the agent was not linked")
        self.leave(terminal)

    def test_a_second_call_goes_on_looking_while_it_still_asks(self):
        first = self.person("claude", "--", "--late")
        self.until(lambda: start_agent.WORDS["enter"] in first.text, "no question for Enter")
        first.send("\x04")
        self.assertEqual(first.end(), 0, first.text)
        second = self.person("claude")
        self.until(self.clients, "the agent was not opened")
        (self.home / "answered").touch()
        self.until(self.tap, "the agent was not linked")
        self.leave(second)
        self.assertIn(start_agent.WORDS["first"], second.text)

    def test_under_an_agent_it_opens_nothing_and_gives_no_power(self):
        terminal = self.person("claude", **{AGENT_VARIABLE: "1"})
        self.assertEqual(terminal.end(), 0, terminal.text)
        self.assertEqual((self.tap(), self.clients(), len(self.panes())), (("asks", False, False), [], 1))

    def test_inside_a_tmux_it_opens_a_window(self):
        terminal = Terminal(["tmux", "-f", "/dev/null", "new-session", "-s", "hold", *command("start-agent", "claude")],
                            self.garden)
        self.addCleanup(terminal.process.kill)
        self.until(lambda: any("Press Enter" in line for line in self.tmux("capture-pane", "-p", "-t", "hold:0")),
                   "no question for Enter")
        self.assertEqual(sorted(row.split()[0] for row in self.panes()), ["hold", "hold"])
        self.assertEqual(self.tap(), ("asks", False, False))
        terminal.send("\n")
        self.until(lambda: self.panes() == ["hold claude-garden"], "the first window did not end")
        self.assertEqual(self.clients(), ["hold"])

    def test_where_it_stops(self):
        alone = str(self.root / "alone")
        os.mkdir(alone)
        shutil.copy(self.bin / "claude", alone)
        put_program(Path(alone, "apt-get"), "")
        for name, words, variables, expected in (
                ("no tmux", ("claude",), {"PATH": alone}, "sudo apt install tmux"),
                ("no program", ("agy",), {"PATH": f"{alone}:{os.path.dirname(shutil.which('tmux'))}"}, "start-agent agy"),
                ("it ends at once", ("claude", "--", "--end"), {}, "start-agent claude")):
            if name == "no program" and shutil.which("agy", path=variables["PATH"]):
                continue
            with self.subTest(name):
                code, lines, err = self.quiet(*words, **variables)
                self.assertEqual((code, lines, len(err.splitlines())), (1, [], 1), err)
                self.assertIn(expected, err)
                self.assertEqual((self.panes(), list(self.links.iterdir())), ([], []))

    def test_codex_runs_in_the_shared_app_server(self):
        for folder in ("garden", "moss"):
            (self.home / folder).mkdir(exist_ok=True)
            code, lines, err = self.quiet("codex", "--", "--search", cwd=self.home / folder)
            self.assertEqual((code, len(lines)), (0, 4), err)
        calls = [json.loads(line) for line in (self.home / "codex.log").read_text().splitlines()]
        place = self.home / ".codex" / "app-server-control" / "app-server-control.sock"
        self.assertEqual(calls, [["app-server", "daemon", "start"],
                                 *(["--remote", f"unix://{place}", "--cd", str(self.home / folder), "--search"]
                                   for folder in ("garden", "moss"))])


@unittest.skipUnless(os.path.exists("/proc/self/stat") and hasattr(socket, "SO_PEERCRED"),
                     "requires /proc and SO_PEERCRED")
class AppServerTests(unittest.TestCase):
    def test_a_server_that_answers_is_reused_and_one_that_comes_late_stops_the_start(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="start-"))).resolve()
        environ = {key: value for key, value in os.environ.items() if key not in OWN_VARIABLES}
        self.enterContext(patch.dict(os.environ, {**environ, "HOME": str(root)}, clear=True))
        place = start_agent.codex_socket()
        place.parent.mkdir(parents=True)
        server = self.enterContext(socket.socket(socket.AF_UNIX))
        server.bind(str(place))
        server.listen(16)
        self.enterContext(patch.object(attend, "END_WAIT_SECONDS", 0.2))
        launch = self.enterContext(patch.object(start_agent.subprocess, "run"))

        start_agent.start_app_server()
        # The first check found nothing, and the socket answers since.
        with patch.object(join, "listens", return_value=False), self.assertRaises(join.Stop):
            start_agent.start_app_server()
        launch.assert_not_called()


def run_as_program(words):
    under = bool(os.environ.get(AGENT_VARIABLE))
    # `setup` tries the system `openssl` in this process, where no patch of the test itself reaches.
    with (openssl_of_another(), openssl_of_root(), join_tests.prepared(),
          patch.object(join, "under_agent", return_value=under), patch.object(person, "agent_above", return_value=under)):
        main(words)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--run"]:
        run_as_program(sys.argv[2:])
    else:
        unittest.main()
