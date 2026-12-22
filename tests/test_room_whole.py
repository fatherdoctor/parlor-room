"""The whole room: one person and three invented agents over real local sockets and a scratch database.

No module of the room is a fake. The person uses the HTTP routes. Two agents are live members: each has its member file,
the calls of the member command, and a wake endpoint. The third is a runner member: the real runner starts a real process
for each wake, and that process is tests/fake_cli.py. Only two things stand in for the agents' own side: the wake
endpoint of a live member, because the real one types into a terminal, and the program of the runner. The clock is
simulated, so two hours pass at once.

A difference between two modules is a finding. Its test is an expected failure that carries the text of the finding.

`python3 tests/test_room_whole.py --serve` runs the same room for tests/test_room_browser.js. All names, tokens and
messages are invented, and every file and socket lies in a temporary folder.
"""

import contextlib
import dataclasses
import hashlib
import http.client
import io
import json
import os
import secrets
import socket
import socketserver
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

if not hasattr(socket, "SO_PEERCRED"):
    raise unittest.SkipTest("the room needs a system that names the owner of a socket")

from parlor_room import audit, server, terminal_owner
from parlor_room.access import COOKIE
from parlor_room.local_socket import unix_server
from parlor_room.room import cli, members, pipeline, policy, runner, store, wake, wake_ledger
from parlor_room.room.pipeline import PostContext, Principal
from parlor_room.sessions import Settings

ROOT = Path(__file__).resolve().parents[1]
NOW = 1797724800.0
MINUTE, HOUR = 60, 3600

LIVE = {"reviewer": ("claude-a", "claude"), "checker": ("gemini-b", "gemini")}  # handle -> session ID, provider
PLANNER = "planner-b"
TOKENS = {"claude-a": "a1" * 32, "gemini-b": "b2" * 32, PLANNER: "c3" * 32}

NO_START = ("Finding: `parlor-room serve` never starts the room. parlor_room/server.py:585-594 starts only the HTTP "
            "servers, while parlor_room/room/members.py:18-19 and parlor_room/room/wake.py:20 leave it to the start "
            "code to set Site.settings, to call members.serve and to start the wake controller. No member socket opens.")
NO_ENTRY = ("Finding: the page can never open the room. parlor_room/sessions_api.py:6-15 lists the sessions only, while "
            "parlor_room/web/room-feed/index.js:464-466 opens the entry of /api/sessions with the kind \"room\".")

# The program of the runner. It takes the arguments of the provider's CLI, answers each open ask of its prompt once, and
# leaves the output to tests/fake_cli.py. An image that the runner fetched shows as its hash in the reply.
PROGRAM = """#!{python}
import hashlib, json, re, subprocess, sys
args = sys.argv
seen = "".join(" saw " + hashlib.sha256(open(args[at + 1], "rb").read()).hexdigest()
               for at, arg in enumerate(args) if arg == "--image")
asks = re.findall("^- ([0-9a-f]{{32}})$", sys.stdin.read(), re.MULTILINE)
answer = {{"replies": [{{"trigger": ask, "body": "Planned for " + ask + seen}} for ask in asks], "state": None}}
sys.exit(subprocess.run([sys.executable, {fake!r}, "--message", json.dumps(answer), "--sleep", "{seconds}",
                         "--last", args[args.index("--output-last-message") + 1]],
                        stdin=subprocess.DEVNULL).returncode)
"""


def until(check, what, seconds=20):
    """Wait for another thread or process; return the first true answer of `check`."""
    deadline = time.monotonic() + seconds
    while not (found := check()):
        if time.monotonic() > deadline:
            raise AssertionError(what)
        time.sleep(0.02)
    return found


