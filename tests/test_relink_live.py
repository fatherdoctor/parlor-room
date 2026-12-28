"""A session that starts again is found again, with the real programs (docs/designs/relink-after-a-restart.md, section 11).

The house is the one of test_room_live.py: a tmux server and a page server of the test. `parlor-room join` starts the real
helper, and only the agents are invented. A unit of the account would outlive the test, so the small parent keeps each
helper here, also on a computer with a user manager. This file is also the program of each command (`--run ...`), with
short times and with a look at the processes of the test's own home folder alone.
"""

import contextlib
import io
import json
import os
import re
import secrets
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from collections import Counter
from http.client import HTTPConnection
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import test_room_live as live  # First: it skips where a socket does not name its owner.
import fcntl  # After it: a system without this module skips there.
from parlor_room import link_health, registry, terminal_owner
from parlor_room.access import COOKIE, Access
from parlor_room.first_setup import new_config
from parlor_room.link_health import RECONNECTING, SENTENCES
from parlor_room.main import main
from parlor_room.onboard import attend, find, join, member_files, paths, units
from parlor_room.room import endpoint, pipeline, wake_ledger, wake_stamp
from test_codex_adapter import THREAD, ScriptedWebSocket
from test_codex_reconnect import LISTENER
from test_onboard_attend import OWN_VARIABLES, needs_host

CONNECTED, UID = "Connected", os.geteuid()
PREFIX, LOCK = "relink-", "house.lock"
LOOKS = {"LOOK_SECONDS": 0.5, "AWAY_LOOK_SECONDS": 0.2}
TAG = "@parlor_room_owner"
# It draws a composer, keeps the record of its session as Claude Code does, and answers a wake with the real member
# command. Each piece of input goes into the log with its process, also one that no Enter follows.
AGENT = r'''
import datetime, json, os, re, subprocess, sys, tty
from pathlib import Path

session, transcript, log, started, *member = sys.argv[1:]
ticks = Path("/proc/self/stat").read_text().rsplit(")", 1)[1].split()[19]
draft = ""

def draw():
    rows = ["-" * 20, "> " + draft, "-" * 20, "Ready", ""]
    out = "\x1b[2J" + "".join("\x1b[%d;1H%s" % (index + 1, row) for index, row in enumerate(rows))
    os.write(1, (out + "\x1b[2;%dH" % (3 + len(draft))).encode())

def put(path, value):
    path.with_suffix(".new").write_text(json.dumps(value))
    path.with_suffix(".new").rename(path)

def record(role, text):
    row = {"sessionId": session, "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(), "type": role}
    with open(transcript, "a") as out:
        out.write(json.dumps({**row, "message": {"role": role, "content": text}}) + "\n")

notes = Path.home() / ".claude" / "sessions"
notes.mkdir(parents=True, exist_ok=True)
put(notes / f"{os.getpid()}.json", {"pid": os.getpid(), "procStart": ticks, "sessionId": session, "cwd": os.getcwd()})
tty.setraw(0)
draw()
put(Path(started), {"pid": os.getpid(), "start_ticks": int(ticks)})
while typed := os.read(0, 4096).decode("utf-8", "replace"):
    with open(log, "a") as out:
        out.write(json.dumps([os.getpid(), typed]) + "\n")
    for char in typed:
        if char == "\r":
            line, draft = draft, ""
            record("user", line)
            draw()
            if "member read" in line:
                feed = subprocess.run([*member, "read"], capture_output=True, text=True, timeout=20).stdout
                for trigger, room in re.findall(r'member post ([0-9a-f]{32}) --room (\S+?)"', feed):
                    subprocess.run([*member, "post", trigger, "--room", room], input="Read and done.", text=True,
                                   timeout=20, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                record("assistant", "Done.")
        elif char.isprintable():
            draft += char
    draw()
'''


def command(*words):
    return [sys.executable, "-B", "-m", Path(__file__).stem, "--run", *words]


def prepared():
    """What a command of the test does not take from the computer."""
    real = find.read_processes

    def own(proc):
        return {pid: process for pid, process in real(proc).items()
                if (find.environment(proc, pid) or {}).get("HOME") == os.environ["HOME"]}

    return (patch.multiple(units, kind=lambda _: units.NO_MANAGER,
                           parent_command=lambda identifier: command("unit", identifier, "--keep")),
            patch.multiple(join, helper_command=lambda identifier: command("attend", identifier), under_agent=lambda: False),
            patch.object(find, "read_processes", own))


