"""The helper of one agent (`parlor-room attend`) and the rule that it adds.

The agent is a small terminal program in a tmux server of the test, under the name of the provider's command. It draws
a composer, and Enter writes what was typed into its transcript, as Claude Code does. The server is a stand-in on a
socket of the test: it answers the verb `powers` as the test says. The files of the agent are those that `join` writes.
Every name, text and value is invented, and all of it lies in the test's own folder.

`RelinkTests` ends that agent and starts one again in the same tmux session, as a restart of a session does
(docs/designs/relink-after-a-restart.md); it, the tests of the rule and of the command stand in `test_onboard_attend_more.py`,
which imports the base case and the helpers from here.
"""

import contextlib
import hashlib
import io
import json
import os
import re
import secrets
import shlex
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import Future
from pathlib import Path
from unittest.mock import patch

from parlor_room.onboard import ask_server, attend, member_files, permission_rule
from parlor_room.room.wake_paste import WAKE_LINE
from parlor_room.terminal_owner import NONE, process_identity
from test_ask_server import StandIn


ROOT = Path(__file__).resolve().parents[1]
TMUX = "/usr/bin/tmux"
WAIT = 20
AGENT_ID = "claude-rivet"
OWN_VARIABLES = ("XDG_CONFIG_HOME", "XDG_RUNTIME_DIR", "PARLOR_ROOM_HOME", "PARLOR_ROOM_MEMBER", "CLAUDE_CONFIG_DIR",
                 "CODEX_HOME", "TMUX", "TMUX_PANE")
YES = {"answer": "allowed", "write": True, "wake": True}
NO = {"answer": "allowed", "write": False, "wake": False}

# The agent: a composer that a real pane draws. It keeps the record of its session as Claude Code does, in the folder
# that its own environment names, and Enter writes the typed line into the transcript of the session that the record
# names at that moment. Its words: the session, a file for its process number and start ticks, and `record` or
# `silent`. A silent one keeps no record, as a program that does not say which conversation it runs.
AGENT = r'''
import datetime, json, os, re, select, sys, tty
from pathlib import Path

home = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
project = home / "projects" / re.sub(r"[^A-Za-z0-9]", "-", os.getcwd())
note = home / "sessions" / f"{os.getpid()}.json"
ticks = Path("/proc/self/stat").read_bytes().rsplit(b")", 1)[1].split()[19].decode()
draft = ""
for folder in (project, note.parent):
    folder.mkdir(parents=True, exist_ok=True)


def draw():
    rows = ["-" * 20, "> " + draft, "-" * 20, "Ready", ""]
    out = "\x1b[2J" + "".join("\x1b[%d;1H%s" % (index + 1, row) for index, row in enumerate(rows))
    os.write(1, (out + "\x1b[2;%dH" % (3 + len(draft))).encode())


def record(text):
    session = json.loads(note.read_text())["sessionId"] if note.exists() else sys.argv[1]
    row = {"sessionId": session, "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
           "type": "user", "message": {"role": "user", "content": text}}
    with open(project / f"{session}.jsonl", "a", encoding="utf-8") as out:
        out.write(json.dumps(row) + "\n")


def put(path, text):
    new = path.with_name(path.name + ".new")
    new.write_text(text)
    new.rename(path)


if sys.argv[3] == "record":
    put(note, json.dumps({"pid": os.getpid(), "procStart": ticks, "sessionId": sys.argv[1], "cwd": os.getcwd()}))
put(Path(sys.argv[2]), f"{os.getpid()} {ticks}")
tty.setraw(0)
draw()
while True:
    if not select.select([0], [], [], 0.05)[0]:
        continue
    typed = os.read(0, 4096)
    if not typed:  # The terminal is gone.
        break
    for char in typed.decode("utf-8", "replace"):
        if char == "\r":
            record(draft)
            draft = ""
        elif char.isprintable():
            draft += char
    draw()
'''


def allowed(write, wake):
    return {"answer": "allowed", "write": write, "wake": wake}


