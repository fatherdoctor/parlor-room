"""The first install through the CLI and the HTTP requests made by the page."""

import contextlib
import http.client
import http.cookiejar
import io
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
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room.access import COOKIE
from parlor_room.main import main
from parlor_room.onboard import find, join, person, wizard
from parlor_room.onboard.words import say
from parlor_room.passkey_verify import ES256
from parlor_room.room import service, store
from parlor_room.server import Server
from parlor_room.site_config import DEFAULT_OPENSSL, DISPLAY_CHOICES, openssl_is_fit
from passkey_fakes import Authenticator
from passkey_keys import generate_key, openssl_of_another, openssl_of_root, sign
from passkey_site import OPTIONS, REGISTER, SIGN_IN, encode_touch, raw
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
# When a step counts as stalled. Every step ends with its event, so only a failure waits this long. It is longer than the
# longest wait of the product in one step: `setup` gives its server 20 seconds to start.
STEP_SECONDS = 40
TEST_PROCESS = "PARLOR_TEST_PROCESS"
TEST_LISTENER = "PARLOR_TEST_LISTENER"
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


def new_setup():
    """`setup --yes` with no other option, in the home folder of the environment."""
    return wizard.Setup(SimpleNamespace(yes=True, name=None, time_zone=None, port=None, access_file=None,
                                        **dict.fromkeys(DISPLAY_CHOICES)))


def own_port(test):
    """Reserve a loopback port before setup and keep it bound across the restart."""
    holder = test.enterContext(socket.socket())
    holder.bind(("127.0.0.1", 0))
    return holder


def use_port(holder):
    """Give the wizard the reserved port without probing it with another bind."""
    port = holder.getsockname()[1]
    return patch.object(wizard.Setup, "free_port", return_value=port)