class Scripted(ScriptedWebSocket):
    """The scripted app-server of Codex. The test writes the state of its thread into a file."""

    status = property(lambda self: (Path.home() / "thread-state").read_text(), lambda self, _: None)

    def __init__(self, path, owner_uid=None):
        super().__init__(path)


def run(words):
    for each in (*prepared(), patch.multiple(terminal_owner, LOST_SECONDS=6, **LOOKS), patch.multiple(attend, **LOOKS),
                 patch.object(units, "RESTART_SECONDS", 0.2), patch.object(link_health, "POLL_SECONDS", 0.2),
                 patch.object(registry, "SCAN_SECONDS", 0.2), patch.object(wake_stamp, "FLOOR", 1),
                 patch.object(wake_ledger, "FLOOR", 1),
                 # The test asks more often in a minute than the page lets a person ask.
                 patch.object(pipeline, "HUMAN_POST_WINDOW", 1),
                 patch("parlor_room.codex_adapter.UnixWebSocket", Scripted)):
        each.start()

    def end_with_the_test():
        # A helper has a session of its own, so no signal comes to it when the test is killed.
        while (maker := live.recorded_process(Path.home().parent)) and live.running(*maker):
            time.sleep(1)
        os._exit(1)

    threading.Thread(target=end_with_the_test, daemon=True).start()
    main(words)