class Tap(StandIn):
    """The stand-in server of one agent. It gives `once` to the first question after the test set `fresh`, and `then`
    to every other one. `asks` counts the questions."""

    def __init__(self, path):
        self.once, self.then, self.fresh, self.asks, self.broken = None, NO, False, 0, False
        super().__init__(path)
        self.reply = self.script

    def script(self, request):
        self.asks += 1
        answer = self.once if self.fresh and self.once is not None else self.then
        self.fresh = False
        return b"yes\n" if self.broken else self.line({"id": request["id"], "ok": True, **answer})


needs_host = unittest.skipUnless(os.path.exists(TMUX) and os.path.exists("/proc/self/stat")
                                 and hasattr(socket, "SO_PEERCRED") and os.geteuid(),
                                 "requires non-root tmux, /proc and SO_PEERCRED")


class World(unittest.TestCase):
    """One agent in its tmux session, its files, the stand-in server, and what a test asks of the helper."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="attend-", dir="/tmp"))).resolve()
        self.home, self.sockets, self.links = (self.root / name for name in ("home", "run", "links"))
        for folder in (self.home, self.sockets, self.links):
            folder.mkdir(mode=0o700)
        environ = {key: value for key, value in os.environ.items() if key not in OWN_VARIABLES}
        environ.update(HOME=str(self.home), TMUX_TMPDIR=str(self.root), SHELL="/bin/sh", PYTHONPATH=str(ROOT),
                       PYTHONDONTWRITEBYTECODE="1")
        self.enterContext(patch.dict(os.environ, environ, clear=True))
        self.log = self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.server = Tap(self.sockets / "agents.sock")
        self.addCleanup(lambda: self.server.close())
        self.folder = member_files.agents_folder() / AGENT_ID
        self.write_socket, self.wake_socket = self.sockets / "rivet-write", self.sockets / "rivet-wake"
        self.addCleanup(self.tmux, "kill-server", check=False)
        self.start_agent()
        self.write_files()

    # The terminal and the agent.

    def tmux(self, *words, check=True):
        return subprocess.run([TMUX, "-S", str(self.root / "tmux.sock"), "-f", "/dev/null", *words],
                              capture_output=True, text=True, timeout=10, check=check).stdout.strip()

    def until(self, look, what):
        deadline = time.monotonic() + WAIT
        while not (found := look()):
            self.assertLess(time.monotonic(), deadline, what)
            time.sleep(0.02)
        return found

    def screen(self):
        return self.tmux("capture-pane", "-p", "-t", self.pane)

    def start_agent(self):
        self.work = self.home / "rivet"
        self.config = self.home / ".claude"
        self.starts = 0
        self.work.mkdir()
        (self.root / "agent.py").write_text(AGENT)
        self.first_row()
        self.tag = secrets.token_hex(16)
        self.process = self.new_session()

    def first_row(self, session="session-a"):
        """A conversation from before the link, as its first row says."""
        self.project = self.config / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(self.work))
        self.project.mkdir(parents=True, exist_ok=True)
        self.transcript = self.project / f"{session}.jsonl"
        self.transcript.write_text(json.dumps({"type": "system", "sessionId": session,
                                               "timestamp": "2020-01-01T00:00:00Z"}) + "\n")

    def agent_command(self, session="session-a", program="claude", record=True, config=None):
        """The command line of one agent, and the file in which it says which process it is."""
        self.starts += 1
        started = self.root / f"start-{self.starts}"
        link = self.root / program  # The link gives the interpreter the name of a command.
        if not link.is_symlink():
            link.symlink_to(os.path.realpath(sys.executable))
        words = [str(link), "-B", str(self.root / "agent.py"), session, str(started), "record" if record else "silent"]
        if config is not None:
            words = ["/usr/bin/env", f"CLAUDE_CONFIG_DIR={config}", *words]
        return shlex.join(words), started

    def new_session(self, tagged=True, **how):
        """A tmux server with the session of the agent. Its pane stays when the agent ends."""
        command, started = self.agent_command(**how)
        self.tmux("new-session", "-d", "-s", "rivet", "-x", "100", "-y", "12", "-c", str(self.work), command)
        self.tmux("set-window-option", "-t", "rivet", "remain-on-exit", "on")
        if tagged:
            self.tmux("set-option", "-s", "@parlor_room_owner", self.tag)
        self.pane = self.tmux("list-panes", "-t", "rivet", "-F", "#{pane_id}")
        return self.took(started)

    def took(self, started):
        """The process of the agent that was just started, when its screen is drawn."""
        pid, ticks = map(int, self.until(lambda: started.exists() and started.read_text().split(),
                                         "the agent did not start"))
        self.until(lambda: "Ready" in self.screen(), "the agent drew nothing")
        self.pid = pid
        pane_pid = int(self.tmux("display-message", "-p", "-t", self.pane, "#{pane_pid}"))
        self.pane_process = {"pane_pid": pane_pid, "pane_start_ticks": process_identity(pane_pid, os.geteuid())[1]}
        return {"pid": pid, "start_ticks": ticks}

    def clear(self, session):
        """What `/clear` does to the record of the session: the same process, another conversation."""
        note = self.home / ".claude" / "sessions" / f"{self.pid}.json"
        new = note.with_suffix(".new")
        new.write_text(json.dumps({**json.loads(note.read_text()), "sessionId": session}))
        new.rename(note)

    # The files that `join` writes.

    def put(self, name, value):
        member_files.put(self.folder / name, value)

    def write_files(self, marked=True, console=None):
        uid, path = os.geteuid(), self.folder
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)  # `parents` gives the mode to the last folder only
        path.mkdir(mode=0o700, exist_ok=True)
        self.value = secrets.token_hex(32)
        (path / "token").write_text(self.value + "\n")
        (path / "token").chmod(0o600)
        self.put("agent.json", {"id": AGENT_ID, "program": "claude", "name": "Rivet", "folder": str(self.work)})
        # `join` itself made the owner tag of this tmux server.
        self.put("tag.json", {"tmux_socket": str(self.root / "tmux.sock"), "tag": self.tag, "made": True})
        self.put("member.json", {"id": AGENT_ID, "kind": "local", "token_file": str(path / "token"),
                                 "socket": self.server.path, "console_uid": console or uid,
                                 "owner_process": self.process})
        self.put("session.json", {
            "provider": "claude", "owner_tag": self.tag, "owner_process": self.process, "session_name": "rivet",
            "tmux_socket": str(self.root / "tmux.sock"), "pane": self.pane, "gate_socket": str(self.write_socket),
            "transcript": str(self.transcript), "input_lock": str(path / "input.lock"), "caller_uid": uid,
            "automatic": {**self.pane_process, "enable_file": str(path / "write.enabled")}})
        wake = {"registration": str(path / "session.json"), "wake_socket": str(self.wake_socket), "caller_uid": uid,
                "enable_file": str(path / "wake.enabled"), "stamp_file": str(path / "wake.stamp"),
                "member_file": str(path / "member.json")}
        self.put("helper.json", {
            "id": AGENT_ID, "link": str(self.links / f"{AGENT_ID}.json"), "registration": str(path / "session.json"),
            "wake": wake, "member_file": str(path / "member.json"),
            "stop_files": {power: str(path / f"{power}.stopped") for power in ("write", "wake")},
            **({"page_decides": True} if marked else {})})
        link = self.links / f"{AGENT_ID}.json"
        link.write_text(json.dumps({
            "id": AGENT_ID, "provider": "claude", "send": True, "handle": "rivet",
            "token_sha256": hashlib.sha256(self.value.encode()).hexdigest(), "wake_socket": str(self.wake_socket),
            "asks": {"program": "claude", "folder": "~/rivet", "wake": True}, "label": "Rivet",
            "transcript": str(self.transcript), "input_socket": str(self.write_socket),
            "owner_process": self.process}, indent=2) + "\n")

    def link(self):
        return json.loads((self.links / f"{AGENT_ID}.json").read_text())

    def read(self, name):
        return json.loads((self.folder / name).read_text())

    # The helper.

    def start_helper(self, hold=None):
        """The helper in this process, so that a test can stand in for the account of the server. `end` of the
        answer ends it as a signal does. With the event `hold` its first look waits for that event, and this call does
        not wait for the look: `looked` of the answer says when it is over."""
        helper = attend.Helper(AGENT_ID)
        self.addCleanup(helper.close)
        helper.open()
        look, looked = helper.look, Future()

        def first_look():
            del helper.look  # From here on it is the method of the class again.
            try:
                if hold is not None:
                    self.assertTrue(hold.wait(WAIT), "the test did not release the first look")
                look()
            except Exception as error:
                looked.set_exception(error)
            else:
                looked.set_result(None)

        helper.look, helper.looked = first_look, looked
        thread = threading.Thread(target=helper.attend, daemon=True)
        thread.start()

        def end():
            helper.ended.set()
            if hold is not None:
                hold.set()
            thread.join(WAIT)
            helper.close()

        helper.end = end
        self.addCleanup(end)
        # The thread looks once at its start. A test that went on before could end and start the agent under that look,
        # which then writes the files at a moment that the test did not choose.
        if hold is None:
            looked.result(timeout=WAIT)
        return helper

    def helper_command(self):
        return [sys.executable, "-B", "-m", "parlor_room.onboard.attend", AGENT_ID]

    def helper_process(self, log):
        """The helper as a process of its own, with a log file as `join` gives it one."""
        out = open(log, "ab")
        self.addCleanup(out.close)
        process = subprocess.Popen(self.helper_command(), cwd=ROOT, stdin=subprocess.DEVNULL, stdout=out, stderr=out)

        def end():
            process.kill()
            process.wait(WAIT)

        self.addCleanup(end)
        return process

    # What the server's side asks of the gates, and what the agent got.

    def ask_gate(self, path, **request):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
            channel.settimeout(WAIT)
            channel.connect(str(path))
            channel.sendall(json.dumps({"id": secrets.token_hex(16), **request}).encode() + b"\n")
            with channel.makefile("rb") as stream:
                line = stream.readline()
        return json.loads(line) if line else {}

    def answers(self):
        try:
            return "generation" in self.ask_gate(self.write_socket, type="status")
        except OSError:
            return False

    def away(self):
        """What the two sockets say of a session that is away: the word of the send gate, and the reason of the wake
        endpoint when it says that no wake can be tried."""
        asked = self.ask_gate(self.wake_socket, type="status")
        return (self.ask_gate(self.write_socket, type="status").get("away"),
                None if asked.get("available") is not False else asked.get("reason"))

    def send(self, text, transcript=None):
        """One message as the page sends it: a look, then the text for the conversation that the page shows."""
        status = self.ask_gate(self.write_socket, type="status")
        if transcript is None:
            info = os.stat(self.transcript)
            transcript = f"{info.st_dev}:{info.st_ino}"
        self.server.fresh = True
        return self.ask_gate(self.write_socket, type="send", text=text, transcript=transcript,
                             owner_generation=status.get("generation"))

    def wake(self):
        # The agent draws its empty box a moment after it wrote the row of a message.
        self.until(lambda: self.box() == ">", "the box of the agent did not get empty")
        self.server.fresh = True
        return self.ask_gate(self.wake_socket, type="wake", cause="auto")

    def typed(self, transcript=None):
        rows = [json.loads(line) for line in (transcript or self.transcript).read_text().splitlines()]
        return [row["message"]["content"] for row in rows if row["type"] == "user"]

    def box(self):
        """The row of the composer: only its sign while nothing waits there."""
        return self.screen().splitlines()[1].rstrip()

    # What can stand against a yes.

    @contextlib.contextmanager
    def stopped(self, *powers):
        paths = [self.folder / f"{power}.stopped" for power in powers]
        for path in paths:
            path.write_text("stopped\n")
        try:
            yield
        finally:
            for path in paths:
                path.unlink()

    @contextlib.contextmanager
    def server_is(self, **changes):
        before = {name: getattr(self.server, name) for name in changes}
        for name, value in changes.items():
            setattr(self.server, name, value)
        try:
            yield
        finally:
            for name, value in before.items():
                setattr(self.server, name, value)

    @contextlib.contextmanager
    def no_server(self):
        self.server.close()
        yield

@needs_host
class HelperTests(World):
    def test_an_input_is_typed_only_with_the_yes_of_the_console_for_that_input(self):
        self.start_helper()
        other_account = patch.object(ask_server, "peer_uid", return_value=os.geteuid() + 1)
        # The answer to the first question of an input, the answer to every other one, what else holds, and whether the
        # message and the wake line are typed.
        cases = [
            ("no power", None, NO, None, False, False),
            ("both powers", None, YES, None, True, True),
            ("the power to write alone", None, allowed(True, False), None, True, False),
            ("the power to wake alone", None, allowed(False, True), None, False, True),
            ("a stop file against a yes", None, YES, self.stopped("write", "wake"), False, False),
            ("a stop file for the messages alone", None, YES, self.stopped("write"), False, True),
            ("a power that goes off between the look and the paste", YES, NO, None, False, False),
            ("a server of another account", None, YES, other_account, False, False),
            ("a slow server", None, YES, self.server_is(delay=ask_server.ASK_SECONDS + 0.4), False, False),
            ("a broken answer", None, YES, self.server_is(broken=True), False, False),
            ("not now", None, {"answer": "not_now", "write": False, "wake": False}, None, False, False),
            ("taken back", None, {"answer": "taken_back", "write": False, "wake": False}, None, False, False),
            ("a true power beside asks", None, {"answer": "asks", "write": True, "wake": True}, None, False, False),
            ("no server", None, YES, self.no_server(), False, False),
        ]
        settings = self.work / ".claude" / "settings.local.json"
        expected = []
        for number, (name, once, then, more, sends, wakes) in enumerate(cases):
            with self.subTest(name), more or contextlib.nullcontext():
                self.server.once, self.server.then = once, then
                # Each case has the wake limits of a fresh agent.
                (self.folder / "wake.stamp").unlink(missing_ok=True)
                text = f"Message {number} of the test."
                sent, woke = self.send(text), self.wake()
                expected += [text] * sends + [WAKE_LINE] * wakes
                self.assertEqual((sent.get("accepted"), woke.get("accepted")), (sends, wakes))
                self.assertEqual((self.typed(), self.box()), (expected, ">"))
            if name == "no power":
                self.assertFalse(settings.exists(), "the rule came before a wake was allowed")
        # The first allowed wake brought the rule, and its note for `leave`.
        self.assertEqual(json.loads(settings.read_text()), {"permissions": {"allow": [permission_rule.RULE]}})
        self.assertEqual(json.loads((self.folder / "rule.json").read_text()),
                         {"file": str(settings), "rule": permission_rule.RULE})
        # The log has words, and nothing of what was typed or of the agent's own value.
        shown = self.log.getvalue()
        digest = hashlib.sha256(self.value.encode()).hexdigest()
        self.assertTrue(shown.strip(), "the helper logged nothing")
        self.assertFalse(any(text in shown for text in ("of the test.", self.value, digest)))

    def test_stop_needs_the_power_to_write(self):
        self.start_helper()
        words = []
        for then in (allowed(False, True), YES):
            self.server.then = then
            status = self.ask_gate(self.write_socket, type="status")
            answer = self.ask_gate(self.write_socket, type="stop", turn="turn-of-the-test",
                                   owner_generation=status["generation"])
            words.append(answer.get("reason"))
        # With the power, the gate comes to its own checks, and no turn runs here.
        self.assertEqual((words[0], words[1] != "off"), ("off", True))
        self.assertEqual((self.typed(), self.box()), ([], ">"))

    def test_a_helper_without_the_mark_follows_the_enable_files_and_asks_no_server(self):
        self.write_files(marked=False)
        self.server.then = YES
        self.start_helper()
        self.assertEqual((self.send("Without a switch.").get("accepted"), self.wake().get("accepted")), (False, False))
        for power in ("write", "wake"):
            switch = self.folder / f"{power}.enabled"
            switch.write_text("enabled\n")
            switch.chmod(0o600)
        self.assertEqual((self.send("With the switch.").get("accepted"), self.wake().get("accepted")), (True, True))
        (self.folder / "wake.stamp").unlink()
        with self.stopped("write", "wake"):
            self.assertEqual((self.send("Stopped.").get("accepted"), self.wake().get("accepted")), (False, False))
        self.assertEqual((self.typed(), self.box(), self.server.asks), (["With the switch.", WAKE_LINE], ">", 0))

    def test_the_mark_with_the_console_of_another_account_is_refused(self):
        self.write_files(console=os.geteuid() + 1)
        self.server.then = YES
        with self.assertRaises(attend.Refused):
            attend.Helper(AGENT_ID)
        done = subprocess.run(self.helper_command(), cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              timeout=WAIT)
        self.assertEqual((done.returncode, bool(done.stderr.strip())), (1, True))
        self.assertEqual((list(self.sockets.glob("rivet-*")), self.server.asks), ([], 0))

    def test_an_idle_helper_shows_no_permission_requests_and_takes_their_endpoint_with_it(self):
        """A producer endpoint is there only for a server of another account. Nothing attaches a producer, so the status
        stays as it was, and a caller that is not below the agent's program gets no place."""
        shown, uid = [], os.geteuid()
        for caller, sockets in ((uid, 2), (uid + 1, 3)):
            with self.subTest(sockets=sockets), \
                    patch("parlor_room.claude_terminal.peer_identity", return_value=(os.getpid(), caller)):
                self.put("session.json", {**self.read("session.json"), "caller_uid": caller})
                helper = self.start_helper()
                found = list(self.sockets.glob("rivet-*"))
                self.assertEqual(len(found), sockets)
                for path in set(found) - {self.write_socket, self.wake_socket}:
                    self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
                    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
                        channel.settimeout(WAIT)
                        channel.connect(str(path))
                        channel.sendall(b'{"type": "register"}\n')
                        self.assertEqual(channel.recv(1), b"")
                shown.append(set(self.ask_gate(self.write_socket, type="status")))
                answer = self.ask_gate(self.write_socket, type="permission_list")
                self.assertEqual((answer.get("accepted"), "permissions" in answer), (False, False))
                helper.end()
                self.assertEqual(list(self.sockets.glob("rivet-*")), [])
        self.assertEqual(shown[0], shown[1])
        self.assertNotIn("permissions", shown[0])

    def test_the_producer_socket_stays_within_the_path_a_unix_socket_takes(self):
        """The private producer socket of the page answers lies beside the send socket, at the full path. A path too
        long for a Unix socket leaves the helper serving without it, and says which path it is and how to choose a
        shorter folder."""
        other = os.geteuid() + 1
        for name, deep in (("the path fits", False), ("the path is too long", True)):
            with self.subTest(name), \
                    patch("parlor_room.claude_terminal.peer_identity", return_value=(os.getpid(), other)):
                if deep:
                    folder = self.root / ("d" * (90 - len(str(self.root)) - 1))
                    folder.mkdir(mode=0o700)
                    self.write_socket = folder / "rivet-write"
                self.write_files()
                self.put("session.json", {**self.read("session.json"), "caller_uid": other,
                                          "gate_socket": str(self.write_socket)})
                self.server.then = YES
                helper = self.start_helper()
                self.assertIs(self.send("A message for the test.").get("accepted"), True)
                said, producer = self.log.getvalue(), Path(f"{self.write_socket}-permission")
                if deep:
                    self.assertFalse(producer.exists())
                    self.assertIn(str(producer), said)
                    self.assertIn("shorter", said)
                else:
                    self.assertTrue(producer.exists())
                    self.assertNotIn("too long", said)
                helper.end()

    def test_the_link_offers_answers_only_while_the_mark_is_there(self):
        """For a server of another account: the mark gives the link its field and lets the hook register."""
        other = os.geteuid() + 1
        mark = self.folder / attend.PERMISSIONS_MARK
        with patch("parlor_room.claude_terminal.peer_identity", return_value=(os.getpid(), other)):
            self.put("session.json", {**self.read("session.json"), "caller_uid": other})
            helper = self.start_helper()
            path = self.links / f"{AGENT_ID}.json"
            before = self.link()

            def registers():
                # The producer stands for the hook: the test's sockets cannot put it below the agent, so its peer is
                # named as the agent's own process.
                peer = (helper.gates[0].owner_pid, os.geteuid())
                with patch("parlor_room.permission_relay.peer_identity", return_value=peer), \
                        socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
                    channel.settimeout(WAIT)
                    channel.connect(f"{self.write_socket}-permission")
                    channel.sendall(b'{"type": "register"}\n')
                    return channel.recv(100) == b'{"type": "registered"}\n'

            # Without the mark: no field, no rewrite, no producer.
            self.assertNotIn("approvals", before)
            self.assertFalse(registers())
            mark.write_text("on\n")
            helper.look()
            self.assertEqual(self.link(), {**before, "approvals": True})
            self.assertTrue(registers())
            written = os.stat(path).st_mtime_ns, os.stat(path).st_ino
            helper.look()
            self.assertEqual((os.stat(path).st_mtime_ns, os.stat(path).st_ino), written)
            # A link that may not send never has it.
            path.write_text(json.dumps({**before, "send": False, "approvals": True}))
            helper.look()
            self.assertEqual(self.link(), {**before, "send": False})
            path.write_text(json.dumps(before))
            helper.look()
            mark.unlink()
            self.assertFalse(registers())
            helper.look()
            self.assertEqual(self.link(), before)

    def test_no_answers_for_a_server_of_the_same_account_or_for_gemini(self):
        (self.folder / attend.PERMISSIONS_MARK).write_text("on\n")
        other = os.geteuid() + 1
        for name, program, caller in (("the same account", "claude", os.geteuid()), ("Gemini CLI", "gemini", other)):
            with self.subTest(name), \
                    patch("parlor_room.claude_terminal.peer_identity", return_value=(os.getpid(), caller)):
                self.put("agent.json", {**self.read("agent.json"), "program": program})
                self.put("session.json", {**self.read("session.json"), "caller_uid": caller, "provider": program})
                helper = self.start_helper()
                helper.look()
                self.assertEqual(sorted(self.sockets.glob("rivet-*")), [self.wake_socket, self.write_socket])
                self.assertNotIn("approvals", self.link())
                helper.end()

    def test_after_clear_the_helper_follows_the_conversation_and_renews_the_link(self):
        helper = self.start_helper()
        self.server.then = YES
        self.assertIs(self.send("Before the clear.").get("accepted"), True)
        before, old, new = self.link(), self.transcript, self.project / "session-b.jsonl"
        with member_files.locked():  # `join` and `leave` write the link now, so the helper waits.
            self.clear("session-b")
            helper.look()
            self.assertEqual(self.link(), before)
        # The page still shows the old conversation: its message is not typed into the new one.
        self.assertIsNot(self.send("For the old conversation.").get("accepted"), True)
        after = self.link()
        self.assertEqual((after, list(after)), ({**before, "transcript": str(new)}, list(before)))
        self.assertFalse(new.exists())
        self.transcript = new
        self.assertIs(self.send("After the clear.", transcript="new").get("accepted"), True)
        self.assertIs(self.wake().get("accepted"), True)
        self.assertEqual((self.typed(old), self.typed(new), self.box()),
                         (["Before the clear."], ["After the clear.", WAKE_LINE], ">"))

    def test_one_helper_for_an_agent_and_a_killed_one_stops_no_next(self):
        self.server.then = YES
        log = self.root / "helper.log"
        log.write_bytes(b"x" * attend.MAX_LOG)
        log.chmod(0o644)
        first = self.helper_process(log)
        self.until(self.answers, "the helper did not start")
        second = subprocess.run(self.helper_command(), cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True,
                                text=True, timeout=WAIT)
        self.assertEqual((second.returncode, bool(second.stderr.strip()), first.poll()), (1, True, None))
        self.assertTrue(self.answers(), "the second helper took something of the first")

        first.kill()
        first.wait(WAIT)
        self.assertFalse(self.answers())
        third = self.helper_process(log)
        self.until(self.answers, "no helper started after a killed one")
        self.assertIs(self.send("After a killed helper.").get("accepted"), True)

        # The agent ends: the helper stays, and answers `status` with the word of a session that is away.
        os.kill(self.pid, signal.SIGKILL)
        self.until(lambda: self.away() == (NONE, NONE), "the helper did not say that its session is away")
        self.assertIsNone(third.poll())
        # A signal ends it with status 0, and it takes its sockets with it.
        third.terminate()
        self.assertEqual(third.wait(WAIT), 0)
        self.assertEqual(list(self.sockets.glob("rivet-*")), [])
        info = log.stat()
        self.assertEqual(stat.S_IMODE(info.st_mode), 0o600)
        self.assertLessEqual(info.st_size, attend.MAX_LOG)
        self.assertNotIn("After a killed helper.", log.read_text())
        self.assertEqual(self.typed(), ["After a killed helper."])


