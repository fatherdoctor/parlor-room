"""The first install through the CLI and the HTTP requests made by the page."""

import contextlib
import http.client
import http.cookiejar
import json
import os
import re
import secrets
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from unittest.mock import patch

from parlor_room.access import COOKIE
from parlor_room.first_setup import new_config
from parlor_room.main import main
from parlor_room.onboard import find, join, person, wizard
from parlor_room.server import Server
from parlor_room.sessions import Settings

# The helpers import each other by their bare names, also when this file is loaded as `tests.test_first_install`.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_onboard_join import own_processes
from test_room_live import AGENT, ROOT
from test_start_agent import OWN_VARIABLES, Terminal, end_all, put_program

# Reuse the tmux composer and room reply behavior. Give each folder a conversation that
# survives a restart, and let the first turn create its transcript.
CLAUDE = r'''
import json, os, re, sys
from pathlib import Path

home, work = Path.home(), Path.cwd()
record = home / ".claude" / "sessions" / f"{os.getpid()}.json"
record.parent.mkdir(parents=True, exist_ok=True)
with record.with_suffix(".new").open("w") as out:
    ticks = Path("/proc/self/stat").read_bytes().rsplit(b")", 1)[1].split()[19].decode()
    json.dump({"procStart": ticks, "sessionId": work.name, "cwd": str(work)}, out)
record.with_suffix(".new").rename(record)
transcript = home / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(work)) / f"{work.name}.jsonl"
transcript.parent.mkdir(parents=True, exist_ok=True)
sys.argv = ["claude", str(transcript), "/nonexistent", "parlor-room", "member"]
''' + AGENT

ENROLL_FIELD = "key"
TEST_PROCESS = "PARLOR_TEST_PROCESS"
TEST_PORT = "PARLOR_TEST_PORT"
# Python loads this at its start from the PYTHONPATH of the test. Setup starts the server as a process of its own, so no
# patch of this file reaches it. It lets our two servers, and no other one, share the port that `own_port` holds.
SHARE_PORT = '''
import sys
if "serve" in sys.orig_argv:
    import os
    from http.server import HTTPServer
    from parlor_room.server import Handler

    HTTPServer.allow_reuse_port = True
    Handler.version_string = lambda self: f"Parlor Room test process {os.getpid()}"
'''
COMMAND = re.compile(r"(?<![\w./-])(?:[\w./~-]*/)?parlor-room [a-z][a-z-]*(?: claude)?\b")
PAGES = ("README.md", "docs/first-ten-minutes.md", "docs/setup-and-recovery.md",
         "docs/linking-agents.md", "docs/security-model.md")


class Directions:
    """Only run a command when the public pages or an earlier response gave it."""

    def __init__(self):
        self.commands = set()

    def see(self, text):
        self.commands.update(COMMAND.findall(text))

    def command(self, words):
        if words not in self.commands:
            raise AssertionError(f"No earlier instruction named {words}")
        name, *args = shlex.split(words)
        if name != "./parlor-room" and not shutil.which(name):
            raise AssertionError(f"The printed command is unavailable: {name}")
        return [sys.executable, "-B", str(Path(__file__).resolve()), *args]


