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
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from collections import Counter
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch

import test_room_live as live  # First: it skips where a socket does not name its owner.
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


class Relinked(live.House):
    """The house with linked agents. An agent has the name of its folder, of its tmux session and of its handle."""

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
        self.until(lambda: self.http("GET", "/api/agents")[0] == 200, "the server does not answer")
        for name in names:
            self.start(name)
            self.join(name)
            self.allow(f"claude-{name}")
        if names:
            agents = [f"claude-{name}" for name in names]
            status, room = self.http("POST", "/api/rooms", {"label": "Garden", "agents": agents})
            if status != 201:
                raise AssertionError(room)
            self.room = room["id"]

    def close(self):
        for record in member_files.records():
            join.end_running(record.id)
        super().close()

    def start(self, name, program="claude", session=None, second=False):
        """The agent in its pane, in a second pane, or in a new tmux session when it has none."""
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
        os.kill(self.process[name]["pid"], signal.SIGKILL)
        self.until(lambda: not live.running(*self.process[name].values()), f"{name} did not end")

    def end_tmux(self):
        """End the tmux server. A new session that comes while it still ends would fail with it."""
        pid = int(self.tmux("display-message", "-p", "#{pid}"))
        self.tmux("kill-server")
        self.until(lambda: member_files.read_stat(pid) is None, "the tmux server did not end")

    def join(self, name):
        done = subprocess.run(command("join", name), cwd=live.ROOT, stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, timeout=60)
        if done.returncode:
            raise AssertionError(done.stdout + done.stderr)

    def allow(self, identifier):
        body = {"agent": identifier, "handle": identifier.split("-")[1], "write": True, "wake": True}
        self.until(lambda: self.http("POST", "/api/agents/allow", body)[0] == 200, f"{identifier} was not allowed")

    def shows(self, identifier, words):
        """Wait until the row of the chat list says this."""
        def look():
            rows = self.http("GET", "/api/sessions?summary=1")[1].get("sessions", [])
            return any(row["id"] == identifier and words in row["summary"]["status"] for row in rows)
        self.until(look, f"the row of {identifier} does not say: {words}", 40)

    def files(self, name):
        folder = member_files.agents_folder() / f"claude-{name}"
        return [*(member_files.read_private(folder / file) for file in ("session.json", "member.json")),
                json.loads((paths.link_folder() / f"claude-{name}.json").read_text())]

    def back(self, name):
        """The three files name the process of now, with no trial left, and the row is as before."""
        self.until(lambda: all(file["owner_process"] == self.process[name] and "trial" not in file for file in self.files(name)),
                   f"the files of {name} do not name its new process")
        self.shows(f"claude-{name}", CONNECTED)

    def ask(self, *names):
        """One ask in the room: its wake reaches the process of now, and each agent answers it once."""
        text = " ".join([*(f"@{name}" for name in names), secrets.token_hex(16)])
        status, answer = self.http("POST", "/api/room/send",
                                   {"room": self.room, "text": text, "client_msg_id": secrets.token_hex(16)})
        if status != 200:
            raise AssertionError(answer)
        for name in names:
            self.asked[name] += 1
            self.until(lambda name=name: self.answers(name) == self.asked[name], f"{name} did not answer once", 60)
            if not self.typed(name, "member read").get(self.process[name]["pid"]):
                raise AssertionError(f"the wake did not reach the new process of {name}")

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
        folder = Path(self.enterContext(tempfile.TemporaryDirectory(prefix=live.PREFIX, ignore_cleanup_errors=True))).resolve()
        (folder / "home").mkdir(mode=0o700)
        environ = {key: value for key, value in os.environ.items() if key not in OWN_VARIABLES}
        environ.update(HOME=str(folder / "home"), TMUX_TMPDIR=str(folder), SHELL="/bin/sh", PYTHONDONTWRITEBYTECODE="1",
                       PYTHONPATH=os.pathsep.join((str(live.ROOT), str(live.ROOT / "tests"))))
        self.enterContext(patch.dict(os.environ, environ, clear=True))
        for each in prepared():
            self.enterContext(each)
        self.house = Relinked(folder)
        self.addCleanup(self.house.close)

    def test_each_restart_comes_back_and_the_room_reaches_the_agent(self):
        house, everyone = self.house, ("rivet", "moss", "fern")
        house.open(*everyone)
        for what, names in (*((f"{name} alone", (name,)) for name in everyone), ("two together", everyone[:2]),
                            ("all", everyone), ("the tmux server", everyone), ("one helper alone", everyone[:1])):
            with self.subTest(what):
                parents = []
                if what == "one helper alone":
                    # Its parent is held until the page saw the gap, which is shorter than a look on a fast computer.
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
        house.open("rivet", "fern")
        house.kill("fern")
        house.shows("claude-fern", RECONNECTING)
        house.shows("claude-fern", SENTENCES["none"])
        house.start_again("serve")
        house.shows("claude-fern", RECONNECTING)
        house.shows("claude-fern", SENTENCES["none"])
        house.start("fern")
        house.back("fern")

        ended = 0
        while helpers := house.until(lambda: join.helpers("claude-rivet") or not join.parents("claude-rivet") and "given up",
                                     "no helper and no end of its parent"):
            if helpers == "given up":
                break
            ended += 1
            self.assertLessEqual(ended, 6, "the helper is started without an end")
            os.kill(helpers[0].pid, signal.SIGKILL)
            house.until(lambda pid=helpers[0].pid: member_files.read_stat(pid) is None, "the helper did not end")
        house.shows("claude-rivet", SENTENCES["no_helper"])
        house.join("rivet")
        house.back("rivet")
        house.ask("rivet", "fern")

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


if __name__ == "__main__":
    if sys.argv[1:2] == ["--run"]:
        run(sys.argv[2:])
    else:
        unittest.main()
