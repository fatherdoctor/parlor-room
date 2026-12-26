"""The room of a real house: every program is the real one, and only the agents are invented.

`parlor-room serve`, the wake endpoint `room.wake_owner` and the runner `room.runner` run as processes of their own. The
live member is a small terminal program inside a wrapper script in a tmux server of the test, as an owner keeps an agent
running. When the wake types its line, that program runs the real member command as its child. The provider's command of
the runner is a stand-in too. Every file and socket lies in a temporary folder.

When the test is killed, its programs end with it. Its tmux server and its folder stay until the next house starts.

`python3 tests/test_room_live.py --serve` keeps this house open for tests/test_room_browser.js.
"""

import contextlib
import ctypes
import hashlib
import http.client
import json
import os
import secrets
import shlex
import shutil
import signal
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

if not hasattr(socket, "SO_PEERCRED"):
    raise unittest.SkipTest("the room needs a system that names the owner of a socket")

from parlor_room.access import COOKIE, Access
from parlor_room.terminal_owner import pane_descendants, process_identity, read_registration

ROOT = Path(__file__).resolve().parents[1]
TMUX = "/usr/bin/tmux"
WAIT = 20
PREFIX = "room-live-"
WAKE_LINE = 'Run "parlor-room member read" now and answer in the room.'
PR_SET_PDEATHSIG = 1
# Looked up here, because a process between fork and exec must do as little as possible.
PRCTL = ctypes.CDLL(None).prctl if sys.platform == "linux" else None
if PRCTL:
    PRCTL.argtypes = (ctypes.c_int, ctypes.c_ulong)

# The live agent: a composer that a real pane draws. Enter writes the operator's record and starts a turn. A wake line
# makes it read the room and answer each ask, with the real command. It is at work while the file `work` exists, and the
# text of that file stands on its screen.
AGENT = r'''
import datetime, json, os, re, select, subprocess, sys, tty

transcript, work, *member = sys.argv[1:]
draft = ""


def draw(busy):
    rows = ["-" * 20, "> " + draft, "-" * 20, "Ready" if busy is None else "Working (esc to interrupt)", busy or ""]
    out = "\x1b[2J" + "".join("\x1b[%d;1H%s" % (index + 1, row) for index, row in enumerate(rows))
    os.write(1, (out + "\x1b[2;%dH" % (3 + len(draft))).encode())


def record(role, text):
    row = {"sessionId": os.path.basename(transcript).removesuffix(".jsonl"),
           "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat()}
    with open(transcript, "a", encoding="utf-8") as out:
        out.write(json.dumps({**row, "type": role, "message": {"role": role, "content": text}}) + "\n")


def working():
    try:
        with open(work, encoding="utf-8") as text:
            return text.read()
    except FileNotFoundError:
        return None


def turn(text):
    record("user", text)
    draw(working() or "")
    if "member read" in text:
        feed = subprocess.run([*member, "read"], capture_output=True, text=True, timeout=20).stdout
        for trigger in re.findall(r"asks you: trigger ([0-9a-f]{32})", feed):
            subprocess.run([*member, "post", trigger], input="Read and done.", text=True, timeout=20,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    record("assistant", "Done.")


tty.setraw(0)
busy = False
while True:
    if busy != working():
        busy = working()
        draw(busy)
    if not select.select([0], [], [], 0.05)[0]:
        continue
    typed = os.read(0, 4096)
    if not typed:  # The terminal is gone.
        break
    for char in typed.decode("utf-8", "replace"):
        if char == "\r":
            turn(draft)
            draft = ""
        elif char.isprintable():
            draft += char
    draw(busy)
'''


def tmux(folder, *arguments, check=True):
    return subprocess.run([TMUX, "-S", str(folder / "tmux.sock"), "-f", "/dev/null", *arguments], check=check,
                          capture_output=True, text=True, timeout=5).stdout.strip()


def running(pid, start_ticks):
    identity = process_identity(pid, os.getuid())
    return identity is not None and identity[1] == start_ticks


