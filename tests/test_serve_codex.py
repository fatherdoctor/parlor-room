"""A wake through the Codex bridge, with the room, the bridge and an app-server as three programs.

`parlor-room serve` and `python3 -m parlor_room.codex_read_bridge` are the real ones and run as processes. Only the
Codex app-server is a stand-in: it listens on a Unix socket in a thread of the test and speaks the WebSocket form that
`UnixWebSocket` in `codex_adapter.py` expects. When it takes a wake line, it does what the line says with the real
member command, as an agent does. Every file and socket lies in a temporary folder.
"""

import base64
import contextlib
import hashlib
import http.client
import json
import os
import re
import secrets
import socket
import socketserver
import sqlite3
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

if not hasattr(socket, "SO_PEERCRED"):
    raise unittest.SkipTest("the room needs a system that names the owner of a socket")

from parlor_room.access import COOKIE, Access
from parlor_room.codex_read_bridge import HEALTH_REQUEST, CodexBridgeAdapter
from parlor_room.room.wake_paste import WAKE_LINE
from test_transcript_codex import THREAD, encode, meta, told

ROOT = Path(__file__).resolve().parents[1]
MEMBER = "codex-c"
ASK = f"@{MEMBER} please read"
ANSWER = "Two points."
WAIT = 15


class AppServer(socketserver.ThreadingUnixStreamServer):
    """The stand-in for the Codex app-server, with one thread and its queue, and the agent of that thread."""

    daemon_threads = True

    def __init__(self, path, member_file, status, rollout):
        self.member_file, self.status = member_file, status  # "idle", "active" or "notLoaded"
        self.rollout = rollout  # the saved file of the thread: no call of this stand-in lists its messages
        self.added = []  # the parameters of each `thread/queue/add`
        self.steered = []  # the parameters of each `turn/steer`
        self.steer = "taken"  # what a `turn/steer` gets: "taken", "refused" or "lost" (it arrives, no answer comes)
        self.waiting = []  # the lines that no turn has taken yet
        self.queue_lock = threading.Lock()
        self.finished = 0  # the turns that ended
        self.problems = []  # each one makes the test fail
        now = int(time.time())
        self.turns = [{"id": "turn-1", "status": "completed", "startedAt": now - 60, "completedAt": now - 30}]
        if status == "active":
            self.turns.insert(0, {"id": "turn-2", "status": "inProgress", "startedAt": now - 10})
        super().__init__(str(path), AppConnection)
        threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()

    def result(self, method, params):
        """The result of one call, or None for a call that the stand-in does not know."""
        if method == "initialize":
            return {}
        if params.get("threadId") != THREAD:
            return None
        if method == "thread/read":
            thread = {"id": THREAD, "status": {"type": self.status}, "model": "model-a", "reasoningEffort": "high",
                      "path": self.rollout}
            if self.status == "active":
                thread["activeTurn"] = self.turns[0]  # Only this answer names the turn that runs.
            return {"thread": thread}
        if method == "turn/steer":
            with self.queue_lock:
                self.steered.append(params)
            if self.steer == "taken":
                # The turn that runs reads the line now and goes on.
                threading.Thread(target=self.work, args=([params["input"][0]["text"]],), daemon=True).start()
                return {"turnId": params["expectedTurnId"]}
            return {}
        if method == "thread/queue/add":
            with self.queue_lock:
                self.added.append(params)
                self.waiting.append(params["input"][0]["text"])
                if self.status == "idle":
                    self.next_turn()
            return {}
        return None

    def end_turn(self):
        """The turn that runs ends, and the thread takes what waits in its queue."""
        with self.queue_lock:
            if self.status == "active":
                self.status = "idle"
                self.next_turn()

    def next_turn(self):
        lines, self.waiting = self.waiting, []
        threading.Thread(target=self.work, args=(lines,), daemon=True).start()

    def work(self, lines):
        try:
            for line in lines:
                command = re.search(r'"parlor-room (member [a-z]+)"', line)
                if command is None:
                    raise ValueError(f"The line names no member command: {line}")
                for trigger in re.findall(r"asks you: trigger ([0-9a-f]{32})", self.command(command[1].split())):
                    self.command(["member", "post", trigger], ANSWER)
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            self.problems.append(f"The agent failed: {error}")
        self.finished += 1

    def command(self, arguments, text=""):
        done = subprocess.run([sys.executable, "-B", "-m", "parlor_room", *arguments], cwd=ROOT, input=text, text=True,
                              capture_output=True, timeout=WAIT,
                              env={**os.environ, "PARLOR_ROOM_MEMBER": self.member_file})
        if done.returncode:
            raise ValueError(f"{arguments[:2]} ended with {done.returncode}: {done.stderr}")
        return done.stdout


