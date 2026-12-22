"""The real command: `parlor-room serve` with a room in its configuration, and three invented agents beside it.

Every other test of the room starts the part that it looks at. This one starts nothing of the room itself: when the
server does not open the member socket, does not wake a member or does not list the room, a test here fails. The three
agents are invented: each has a wake socket of its own and answers with the real member command's functions. Every
file and socket lies in a temporary folder. No provider and no session is started.
"""

import contextlib
import hashlib
import http.client
import json
import os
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

from parlor_room import terminal_owner
from parlor_room.access import Access
from parlor_room.room import cli

ROOT = Path(__file__).resolve().parents[1]
HOST = "parlor-room.test"
AGENTS = ("rivet", "moss", "scout")
WAIT = 15


class Agent(socketserver.UnixStreamServer):
    """The owner's side of one invented member: it takes a wake, reads the room and does what `act` says."""

    def __init__(self, folder, name):
        self.name, self.wakes, self.heard, self.act = name, [], [], None
        self.member_file = folder / f"{name}.json"
        super().__init__(str(folder / f"{name}.wake"), Wake)
        threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()

    def call(self, verb, **fields):
        return cli.call(cli.load_member(str(self.member_file)), verb, **fields)

    def work(self):
        for trigger in self.call("read", after=None, limit=20)["triggers"]:
            self.heard.append(trigger["body"])
            if self.act is not None:
                self.act(self, trigger["trigger"])


class Wake(socketserver.StreamRequestHandler):
    def handle(self):
        request = json.loads(self.rfile.readline())
        self.server.wakes.append(request["type"])
        self.wfile.write(json.dumps({"id": request["id"], "accepted": True}).encode() + b"\n")
        threading.Thread(target=self.server.work, daemon=True).start()


def reply(text):
    return lambda agent, trigger: agent.call("post", trigger=trigger, client_msg_id=cli.reply_id(trigger), body=text)