class Joined(World):
    """Run join with the helper in this process so each look can be requested separately."""

    def setUp(self):
        from test_registry import Room
        self.room = Room(send=True)
        self.addCleanup(self.room.temp.cleanup)
        self.root = self.room.root
        self.room.grant["roots"].append(str(self.room.folder))
        self.home = self.root / "home"
        self.home.mkdir()
        env = {key: value for key, value in os.environ.items() if key not in OWN_VARIABLES}
        env.update(HOME=str(self.home), TMUX_TMPDIR=str(self.root), SHELL="/bin/sh")
        self.enterContext(patch.dict(os.environ, env, clear=True))
        self.log = self.enterContext(contextlib.redirect_stderr(io.StringIO()))

    def join_agent(self, program, caller, process):
        from parlor_room.onboard import find, join
        from test_codex_adapter import THREAD
        codex = program == "codex"
        agent = find.Agent(program, process["pid"], process["start_ticks"], str(self.home / "rivet"), "Rivet",
                           THREAD if codex else str(self.transcript), None, str(self.root / "app") if codex else None,
                           None if codex else self.pane, None if codex else str(self.root / "tmux.sock"), True)
        place = join.Place(self.room.folder, str(self.root / "agents.sock"), caller, page_decides=False)
        joining = join.Join(agent, [agent], place)

        def start():
            self.helper = attend.Helper(joining.record.id)
            self.addCleanup(self.helper.close)
            self.helper.open()

        with patch.object(join, "end_helper"), patch.object(join.units, "kind", return_value=join.units.NO_MANAGER), \
                patch.object(joining, "start", start):
            self.record = joining.run()
        return self.record.link

    def switch(self, action, expected=0):
        from test_claude_permissions import CommandTests
        with patch("parlor_room.onboard.person.is_terminal", return_value=True), \
                patch("parlor_room.onboard.person.agent_above", return_value=False):
            status, said = CommandTests.command(self, action, self.record.name)
        self.assertEqual(status, expected, said)
        return said


