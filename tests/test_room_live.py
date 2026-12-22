"""The room of a real house: every program is the real one, and only the agents are invented.

`parlor-room serve`, the wake endpoint `room.wake_owner` and the runner `room.runner` run as processes of their own. The
live member is a small terminal program inside a wrapper script in a tmux server of the test, as an owner keeps an agent
running. When the wake types its line, that program runs the real member command as its child. The provider's command of
the runner is a stand-in too. Every file and socket lies in a temporary folder.

`python3 tests/test_room_live.py --serve` keeps this house open for tests/test_room_browser.js.
"""

import hashlib
import http.client
import json
import os
import secrets
import shlex
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

if not hasattr(socket, "SO_PEERCRED"):
    raise unittest.SkipTest("the room needs a system that names the owner of a socket")

from parlor_room.access import COOKIE, Access
from parlor_room.terminal_owner import process_identity

ROOT = Path(__file__).resolve().parents[1]
TMUX = "/usr/bin/tmux"
WAIT = 20

# The live agent: a composer that a real pane draws. Enter writes the operator's record and starts a turn. A wake line
# makes it read the room and answer each ask, with the real command. It is at work while the file `work` exists.
AGENT = r'''
import json, os, re, select, subprocess, sys, tty

transcript, work, *member = sys.argv[1:]
draft = ""


def draw(busy):
    rows = ["-" * 20, "> " + draft, "-" * 20, "Working (esc to interrupt)" if busy else "Ready"]
    out = "\x1b[2J" + "".join("\x1b[%d;1H%s" % (index + 1, row) for index, row in enumerate(rows))
    os.write(1, (out + "\x1b[2;%dH" % (3 + len(draft))).encode())


def record(role, text):
    with open(transcript, "a", encoding="utf-8") as out:
        out.write(json.dumps({"type": role, "message": {"role": role, "content": text}}) + "\n")


def turn(text):
    record("user", text)
    draw(True)
    if "member read" in text:
        feed = subprocess.run([*member, "read"], capture_output=True, text=True, timeout=20).stdout
        for trigger in re.findall(r"asks you: trigger ([0-9a-f]{32})", feed):
            subprocess.run([*member, "post", trigger], input="Read and done.", text=True, timeout=20,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    record("assistant", "Done.")


tty.setraw(0)
busy = None
while True:
    if busy != os.path.exists(work):
        busy = os.path.exists(work)
        draw(busy)
    if not select.select([0], [], [], 0.05)[0]:
        continue
    for char in os.read(0, 4096).decode("utf-8", "replace"):
        if char == "\r":
            turn(draft)
            draft = ""
        elif char.isprintable():
            draft += char
    draw(busy)
'''


class House:
    """The programs and files of one house. `close` ends them all."""

    def __init__(self, folder):
        self.folder, self.uid, self.processes = folder, os.getuid(), []
        self.work = folder / "work"
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            self.port = free.getsockname()[1]
        self.origin = f"http://127.0.0.1:{self.port}"
        self.write("wake.enabled", "enabled\n")
        self.write("agent.py", AGENT)
        self.transcript = self.write("live.jsonl", "")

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
        with open(self.folder / f"{name}.log", "wb") as log:
            self.processes.append((name, subprocess.Popen(
                [sys.executable, "-B", "-m", *arguments], cwd=ROOT, stdin=subprocess.DEVNULL, stdout=log, stderr=log)))

    def tmux(self, *arguments, check=True):
        return subprocess.run([TMUX, "-S", str(self.folder / "tmux.sock"), "-f", "/dev/null", *arguments], check=check,
                              capture_output=True, text=True, timeout=5).stdout.strip()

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
                  "reply = {'replies': [{'trigger': ask, 'body': 'Planned.'} for ask in asks], 'state': None}\n"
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
        folder = tempfile.TemporaryDirectory(prefix="room-live-")
        self.addCleanup(folder.cleanup)
        self.house = House(Path(folder.name))
        self.addCleanup(self.house.close)
        self.house.open()

    def test_everyone_answers_once(self):
        self.house.say("@everyone who is here?")
        for name in ("reviewer", "planner"):
            self.house.until(lambda name=name: self.house.said(name), f"{name} did not answer")
        self.assertEqual(self.house.typed(), ['Run "parlor-room member read" now and answer in the room.'])
        self.assertEqual((self.house.said("reviewer"), self.house.said("planner")), (1, 1))

    def test_each_program_starts_again_after_it_was_killed(self):
        # A kill leaves the socket file behind.
        for name in ("wake", "runner", "serve"):
            self.house.start_again(name)
        self.house.until(self.house.listed, "the server does not list the room")
        self.house.say("@everyone are you back?")
        for name in ("reviewer", "planner"):
            self.house.until(lambda name=name: self.house.said(name), f"{name} did not answer after the restart")

    def test_an_agent_at_work_is_woken_when_it_is_done(self):
        house = self.house
        house.work.touch()
        house.until(lambda: "Working" in house.tmux("capture-pane", "-p", "-t", "agent"), "the agent does not work")
        house.say("@reviewer when you are done")
        # The room looks at once and after 5 and 15 seconds. Its next look is 20 seconds later, so before that only the
        # note of the endpoint can bring the wake.
        log = house.folder / "wake.log"
        house.until(lambda: log.read_text().count('"busy"') >= 3, "the room did not look three times", 25)
        self.assertEqual(house.typed(), [])
        house.work.unlink()
        house.until(lambda: house.said("reviewer"), "the note that the agent is idle was lost", 12)
        self.assertEqual(len(house.typed()), 1)


def serve_for_the_browser():
    """Print the page's address and its cookie, and keep the house open until standard input ends."""
    with tempfile.TemporaryDirectory(prefix="room-live-") as folder:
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