class ServeTests(unittest.TestCase):
    def setUp(self):
        if not hasattr(socket, "SO_PEERCRED"):
            self.skipTest("the member socket needs SO_PEERCRED")
        if os.getuid() == 0 or terminal_owner.process_identity(os.getpid(), os.getuid()) is None:
            self.skipTest("needs an unprivileged account and a readable process table")
        folder = tempfile.TemporaryDirectory(prefix="room-serve-")
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            self.port = free.getsockname()[1]
        members = []
        for name in AGENTS:
            token = hashlib.sha256(name.encode()).hexdigest()
            self.private(f"{name}.token", token + "\n")
            self.private(f"{name}.json", json.dumps(
                {"id": name, "room": "desk", "kind": "local", "console_uid": os.getuid(),
                 "socket": str(self.folder / "desk.sock"), "token_file": str(self.folder / f"{name}.token")}))
            members.append({"runner": {"id": name, "label": name.title(), "provider": "codex", "uid": os.getuid()},
                            "handle": name, "wake_socket": str(self.folder / f"{name}.wake"),
                            "token_sha256": hashlib.sha256(token.encode()).hexdigest()})
        # A live member beside the three: a session of the server, with an invented transcript and no agent behind it.
        transcript = self.private("clerk.jsonl", "")
        members.append({"session": "clerk", "handle": "clerk", "token_sha256": "0" * 64})
        self.config = self.private("config.json", json.dumps({
            "binds": ["127.0.0.1"], "port": self.port, "hosts": [f"{HOST}:{self.port}"], "clients": ["127.0.0.1/32"],
            "access_file": str(self.folder / "access.json"),
            "sessions": [{"id": "clerk", "provider": "claude", "label": "Clerk", "transcript": str(transcript),
                          "owner_uid": os.getuid()}],
            "wake_ledger": str(self.folder / "wakes.jsonl"),
            "rooms": [{"id": "desk", "label": "Desk", "kind": "local", "form": "group", "waker": "room",
                       "database": str(self.folder / "desk.sqlite3"), "member_socket": str(self.folder / "desk.sock"),
                       "members": members}]}))
        access = Access(str(self.folder / "access.json"))
        self.cookie = f"parlor_room_operator={access.redeem(access.issue())}"
        self.agents = {name: Agent(self.folder, name) for name in AGENTS}
        for agent in self.agents.values():
            self.addCleanup(agent.server_close)
            self.addCleanup(agent.shutdown)
        self.start()

    def private(self, name, text):
        path = self.folder / name
        path.write_text(text, encoding="utf-8")
        path.chmod(0o600)
        return path

    def start(self):
        self.log = open(self.folder / "server.log", "ab")
        self.addCleanup(self.log.close)
        self.server = subprocess.Popen([sys.executable, "-B", "-m", "parlor_room", "serve", str(self.config)], cwd=ROOT,
                                       stdin=subprocess.DEVNULL, stdout=self.log, stderr=self.log)
        self.addCleanup(self.end, signal.SIGKILL)
        self.until(self.listed, "the server does not answer")

    def end(self, how):
        if self.server.poll() is None:
            self.server.send_signal(how)
        self.server.wait(timeout=WAIT)

    def until(self, look, what):
        deadline = time.monotonic() + WAIT
        while True:
            try:
                found = look()
            except (OSError, http.client.HTTPException):
                found = None
            if found:
                return found
            if self.server.poll() is not None or time.monotonic() > deadline:
                self.fail(f"{what}\n{(self.folder / 'server.log').read_text(encoding='utf-8')[-2000:]}")
            time.sleep(0.05)

    def http(self, method, path, body=None):
        """Return the status and the JSON of an answer. Of an event stream it is the first event."""
        host = f"{HOST}:{self.port}"
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=WAIT)
        try:
            connection.request(method, path, None if body is None else json.dumps(body), {
                "Host": host, "Origin": f"http://{host}", "Cookie": self.cookie, "Content-Type": "application/json"})
            with connection.getresponse() as answer:
                if answer.getheader("Content-Type", "").startswith("text/event-stream"):
                    return answer.status, json.loads(next(line for line in answer if line.startswith(b"data: "))[6:])
                return answer.status, json.loads(answer.read())
        finally:
            connection.close()

    def listed(self):
        status, answer = self.http("GET", "/api/sessions")
        return status == 200 and answer["sessions"]

    def snapshot(self):
        status, answer = self.http("GET", "/api/room/events?room=desk")
        self.assertEqual(status, 200, answer)
        return answer

    def post(self, path, **body):
        return self.http("POST", path, {"room": "desk", **body})

    def say(self, text, number):
        status, answer = self.post("/api/room/send", text=text, client_msg_id=f"{number:032x}")
        self.assertEqual(status, 200, answer)

    def bodies(self):
        # Not the stream: the server has eight for everybody, and sees the end of one only at its next event.
        status, answer = self.http("GET", "/api/room/history?room=desk&before=999999")
        self.assertEqual(status, 200, answer)
        return [message["text"] for message in answer["messages"]]

    def wake_states(self, statement="SELECT state FROM wake_state"):
        with contextlib.closing(sqlite3.connect(self.folder / "desk.sqlite3", timeout=5)) as database, database:
            return [row[0] for row in database.execute(statement)]

    def test_everyone_is_asked_and_a_restart_keeps_the_room(self):
        room = self.listed()[1]
        members = room.pop("members")
        self.assertEqual(room, {"id": "desk", "label": "Desk", "kind": "room", "form": "group", "room_kind": "local"})
        self.assertEqual([member["id"] for member in members], ["rivet", "moss", "scout", "clerk"])
        self.agents["moss"].act = reply("I read it. Two points.")
        self.say("@everyone please look at the plan", 1)
        for agent in self.agents.values():
            self.until(lambda agent=agent: agent.heard, f"{agent.name} was not woken")
        self.until(lambda: "I read it. Two points." in self.bodies(), "the answer is not in the room")
        # The two that say nothing have an open ask: the room shows them at work, and nothing waits for them.
        # The server writes down a wake after the agent took it, so the sign can come a moment after `heard`.
        busy = {"rivet": True, "moss": False, "scout": True, "clerk": False}
        self.until(lambda: {member["id"]: member["running"] for member in self.snapshot()["members"]} == busy,
                   "the wrong members show as busy")

        for how in (signal.SIGTERM, signal.SIGKILL):  # a stop, and a crash that leaves the member socket behind
            with self.subTest(how=how):
                self.end(how)
                self.start()
                self.assertEqual(self.bodies()[:2], ["@everyone please look at the plan", "I read it. Two points."])
        self.agents["scout"].act = reply("Still here.")
        self.say("@scout are you there?", 2)
        self.until(lambda: "Still here." in self.bodies(), "a member does not reach the room after the restart")

    def test_the_room_knows_the_sessions_of_the_server(self):
        # Without this link a live member is a stranger to the room: no wake, no read, and no way to its chat.
        clerk = next(member for member in self.snapshot()["members"] if member["id"] == "clerk")
        self.assertEqual((clerk["label"], clerk["session"]), ("Clerk", "clerk"))

    def test_an_ask_that_reached_nobody_goes_out_after_a_restart(self):
        # The next message would start the wakes of the room too. Here nobody writes one.
        here, away = self.folder / "scout.wake", self.folder / "scout.away"
        here.rename(away)
        self.say("@scout please look at the plan", 1)
        self.until(lambda: self.wake_states() == ["deferred"], "the room did not try to wake the member")
        self.end(signal.SIGKILL)
        # As if the crash came before the first attempt. A kill at a moment of its own would sometimes hit the attempt,
        # and a wake that was on its way is never repeated.
        self.wake_states("DELETE FROM wake_state")
        (self.folder / "wakes.jsonl").unlink(missing_ok=True)
        away.rename(here)
        self.assertEqual(self.agents["scout"].wakes, [])
        self.start()
        self.until(lambda: self.agents["scout"].heard, "nobody looked at the open ask after the restart")

    def test_the_menu_of_a_face_works(self):
        self.assertEqual(self.snapshot()["offers"], ["nudge", "mute", "remove", "add"])
        self.assertEqual(self.post("/api/room/mute", member="rivet", muted=True)[0], 200)
        self.assertEqual(self.post("/api/room/remove", member="moss")[0], 200)
        self.say("@everyone who is here?", 3)
        self.until(lambda: self.agents["scout"].heard, "the member that is left was not woken")
        self.assertEqual((self.agents["rivet"].wakes, self.agents["moss"].wakes), ([], []))
        self.assertEqual([member["id"] for member in self.snapshot()["removed"]], ["moss"])
        self.assertEqual(self.post("/api/room/add", member="moss")[0], 200)
        after = self.snapshot()
        self.assertEqual((after["removed"], "moss" in [member["id"] for member in after["members"]]), ([], True))
        # The ask of the agent that was just woken is open and read, so there is nothing to nudge it for.
        self.assertEqual(self.post("/api/room/nudge", member="scout"), (200, {"state": "nothing"}))

    def test_a_room_that_cannot_open_stops_the_start(self):
        self.end(signal.SIGTERM)
        (self.folder / "desk.sock").unlink(missing_ok=True)
        (self.folder / "desk.sock").write_text("no socket")
        done = subprocess.run([sys.executable, "-B", "-m", "parlor_room", "serve", str(self.config)], cwd=ROOT,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=WAIT)
        self.assertEqual(done.returncode, 1)
        self.assertIn("The room does not start", done.stderr)
        self.assertEqual((self.folder / "desk.sock").read_text(), "no socket")


if __name__ == "__main__":
    unittest.main()