@unittest.skipUnless(hasattr(socket, "SO_PEERCRED") and os.geteuid(), "needs a non-root Unix account")
class CodexSwitchTests(Joined):
    def test_live_thread_follows_consent_and_send(self):
        process = {"pid": os.getpid(), "start_ticks": member_files.read_stat(os.getpid())[1]}
        path = self.join_agent("codex", os.geteuid() + 1, process)
        before = json.loads(path.read_text())
        self.assertNotIn("approvals", before)
        off = self.switch("status")
        self.assertIn("Codex", off)
        self.switch("on")
        self.assertFalse(self.record.path("permissions.json").exists())
        on = self.switch("status")
        self.assertIn("Codex", on)
        self.assertNotEqual(on, off)
        self.helper.look()
        self.assertEqual(json.loads(path.read_text()), {**before, "approvals": True})
        written = path.stat()
        self.helper.look()
        self.assertTrue(os.path.samestat(written, path.stat()))
        self.switch("off")
        self.helper.look()
        self.assertEqual(json.loads(path.read_text()), before)
        self.switch("on")
        self.helper.look()
        path.write_text(json.dumps({**before, "send": False, "approvals": True}))
        self.helper.look()
        self.assertEqual(json.loads(path.read_text()), {**before, "send": False})


if __name__ == "__main__":
    unittest.main()