def use_listener(holder):
    """Let the real HTTP server listen on a duplicate of the already bound socket."""
    def bind(server):
        if server.server_address != holder.getsockname():
            raise AssertionError("The server did not ask for the reserved address")
        server.socket.close()
        server.socket = holder.dup()
        server.server_name, server.server_port = server.server_address

    return patch.object(Server, "server_bind", bind)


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
                result = subprocess.run(command, capture_output=True, text=True, timeout=STEP_SECONDS)
                self.assertTrue(result.returncode == 0 or (
                    command[0] == "git" and result.returncode == 129 and "usage: git" in result.stdout),
                    result.stdout + result.stderr)

    @unittest.skipUnless(hasattr(socket, "SO_PEERCRED") and os.geteuid(), "requires a normal account and SO_PEERCRED")
    def test_setup_waits_only_for_a_socket_that_the_home_can_hold(self):
        """The rooms of the site start in both homes. In the long one they open no member socket, and `Setup.serves`, for
        which `setup` waits before its third question, finds the server without it. In the short one it waits for the
        socket: before the rooms run, an answer at the port is not enough."""
        self.addCleanup(store.configure, ())
        for name, folder, before in (("short", "home", False), ("long", "h" * join.MAX_SOCKET, True)):
            with (self.subTest(name), tempfile.TemporaryDirectory(prefix="first-", dir="/tmp") as root,
                  contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO())):
                home = Path(root).resolve() / folder
                home.mkdir(mode=0o700)
                # Nothing here opens the port, so another program may hold it.
                with (patch.dict(os.environ, {"HOME": str(home), "PATH": os.environ["PATH"]}, clear=True),
                      patch.object(wizard, "is_free", return_value=True)):
                    setup = new_setup()
                    setup.make_site()
                    # The port is said to answer as ours, so only the socket is left to decide.
                    with patch.object(setup, "holders", return_value={wizard.doctor.OURS}):
                        self.assertIs(setup.serves(), before)
                        with service.running(setup.settings):
                            self.assertIs(setup.serves(), True)

    @unittest.skipUnless(hasattr(socket, "SO_PEERCRED") and os.geteuid(), "requires a normal account and SO_PEERCRED")
    def test_another_site_on_the_port_answers_401_to_our_browser(self):
        """Why the story needs a port of its own. Two copies of `setup` that look while no server listens choose the
        same port. When the other server is there first, as in the moment of our restart, ours cannot start, and the
        other one answers 401 to the browser that is signed in here."""
        self.addCleanup(store.configure, ())
        for name, count, status in (("both sites on one port", 1, 401), ("each site on a port of its own", 2, 200)):
            holders = [own_port(self) for _ in range(count)]
            with (self.subTest(name), tempfile.TemporaryDirectory(prefix="first-", dir="/tmp") as root,
                  patch.dict(os.environ, {"HOME": root, "PATH": os.environ["PATH"]}, clear=True),
                  contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()),
                  contextlib.ExitStack() as running):
                sites = []
                for folder, holder in (("other", holders[0]), ("ours", holders[-1])):
                    home = Path(root).resolve() / folder
                    home.mkdir(mode=0o700)
                    os.environ["HOME"] = str(home)
                    with use_port(holder):
                        setup = new_setup()
                        setup.make_site()
                    sites.append(setup.settings)
                other, ours = sites
                cookie = ours.access.redeem(ours.access.issue())
                running.enter_context(service.running(ours))
                # Even before the first listen, the reservation excludes a competing server.
                with self.assertRaises(OSError), Server(other):
                    pass
                with use_listener(holders[0]):
                    server = running.enter_context(Server(other))
                if count == 1:
                    with self.assertRaises(OSError), Server(ours):
                        pass
                else:
                    with use_listener(holders[-1]):
                        server = running.enter_context(Server(ours))
                with contextlib.closing(http.client.HTTPConnection("127.0.0.1", ours.port, timeout=STEP_SECONDS)) as browser:
                    browser.request("GET", "/api/sessions", headers={"Cookie": f"{COOKIE}={cookie}"})
                    server.handle_request()
                    self.assertEqual(browser.getresponse().status, status)

    @unittest.skipUnless(shutil.which("tmux") and hasattr(socket, "SO_PEERCRED")
                         and Path("/proc/self/stat").exists() and os.geteuid(), "requires non-root Linux and tmux")
    def test_first_install(self):
        # Not below the checkout or TMPDIR: a Unix socket takes a path of 107 bytes, and the site has sockets in this
        # home. With a longer path the site has no member socket, and the messages and rooms of this story need it
        # (`test_setup_waits_only_for_a_socket_that_the_home_can_hold`).
        work = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="first-", dir="/tmp"))).resolve()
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
        environment = {key: value for key, value in os.environ.items() if key not in OWN_VARIABLES}
        environment.update(HOME=str(self.home), PATH=str(programs), SHELL=str(shell), TMUX_TMPDIR=str(work),
                           DISPLAY=":0", PYTHONDONTWRITEBYTECODE="1",
                           PYTHONPATH=str(ROOT), **{TEST_PROCESS: str(os.getpid())})
        # No other server of this computer comes to our port, neither before `setup` starts ours nor while it restarts
        # (`test_another_site_on_the_port_answers_401_to_our_browser`).
        self.listener = own_port(self)
        environment[TEST_LISTENER] = str(self.listener.fileno())
        self.enterContext(patch.dict(os.environ, environment, clear=True))
        self.addCleanup(end_all)
        folders = {name: self.home / name.lower() for name in ("Rivet", "Moss", "Kite")}
        for folder in folders.values():
            folder.mkdir()
        self.directions, self.touched = Directions(), []
        self.directions.see((ROOT / "README.md").read_text())
        plain = self.terminal(["claude"], folders["Rivet"])
        self.until(lambda: "Ready" in plain.text, "plain terminal")
        plain.send("Hello\r")
        project = self.home / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(folders["Rivet"]))
        transcript = project / "rivet.jsonl"
        self.until(lambda: transcript.exists() and transcript.read_bytes().endswith(b"\n"), "Rivet's first turn")
        # An agent session of the same account that is not of this test: `setup` must not ask about it. With a fourth
        # question the story would stop at "setup completion".
        other = work / "other"
        other.mkdir()
        stranger = self.terminal(["claude"], other, HOME=str(other))
        self.until(lambda: "Ready" in stranger.text, "the session that is not of this test")

        setup = self.terminal(self.directions.command("./parlor-room setup"), ROOT)
        seen = 0

        def ended():
            """What setup printed, without the sign-in link, when it has ended."""
            if setup.process.poll() is None:
                return None
            setup.reader.join(STEP_SECONDS)
            return re.sub(r"http://\S+", "<browser address>", setup.text)

        def question():
            output = ended()
            self.assertIsNone(output, f"setup ended before its question: {output}")
            return re.search(r"\[[^\r\n]+\]:? $", setup.text[seen:])

        for _ in range(3):
            self.until(question, "setup question")
            seen = len(setup.text)
            setup.send("\n")
        safe_output = self.until(ended, "setup completion")
        self.assertEqual(setup.process.returncode, 0, safe_output)
        self.directions.see(setup.text)
        serve = next(words for words in self.directions.commands if words.endswith("parlor-room serve"))
        start = next(words for words in self.directions.commands if words.endswith("parlor-room start-agent claude"))
        link = re.search(r"http://parlor\.localhost:\d+/#[^\s]+", setup.text)
        self.assertIsNotNone(link, "setup did not print a sign-in link")
        address = urllib.parse.urlsplit(link.group())
        self.origin = f"{address.scheme}://{address.netloc}"
        # The name is this computer's: connect to the loopback address and send the name as `Host`, as a browser does.
        self.base, self.host, self.passkey = f"http://127.0.0.1:{address.port}", address.netloc, None
        self.browser = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                                   urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.request("/")
        self.request("/api/agents", status=401)
        # Only where the system has no `openssl`, setup prints the session link, and the story has no passkey.
        (word, value), = urllib.parse.parse_qsl(address.fragment)
        self.assertEqual(word == "passkey", openssl_is_fit(DEFAULT_OPENSSL), "setup printed the other kind of link")
        if word == "passkey":
            self.make_passkey(value, address.hostname)
        else:
            self.request("/api/enroll", {ENROLL_FIELD: value})
        site = self.home / ".config/parlor-room/site.json"
        original = site.read_bytes()

        rivet = self.until(lambda: self.agent("Rivet"), "Rivet's request")
        self.assertEqual((rivet["state"], rivet["can_write"], rivet["can_wake"]), ("asks", False, False))
        self.allow(rivet, writable=False)
        self.assertTrue(self.snapshot(rivet["id"], lambda shown: shown["events"], "Rivet's conversation")["events"])

        moss = self.start(start, folders["Moss"], "Moss")
        self.allow(moss)
        # Before the gate of the agent answered, the page can send nothing, and the generation still changes.
        empty = self.snapshot(moss["id"], lambda shown: shown["send"], "Moss's open terminal")
        self.assertFalse(empty["events"])
        self.request("/api/send", {"session": moss["id"], "generation": empty["generation"],
                                  "text": "Hello from Parlor Room. Answer with one sentence.",
                                  "id": secrets.token_hex(16)})
        self.snapshot(moss["id"], lambda shown: any(event["role"] == "assistant" for event in shown["events"]),
                      "first answer")

        kite = self.start(start, folders["Kite"], "Kite")
        self.change_agent("not-now", kite, "not_now")
        self.directions.see((ROOT / "docs/linking-agents.md").read_text())
        join_terminal = self.terminal(self.directions.command("parlor-room join"), folders["Kite"])
        choice = self.until(lambda: re.search(r"(?m)^(\d+)\. Kite:", join_terminal.text), "choose Kite")
        join_terminal.send(choice[1] + "\n")
        self.until(lambda: say("rules_question") in join_terminal.text, "the question about the instructions")
        join_terminal.send("\n")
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
        # Wait for the old server to stop serving before starting its replacement on the same listener.
        self.until(lambda: find.read_process(Path(f"/proc/{pid}"), pid) is None, "server stopped")
        with socket.socket() as competitor:
            competitor.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            with self.assertRaises(OSError):
                competitor.bind(self.listener.getsockname())
        self.terminal(self.directions.command(serve), ROOT)
        self.until(self.server_ready, "server restarted")
        self.assertEqual(self.agent("Moss")["state"], "allowed")
        self.assertEqual(self.replies(history, expected), expected)
        self.assertEqual(site.read_bytes(), original, "the site configuration changed during the story")
        if self.passkey:
            # Each of the four Allows asked for its own touch.
            self.assertEqual(self.touched.count("/api/agents/allow"), 4)

    def terminal(self, command, folder, **variables):
        if command[2:3] == [str(Path(__file__).resolve())] and command[3] in ("setup", "serve"):
            spawn = partial(subprocess.Popen, pass_fds=(self.listener.fileno(),))
            with patch.object(subprocess, "Popen", spawn):
                terminal = Terminal(command, folder, **variables)
        else:
            terminal = Terminal(command, folder, **variables)

        def cleanup():
            if terminal.process.poll() is None:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(terminal.process.pid, signal.SIGKILL)
            terminal.end()

        self.addCleanup(cleanup)
        return terminal

    def until(self, look, step):
        deadline = time.monotonic() + STEP_SECONDS
        while time.monotonic() < deadline:
            if result := look():
                return result
            time.sleep(0.05)
        self.fail(f"First install stalled at {step}")

    def make_passkey(self, link, name):
        """The page "Make a passkey" with the link of setup: the passkey, and at once its proof."""
        private, public = generate_key(ES256)
        offer = self.request(OPTIONS, {"key": link})["publicKey"]
        device = Authenticator(partial(sign, private), account=raw(offer["user"]["id"]).decode(),
                               key={1: 2, 3: ES256, -1: 1, -2: public["x"], -3: public["y"]})
        made = device.registration(raw(offer["challenge"]), self.origin, name)
        proof = self.request(REGISTER, {"key": link, "credential": made})["publicKey"]
        answer = device.assertion(raw(proof["challenge"]), self.origin, name)
        self.request(SIGN_IN, {"key": link, "credential": answer})
        self.passkey = partial(device.assertion, origin=self.origin, rp_id=name)

    def request(self, path, body=None, status=200, ready=None, touch=None):
        """The answer to one request; of a stream the first snapshot that is `ready`, or None when it ended before.
        An act that asks for a touch gets it, and goes once more."""
        headers = {"Host": self.host, "Origin": self.origin, "Content-Type": "application/json"}
        if touch:
            headers["Parlor-Touch"] = touch
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(self.base + path, data, headers)
        try:
            # The server itself waits 2 seconds for a snapshot and longer for the receipt of a message.
            response = self.browser.open(request, timeout=STEP_SECONDS)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            if response.status == 401 != status and self.passkey and not touch:
                asked = json.load(response)
                self.assertEqual(asked["error"], "touch_needed", f"Unexpected response to {path}")
                proof = encode_touch(self.passkey(raw(asked["publicKey"]["challenge"])))
                self.touched.append(path)
                return self.request(path, body, status, ready, proof)
            self.assertEqual(response.status, status, f"Unexpected response to {path}")
            if path == "/":
                return None
            if path.startswith("/api/events?"):
                for line in response:
                    # A heartbeat and the end of a stream have an empty object.
                    if line.startswith(b"data: ") and (shown := json.loads(line[6:])) and ready(shown):
                        return shown
                return None
            return json.load(response)

    def snapshot(self, identifier, ready, step):
        """Wait in one stream, as the page does. A new stream for each look would soon be refused: the server allows
        an account three, and sees only after some seconds that one was closed."""
        path = "/api/events?" + urllib.parse.urlencode({"session": identifier})
        return self.until(lambda: self.request(path, ready=ready), step)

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
        return subprocess.check_output(["tmux", *words], text=True, timeout=STEP_SECONDS)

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
            return os.fsencode(Path(__file__).resolve()) in args and b"serve" in args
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
    # `setup` tries the system `openssl`, and `serve` checks each passkey with it, both in a process of their own.
    with (openssl_of_another(), openssl_of_root(),
          patch.object(find, "read_processes", own_processes),
          patch.object(person, "agent_above", agent_in_test),
          patch.object(join, "agent_above", agent_in_test)):
        if sys.argv[1] in ("setup", "serve"):
            with socket.socket(fileno=int(os.environ[TEST_LISTENER])) as holder:
                os.set_inheritable(holder.fileno(), False)
                if sys.argv[1] == "serve":
                    with use_listener(holder):
                        main(sys.argv[1:])
                else:
                    spawn = subprocess.Popen

                    def start_with_listener(words, **options):
                        # Setup launches serve in the background. Only serve gets a copy of the reservation.
                        if words[3:6] == ["-m", "parlor_room", "serve"]:
                            words = [sys.executable, "-B", __file__, *words[5:]]
                            options["pass_fds"] = (holder.fileno(),)
                            options["env"][TEST_PROCESS] = os.environ[TEST_PROCESS]
                            options["env"][TEST_LISTENER] = os.environ[TEST_LISTENER]
                        return spawn(words, **options)

                    with use_port(holder), patch.object(wizard.subprocess, "Popen", start_with_listener):
                        main(sys.argv[1:])
        else:
            main(sys.argv[1:])