# The folder of a house. `live.remove_left_houses` deletes each folder with its own prefix whose noted process number does
# not run. A copy of the tests with a process table of its own and the same temporary folder sees no process of the
# others, so it deleted the folder of a house in use, and that test ended with a FileNotFoundError for `serve.log`. The
# houses of this file have another prefix, and a lock that every copy can see. The kernel gives it back at the end of
# the test, also after a kill.
def hold(folder):
    """Mark the house as in use until the descriptor is closed. The lock file gets its name when it is locked already."""
    descriptor = os.open(folder / f".{LOCK}", os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    os.rename(folder / f".{LOCK}", folder / LOCK)
    return descriptor


def remove_left_houses():
    """End the tmux server and delete the folder of each house of this file whose test was killed."""
    for folder in Path(tempfile.gettempdir()).glob(f"{PREFIX}*"):
        try:
            info = folder.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != UID:
                continue
            descriptor = os.open(folder / LOCK, os.O_RDWR | os.O_NOFOLLOW)
        except OSError:
            continue  # It has no lock yet, or it is gone.
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            live.tmux(folder, "kill-server", check=False)
        except (OSError, subprocess.TimeoutExpired):
            continue  # Its test lives, or its tmux server does not answer: the next house tries again.
        else:
            shutil.rmtree(folder, ignore_errors=True)
        finally:
            os.close(descriptor)


def house_folder(test):
    """A new folder for the house of this test, in use until the test ends, with its home folder."""
    folder = Path(test.enterContext(tempfile.TemporaryDirectory(prefix=PREFIX, ignore_cleanup_errors=True))).resolve()
    test.addCleanup(os.close, hold(folder))
    (folder / "home").mkdir(mode=0o700)
    return folder


class Relinked(live.House):
    """The house with linked agents. An agent has the name of its folder, of its tmux session and of its handle."""

    def __init__(self, folder):
        # Only the houses of this file are cleared here, by their lock.
        with patch.object(live, "remove_left_houses", remove_left_houses):
            super().__init__(folder)

    def open(self, *names):
        self.write("agent.py", AGENT)
        self.process, self.asked, path, links = {}, Counter(), paths.site_file(), paths.link_folder()
        links.mkdir(mode=0o700, parents=True)
        path.parent.chmod(0o700)
        (path.parent / "access").mkdir(mode=0o700)
        config = new_config(path, self.port, None)
        config["registrations"] = [{"uid": UID, "dir": str(links), "providers": ["claude", "codex"],
                                    "roots": [str(Path.home())], "max_sessions": 8, "send": True}]
        path.write_text(json.dumps(config))
        path.chmod(0o600)
        access = Access(config["access_file"])
        self.cookie = access.redeem(access.issue())
        self.program("serve", *command("serve")[3:])
        self.step = "the page answers"
        self.until(lambda: self.http("GET", "/api/agents")[0] == 200, "the server does not answer")
        for name in names:
            self.start(name)
            self.join(name)
            self.allow(f"claude-{name}")
        if names:
            agents = [f"claude-{name}" for name in names]
            self.step = "the page makes the room"
            status, room = self.http("POST", "/api/rooms", {"label": "Garden", "agents": agents})
            if status != 201:
                raise AssertionError(f"{status} {room}\n{self.witness()}")
            self.room = room["id"]

    def close(self):
        for record in member_files.records():
            join.end_running(record.id)
        super().close()

    # What a failure of a wait names. `House.until` says the step and the logs of the programs of this test; the helper
    # of an agent is none of them, and a row that says nothing is not a reason. So each failure also holds the step
    # that waits now, the text of every row of the chat list, and the state of every helper of this house.

    step = ""  # the step of the test that waits now
    # How long each wait of the house may take. A test that drives a wait to its failure makes these short.
    SHOWS_SECONDS, ASK_SECONDS = 40, 60

    def statuses(self):
        """The status of each row of the chat list, in the words of the page."""
        found = self.http("GET", "/api/sessions?summary=1")[1].get("sessions", [])
        return [f"{row.get('id')}: {(row.get('summary') or {}).get('status')}" for row in found]

    def kept(self, record):
        """What keeps the helper of one agent: how many of its parent and of its helpers run, whether each socket of
        its helper takes a connection, and the last lines of its log. A helper that runs takes a connection and writes
        a record of it (`claude_terminal.ClaudeHandler`), so the log is read first: the witness prints the log as it
        was before it looked, and not the lines its own probes made."""
        session, told = record.read("session.json"), record.read("helper.json")
        wake = told.get("wake") if isinstance(told.get("wake"), dict) else {}
        try:
            held = (record.folder / "helper.log").read_text(encoding="utf-8", errors="replace")[-300:].strip()
        except OSError:
            held = ""
        sockets = {name: join.listens(path) for name, path in
                   (("gate", session.get("gate_socket")), ("read", session.get("read_socket")),
                    ("wake", wake.get("wake_socket"))) if isinstance(path, str)}
        return (f"parent {len(join.parents(record.id))}, helper {len(join.helpers(record.id))}, sockets {sockets}, "
                f"log {held or 'none'}")

    def helpers_kept(self):
        """One line for each helper of this house. A record that cannot be read costs its own line, and none of the
        others with it."""
        found = []
        for record in member_files.records():
            try:
                found.append(f"{record.id}: {self.kept(record)}")
            except Exception as error:
                found.append(f"{record.id}: none ({type(error).__name__})")
        return found

    def witness(self):
        """The step, every row and the state of every helper, for the text of a failure. It raises nothing: the
        witness is more to read, and a failure never becomes another one."""
        lines = [f"step: {self.step or 'the test names no step'}"]
        if not self.folder.is_dir():
            lines.append("the folder of the house is gone")
        for what, found in (("row", self.statuses), ("helper", self.helpers_kept)):
            try:
                lines += [f"{what}: {line}" for line in found()] or [f"{what}: none"]
            except Exception as error:
                lines.append(f"{what}: none ({type(error).__name__})")
        return "\n".join(lines)

    def until(self, look, what, seconds=None):
        """`House.until`, and a failure also names the step, the rows and the helpers. The default is looked up at each
        call, so a test can make every wait of the house short."""
        try:
            return super().until(look, what, live.WAIT if seconds is None else seconds)
        except AssertionError as failure:
            raise AssertionError(f"{failure}\n{self.witness()}") from None

    @contextlib.contextmanager
    def named(self):
        """Every other error inside gets the witness too: a tmux command or a `join` that took too long, a process that
        was gone before its kill, and a file that is not there. It stays a failure, whatever it was."""
        try:
            yield
        except Exception as failure:
            if f"step: {self.step}" in str(failure):
                raise  # It has its witness.
            raise AssertionError(f"{type(failure).__name__}: {failure}\n{self.witness()}") from failure

    def start(self, name, program="claude", session=None, second=False):
        """The agent in its pane, in a second pane, or in a new tmux session when it has none."""
        self.step = f"{name} starts again"
        work, session, started = Path.home() / name, session or f"session-{name}", self.folder / f"{name}.json"
        work.mkdir(exist_ok=True)
        started.unlink(missing_ok=True)
        transcript = Path.home() / ".claude/projects" / re.sub(r"[^A-Za-z0-9]", "-", str(work)) / f"{session}.jsonl"
        transcript.parent.mkdir(parents=True, exist_ok=True)
        if not transcript.exists():
            first = {"type": "system", "sessionId": session, "timestamp": "2020-01-01T00:00:00Z"}
            transcript.write_text(json.dumps(first) + "\n")
        link = self.folder / program  # The link gives the interpreter the name of a command.
        if not link.is_symlink():
            link.symlink_to(os.path.realpath(sys.executable))
        words = shlex.join(map(str, [link, "-B", self.folder / "agent.py", session, transcript, self.folder / f"{name}.typed",
                                     started, sys.executable, "-B", "-m", "parlor_room", "member"]))
        if second:
            self.tmux("split-window", "-d", "-h", "-t", name, "-c", str(work), words)
        elif self.tmux("list-panes", "-t", name, check=False):
            self.tmux("respawn-pane", "-k", "-t", name, "-c", str(work), words)
        else:
            self.tmux("new-session", "-d", "-s", name, "-x", "100", "-y", "12", "-c", str(work), words)
            self.tmux("set-window-option", "-t", name, "remain-on-exit", "on")
        self.until(started.exists, f"{name} did not start")
        self.process[name] = json.loads(started.read_text())

    def kill(self, name):
        self.step = f"{name} ends"
        os.kill(self.process[name]["pid"], signal.SIGKILL)
        self.until(lambda: not live.running(*self.process[name].values()), f"{name} did not end")

    def end_tmux(self):
        """End the tmux server. A new session that comes while it still ends would fail with it."""
        self.step = "the tmux server ends"
        pid = int(self.tmux("display-message", "-p", "#{pid}"))
        self.tmux("kill-server")
        self.until(lambda: member_files.read_stat(pid) is None, "the tmux server did not end")

    def join(self, name):
        self.step = f"join {name}"
        done = subprocess.run(command("join", name), cwd=live.ROOT, stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, timeout=60)
        if done.returncode:
            raise AssertionError(f"{done.stdout + done.stderr}\n{self.witness()}")

    def allow(self, identifier):
        self.step = f"the page allows {identifier}"
        body = {"agent": identifier, "handle": identifier.split("-")[1], "write": True, "wake": True}
        self.until(lambda: self.http("POST", "/api/agents/allow", body)[0] == 200, f"{identifier} was not allowed")

    def shows(self, identifier, words):
        """Wait until the row of the chat list says this."""
        self.step = f"the row of {identifier} says {words}"

        def look():
            rows = self.http("GET", "/api/sessions?summary=1")[1].get("sessions", [])
            return any(row["id"] == identifier and words in row["summary"]["status"] for row in rows)
        self.until(look, f"the row of {identifier} does not say: {words}", self.SHOWS_SECONDS)

    def files(self, name):
        folder = member_files.agents_folder() / f"claude-{name}"
        return [*(member_files.read_private(folder / file) for file in ("session.json", "member.json")),
                json.loads((paths.link_folder() / f"claude-{name}.json").read_text())]

    def back(self, name):
        """The three files name the process of now, with no trial left, and the row is as before."""
        self.step = f"claude-{name} comes back"
        self.until(lambda: all(file["owner_process"] == self.process[name] and "trial" not in file for file in self.files(name)),
                   f"the files of {name} do not name its new process")
        self.shows(f"claude-{name}", CONNECTED)

    def ask(self, *names):
        """One ask in the room: its wake reaches the process of now, and each agent answers it once."""
        self.step = f"the room reaches {' and '.join(names)}"
        text = " ".join([*(f"@{name}" for name in names), secrets.token_hex(16)])
        status, answer = self.http("POST", "/api/room/send",
                                   {"room": self.room, "text": text, "client_msg_id": secrets.token_hex(16)})
        if status != 200:
            raise AssertionError(f"{status} {answer}\n{self.witness()}")
        for name in names:
            self.asked[name] += 1
            self.until(lambda name=name: self.answers(name) == self.asked[name], f"{name} did not answer once",
                       self.ASK_SECONDS)
            if not self.typed(name, "member read").get(self.process[name]["pid"]):
                # The state of the helper is what says why: whether its sockets took a connection, and its log.
                raise AssertionError(f"the wake did not reach the new process of {name}\n{self.witness()}")

    def answers(self, name):
        rows = self.http("GET", f"/api/room/history?room={self.room}&before=999999")[1].get("messages", [])
        return sum(row["sender_id"] == f"claude-{name}" for row in rows)

    def typed(self, name, text):
        """How often each process of this agent got the text."""
        log, got = self.folder / f"{name}.typed", {}
        for pid, piece in map(json.loads, log.read_text().splitlines() if log.exists() else ()):
            got[pid] = got.get(pid, "") + piece
        return {pid: whole.count(text) for pid, whole in got.items()}

    def view(self, name, before=None):
        """The view that a send must name, when it is another one than `before`."""
        self.step = f"the page has a new view of {name}"

        def look():
            connection = HTTPConnection("127.0.0.1", self.port, timeout=live.WAIT)
            with contextlib.closing(connection), contextlib.suppress(OSError):
                connection.request("GET", f"/api/events?session=claude-{name}", headers={"Cookie": f"{COOKIE}={self.cookie}"})
                with connection.getresponse() as answer:
                    row = next((line for line in answer if line.startswith(b"data: ")), b"data: {}")
                found = json.loads(row[6:])
                return found.get("send") and found["generation"] != before and found["generation"]
        return self.until(look, f"the page has no new view of {name}")

    def send(self, name, view, value):
        return self.http("POST", "/api/send", {"session": f"claude-{name}", "text": value, "generation": view,
                                               "id": secrets.token_hex(16)})[0]


@needs_host
class RelinkLiveTests(unittest.TestCase):
    def setUp(self):
        folder = house_folder(self)
        environ = {key: value for key, value in os.environ.items() if key not in OWN_VARIABLES}
        environ.update(HOME=str(folder / "home"), TMUX_TMPDIR=str(folder), SHELL="/bin/sh", PYTHONDONTWRITEBYTECODE="1",
                       PYTHONPATH=os.pathsep.join((str(live.ROOT), str(live.ROOT / "tests"))))
        self.enterContext(patch.dict(os.environ, environ, clear=True))
        for each in prepared():
            self.enterContext(each)
        self.house = Relinked(folder)
        self.addCleanup(self.house.close)

    def test_each_restart_comes_back_and_the_room_reaches_the_agent(self):
        house, everyone = self.house, ("rivet", "moss", "kite")
        with house.named():
            house.open(*everyone)
        for what, names in (*((f"{name} alone", (name,)) for name in everyone), ("two together", everyone[:2]),
                            ("all", everyone), ("the tmux server", everyone), ("one helper alone", everyone[:1])):
            with self.subTest(what), house.named():
                parents = []
                if what == "one helper alone":
                    # Its parent is held until the page saw the gap, which is shorter than a look on a fast computer.
                    # No step is named here: the wait that can fail is the one below, and it names its own.
                    parents, helpers = join.parents("claude-rivet"), join.helpers("claude-rivet")
                    for processes, word in ((parents, signal.SIGSTOP), (helpers, signal.SIGKILL)):
                        for process in processes:
                            os.kill(process.pid, word)
                elif what == "the tmux server":
                    house.end_tmux()
                else:
                    for name in names:
                        house.kill(name)
                for name in names:
                    house.shows(f"claude-{name}", RECONNECTING)
                for process in parents:
                    os.kill(process.pid, signal.SIGCONT)
                for name in names if not parents else ():
                    house.start(name)
                for name in names:
                    house.back(name)
                house.ask(*names)

    def test_a_process_that_is_not_the_session_is_refused(self):
        house = self.house
        house.open("rivet")
        # How the agent starts again, and the word of the helper.
        for what, how, word in (("another program under the name", {"program": "other"}, "none"),
                                ("a second pane that fits", {}, "two"),
                                ("another conversation", {"session": "session-other"}, "other_conversation"),
                                ("another tmux server at the path", {}, "none")):
            with self.subTest(what):
                view, before, value = house.view("rivet"), house.files("rivet"), secrets.token_hex(16)
                helpers = join.helpers("claude-rivet")
                # The helper is held, so it does not see a half of the change.
                for process in helpers:
                    os.kill(process.pid, signal.SIGSTOP)
                if "server" in what:
                    house.end_tmux()
                else:
                    house.kill("rivet")
                house.start("rivet", **how)
                if word == "two":
                    house.start("rivet", second=True)
                if "server" in what:
                    house.tmux("set-option", "-s", TAG, secrets.token_hex(16))
                typed = house.typed("rivet", "")
                for process in helpers:
                    os.kill(process.pid, signal.SIGCONT)
                sockets = before[0]["gate_socket"], before[2]["wake_socket"]
                for kind, path in zip(("gate", "wake"), sockets, strict=True):
                    house.until(lambda kind=kind, path=path, word=word: link_health.look(kind, path, UID) == word,
                                f"the {kind} does not say {word}")
                house.shows("claude-rivet", RECONNECTING)
                self.assertNotEqual(house.send("rivet", view, value), 200)
                self.assertEqual(endpoint.ask(sockets[1], UID, "wake", secrets.token_hex(16), "operator").result, "refused")
                self.assertEqual((house.files("rivet"), house.typed("rivet", "")), (before, typed))
                # The session itself comes back after that.
                house.end_tmux()
                house.start("rivet")
                house.back("rivet")
        house.ask("rivet")

    def test_a_message_at_the_moment_of_a_restart_reaches_no_new_process(self):
        house, sent, view, value = self.house, [], None, secrets.token_hex(16)
        house.open("rivet")
        # With no restart the same message arrives, so the counts below can see one.
        self.assertEqual(house.send("rivet", house.view("rivet"), value), 200)
        self.assertEqual(house.typed("rivet", value), {house.process["rivet"]["pid"]: 1})
        for turn in range(20):
            view, value, old = house.view("rivet", view), secrets.token_hex(16), house.process["rivet"]["pid"]
            sent.append((value, old))
            # From a quarter of a second before the end of the old process to after the start of the new one.
            sender = threading.Timer(turn * 0.03, house.send, ("rivet", view, value))
            sender.start()
            time.sleep(0.25)
            house.kill("rivet")
            house.start("rivet")
            sender.join()
            house.back("rivet")
        for value, old in sent:
            got = house.typed("rivet", value)
            self.assertLessEqual(got.pop(old, 0), 1)
            self.assertFalse(any(got.values()), "a new process got the message")

    def test_a_session_or_a_helper_that_does_not_come_back_says_why(self):
        house = self.house
        with house.named():
            house.open("rivet", "kite")
            house.kill("kite")
            house.shows("claude-kite", RECONNECTING)
            house.shows("claude-kite", SENTENCES["none"])
            house.start_again("serve")
            house.shows("claude-kite", RECONNECTING)
            house.shows("claude-kite", SENTENCES["none"])
            house.start("kite")
            house.back("kite")

            ended = 0
            house.step = "the helper of rivet ends again"
            while helpers := house.until(
                    lambda: join.helpers("claude-rivet") or not join.parents("claude-rivet") and "given up",
                    "no helper and no end of its parent"):
                if helpers == "given up":
                    break
                ended += 1
                house.step = f"the helper of rivet is ended for the {ended}. time, and its parent has not given up"
                self.assertLessEqual(ended, 6, "the helper is started without an end")
                os.kill(helpers[0].pid, signal.SIGKILL)
                house.until(lambda pid=helpers[0].pid: member_files.read_stat(pid) is None, "the helper did not end")
            house.shows("claude-rivet", SENTENCES["no_helper"])
            house.join("rivet")
            house.back("rivet")
            house.ask("rivet", "kite")

    def test_codex_says_that_its_thread_is_not_open_and_that_its_old_server_runs(self):
        house, app, state = self.house, self.house.folder / "app.sock", Path.home() / "thread-state"
        house.open()
        state.write_text("idle")
        ticks = member_files.read_stat(os.getpid())[1]
        agent = find.Agent("codex", os.getpid(), ticks, str(Path.home() / "fern"), "Fern", THREAD, None, str(app),
                           None, None, None)
        server = subprocess.Popen([sys.executable, "-c", LISTENER, str(app)], stdout=subprocess.PIPE)
        for step in (server.stdout.close, server.wait, server.kill):
            self.addCleanup(step)
        self.assertTrue(server.stdout.readline())
        with contextlib.redirect_stdout(io.StringIO()):
            join.Join(agent, [agent], join.Site().place(agent)).run()
        house.allow("codex-fern")
        house.shows("codex-fern", CONNECTED)
        for thread, words in (("notLoaded", SENTENCES["not_open"]), ("idle", CONNECTED)):
            state.write_text(thread)
            house.shows("codex-fern", words)
        with patch.object(attend, "END_WAIT_SECONDS", 0.3), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(attend.main(["--wait-end", str(app)]), 1)
        house.shows("codex-fern", SENTENCES["old_server"])
        server.kill()
        house.shows("codex-fern", CONNECTED)


@needs_host
class WitnessTests(unittest.TestCase):
    """What the text of a failure of a wait holds (`Relinked.witness`). One house, no program of it running, no tmux
    server and no page: every wait of the house is driven to its own failure, so each step is short. The state of the
    agent is the one of a helper that ended, and no process runs for it."""

    def setUp(self):
        folder = house_folder(self)
        environ = {key: value for key, value in os.environ.items() if key not in OWN_VARIABLES}
        environ.update(HOME=str(folder / "home"), TMUX_TMPDIR=str(folder), SHELL="/bin/sh", PYTHONDONTWRITEBYTECODE="1",
                       PYTHONPATH=os.pathsep.join((str(live.ROOT), str(live.ROOT / "tests"))))
        self.enterContext(patch.dict(os.environ, environ, clear=True))
        self.house = Relinked(folder)
        # Every wait is short here, also the ones that take their time from the house.
        self.enterContext(patch.object(live, "WAIT", 0.1))
        self.house.SHOWS_SECONDS = self.house.ASK_SECONDS = 0.1
        self.house.http = lambda *_, **__: (200, {"sessions": []})  # No page runs; one that answers nothing.

    def agent(self, name="rivet", owner=None):
        """One linked agent whose three files name `owner`, and no process runs for it or for its helper."""
        owner = {"pid": 1, "start_ticks": 1} if owner is None else owner
        folder = member_files.agents_folder() / f"claude-{name}"
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        member_files.put(folder / "agent.json", {"id": f"claude-{name}", "program": "claude", "name": name.title(),
                                                 "folder": str(Path.home())})
        member_files.put(folder / "member.json", {"owner_process": owner})
        member_files.put(folder / "session.json", {"owner_process": owner,
                                                  "gate_socket": str(self.house.folder / "gone.sock")})
        member_files.put(folder / "helper.json", {"wake": {"wake_socket": str(self.house.folder / "wake")}})
        paths.link_folder().mkdir(mode=0o700, parents=True, exist_ok=True)
        member_files.put(paths.link_folder() / f"claude-{name}.json", {"id": f"claude-{name}", "owner_process": owner})
        return folder

    def test_every_step_names_the_wait_that_fails(self):
        """Each step of `Relinked` names the wait that follows it. Take one of those names out and the failure of this
        case names the step of the case before instead."""
        house = self.house

        def page(method, path, body=None):
            """A page that answers nothing: a send goes in, and every other question fails."""
            return (200, {}) if path == "/api/room/send" else (500, {})

        house.http = page
        house.program = lambda *words, **more: None  # No server runs, so `open` waits for one that never answers.
        house.tmux = lambda *words, **more: "" if words[:1] == ("list-panes",) else "1"
        ended = SimpleNamespace(returncode=1, stdout="", stderr="the join failed")

        def comes_back():
            """The only case that reads the files of an agent: they name a process that ended, and the house names
            this one. The agent is made here and not in the arrange below, because `open` makes its own folder."""
            self.agent("rivet", owner={"pid": 1, "start_ticks": 2})
            return house.back("rivet")

        cases = (
            ("the page answers", lambda: house.open()),
            ("rivet starts again", lambda: house.start("rivet")),
            ("rivet ends", lambda: house.kill("rivet")),
            ("the tmux server ends", lambda: house.end_tmux()),
            ("join rivet", lambda: house.join("rivet")),
            ("the page allows claude-rivet", lambda: house.allow("claude-rivet")),
            ("the row of claude-rivet says Nowhere", lambda: house.shows("claude-rivet", "Nowhere")),
            ("claude-rivet comes back", comes_back),
            ("the room reaches rivet", lambda: house.ask("rivet")),
            ("the page has a new view of rivet", lambda: house.view("rivet")),
        )
        with (patch.object(os, "kill"), patch.object(live, "running", lambda *args: True),
              patch.object(member_files, "read_stat", lambda *args, **more: (1, 1)),
              patch.object(subprocess, "run", lambda *args, **more: ended)):
            for what, call in cases:
                with self.subTest(what):
                    # `open` leaves the house without a process of its own; every case names one.
                    house.process = {"rivet": {"pid": os.getpid(), "start_ticks": 1}}
                    house.asked, house.room = Counter(), "Garden"
                    with self.assertRaises(AssertionError) as raised:
                        call()
                    self.assertIn(what, str(raised.exception))

    def test_a_failure_names_the_row_and_the_helper(self):
        house = self.house
        self.agent()
        house.step = f"the row of claude-rivet says {RECONNECTING}"
        house.http = lambda *_, **__: (200, {"sessions": [{"id": "claude-rivet", "summary": {"status": RECONNECTING}}]})
        text = house.witness()
        for part in (house.step, f"row: claude-rivet: {RECONNECTING}", "helper: claude-rivet: parent 0, helper 0",
                     "sockets {'gate': False, 'wake': False}", "log none"):
            with self.subTest(part):
                self.assertIn(part, text)

    def test_one_helper_that_cannot_be_read_costs_only_its_own_line(self):
        house = self.house
        self.agent("rivet")
        self.agent("moss")
        kept = house.kept

        def one(record):
            if record.id == "claude-moss":
                raise ValueError("the files of moss cannot be read")
            return kept(record)

        house.kept = one
        house.step = "the row of claude-rivet says Reconnecting"
        text = house.witness()
        with self.subTest("the one that was read"):
            self.assertIn("helper: claude-rivet: parent 0, helper 0", text)
        with self.subTest("the one that could not"):
            self.assertIn("helper: claude-moss: none (ValueError)", text)

    def test_the_log_is_read_before_the_sockets_are_probed(self):
        """A helper that runs takes a connection and writes a record of it, so the log the witness prints must be the
        one from before its probes."""
        house = self.house
        folder = self.agent()
        (folder / "helper.log").write_text("helper started\n", encoding="utf-8")
        listens = join.listens

        def probe(path):
            with open(folder / "helper.log", "a", encoding="utf-8") as log:
                log.write("gate_request invalid\n")
            return listens(path)

        house.step = "the row of claude-rivet says Reconnecting"
        with patch.object(join, "listens", probe):
            text = house.witness()
        with self.subTest("what the helper said before"):
            self.assertIn("log helper started", text)
        with self.subTest("what the probe wrote after"):
            self.assertNotIn("gate_request invalid", text)

    def test_an_error_that_is_no_failed_wait_names_the_step_too(self):
        """The log of a program is gone with the folder of the house: `House.until` then ends with that error, and not
        with its own words. A failure that has the witness already does not get a second one."""
        house = self.house
        house.processes = [("serve", SimpleNamespace(poll=lambda: None))]
        with self.assertRaises(AssertionError) as raised, house.named():
            house.step = "the page answers"
            house.until(lambda: False, "the server does not answer")
        for part in ("FileNotFoundError", "serve.log", "step: the page answers", "helper: none"):
            with self.subTest(part):
                self.assertIn(part, str(raised.exception))
        house.processes = []
        with self.assertRaises(AssertionError) as raised, house.named():
            house.until(lambda: False, "the server does not answer")
        self.assertEqual(str(raised.exception).count("step: "), 1)


@needs_host
class LeftHouseTests(unittest.TestCase):
    def test_only_a_house_whose_test_ended_is_removed(self):
        """The process number in `house.json` says nothing to a copy with a process table of its own, so here it names
        no process at all, and the lock alone says whether the test lives."""
        place = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="places-"))).resolve()
        self.enterContext(patch.object(tempfile, "tempdir", str(place)))
        houses = {what: place / f"{PREFIX}{what}" for what in ("living", "ended", "unmarked")}
        for folder in houses.values():
            folder.mkdir(mode=0o700)
            record = folder / "house.json"
            record.touch(0o600)
            record.write_text(json.dumps({"pid": 2 ** 30, "start_ticks": 1}))
        self.addCleanup(os.close, hold(houses["living"]))
        os.close(hold(houses["ended"]))
        live.remove_left_houses()  # That of the other live tests, which looks at the process number.
        self.assertEqual([what for what, folder in houses.items() if not folder.exists()], [])
        remove_left_houses()
        self.assertEqual([what for what, folder in houses.items() if not folder.exists()], ["ended"])


if __name__ == "__main__":
    if sys.argv[1:2] == ["--run"]:
        run(sys.argv[2:])
    else:
        unittest.main()