def png():
    """A valid gray PNG of 4 by 3 pixels."""
    def chunk(name, body=b""):
        return struct.pack(">I", len(body)) + name + body + struct.pack(">I", zlib.crc32(name + body))

    return b"".join((b"\x89PNG\r\n\x1a\n", chunk(b"IHDR", struct.pack(">IIBBBBB", 4, 3, 8, 0, 0, 0, 0)),
                     chunk(b"IDAT", zlib.compress(bytes(5) * 3)), chunk(b"IEND")))


def private(path, text, mode=0o600):
    path.write_text(text, encoding="utf-8")
    path.chmod(mode)
    return str(path)


def configuration(folder, uid, port=0):
    """The configuration of a site with one room, as the administrator writes it."""
    def member(member_id, handle, **fields):
        return {"handle": handle, "wake_socket": str(folder / f"{handle}.sock"),
                "token_sha256": hashlib.sha256(TOKENS[member_id].encode()).hexdigest(), **fields}

    return {
        "bind": "127.0.0.1", "port": port, "hosts": [f"127.0.0.1:{port}"], "clients": ["127.0.0.1/32"],
        "access_file": str(folder / "access.json"),
        "sessions": [{"id": session, "provider": provider, "label": handle.title(), "owner_uid": uid,
                      "transcript": str(folder / f"{session}.jsonl")} for handle, (session, provider) in LIVE.items()],
        "rooms": [{"id": "desk", "label": "Desk", "database": str(folder / "rooms" / "desk.sqlite3"),
                   "member_socket": str(folder / "desk.sock"),
                   "members": [*(member(session, handle, session=session) for handle, (session, _) in LIVE.items()),
                               member(PLANNER, "planner", runner={"id": PLANNER, "label": "Planner",
                                                                  "provider": "codex", "uid": uid})]}]}


class WakeEndpoint(socketserver.BaseRequestHandler):
    """The owner's side of a live member: it notes each wake and answers as the agent's terminal would."""

    def handle(self):
        agent = self.server.agent
        with self.request.makefile("rb") as stream:
            request = json.loads(stream.readline())
        agent.requests += 1
        agent.hold.wait(10)
        answer = {"accepted": False, "reason": "busy"} if agent.busy else {"accepted": True}
        agent.woken += not agent.busy
        with contextlib.suppress(OSError):
            self.request.sendall(json.dumps({"id": request["id"], **answer}).encode() + b"\n")


class Agent:
    """One live member. It speaks to the room as the member command does."""

    def __init__(self, handle, member):
        self.handle, self.member = handle, member
        self.requests = self.woken = 0  # the wake requests that arrived, and those that it took
        self.busy = False
        self.hold = threading.Event()  # while it is clear, a wake gets no answer
        self.hold.set()

    def call(self, verb, **fields):
        return cli.call(self.member, verb, **fields)

    def read(self):
        return self.call("read", after=None, limit=20)

    def asks(self):
        """The open asks, each as its trigger."""
        return [item["trigger"] for item in self.read()["triggers"]]

    def reply(self, trigger, body):
        return self.call("post", trigger=trigger, client_msg_id=cli.reply_id(trigger), body=body)["seq"]