class FirstInstallTests(unittest.TestCase):
    def test_missing_direction_stops_the_story(self):
        directions = Directions()
        directions.see("Run: parlor-room start-agent claude")
        for command in ("parlor-room serve", "parlor-room doctor", "edit site.json"):
            with self.subTest(command=command), self.assertRaises(AssertionError):
                directions.command(command)

    def test_documented_commands_have_help(self):
        commands = {shlex.split(words)[1] for page in PAGES
                    for words in COMMAND.findall((ROOT / page).read_text())}
        # The clone and checkout instructions also use shell and Git commands.
        git = set(re.findall(r"`git (\w+)|^git (\w+)", (ROOT / PAGES[0]).read_text() +
                             (ROOT / "docs/setup-and-recovery.md").read_text(), re.MULTILINE))
        checks = [[str(ROOT / "parlor-room"), verb, "--help"] for verb in sorted(commands)]
        checks += [["git", first or second, "-h"] for first, second in sorted(git)]
        checks.append(["sh", "-c", 'command -v cd'])
        for command in checks:
            with self.subTest(command=command):
                result = subprocess.run(command, capture_output=True, text=True, timeout=3)
                self.assertTrue(result.returncode == 0 or (
                    command[0] == "git" and result.returncode == 129 and "usage: git" in result.stdout),
                    result.stdout + result.stderr)

    @unittest.skipUnless(sys.platform == "linux", "the rules for a shared port are those of Linux")
    def test_no_other_server_takes_the_port_during_a_restart(self):
        """A second site on the same port can return 401 for the first site's cookie.

        The first site keeps the sign-in across a restart. Holding the port excludes ordinary servers.
        """
        root, port = Path(self.enterContext(tempfile.TemporaryDirectory())), self.own_port()
        sharing = type("Sharing", (Server,), {"allow_reuse_port": True})

        def site(name):
            settings = Settings(new_config(root / name / "site.json", port, None))
            settings.access.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            return settings

        def status_of(settings):
            with sharing(settings) as server:
                threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
                try:
                    with contextlib.closing(http.client.HTTPConnection("127.0.0.1", port, timeout=5)) as connection:
                        connection.request("GET", "/api/sessions", headers={"Cookie": cookie})
                        response = connection.getresponse()
                        response.read()
                        return response.status
                finally:
                    server.shutdown()

        access = site("ours").access
        cookie = f"{COOKIE}={access.redeem(access.issue())}"
        # The other site shares the held port here so we can reproduce the likely cause of the reported 401.
        for step, name, status in (("before the stop", "ours", 200), ("another site while ours is down", "other", 401),
                                   ("after the restart", "ours", 200)):
            with self.subTest(step):
                with self.assertRaises(OSError):
                    Server(site("other")).server_close()
                self.assertEqual(status_of(site(name)), status)

    @unittest.skipUnless(shutil.which("tmux") and hasattr(socket, "SO_PEERCRED")
                         and Path("/proc/self/stat").exists() and os.geteuid(), "requires non-root Linux and tmux")
    def test_first_install(self):
        self.deadline = time.monotonic() + 48
        work = Path(self.enterContext(tempfile.TemporaryDirectory(prefix=".first-", dir=ROOT)))
        self.home = work / "home"
        programs = self.home / "bin"
        programs.mkdir(mode=0o700, parents=True)
        for program in ("tmux", "python3", "dirname", "env"):
            (programs / program).symlink_to(shutil.which(program))
        # The login shell check uses the test PATH, without reading the host's profile.
        shell = programs / "shell"
        shell.write_text(f"#!/bin/sh\nprintf '%s\\n' {shlex.quote(str(programs / 'parlor-room'))}\n")
        shell.chmod(0o700)
        put_program(programs / "claude", CLAUDE)
        port = self.own_port()
        at_start = work / "at-start"
        at_start.mkdir()
        (at_start / "sitecustomize.py").write_text(SHARE_PORT)
        environment = {key: value for key, value in os.environ.items() if key not in OWN_VARIABLES}
        environment.update({TEST_PORT: str(port)})
        environment.update(HOME=str(self.home), PATH=str(programs), SHELL=str(shell), TMUX_TMPDIR=str(work),
                           DISPLAY=":0", PYTHONDONTWRITEBYTECODE="1",
                           PYTHONPATH=f"{ROOT}:{at_start}", **{TEST_PROCESS: str(os.getpid())})
        self.enterContext(patch.dict(os.environ, environment, clear=True))
        self.addCleanup(end_all)
        folders = {name: self.home / name.lower() for name in ("Rivet", "Moss", "Kite")}
        for folder in folders.values():
            folder.mkdir()
        self.directions = Directions()
        self.directions.see((ROOT / "README.md").read_text())
        plain = self.terminal(["claude"], folders["Rivet"])
        self.until(lambda: "Ready" in plain.text, "plain terminal")
        plain.send("Hello\r")

        setup = self.terminal(self.directions.command("./parlor-room setup"), ROOT)
        seen = 0
        for _ in range(3):
            self.until(lambda: re.search(r"\[[^\r\n]+\]:? $", setup.text[seen:]), "setup question")
            seen = len(setup.text)
            setup.send("\n")
        self.until(lambda: setup.process.poll() is not None, "setup completion")
        setup.reader.join(2)
        safe_output = re.sub(r"http://\S+", "<browser address>", setup.text)
        self.assertEqual(setup.process.returncode, 0, safe_output)
        self.directions.see(setup.text)
        serve = next(words for words in self.directions.commands if words.endswith("parlor-room serve"))
        start = next(words for words in self.directions.commands if words.endswith("parlor-room start-agent claude"))
        link = re.search(r"http://127\.0\.0\.1:\d+/#[^\s]+", setup.text)
        self.assertIsNotNone(link, "setup did not print a sign-in link")
        address = urllib.parse.urlsplit(link.group())
        self.assertEqual(address.port, port)
        self.origin = f"{address.scheme}://{address.netloc}"
        self.browser = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                                   urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.request("/")
        self.request("/api/agents", status=401)
        self.request("/api/enroll", {ENROLL_FIELD: dict(urllib.parse.parse_qsl(address.fragment))[ENROLL_FIELD]})
        site = self.home / ".config/parlor-room/site.json"
        original = site.read_bytes()

        rivet = self.agent("Rivet")
        self.assertEqual((rivet["state"], rivet["can_write"], rivet["can_wake"]), ("asks", False, False))
        self.allow(rivet, writable=False)
        self.assertTrue(self.snapshot(rivet["id"])["events"])

        moss = self.start(start, folders["Moss"], "Moss")
        self.allow(moss)
        empty = self.snapshot(moss["id"])
        self.assertFalse(empty["events"])
        self.request("/api/send", {"session": moss["id"], "generation": empty["generation"],
                                  "text": "Hello from Parlor Room. Answer with one sentence.",
                                  "id": secrets.token_hex(16)})
        self.until(lambda: any(event["role"] == "assistant" for event in self.snapshot(moss["id"])["events"]),
                   "first answer")

        kite = self.start(start, folders["Kite"], "Kite")
        self.change_agent("not-now", kite, "not_now")
        self.directions.see((ROOT / "docs/linking-agents.md").read_text())
        join_terminal = self.terminal(self.directions.command("parlor-room join"), folders["Kite"])
        choice = self.until(lambda: re.search(r"(?m)^(\d+)\. Kite:", join_terminal.text), "choose Kite")
        join_terminal.send(choice[1] + "\n")
        self.until(lambda: join_terminal.process.poll() is not None, "join completion")
        self.assertEqual(join_terminal.process.returncode, 0)
        self.assertEqual(self.agent("Kite")["state"], "not_now")
        self.allow(kite)
        self.change_agent("take-back", kite, "taken_back")
        self.allow(kite)

        room = self.request("/api/rooms", {"label": "Scout", "agents": [moss["id"], kite["id"]]}, status=201)
        self.assertEqual(room["label"], "Scout")
        place = {"room": room["id"]}
        history = f'/api/room/history?room={room["id"]}&before=999999'
        self.request("/api/room/send", {**place, "text": "@everyone What do you work on?",
                                        "client_msg_id": secrets.token_hex(16)})
        expected = sorted([moss["id"], kite["id"]])
        self.until(lambda: self.replies(history, expected) == expected, "two room answers")

        member = {**place, "member": kite["id"]}
        renamed = self.request("/api/room/profile", {**member, "name": "Juniper", "look": None, "face": None})
        self.assertEqual(renamed["profile"]["name"], "Juniper")
        for action in ("remove", "add"):
            self.request(f"/api/room/{action}", member)
            current, = self.request("/api/rooms")["rooms"]
            self.assertEqual(kite["id"] in current["agents"], action == "add")

        self.tmux("kill-session", "-t", self.pane_session(folders["Moss"]))
        self.until(lambda: not self.agent("Moss")["running"], "agent stopped")
        self.assertEqual(self.start(start, folders["Moss"], "Moss")["state"], "allowed")

        pid, = [pid for pid in own_processes("/proc") if self.is_server(pid)]
        os.kill(pid, signal.SIGTERM)
        self.until(lambda: not self.is_server(pid), "server stopped")
        self.terminal(self.directions.command(serve), ROOT)
        self.until(self.server_ready, "server restarted")
        self.assertEqual(self.agent("Moss")["state"], "allowed")
        self.assertEqual(self.replies(history, expected), expected)
        self.assertEqual(site.read_bytes(), original, "the site configuration changed during the story")

    def own_port(self):
        """A port that stays ours while the server is down. Setup takes the first free one of a few fixed ports, so the
        setup of another test that runs beside this one could take ours during the restart, and its server would answer
        our cookie with 401. A socket that is bound and does not listen keeps the port. It has no SO_REUSEADDR, so a
        server that sets only that, as `Server` does, is refused, also when it names this port. SO_REUSEPORT on both
        sides lets our own server in (`SHARE_PORT`); no product code and no other test sets it."""
        held = self.enterContext(socket.socket())
        held.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        held.bind(("127.0.0.1", 0))
        return held.getsockname()[1]

    def terminal(self, command, folder):
        terminal = Terminal(command, folder)

        def cleanup():
            if terminal.process.poll() is None:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(terminal.process.pid, signal.SIGKILL)
            terminal.end()

        self.addCleanup(cleanup)
        return terminal

    def until(self, look, step):
        while time.monotonic() < self.deadline:
            if result := look():
                return result
            time.sleep(0.05)
        self.fail(f"First install stalled at {step}")

    def request(self, path, body=None, status=200):
        headers = {"Origin": self.origin, "Content-Type": "application/json"}
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(self.origin + path, data, headers)
        try:
            response = self.browser.open(request, timeout=2)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            server = response.headers.get("Server", "unidentified server")
            self.assertEqual(response.status, status, f"Unexpected response to {path} from {server}")
            if path == "/":
                return None
            if path.startswith("/api/events?"):
                for line in response:
                    if line.startswith(b"data: "):
                        return json.loads(line[6:])
                self.fail("The session stream did not provide a snapshot")
            return json.load(response)

    def snapshot(self, identifier):
        return self.request("/api/events?" + urllib.parse.urlencode({"session": identifier}))

    def agent(self, label):
        return next((row for row in self.request("/api/agents")["agents"] if row["label"] == label), None)

    def change_agent(self, action, row, state, **fields):
        changed = self.request(f"/api/agents/{action}", {"agent": row["id"], **fields})["agent"]
        self.assertEqual(changed["state"], state)
        return changed

    def allow(self, row, writable=True):
        changed = self.change_agent("allow", row, "allowed", handle=row["handle"], write=writable, wake=writable)
        self.assertEqual((changed["write"], changed["wake"]), (writable, writable))

    def start(self, words, folder, label):
        terminal = self.terminal(self.directions.command(words), folder)
        self.until(lambda: "Press Enter" in terminal.text, f"open {label} in tmux")
        terminal.send("\n")
        self.until(lambda: "Ready" in terminal.text, f"{label}'s terminal")
        terminal.send("\x02d")
        self.until(lambda: terminal.process.poll() is not None, f"detach {label}")
        self.assertEqual(terminal.process.returncode, 0)
        self.directions.see(terminal.text)
        return self.until(lambda: (row := self.agent(label)) and row["running"] and row, f"{label}'s request")

    def tmux(self, *words):
        return subprocess.check_output(["tmux", *words], text=True, timeout=3)

    def pane_session(self, folder):
        return next(line.split(" ", 1)[0] for line in self.tmux(
            "list-panes", "-a", "-F", "#{session_id} #{pane_current_path}").splitlines()
                    if line.split(" ", 1)[1] == str(folder))

    def replies(self, history, agents):
        return sorted(row["sender_id"] for row in self.request(history)["messages"] if row["sender_id"] in agents)

    @staticmethod
    def is_server(pid):
        with contextlib.suppress(FileNotFoundError, ProcessLookupError):
            args = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
            return b"parlor_room" in args and b"serve" in args
        return False

    def server_ready(self):
        with contextlib.suppress(urllib.error.URLError, ConnectionResetError, TimeoutError):
            return self.request("/api/agents")


def agent_in_test(pid, commands=person.AGENT_COMMANDS):
    """Stop the ancestor walk at the simulated person's process, below the test runner."""
    while pid > 1 and pid != int(os.environ[TEST_PROCESS]):
        try:
            pid, comm, argv = person.read_process("/proc", pid)
        except (OSError, ValueError, IndexError):
            return False
        if person.is_agent(comm, argv, commands):
            return True
    return False


if __name__ == "__main__":
    own = int(os.environ[TEST_PORT])
    # The test holds the port for our server, so the look of setup, which would find it taken, is answered here.
    with (patch.multiple(wizard, DEFAULT_PORT=own, LAST_PORT=own, is_free=lambda port: port == own),
          patch.object(find, "read_processes", own_processes),
          patch.object(person, "agent_above", agent_in_test),
          patch.object(join, "agent_above", agent_in_test)):
        main(sys.argv[1:])
