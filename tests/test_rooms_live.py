"""The rooms of the page from the first one to a restart, with the real programs (docs/designs/rooms-from-the-page.md).

`parlor-room serve`, `parlor-room link` and `parlor-room member` run as processes. Only the agents are invented: a session
is a small process that runs the member command below itself, and the wake endpoint of one agent is a socket of this test
that counts. Both agents belong to the account that runs the test and share one member file, the one that the first link
makes. Every file and socket lies in a temporary folder.
"""

import contextlib
import http.client
import json
import os
import re
import secrets
import signal
import socket
import socketserver
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from parlor_room.access import COOKIE, Access
from parlor_room.terminal_owner import process_identity

ROOT = Path(__file__).resolve().parents[1]
COMMAND = [sys.executable, "-B", "-m", "parlor_room"]
WAIT = 10  # seconds for one wait
WHOLE = 35  # seconds for all of them

# A session: it runs each command of its input as its child and gives the result back.
SESSION = """
import json, subprocess, sys
for line in sys.stdin:
    argv, text, seconds = json.loads(line)
    try:
        done = subprocess.run(argv, input=text, capture_output=True, encoding="utf-8", timeout=seconds)
        result = [done.returncode, done.stdout, done.stderr]
    except subprocess.TimeoutExpired:
        result = [-1, "", "The command took too long"]
    print(json.dumps(result), flush=True)
"""


class WakeEndpoint(socketserver.UnixStreamServer):
    """The wake socket of one agent. It takes every wake and counts it, and it answers the question `status` of the
    server, which is no wake; the test decides when the agent reads."""

    def __init__(self, path):
        self.wakes = 0
        super().__init__(str(path), Wake)
        threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()


class Wake(socketserver.StreamRequestHandler):
    def handle(self):
        request = json.loads(self.rfile.readline())
        if request["type"] == "status":
            # The look of the server at its helpers is no wake. The answer is that of an endpoint that is well.
            answer = {"up": True, "available": True, "reason": None}
        else:
            self.server.wakes += 1
            answer = {"accepted": True}
        self.wfile.write(json.dumps({"id": request["id"], **answer}).encode() + b"\n")


@unittest.skipUnless(hasattr(socket, "SO_PEERCRED") and os.geteuid() > 0 and process_identity(os.getpid(), os.geteuid()),
                     "needs SO_PEERCRED, a readable process table and an unprivileged account")