def recorded_process(folder):
    """The process ID and start ticks of the test that made this folder, or None if that is not known."""
    try:
        info = folder.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
            return None
        record = read_registration(folder / "house.json")
        return int(record["pid"]), int(record["start_ticks"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def remove_left_houses():
    """End the tmux server and delete the folder of each house whose test was killed."""
    for folder in Path(tempfile.gettempdir()).glob(f"{PREFIX}*"):
        process = recorded_process(folder)
        if process is None or running(*process):
            continue
        try:
            tmux(folder, "kill-server", check=False)
        except subprocess.TimeoutExpired:
            continue  # The folder has the only way to this server, so it stays for the next house.
        # Another test can delete the same folder at the same time.
        shutil.rmtree(folder, ignore_errors=True)


class House:
    """The programs and files of one house. `close` ends them all."""

    def __init__(self, folder):
        self.folder, self.uid, self.processes = folder, os.getuid(), []
        self.write("house.json", {"pid": os.getpid(), "start_ticks": process_identity(os.getpid(), self.uid)[1]})
        remove_left_houses()
        self.work = folder / "work"
        self.plan = folder / "plan"  # what the runner's agent answers
        self.write("plan", "Planned.")
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            self.port = free.getsockname()[1]
        self.origin = f"http://127.0.0.1:{self.port}"
        self.write("wake.enabled", "enabled\n")
        self.write("agent.py", AGENT)
        self.transcript = self.write(
            "live.jsonl", '{"type": "system", "sessionId": "live", "timestamp": "2020-01-01T00:00:00Z"}\n')

    def write(self, name, text, mode=0o600):
        path = self.folder / name
        path.write_text(text if isinstance(text, str) else json.dumps(text), encoding="utf-8")
        path.chmod(mode)
        return str(path)

    def until(self, look, what, seconds=WAIT):
        deadline = time.monotonic() + seconds
        while not (found := look()):
            if time.monotonic() > deadline or any(process.poll() is not None for _, process in self.processes):
                logs = "\n".join(f"== {name}\n{(self.folder / f'{name}.log').read_text()[-1500:]}"
                                 for name, _ in self.processes)
                raise AssertionError(f"{what}\n{logs}")
            time.sleep(0.05)
        return found

    def program(self, name, *arguments):
        """Start a program that ends with this test. Call it from the main thread: the signal comes when the thread
        that started the program ends."""
        parent = os.getpid()

        def end_with_parent():
            # The parent can have ended before the call; then no signal comes.
            if PRCTL(PR_SET_PDEATHSIG, signal.SIGKILL) != 0 or os.getppid() != parent:
                os._exit(1)

        with open(self.folder / f"{name}.log", "wb") as log:
            self.processes.append((name, subprocess.Popen(
                [sys.executable, "-B", "-m", *arguments], cwd=ROOT, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                preexec_fn=end_with_parent if PRCTL else None)))

    def tmux(self, *arguments, check=True):
        return tmux(self.folder, *arguments, check=check)

    def member(self, name):
        """The member's token and file; returns its keys of the room's list."""
        token = secrets.token_hex(32)
        self.write(f"{name}.json", {"id": name, "room": "desk", "kind": "local", "console_uid": self.uid,
                                    "socket": str(self.folder / "desk.sock"),
                                    "token_file": self.write(f"{name}.token", token + "\n")})
        return {"handle": name, "wake_socket": str(self.folder / f"{name}.wake"),
                "token_sha256": hashlib.sha256(token.encode()).hexdigest()}

    def open(self):
        live, planner = self.member("reviewer"), self.member("planner")
        owner = self.start_agent()
        self.write("config.json", {
            "binds": ["127.0.0.1"], "port": self.port, "hosts": [f"127.0.0.1:{self.port}"], "clients": ["127.0.0.1/32"],
            "access_file": str(self.folder / "access.json"), "wake_ledger": str(self.folder / "wakes.jsonl"),
            "sessions": [{"id": "reviewer", "provider": "claude", "label": "Reviewer", "transcript": self.transcript,
                          "owner_uid": self.uid, "owner_process": owner}],
            "rooms": [{"id": "desk", "label": "Desk", "kind": "local", "form": "group", "waker": "room",
                       "database": str(self.folder / "desk.sqlite3"), "member_socket": str(self.folder / "desk.sock"),
                       "members": [{"session": "reviewer", **live}, {"runner": {
                           "id": "planner", "label": "Planner", "provider": "codex", "uid": self.uid}, **planner}]}]})
        access = Access(str(self.folder / "access.json"))
        self.cookie = access.redeem(access.issue())
        self.start_runner()
        self.program("wake", "parlor_room.room.wake_owner", str(self.folder / "wake.json"))
        self.program("serve", "parlor_room", "serve", str(self.folder / "config.json"))
        for name in ("reviewer.wake", "planner.wake", "desk.sock"):
            self.until((self.folder / name).exists, f"{name} did not open")
        self.until(self.listed, "the server does not list the room")

    def start_agent(self):
        """The agent in its wrapper script, and the registration of its owner."""
        program = self.folder / "claude"  # The link gives the interpreter the name of the provider's command.
        program.symlink_to(os.path.realpath(sys.executable))
        member = [sys.executable, "-B", "-m", "parlor_room", "member"]
        command = shlex.join([str(program), str(self.folder / "agent.py"), self.transcript, str(self.work), *member])
        script = self.write("keep-running", "#!/bin/bash\n"
                            f"cd {shlex.quote(str(ROOT))}\nexport PARLOR_ROOM_MEMBER={shlex.quote(str(self.folder))}"
                            f"/reviewer.json\n{command}\nsleep 60\n", 0o700)
        self.tmux("new-session", "-d", "-s", "agent", "-x", "100", "-y", "12", script, "run")
        tag = secrets.token_hex(16)
        self.tmux("set-option", "-s", "@parlor_room_owner", tag)
        pane = self.tmux("list-panes", "-t", "agent", "-F", "#{pane_id}")
        pane_pid = int(self.tmux("display-message", "-p", "-t", pane, "#{pane_pid}"))
        self.until(lambda: "Ready" in self.tmux("capture-pane", "-p", "-t", pane), "the agent did not start")
        pid = int(Path(f"/proc/{pane_pid}/task/{pane_pid}/children").read_text().split()[0])
        owner = {"pid": pid, "start_ticks": process_identity(pid, self.uid)[1]}
        self.write("session.json", {
            "provider": "claude", "owner_tag": tag, "owner_process": owner, "session_name": "agent",
            "tmux_socket": str(self.folder / "tmux.sock"), "gate_socket": str(self.folder / "send.sock"),
            "transcript": self.transcript, "input_lock": str(self.folder / "input.lock"), "caller_uid": self.uid,
            "pane": pane, "automatic": {"pane_pid": pane_pid, "enable_file": str(self.folder / "send.enabled"),
                                        "pane_start_ticks": process_identity(pane_pid, self.uid)[1]}})
        self.write("wake.json", {
            "registration": str(self.folder / "session.json"), "wake_socket": str(self.folder / "reviewer.wake"),
            "caller_uid": self.uid, "enable_file": str(self.folder / "wake.enabled"),
            "stamp_file": str(self.folder / "wake.stamp"), "member_file": str(self.folder / "reviewer.json")})
        return owner

    def start_runner(self):
        (self.folder / "runner").mkdir(mode=0o700)
        answer = ("import json, re, subprocess, sys\n"
                  "asks = re.findall('^- ([0-9a-f]{32})$', sys.stdin.read(), re.MULTILINE)\n"
                  f"body = open({str(self.plan)!r}, encoding='utf-8').read()\n"
                  "reply = {'replies': [{'trigger': ask, 'body': body} for ask in asks], 'state': None}\n"
                  f"sys.exit(subprocess.run([sys.executable, {str(ROOT / 'tests' / 'fake_cli.py')!r}, '--message',\n"
                  "    json.dumps(reply), '--sleep', '0', '--last',\n"
                  "    sys.argv[sys.argv.index('--output-last-message') + 1]], stdin=subprocess.DEVNULL).returncode)\n")
        self.write("runner.json", {
            "member_file": str(self.folder / "planner.json"), "endpoint": str(self.folder / "planner.wake"),
            "caller_uid": self.uid, "enable_file": str(self.folder / "wake.enabled"), "provider": "codex",
            "state_dir": str(self.folder / "runner"), "access": "owner", "acknowledge_after": 0,
            "command": self.write("program", f"#!{sys.executable}\n{answer}", 0o700)})
        self.program("runner", "parlor_room.room.runner", str(self.folder / "runner.json"))

    def start_again(self, name):
        """Kill one program, as a restart of its terminal does, and start it with the same arguments."""
        entry = next(entry for entry in self.processes if entry[0] == name)
        self.processes.remove(entry)
        entry[1].kill()
        entry[1].wait(10)
        self.program(name, *entry[1].args[3:])

    def close(self):
        for _, process in self.processes:
            process.kill()
            process.wait(10)
        self.tmux("kill-server", check=False)

    # The person, over HTTP.

    def http(self, method, path, body=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=WAIT)
        try:
            connection.request(method, path, None if body is None else json.dumps(body), {
                "Origin": self.origin, "Cookie": f"{COOKIE}={self.cookie}", "Content-Type": "application/json"})
            with connection.getresponse() as answer:
                return answer.status, json.loads(answer.read())
        except OSError:
            return 0, {}
        finally:
            connection.close()

    def listed(self):
        return any(entry["id"] == "desk" for entry in self.http("GET", "/api/sessions")[1].get("sessions", []))

    def say(self, text):
        status, answer = self.http("POST", "/api/room/send",
                                   {"room": "desk", "text": text, "client_msg_id": secrets.token_hex(16)})
        if status != 200:
            raise AssertionError(answer)

    def said(self, member):
        """How often this member has answered."""
        _, answer = self.http("GET", "/api/room/history?room=desk&before=999999")
        return sum(message["sender_id"] == member for message in answer.get("messages", []))

    def typed(self):
        """The records that the live agent wrote when a line came in."""
        rows = [json.loads(line) for line in Path(self.transcript).read_text().splitlines()]
        return [row["message"]["content"] for row in rows if row["type"] == "user"]


@unittest.skipUnless(os.path.exists(TMUX) and os.geteuid(), "requires non-root tmux")
class HouseTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix=PREFIX)
        self.addCleanup(folder.cleanup)
        self.house = House(Path(folder.name))
        self.addCleanup(self.house.close)
        self.house.open()

    def test_everyone_answers_once(self):
        self.house.say("@everyone who is here?")
        for name in ("reviewer", "planner"):
            self.house.until(lambda name=name: self.house.said(name), f"{name} did not answer")
        self.assertEqual(self.house.typed(), [WAKE_LINE])
        self.assertEqual((self.house.said("reviewer"), self.house.said("planner")), (1, 1))

    def test_each_program_starts_again_after_it_was_killed(self):
        # A kill leaves the socket file behind.
        for name in ("wake", "runner", "serve"):
            self.house.start_again(name)
        self.house.until(self.house.listed, "the server does not list the room")
        self.house.say("@everyone are you back?")
        for name in ("reviewer", "planner"):
            self.house.until(lambda name=name: self.house.said(name), f"{name} did not answer after the restart")

    def start_work(self, screen=""):
        """The agent is at work, and `screen` stands on its screen."""
        self.house.write("work", screen)
        self.house.until(lambda: "Working" in (seen := self.house.tmux("capture-pane", "-p", "-t", "agent"))
                         and screen in seen, "the agent does not work")

    def wake_log(self):
        """The rows of the wake endpoint: the word of each answer, and "note" for each idle note it sent. The row of a
        note comes after the call that sent it, so it can stand behind the answer to the wake that the note caused."""
        rows = [json.loads(line) for line in (self.house.folder / "wake.log").read_text().splitlines()
                if line.startswith("{")]
        return ["note" if row["action"] == "wake_idle" else row["result"] for row in rows
                if row["action"] == "gate_wake" or (row["action"], row["result"]) == ("wake_idle", "sent")]

    def assert_waits_for_the_end_of_the_work(self, looks):
        """The room looks so often in vain and nothing is typed. The end of the work brings the one wake, by the note of
        the endpoint and not by the next look of the room."""
        house = self.house
        house.until(lambda: self.wake_log().count("busy") >= looks, f"the room did not look {looks} times", 40)
        self.assertEqual((house.typed(), self.wake_log()), ([], ["busy"] * looks))
        house.work.unlink()
        # The endpoint writes "note" after the room took the note. The room can wake it before that, so the last two rows
        # come in either order, and the answer in the room can come before both are there.
        house.until(lambda: house.said("reviewer") and {"accepted", "note"} <= set(self.wake_log()),
                    "the agent was not woken after its work by the note of the endpoint", 60)
        log = self.wake_log()
        self.assertEqual(house.typed(), [WAKE_LINE])
        self.assertEqual((log[:looks], sorted(log[looks:])), (["busy"] * looks, ["accepted", "note"]))

    def test_the_operators_message_reaches_an_agent_at_work_once(self):
        house = self.house
        self.start_work()
        house.say("@reviewer now, please")
        house.until(lambda: house.said("reviewer"), "the agent at work did not get the message")
        self.assertTrue(house.work.exists(), "the agent answers while it works")
        # The plain request was refused, and the one second request typed the line.
        house.until(lambda: self.wake_log() == ["busy", "accepted"], "the endpoint did not type the line once")
        # Neither the end of the work nor the time of the next look types it again.
        house.work.unlink()
        time.sleep(12)
        self.assertEqual([word for word in self.wake_log() if word != "note"], ["busy", "accepted"])
        self.assertEqual((house.typed(), house.said("reviewer")), ([WAKE_LINE], 1))

    def test_an_agent_at_work_whose_composer_is_not_open_is_woken_when_it_is_done(self):
        self.start_work("Compacting the conversation")
        self.house.say("@reviewer when you are done")
        # The room looks at once and after 5 and 15 seconds. Its next look is 20 seconds later.
        self.assert_waits_for_the_end_of_the_work(3)

    def test_an_agents_message_waits_until_the_other_agent_is_done(self):
        house = self.house
        house.write("plan", "@reviewer please check this.")
        # One agent may ask another only when the room allows it.
        with contextlib.closing(sqlite3.connect(house.folder / "desk.sqlite3", timeout=5)) as room, room:
            room.execute("INSERT INTO room_policy (member_id, key, value) VALUES ('', 'handoffs', '1')")
        self.start_work()
        house.say("@planner make a plan")
        house.until(lambda: house.said("planner"), "planner did not answer")
        # For the message of an agent the room looks once, and then 5 minutes later.
        self.assert_waits_for_the_end_of_the_work(1)


@unittest.skipUnless(sys.platform == "linux" and os.path.exists(TMUX) and os.geteuid(),
                     "requires Linux and non-root tmux")
class KilledTests(unittest.TestCase):
    def folder(self):
        folder = tempfile.TemporaryDirectory(prefix=PREFIX, ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        return Path(folder.name)

    def until_ended(self, processes, what):
        deadline = time.monotonic() + WAIT
        while left := [pid for pid, start_ticks in processes if running(pid, start_ticks)]:
            self.assertLess(time.monotonic(), deadline, f"{what} still run: {left}")
            time.sleep(0.05)

    def test_a_killed_house_leaves_nothing_after_the_next_start(self):
        uid = os.getuid()
        # If this test fails before the kill, the end of standard input closes the house.
        with subprocess.Popen([sys.executable, "-B", str(Path(__file__).resolve()), "--serve"], cwd=ROOT,
                              env={**os.environ, "PYTHONPATH": str(ROOT)}, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE) as served:
            self.assertTrue(served.stdout.readline(), "the house did not open")
            old = next(folder for folder in Path(tempfile.gettempdir()).glob(f"{PREFIX}*")
                       if (recorded_process(folder) or (None,))[0] == served.pid)
            programs = [entry[:2] for entry in pane_descendants(served.pid, uid)[1:]]
            self.assertGreaterEqual(len(programs), 3)
            # The server, the wrapper script and the agent.
            terminal = [entry[:2] for entry in pane_descendants(int(tmux(old, "display-message", "-p", "#{pid}")), uid)]
            self.assertGreaterEqual(len(terminal), 3)
            served.kill()
        self.until_ended(programs, "programs of the killed house")

        own_ticks = process_identity(os.getpid(), uid)[1]
        cases = []
        for what, start_ticks, stays in (("of a living process", own_ticks, True),
                                         ("of an earlier process with the same ID", own_ticks + 1, False),
                                         ("without house.json", None, True)):
            folder = self.folder()
            if start_ticks is not None:
                record = folder / "house.json"
                record.touch(0o600)
                record.write_text(json.dumps({"pid": os.getpid(), "start_ticks": start_ticks}), encoding="utf-8")
            cases.append((what, folder, stays))

        house = House(self.folder())
        self.addCleanup(house.close)
        house.open()
        self.assertFalse(old.exists())
        self.until_ended(terminal, "processes in the terminal of the killed house")
        for what, folder, stays in cases:
            with self.subTest(f"a folder {what}"):
                self.assertEqual(folder.exists(), stays)


def serve_for_the_browser():
    """Print the page's address and its cookie, and keep the house open until standard input ends."""
    with tempfile.TemporaryDirectory(prefix=PREFIX) as folder:
        house = House(Path(folder))
        try:
            house.open()
            print(json.dumps({"origin": house.origin, "cookie": COOKIE, "token": house.cookie}), flush=True)
            sys.stdin.read()
        finally:
            house.close()


if __name__ == "__main__":
    if sys.argv[1:] == ["--serve"]:
        serve_for_the_browser()
    else:
        unittest.main()