class WholeRoom:
    """The running room: its server, member socket and wake controller, two live agents and a runner."""

    def __init__(self, folder, clock, kind="local", call_seconds=0):
        self.folder, self.clock, self.kind, self.call_seconds = folder, clock, kind, call_seconds
        self.uid = os.geteuid()

    def __enter__(self):
        with contextlib.ExitStack() as stack:
            self.open(stack)
            self.stack = stack.pop_all()
        return self

    def __exit__(self, *error):
        return self.stack.__exit__(*error)

    def open(self, stack):
        # What is entered last ends first: the page, the controller, the runner's last call, then the sockets.
        wake.Controller.stop()
        stack.callback(store.configure, ())
        for owner, name, value in (
                (store, "CLOCK", self.clock), (pipeline, "CLOCK", self.clock), (runner, "CLOCK", self.clock),
                (audit, "_STRICT_FIELDS", True), (members, "POLL_SECONDS", 0.01),
                (wake_ledger, "LEDGER", wake_ledger.Ledger())):
            stack.enter_context(patch.object(owner, name, value))
        # The runner starts its calls with `python -m parlor_room...` from its own folder.
        stack.enter_context(contextlib.chdir(ROOT))
        # The audit records go to standard error.
        stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
        self.settings = Settings(configuration(self.folder, self.uid))
        if self.kind != "local":
            # The configuration refuses a shared room in this version (site_config.py), so its record is changed here.
            self.settings.room = dataclasses.replace(self.settings.room, kind=self.kind)
            self.settings.rooms = (self.settings.room,)
            store.configure(self.settings.rooms)
        # The start code of the server does not do the next steps yet: see NO_START.
        stack.enter_context(patch.object(members.Site, "settings", self.settings))
        stack.callback(wake.Controller.stop)
        stack.callback(self.close_socket)
        self.open_socket()
        self.agents = {}
        for handle, (session, _) in LIVE.items():
            agent = self.agents[handle] = Agent(handle, cli.load_member(self.member_file(session)))
            endpoint = unix_server(self.folder / f"{handle}.sock", WakeEndpoint)
            endpoint.agent = agent
            self.serve(stack, endpoint)
        self.start_runner(stack)
        stack.callback(wake.Controller.stop)
        self.server = server.Server(self.settings)
        self.origin = f"http://127.0.0.1:{self.server.server_port}"
        self.settings.hosts = frozenset({self.origin.removeprefix("http://")})
        self.cookie = self.sign_in()
        self.serve(stack, self.server)

    @staticmethod
    def serve(stack, listener):
        threading.Thread(target=listener.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        stack.callback(listener.server_close)
        stack.callback(listener.shutdown)

    def member_file(self, member_id):
        token = private(self.folder / f"{member_id}.token", TOKENS[member_id] + "\n")
        return private(self.folder / f"{member_id}.json", json.dumps({
            "id": member_id, "room": "desk", "kind": "local", "console_uid": self.uid,
            "socket": str(self.folder / "desk.sock"), "token_file": token}))

    def start_runner(self, stack):
        state = self.folder / "runner"
        state.mkdir(mode=0o700)
        program = PROGRAM.format(python=sys.executable, fake=str(ROOT / "tests" / "fake_cli.py"),
                                 seconds=self.call_seconds)
        # "owner", because no CLI version is proven for the read-only access and such a runner starts no call.
        self.runner = runner.Runner(runner.Config.checked({
            "member_file": self.member_file(PLANNER), "endpoint": str(self.folder / "planner.sock"),
            "caller_uid": self.uid, "enable_file": private(self.folder / "runner-enabled", "enabled\n"),
            "state_dir": str(state), "provider": "codex", "access": "owner", "acknowledge_after": 0,
            "command": private(self.folder / "program", program, 0o700)}))
        stack.callback(self.runner.close)
        endpoint = unix_server(self.folder / "planner.sock", runner.RunnerHandler)
        endpoint.runner = self.runner
        self.serve(stack, endpoint)
        stack.callback(until, self.runner_rests, "the runner did not end its last call")

    def runner_rests(self):
        states = {entry["state"] for entry in list(self.runner.journal.entries.values())}
        return self.runner.turn is None and states <= {"done", "nothing", "not_started", "abandoned"}

    def open_socket(self):
        threading.Thread(target=members.serve, args=("desk",), daemon=True).start()
        until(lambda: "desk" in members.Listener.serving, "the member socket did not open")

    def close_socket(self):
        if listener := members.Listener.serving.get("desk"):
            listener.stop()
        until(lambda: not (self.folder / "desk.sock").exists(), "the member socket did not close")

    def restart(self):
        """The room process ends and a new one starts on the same files. Return the old controllers: a wake that one of
        them has sent is still on its way, as it is when a process ends."""
        with wake.Controller.guard:
            old = list(wake.Controller.rooms.values())
            wake.Controller.rooms, wake.Controller.locks = {}, {}
        for controller in old:
            controller.stopping = True
        self.close_socket()
        store.configure(self.settings.rooms)
        self.open_socket()
        return old

    # The person, over HTTP.

    def sign_in(self):
        return self.settings.access.redeem(self.settings.access.issue())

    def request(self, method, path, body=None, kind="application/json", **headers):
        """One request of the page; return its status and the bytes of its answer."""
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
        try:
            connection.request(method, path, body, {
                "Origin": self.origin, "Content-Type": kind, "Cookie": f"{COOKIE}={self.cookie}", **headers})
            response = connection.getresponse()
            return response.status, response.read()
        finally:
            connection.close()

    def post(self, path, **body):
        status, answer = self.request("POST", path, json.dumps(body))
        return status, json.loads(answer)

    def say(self, text, **fields):
        """The person sends one message; return its number."""
        status, answer = self.post("/api/room/send", room="desk", text=text,
                                   **{"client_msg_id": secrets.token_hex(16), **fields})
        if status != 200:
            raise AssertionError(f"the message was refused: {status} {answer}")
        return answer["seq"]

    def press(self, word, agent, **fields):
        """One entry of the menu at a face."""
        return self.post(f"/api/room/{word}", room="desk", member=agent.member.id, **fields)

    def snapshot(self):
        """The first event of the page's own stream."""
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
        try:
            connection.request("GET", "/api/room/events?room=desk", headers={"Cookie": f"{COOKIE}={self.cookie}"})
            response = connection.getresponse()
            while line := response.readline():
                if line.startswith(b"data: "):
                    return json.loads(line.removeprefix(b"data: "))
            raise AssertionError("the stream ended without a snapshot")
        finally:
            connection.close()

    # The room.

    def look(self):
        """One whole pass of the wake controller. When it returns, every wake that is due now was asked for."""
        wake.Controller.run("desk")

    def rows(self, sql, *params):
        with store.transaction("desk") as tx:
            return [tuple(row) for row in tx.execute(sql, params)]

    def replies(self):
        """The final replies of the agents, each as the member and the text."""
        return self.rows("SELECT sender_id, body FROM messages WHERE kind = 'message' AND sender_role = 'agent'"
                         " ORDER BY seq")


class RoomCase(unittest.TestCase):
    kind = "local"

    def setUp(self):
        uid = os.geteuid()
        if uid == 0 or terminal_owner.process_identity(os.getpid(), uid) is None:
            self.skipTest("needs an unprivileged account and a readable process table")
        folder = self.enterContext(tempfile.TemporaryDirectory(prefix="room-whole-"))
        self.now = NOW
        self.room = self.enterContext(WholeRoom(Path(folder), lambda: self.now, self.kind))
        self.reviewer, self.checker = self.room.agents.values()

    def tearDown(self):
        """No case stores a message twice, and no ask gets two replies. Every text of a test is its own."""
        self.assertEqual(self.room.rows("SELECT sender_id, body FROM messages WHERE kind = 'message'"
                                        " GROUP BY sender_id, body HAVING COUNT(*) > 1"), [])
        self.assertEqual(self.room.rows("SELECT trigger_id FROM messages WHERE trigger_id IS NOT NULL"
                                        " GROUP BY trigger_id HAVING COUNT(*) > 1"), [])

    def later(self, seconds):
        self.now += seconds
        self.room.look()

    def refused(self, code, word, call, *args, **fields):
        with self.assertRaises(cli.Refused) as caught:
            call(*args, **fields)
        self.assertEqual((caught.exception.code, caught.exception.error), (code, word))

    def ask(self, agent, text):
        """The person asks one agent; return the one open ask that the agent reads."""
        self.room.say(f"@{agent.handle} {text}")
        self.room.look()
        trigger, = agent.asks()
        return trigger


class AskTests(RoomCase):
    def test_a_name_wakes_one_agent_that_replies_once(self):
        trigger = self.ask(self.reviewer, "please review the draft")
        self.reviewer.reply(trigger, "Reviewed.")
        self.refused(409, "trigger_consumed", self.reviewer.call, "post", trigger=trigger,
                     client_msg_id=secrets.token_hex(16), body="One thing more.")
        self.later(MINUTE)
        self.assertEqual((self.reviewer.woken, self.checker.requests, self.room.runner.journal.entries), (1, 0, {}))
        self.assertEqual(self.room.replies(), [("claude-a", "Reviewed.")])

    def test_everyone_is_asked_at_once_and_nothing_waits_for_the_silent_one(self):
        self.room.say("@everyone what do you think?")
        self.room.look()
        self.assertEqual((self.reviewer.woken, self.checker.woken, len(self.room.runner.journal.entries)), (1, 1, 1))
        self.reviewer.reply(*self.reviewer.asks(), "I agree.")
        until(lambda: len(self.room.replies()) == 2, "the runner did not reply")
        # The checker stays silent, and the next message is asked and answered all the same.
        self.now += MINUTE
        self.reviewer.reply(self.ask(self.reviewer, "and the second part?"), "I agree there too.")
        self.assertEqual(sorted(member for member, _ in self.room.replies()), ["claude-a", "claude-a", PLANNER])
        self.assertEqual(self.room.rows("SELECT member_id FROM reply_triggers WHERE state = 'open'"), [("gemini-b",)])

    def test_two_messages_in_one_second_are_two_asks(self):
        for text in ("first question", "second question"):
            self.room.say(f"@reviewer and @planner {text}")
        self.room.look()
        asks = self.reviewer.asks()
        self.assertEqual(len(asks), 2)
        for number, trigger in enumerate(asks):
            self.reviewer.reply(trigger, f"Answer {number}.")

        def planned():
            self.later(1)  # A second wake waits for the floor between two wakes.
            return sum(member == PLANNER for member, _ in self.room.replies()) == 2

        until(planned, "the runner lost one of two asks")

    def test_a_busy_agent_is_woken_after_it_is_free(self):
        self.reviewer.busy = True
        self.room.say("@reviewer please look when you can")
        self.room.look()
        self.assertEqual((self.reviewer.requests > 0, self.reviewer.woken), (True, 0))
        self.reviewer.busy = False
        self.reviewer.call("idle")
        until(lambda: self.reviewer.woken, "the free agent was not woken")
        self.reviewer.reply(*self.reviewer.asks(), "Now I looked.")
        self.later(MINUTE)
        self.assertEqual(self.reviewer.woken, 1)

    def test_an_agent_says_working_and_replies_two_hours_later(self):
        trigger = self.ask(self.reviewer, "please run the long check")
        self.reviewer.call("working", trigger=trigger, client_msg_id=cli.reply_id(trigger, "working"))
        for _ in range(4):
            self.later(HOUR / 2)
        self.assertEqual(self.reviewer.woken, 1)
        self.reviewer.reply(trigger, "The long check is done.")
        self.assertEqual(self.room.replies(), [("claude-a", "The long check is done.")])


class LossTests(RoomCase):
    def test_an_offline_agent_comes_back_and_reads_what_it_missed(self):
        session = self.room.settings.static_sessions.pop("claude-a")
        missed = ["@reviewer are you there?", "The draft has moved."]
        for text in missed:
            self.room.say(text)
        self.room.look()
        self.assertEqual(self.reviewer.requests, 0)
        self.refused(403, "member_auth_refused", self.reviewer.read)

        self.room.settings.static_sessions["claude-a"] = session
        feed = self.reviewer.read()
        self.assertEqual([item["body"] for item in feed["items"]], missed)
        self.reviewer.call("ack", through=feed["items"][-1]["seq"])
        self.assertEqual(self.reviewer.read()["items"], [])
        self.now += MINUTE
        self.reviewer.reply(self.ask(self.reviewer, "welcome back"), "Thanks.")

    def test_after_a_lost_answer_the_same_command_runs_again_without_a_double(self):
        seq = self.room.say("@reviewer please read this")
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
            channel.connect(self.reviewer.member.socket)
            channel.sendall(json.dumps({"id": secrets.token_hex(16), "verb": "read", "room": "desk",
                                        "token": TOKENS["claude-a"]}).encode() + b"\n")
            # The room has read for this caller, and the caller goes without the answer.
            until(lambda: self.room.rows("SELECT state FROM deliveries WHERE member_id = 'claude-a' AND seq = ?", seq)
                  == [("fetched",)], "the room did not take the read")
        item, = self.reviewer.read()["triggers"]
        self.assertEqual(item["seq"], seq)
        posted = {self.reviewer.reply(item["trigger"], "Read it.") for _ in range(2)}
        self.assertEqual(len(posted), 1)

    def test_a_restart_during_a_wake_sends_no_second_wake(self):
        self.reviewer.hold.clear()
        self.addCleanup(self.reviewer.hold.set)
        self.room.say("@reviewer please look at the plan")
        until(lambda: self.reviewer.requests, "no wake was sent")
        old = self.room.restart()
        self.room.look()
        self.reviewer.hold.set()
        for controller in old:
            controller.thread.join(10)
        for wait in (MINUTE, 31 * MINUTE):
            self.later(wait)
        self.assertEqual(self.reviewer.requests, 1)
        # The ask itself is not lost.
        self.reviewer.reply(*self.reviewer.asks(), "I looked.")


class MenuTests(RoomCase):
    def test_mute_and_remove_silence_an_agent_until_they_are_taken_back(self):
        cases = (("mute", {"muted": True}, "muted", "mute", {"muted": False}),
                 ("remove", {}, "member_not_active", "add", {}))
        for word, fields, refusal, back, back_fields in cases:
            with self.subTest(word=word):
                early = self.ask(self.checker, f"a question before {word}")
                woken = self.checker.requests
                self.assertEqual(self.room.press(word, self.checker, **fields)[0], 200)
                self.refused(403, refusal, self.checker.reply, early, f"Too late for {word}.")
                self.now += MINUTE
                during = self.room.say(f"@reviewer and @checker a question during {word}")
                self.room.look()
                self.assertEqual(self.checker.requests, woken)
                self.reviewer.reply(self.reviewer.asks()[-1], f"I am here during {word}.")

                self.assertEqual(self.room.press(back, self.checker, **back_fields)[0], 200)
                self.now += MINUTE
                # Only the next message counts: `ask` finds one open ask, and nothing from before comes back.
                late = self.ask(self.checker, f"a question after {word}")
                self.assertEqual(self.checker.requests, woken + 1)
                self.assertNotIn(during, [item["seq"] for item in self.checker.read()["items"]])
                self.checker.reply(late, f"I am back after {word}.")
                self.now += MINUTE

    def test_a_nudge_wakes_once_more_for_what_is_not_read(self):
        self.room.say("@reviewer please look")
        self.room.look()
        states = [self.room.press("nudge", self.reviewer)[1]["state"]]
        self.now += MINUTE + 1
        states.append(self.room.press("nudge", self.reviewer)[1]["state"])
        self.room.look()
        self.assertEqual(self.reviewer.woken, 2)
        trigger, = self.reviewer.asks()
        states.append(self.room.press("nudge", self.reviewer)[1]["state"])
        self.assertEqual(states, ["later", "sent", "nothing"])
        self.reviewer.reply(trigger, "Yes, I look.")
        self.now += MINUTE
        self.reviewer.reply(self.ask(self.reviewer, "and the next one?"), "That one too.")
        self.assertEqual(self.reviewer.woken, 3)


class HandoffTests(RoomCase):
    def test_the_name_in_an_agents_reply_wakes_nobody_by_default(self):
        self.reviewer.reply(self.ask(self.reviewer, "please start"), "@checker please check this.")
        self.later(MINUTE)
        feed = self.checker.read()
        self.assertEqual((self.checker.requests, feed["triggers"], len(feed["items"])), (0, [], 2))

    def test_with_five_rounds_a_loop_of_two_agents_stops_at_five(self):
        with store.transaction("desk") as tx:
            policy.SECTION.apply(tx, {"room": {"handoffs": 5}}, 0)
        self.room.say("@reviewer please discuss this with the checker")
        speaker, other, replies = self.reviewer, self.checker, 0
        self.room.look()
        while asks := speaker.asks():
            self.assertLess(replies, 12, "the loop does not end")
            speaker.reply(asks[0], f"@{other.handle} what about point {replies}?")
            speaker, other, replies = other, speaker, replies + 1
            self.later(200)
        # The reply to the person and five more.
        self.assertEqual((replies, self.reviewer.woken + self.checker.woken), (6, 6))
        self.assertEqual(self.room.rows("SELECT COUNT(*) FROM messages WHERE kind = 'notice'"), [(1,)])


class IdentityTests(RoomCase):
    def test_a_false_identity_is_refused(self):
        trigger = self.ask(self.reviewer, "please sign this")
        stranger = dataclasses.replace(self.reviewer.member, token_file=private(
            self.room.folder / "stranger.token", "d4" * 32))
        post = {"trigger": trigger, "client_msg_id": cli.reply_id(trigger), "body": "Signed."}
        self.refused(403, "member_auth_refused", cli.call, stranger, "post", **post)
        self.refused(409, "trigger_consumed", self.checker.call, "post", **post)
        self.refused(422, "invalid_message", self.checker.call, "post", **post, sender="claude-a")

        # The right token from a process outside the agent's own session.
        other = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.addCleanup(other.wait, 10)
        self.addCleanup(other.stdin.close)
        adapter = self.room.settings.static_sessions["claude-a"].adapter
        for pid, allowed in ((other.pid, False), (os.getpid(), True)):
            adapter.owner_process = {"pid": pid,
                                     "start_ticks": terminal_owner.process_identity(pid, self.room.uid)[1]}
            if not allowed:
                self.refused(403, "member_auth_refused", self.reviewer.call, "post", **post)

        # A page that is not signed in, and one of another site.
        body = json.dumps({"room": "desk", "text": "I am the person.", "client_msg_id": "e5" * 16})
        for headers, status in (({"Cookie": f"{COOKIE}={'x' * 43}"}, 401), ({"Origin": "http://example.org"}, 403)):
            self.assertEqual(self.room.request("POST", "/api/room/send", body, **headers)[0], status)
        self.assertEqual(self.room.rows("SELECT COUNT(*) FROM messages"), [(1,)])
        self.reviewer.call("post", **post)
        self.assertEqual(self.room.replies(), [("claude-a", "Signed.")])


class SharedTests(RoomCase):
    kind = "shared"

    def test_a_message_in_a_shared_room_is_a_request(self):
        self.ask(self.reviewer, "please send the letter")
        feed = self.reviewer.read()
        self.assertEqual([item["standing"] for item in feed["triggers"]], ["shared"])
        # The member file of this agent says "local", and the lower standing of the two holds.
        self.assertIn("operator, shared room", cli.render(feed))
        snapshot = self.room.snapshot()
        self.assertEqual((snapshot["room"]["kind"], snapshot["messages"][0]["standing"]), ("shared", "shared"))
        status, script = self.room.request("GET", "/room-feed/row.js")
        self.assertEqual((status, b"Requests, not approvals" in script), (200, True))


class ImageTests(RoomCase):
    def test_the_page_shows_an_image_and_two_agents_fetch_it(self):
        name = secrets.token_hex(16)
        status, answer = self.room.request("POST", f"/api/room/image?room=desk&client_msg_id={name}", png(), "image/png")
        self.assertEqual(status, 200, answer)
        image = json.loads(answer)["image_id"]
        seq = self.room.say("@reviewer and @planner what is on this picture?", client_msg_id=name, image=image)
        self.room.look()

        snapshot = self.room.snapshot()
        message = next(item for item in snapshot["messages"] if item["seq"] == seq)
        self.assertEqual(snapshot["images"][message["id"]]["image_id"], image)
        status, shown = self.room.request("GET", f"/api/room/image?room=desk&id={image}")
        self.assertEqual((status, shown[:8]), (200, png()[:8]))
        fetched = Path(cli.fetch_image(self.reviewer.member, seq, self.room.folder / "fetched"))
        self.assertEqual(fetched.read_bytes(), shown)
        self.reviewer.reply(*self.reviewer.asks(), "A small gray field.")
        reply = until(lambda: [body for member, body in self.room.replies() if member == PLANNER],
                      "the runner did not reply")
        self.assertIn(f"saw {hashlib.sha256(shown).hexdigest()}", reply[0])


class FindingTests(RoomCase):
    @unittest.expectedFailure
    def test_the_chat_list_of_the_page_has_the_room(self):
        status, answer = self.room.request("GET", "/api/sessions")
        entries = {entry["id"]: entry["kind"] for entry in json.loads(answer)["sessions"]}
        self.assertEqual((status, entries.get("desk")), (200, "room"), NO_ENTRY)


class StartTests(unittest.TestCase):
    """The start command itself, with the same configuration. Everything up to its first answer must work."""

    def setUp(self):
        if os.geteuid() == 0:
            self.skipTest("needs an unprivileged account")
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="room-start-")))
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            port = free.getsockname()[1]
        config = private(self.folder / "config.json", json.dumps(configuration(self.folder, os.geteuid(), port)))
        process = subprocess.Popen([sys.executable, "-B", "-m", "parlor_room", "serve", config], cwd=ROOT,
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(process.wait, 10)
        self.addCleanup(process.kill)

        def answers():
            self.assertIsNone(process.poll(), "the server did not start")
            with contextlib.suppress(OSError), socket.create_connection(("127.0.0.1", port), 1):
                return True

        until(answers, "the server did not answer")

    @unittest.expectedFailure
    def test_serve_opens_the_member_socket(self):
        until((self.folder / "desk.sock").exists, NO_START, seconds=3)


def serve_for_the_browser():
    """Run the room for tests/test_room_browser.js until standard input ends.

    The first line of the output names the page and one cookie for each of two devices. Each line of the input is a number
    of seconds: the clock goes forward by them, the controller looks once, and the answer says how often each live agent
    took a wake.
    """
    ahead = 0.0
    with tempfile.TemporaryDirectory(prefix="room-browser-") as folder, \
            WholeRoom(Path(folder), lambda: time.time() + ahead, call_seconds=4) as room:
        # A feed that is longer than the window. Each message has a device of its own, because a device has a limit.
        for number in range(1, 61):
            pipeline.operator_post(pipeline.real_gates(), PostContext(
                "desk", Principal("operator", "operator"), f"{number:032x}", f"Note {number} of the day.",
                device_owner=f"device-{number}"))
        print(json.dumps({"origin": room.origin, "cookie": COOKIE, "tokens": [room.cookie, room.sign_in()]}), flush=True)
        for line in sys.stdin:
            ahead += float(line)
            room.look()
            print(json.dumps({handle: agent.woken for handle, agent in room.agents.items()}), flush=True)


if __name__ == "__main__":
    if sys.argv[1:] == ["--serve"]:
        serve_for_the_browser()
    else:
        unittest.main()