class RoomsLiveTests(unittest.TestCase):
    def setUp(self):
        self.deadline = time.monotonic() + WHOLE
        folder = tempfile.TemporaryDirectory(prefix="rooms-live-")
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve()
        self.links, self.home, self.transcripts = (self.folder / name for name in ("links", "home", "transcripts"))
        for path in (self.links, self.home, self.transcripts):
            path.mkdir(mode=0o700)
        # The owner's files are made in this home, and no member file of the real account is read.
        self.env = {**os.environ, "HOME": str(self.home)}
        self.env.pop("PARLOR_ROOM_MEMBER", None)
        self.env.pop("PARLOR_ROOM_HOME", None)
        self.socket = self.folder / "agents.sock"
        self.data = self.folder / "rooms"  # `room_data` by default: beside the access file
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            self.port = free.getsockname()[1]
        self.config = self.folder / "config.json"
        self.config.write_text(json.dumps({
            "binds": ["127.0.0.1"], "port": self.port, "hosts": [f"127.0.0.1:{self.port}"], "clients": ["127.0.0.1/32"],
            "access_file": str(self.folder / "access.json"), "agent_socket": str(self.socket), "sessions": [],
            "registrations": [{"uid": os.geteuid(), "dir": str(self.links), "providers": ["claude"],
                               "roots": [str(self.transcripts)]}]}), encoding="utf-8")
        self.config.chmod(0o600)
        access = Access(str(self.folder / "access.json"))
        self.cookie = access.redeem(access.issue())
        self.sessions = {name: self.start_session() for name in ("rivet", "moss")}

    # The programs.

    def left(self):
        """The limit of the next wait."""
        return max(0.1, min(WAIT, self.deadline - time.monotonic()))

    def until(self, look, what):
        limit = time.monotonic() + self.left()
        while True:
            try:
                found = look()
            except (OSError, http.client.HTTPException, sqlite3.Error):
                found = None
            if found:
                return found
            if self.server.poll() is not None or time.monotonic() > limit:
                self.fail(f"{what}\n{(self.folder / 'server.log').read_text(encoding='utf-8')[-2000:]}")
            time.sleep(0.02)

    def start_session(self):
        process = subprocess.Popen([sys.executable, "-c", SESSION], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   encoding="utf-8", cwd=ROOT, env=self.env)
        self.addCleanup(process.wait, WAIT)
        self.addCleanup(process.stdout.close)
        self.addCleanup(process.stdin.close)
        return process

    def start_server(self):
        with open(self.folder / "server.log", "ab") as log:
            self.server = subprocess.Popen([*COMMAND, "serve", str(self.config)], cwd=ROOT, env=self.env,
                                           stdin=subprocess.DEVNULL, stdout=log, stderr=log)
        self.addCleanup(self.kill_server, self.server)
        self.until(lambda: self.http("GET", "/api/rooms")[0] == 200, "the server does not answer")

    @staticmethod
    def kill_server(server):
        if server.poll() is None:
            server.send_signal(signal.SIGKILL)
        server.wait(WAIT)

    def link(self, name, *first):
        transcript = self.transcripts / f"{name}.jsonl"
        transcript.touch(0o600)
        done = subprocess.run([*COMMAND, "link", str(self.links), "--provider", "claude", "--id", name, "--label", name.title(),
                               "--transcript", str(transcript), "--pid", str(self.sessions[name].pid), "--room",
                               "--handle", name, *first], cwd=ROOT, env=self.env, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=self.left())
        self.assertEqual(done.returncode, 0, done.stderr)

    # An agent, with the command that `read` prints.

    def member(self, name, *arguments, text=""):
        """Run the member command inside a session, with no word about who asks."""
        process = self.sessions[name]
        process.stdin.write(json.dumps([[*COMMAND, "member", *arguments], text, self.left()]) + "\n")
        process.stdin.flush()
        return json.loads(process.stdout.readline())

    def read(self, name):
        """`read` without a room: the whole output, the handle, and the trigger and the room of the ask."""
        status, out, error = self.member(name, "read")
        self.assertEqual(status, 0, error)
        ask = re.search(r"member post ([0-9a-f]{32}) --room (\S+?)\"", out)
        self.assertIsNotNone(ask, out)
        return out, re.search(r"You are @([a-z0-9-]+)", out)[1], ask[1], ask[2]

    def answer(self, name, room, text):
        """Read with no room, find the ask of this room, and answer it. Return the output of the read."""
        out, handle, trigger, found = self.read(name)
        self.assertEqual((handle, found), (name, room))
        status, _, error = self.member(name, "post", trigger, "--room", found, text=text)
        self.assertEqual(status, 0, error)
        return out

    def assert_not_active(self, name, *arguments):
        status, _, error = self.member(name, "read", *arguments)
        self.assertEqual(status, 1)
        self.assertIn("member_not_active", error)

    # The person, over the routes of the page.

    def http(self, method, path, body=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=self.left())
        with contextlib.closing(connection):
            connection.request(method, path, None if body is None else json.dumps(body), {
                "Origin": f"http://127.0.0.1:{self.port}", "Cookie": f"{COOKIE}={self.cookie}",
                "Content-Type": "application/json"})
            with connection.getresponse() as answer:
                raw = answer.read()
                return answer.status, json.loads(raw) if raw else None

    def rooms(self):
        status, answer = self.http("GET", "/api/rooms")
        self.assertEqual(status, 200, answer)
        return answer

    def create(self, label, *agents):
        status, room = self.http("POST", "/api/rooms", {"label": label, "agents": list(agents)})
        self.assertEqual(status, 201, room)
        return room["id"]

    def say(self, room, text):
        status, answer = self.http("POST", "/api/room/send", {"room": room, "text": text, "client_msg_id": secrets.token_hex(16)})
        self.assertEqual(status, 200, answer)

    def messages(self, room):
        status, answer = self.http("GET", f"/api/room/history?room={room}&before=999999")
        self.assertEqual(status, 200, answer)
        return [(message["sender_id"], message["text"]) for message in answer["messages"]]

    def said(self, room):
        return [entry for entry in self.messages(room) if entry[0] in self.sessions]

    @staticmethod
    def rows(database, statement):
        with contextlib.closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True, timeout=WAIT)) as connection:
            return connection.execute(statement).fetchall()

    def test_rooms_from_the_first_one_to_a_restart(self):
        self.start_server()
        empty = self.rooms()
        self.assertEqual((empty["rooms"], empty["takes_agents"]), ([], True))

        endpoint = WakeEndpoint(self.links / "rivet.wake.sock")
        self.addCleanup(endpoint.server_close)
        self.addCleanup(endpoint.shutdown)
        # Only the first link of the account names the site. The second one uses the member file that is there.
        self.link("rivet", "--socket", str(self.socket), "--console-uid", str(os.geteuid()))
        self.link("moss")
        self.assertEqual({row["id"]: row["state"] for row in self.rooms()["sessions"]}, {"rivet": "ready", "moss": "ready"})

        garden, orchard = self.create("Garden", "rivet", "moss"), self.create("Orchard", "rivet")

        # An ask in each room. While the wake of the first one is open, the second room makes none of its own.
        self.say(garden, "@everyone Which beans?")
        self.until(lambda: endpoint.wakes, "the agent was not woken")
        self.say(orchard, "Which apples?")  # one agent is in this room, so it needs no @
        self.until(lambda: self.rows(self.data / f"{orchard}.sqlite", "SELECT state FROM wake_state") == [("deferred",)],
                   "the second room did not wait for the wake of the first one")

        # The room that waits longest comes first, and each answer lands in the room of its ask.
        self.assertIn(orchard, self.answer("rivet", garden, "Runner beans."), "the read names the other room that waits")
        self.answer("rivet", orchard, "Russets.")
        self.assertEqual(endpoint.wakes, 1)
        # The same member file and the same token, from another session.
        self.answer("moss", garden, "Bush beans.")
        self.assertEqual(self.said(garden), [("rivet", "Runner beans."), ("moss", "Bush beans.")])
        self.assertEqual(self.said(orchard), [("rivet", "Russets.")])

        # Out of one room, and still in the other.
        status, answer = self.http("POST", "/api/room/remove", {"room": garden, "member": "rivet"})
        self.assertEqual(status, 200, answer)
        self.assert_not_active("rivet", "--room", garden)
        self.say(orchard, "And which pears?")
        self.answer("rivet", orchard, "Conference.")

        # A deleted room is closed for its last agent, and its messages lie aside.
        before = self.messages(garden)
        revision = next(room["revision"] for room in self.rooms()["rooms"] if room["id"] == garden)
        status, answer = self.http("POST", "/api/rooms/delete", {"room": garden, "revision": revision})
        self.assertEqual(status, 204, answer)
        self.assert_not_active("moss")
        self.assertFalse((self.data / f"{garden}.sqlite").exists())
        self.assertEqual(self.rows(self.data / "deleted" / garden / f"{garden}.sqlite",
                                   "SELECT sender_id, body FROM messages ORDER BY seq"), before)

        kept = self.messages(orchard)
        self.kill_server(self.server)
        self.start_server()
        self.assertEqual([(room["id"], room["label"], room["agents"]) for room in self.rooms()["rooms"]],
                         [(orchard, "Orchard", ["rivet"])])
        self.assertEqual(self.messages(orchard), kept)
        self.say(orchard, "Are you still there?")
        self.answer("rivet", orchard, "Still here.")
        self.assertEqual(self.said(orchard)[-1], ("rivet", "Still here."))


if __name__ == "__main__":
    unittest.main()