class AppConnection(socketserver.StreamRequestHandler):
    """One WebSocket connection of the bridge: the handshake, then one JSON-RPC message in each frame."""

    def handle(self):
        try:
            self.upgrade()
            while (message := self.receive()) is not None:
                if "id" in message:
                    self.reply(message)
                elif message.get("method") != "initialized":
                    self.server.problems.append(f"Unexpected app-server call: {message.get('method')}")
        except OSError:
            pass  # The bridge was killed.
        except (ValueError, KeyError) as error:
            self.server.problems.append(f"The app-server cannot read the bridge: {error!r}")

    def upgrade(self):
        self.rfile.readline()
        headers = {}
        while (row := self.rfile.readline().strip()):
            name, _, value = row.partition(b":")
            headers[name.lower()] = value.strip()
        # The fixed GUID is that of RFC 6455, section 1.3.
        accept = base64.b64encode(hashlib.sha1(
            headers[b"sec-websocket-key"] + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest())
        self.wfile.write(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                         b"Sec-WebSocket-Accept: " + accept + b"\r\n\r\n")

    def receive(self):
        """The next message, or None at the end of the connection."""
        head = self.rfile.read(2)
        if len(head) < 2 or head[0] == 0x88:
            return None
        if head[0] != 0x81 or not head[1] & 0x80:
            raise ValueError("this is not one whole, masked text frame")
        length = head[1] & 0x7F
        if length >= 126:
            length = int.from_bytes(self.rfile.read(2 if length == 126 else 8), "big")
        mask, data = self.rfile.read(4), self.rfile.read(length)
        if len(data) < length:
            return None
        return json.loads(bytes(value ^ mask[index % 4] for index, value in enumerate(data)))

    def reply(self, message):
        method = message["method"]
        result = self.server.result(method, message["params"])
        answer = {"id": message["id"], "result": result}
        if method == "turn/steer" and self.server.steer == "lost":
            raise OSError("The connection ends before the answer")
        if method == "turn/steer" and self.server.steer == "refused":
            answer = {"id": message["id"], "error": {"code": -32600, "message": "no active turn to steer"}}
        elif result is None:
            self.server.problems.append(f"Unexpected app-server call: {method}")
            answer = {"id": message["id"], "error": {"code": -32601, "message": "Method not found"}}
        data = json.dumps(answer).encode()
        size = bytes((len(data),)) if len(data) < 126 else b"\x7e" + struct.pack("!H", len(data))
        self.wfile.write(b"\x81" + size + data)


@unittest.skipUnless(os.geteuid(), "requires an unprivileged socket peer")
class ServeCodexTests(unittest.TestCase):
    def open_house(self, status="idle"):
        """A fresh room with its bridge and app-server. A second call in one test replaces the first house."""
        folder = tempfile.TemporaryDirectory(prefix="room-codex-")  # It has the mode 0700.
        self.addCleanup(folder.cleanup)
        self.folder, self.programs = Path(folder.name), {}
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            self.port = free.getsockname()[1]
        uid, token = os.getuid(), secrets.token_hex(32)
        self.read_socket = self.folder / "read.sock"
        self.wake_switch = Path(self.private("wake.enabled", "enabled\n"))
        member_file = self.private("member.json", {
            "id": MEMBER, "room": "desk", "kind": "local", "console_uid": uid,
            "socket": str(self.folder / "desk.sock"), "token_file": self.private("member.token", token + "\n")})
        self.private("bridge.json", {
            "app_socket": str(self.folder / "app.sock"), "thread": THREAD, "read_socket": str(self.read_socket),
            "caller_uid": uid, "wake_enable_file": str(self.wake_switch),
            "stamp_file": str(self.folder / "wake.stamp"), "member_file": member_file})
        self.private("config.json", {
            "binds": ["127.0.0.1"], "port": self.port, "hosts": [f"127.0.0.1:{self.port}"],
            "clients": ["127.0.0.1/32"], "access_file": str(self.folder / "access.json"),
            "wake_ledger": str(self.folder / "wakes.jsonl"),
            "sessions": [{"id": MEMBER, "provider": "codex", "label": "Codex", "read_socket": str(self.read_socket),
                          "owner_uid": uid}],
            "rooms": [{"id": "desk", "label": "Desk", "kind": "local", "form": "group", "waker": "room",
                       "database": str(self.folder / "desk.sqlite3"), "member_socket": str(self.folder / "desk.sock"),
                       "members": [{"session": MEMBER, "handle": MEMBER, "wake_socket": str(self.read_socket),
                                    "token_sha256": hashlib.sha256(token.encode()).hexdigest()}]}]})
        access = Access(str(self.folder / "access.json"))
        self.cookie = f"{COOKIE}={access.redeem(access.issue())}"

        # The two messages of the thread are in its saved file, below the Codex folder of the bridge.
        sessions = self.folder / "codex" / "sessions"
        sessions.mkdir(parents=True)
        rollout = sessions / "rollout.jsonl"
        rollout.write_bytes(encode(meta()) + encode(told("What is the plan?", role="user", id="item-1", hours=2))
                            + encode(told("The plan has two parts.", id="item-2")))
        self.app = AppServer(self.folder / "app.sock", member_file, status, str(rollout))
        # The cleanups run from the last to the first: the programs end, then the app-server, then this look at it.
        self.addCleanup(self.assertEqual, self.app.problems, [])
        self.addCleanup(self.app.server_close)
        self.addCleanup(self.app.shutdown)
        self.start_bridge()
        self.start("serve", "parlor_room", "serve", str(self.folder / "config.json"))
        self.until(lambda: self.http("GET", "/api/sessions")[0] == 200, "the server does not answer")

    def private(self, name, content):
        path = self.folder / name
        path.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")
        path.chmod(0o600)
        return str(path)

    def start(self, name, *arguments):
        with open(self.folder / f"{name}.log", "ab") as log:
            program = subprocess.Popen([sys.executable, "-B", "-m", *arguments], cwd=ROOT, stdin=subprocess.DEVNULL,
                                       stdout=log, stderr=log,
                                       env={**os.environ, "CODEX_HOME": str(self.folder / "codex")})
        self.programs[name] = program
        self.addCleanup(self.kill, program)

    def start_bridge(self):
        self.start("bridge", "parlor_room.codex_read_bridge", str(self.folder / "bridge.json"))
        bridge = CodexBridgeAdapter(str(self.read_socket), os.getuid())
        self.until(lambda: bridge.exchange(HEALTH_REQUEST, 1024)["up"], "the bridge does not answer")

    @staticmethod
    def kill(program):
        program.kill()  # This does nothing to a program that has ended.
        program.wait(timeout=WAIT)

    def until(self, look, what):
        deadline = time.monotonic() + WAIT
        while True:
            try:
                found = look()
            except (OSError, RuntimeError, http.client.HTTPException):
                found = None
            if found:
                return
            ended = [name for name, program in self.programs.items() if program.poll() is not None]
            if ended or self.app.problems or time.monotonic() > deadline:
                logs = "\n".join(f"== {name}\n{(self.folder / f'{name}.log').read_text(encoding='utf-8')[-2000:]}"
                                 for name in self.programs)
                self.fail(f"{what}; ended: {ended}; problems: {self.app.problems}\n{logs}")
            time.sleep(0.05)

    def http(self, method, path, body=None):
        """Return the status and the JSON of an answer. Of an event stream it is the first event."""
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=WAIT)
        try:
            connection.request(method, path, None if body is None else json.dumps(body), {
                "Origin": f"http://127.0.0.1:{self.port}", "Cookie": self.cookie, "Content-Type": "application/json"})
            with connection.getresponse() as answer:
                if answer.getheader("Content-Type", "").startswith("text/event-stream"):
                    return answer.status, json.loads(next(line for line in answer if line.startswith(b"data: "))[6:])
                return answer.status, json.loads(answer.read())
        finally:
            connection.close()

    def ask(self):
        status, answer = self.http("POST", "/api/room/send",
                                   {"room": "desk", "text": ASK, "client_msg_id": secrets.token_hex(16)})
        self.assertEqual(status, 200, answer)

    def bodies(self):
        status, answer = self.http("GET", "/api/room/history?room=desk&before=999999")
        self.assertEqual(status, 200, answer)
        return [message["text"] for message in answer["messages"]]

    def wakes(self):
        with contextlib.closing(sqlite3.connect(self.folder / "desk.sqlite3", timeout=5)) as database:
            return database.execute("SELECT state, reason FROM wake_state").fetchall()

    def assert_answered_after_one_wake(self, steered=0, added=1):
        self.until(lambda: self.app.finished, "the agent did not end its turn")
        self.assertEqual(self.bodies(), [ASK, ANSWER])
        self.assertEqual((len(self.app.steered), len(self.app.added)), (steered, added))

    def assert_only_the_fixed_line(self, params):
        self.assertEqual(params["input"], [{"type": "text", "text": WAKE_LINE, "text_elements": []}])
        # "read" is a word of the fixed line too.
        for word in (MEMBER, "please"):
            self.assertNotIn(word, json.dumps(params))

    def assert_no_more_lines(self):
        """The turn ends, and no other line comes in the time of the room's next look (5 seconds after `busy`)."""
        before = len(self.app.steered), len(self.app.added)
        self.app.end_turn()
        time.sleep(7)
        self.assertEqual((len(self.app.steered), len(self.app.added)), before)

    def wake(self, **keys):
        """Send one wake request to the bridge as a room does, and return the answer."""
        request = {"type": "wake", "id": secrets.token_hex(16), **keys}
        with socket.socket(socket.AF_UNIX) as room:
            room.settimeout(WAIT)
            room.connect(str(self.read_socket))
            room.sendall(json.dumps(request).encode() + b"\n")
            answer = json.loads(room.makefile("rb").readline())
        self.assertEqual(answer.pop("id"), request["id"])
        return answer

    def test_an_idle_thread_gets_the_fixed_line_once_and_the_agent_answers(self):
        self.open_house()
        self.ask()
        self.assert_answered_after_one_wake()
        self.assert_only_the_fixed_line(self.app.added[0])

    def test_the_operators_message_reaches_the_turn_that_runs_once(self):
        self.open_house("active")
        self.ask()
        # The agent answers while its turn still runs: nothing waited for the end of the turn or for the queue.
        self.assert_answered_after_one_wake(steered=1, added=0)
        self.assertEqual(self.app.status, "active")
        params = self.app.steered[0]
        self.assertEqual((params["threadId"], params["expectedTurnId"]), (THREAD, "turn-2"))
        self.assert_only_the_fixed_line(params)
        self.assert_no_more_lines()
        self.assertEqual(self.bodies(), [ASK, ANSWER])

    def test_a_turn_that_refuses_the_line_gets_it_from_the_queue_once(self):
        self.open_house("active")
        self.app.steer = "refused"
        self.ask()
        self.until(lambda: self.app.added, "the refused line did not come into the queue")
        self.assertEqual((len(self.app.steered), self.app.finished), (1, 0))
        self.app.end_turn()
        self.assert_answered_after_one_wake(steered=1, added=1)
        self.assert_only_the_fixed_line(self.app.added[0])
        self.assert_no_more_lines()

    def test_a_line_whose_answer_is_lost_is_never_sent_again(self):
        self.open_house("active")
        self.app.steer = "lost"
        self.ask()
        self.until(lambda: [state for state, _ in self.wakes()] == ["uncertain"], "the room does not know the doubt")
        self.assertEqual((len(self.app.steered), self.app.added), (1, []))
        self.assert_no_more_lines()
        self.assertEqual(self.bodies(), [ASK], "the message stays in the room")

    def test_only_the_operators_wake_reaches_a_turn(self):
        for keys in ({"cause": "auto"}, {"cause": "auto", "turn": True}):
            with self.subTest(keys):
                self.open_house("active")
                self.assertEqual(self.wake(**keys), {"accepted": True})
                self.assertEqual((self.app.steered, len(self.app.added), self.app.finished), ([], 1, 0))
                self.assert_only_the_fixed_line(self.app.added[0])

    def test_a_wake_that_the_bridge_refuses_adds_no_line_and_the_message_stays(self):
        for case, status, reason in (("the enable file is gone", "idle", "off"),
                                     ("the thread is not loaded", "notLoaded", "unavailable")):
            with self.subTest(case):
                self.open_house(status)
                if reason == "off":
                    self.wake_switch.unlink()
                self.ask()
                self.until(lambda reason=reason: self.wakes() == [("deferred", reason)], "the room got no clear no")
                self.assertEqual(self.app.added, [])
                self.assertEqual(self.bodies(), [ASK])

    def test_a_killed_bridge_starts_again_and_wakes_the_agent(self):
        # No wake comes before the kill: a second one would have to wait for the floor of 10 seconds.
        self.open_house()
        self.kill(self.programs["bridge"])
        self.assertTrue(stat.S_ISSOCK(self.read_socket.lstat().st_mode), "the kill left no socket in the way")
        self.start_bridge()
        self.ask()
        self.assert_answered_after_one_wake()

    def test_one_socket_serves_the_chat_and_the_wake(self):
        self.open_house()
        self.ask()
        self.assert_answered_after_one_wake()

        def chat():
            status, snapshot = self.http("GET", f"/api/events?session={MEMBER}")
            self.assertEqual(status, 200, snapshot)
            return [(event["role"], event["text"]) for event in snapshot["events"]]

        self.until(lambda: chat() == [("user", "What is the plan?"), ("assistant", "The plan has two parts.")],
                   "the chat does not list the messages of the thread")
        _, snapshot = self.http("GET", f"/api/events?session={MEMBER}")
        self.assertEqual(snapshot.get("context"), {"model": "model-a", "effort": "high"})


if __name__ == "__main__":
    unittest.main()
