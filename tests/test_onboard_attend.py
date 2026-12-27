"""The helper of one agent (`parlor-room attend`) and the rule that it adds.

The agent is a small terminal program in a tmux server of the test, under the name of the provider's command. It draws
a composer, and Enter writes what was typed into its transcript, as Claude Code does. The server is a stand-in on a
socket of the test: it answers the verb `powers` as the test says. The files of the agent are those that `join` writes.
Every name, text and value is invented, and all of it lies in the test's own folder.

`RelinkTests` ends that agent and starts one again in the same tmux session, as a restart of a session does
(docs/designs/relink-after-a-restart.md).
"""

import contextlib
import hashlib
import io
import json
import os
import re
import secrets
import select
import shlex
import shutil
import signal
import socket
import socketserver
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import Future
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room.onboard import ask_server, attend, join, member_files, paths, permission_rule
from parlor_room.room.wake_paste import WAKE_LINE
from parlor_room.terminal_gate import Gate
from parlor_room.terminal_owner import NO_RECEIPT, NONE, OPEN, OTHER_CONVERSATION, TWO, USED, process_identity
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


# One row for each restart of the session. What a row can say:
#   clock    False: no look comes by the clock, so only an input or the test's own call looks
#   starts   the helper starts while the session is away; else it runs while the agent ends and starts again
#   server   False: the tmux server ends too, and the agent starts again in a new one, which has no owner tag
#   folder   False: the sockets lie below XDG_RUNTIME_DIR, and their folder is gone when the helper starts
#   config   the conversation lies in another folder than `~/.claude`, which only the new process names
#   cleared  before the restart: `/clear`, and one message in the new conversation
#   first    the transcript comes after the registration, and no wake made it
#   replaced another file lies at the path of the transcript when the agent starts again
#   held     `join` or `leave` holds the lock of the files at the first look
#   again    how the agent starts again (`World.agent_command`); second: and one more like it in a second pane
#   poll     the page asks `status` before the helper looked
#   word     the session is not taken, and both sockets say this word; without it the new process is linked
#   trial, version: the rows with a course of their own
RESTARTS = {
    "the same conversation": {},
    "an input search finds it first": {"clock": False},
    "a status poll before the look": {"clock": False, "server": False, "poll": True},
    "another program under the name": {"clock": False, "again": {"program": "other"}, "word": NONE},
    "a second pane that fits": {"clock": False, "second": True, "word": TWO},
    "a new process with another conversation": {"clock": False, "again": {"session": "session-b"},
                                                "word": OTHER_CONVERSATION},
    "a first file that no wake proved": {"clock": False, "first": True, "word": NONE},
    "another file in the place of the transcript": {"clock": False, "replaced": True, "word": NONE},
    "the files are held at the first look": {"clock": False, "held": True},
    "a helper that starts while the session is away": {"starts": True},
    "a helper that starts with no tmux server": {"starts": True, "server": False},
    "a helper that starts with no socket folder": {"starts": True, "folder": False},
    "a helper that starts with another CLAUDE_CONFIG_DIR": {"starts": True, "config": True},
    "a helper that starts after a clear with a message": {"starts": True, "cleared": True},
    "no record of the process": {"again": {"session": "session-x", "record": False}, "trial": True},
    "another version": {"version": True},
}


@needs_host
class RelinkTests(World):
    """The helper outlasts its session and links it again. Each row of `RESTARTS` is one test."""

    def three(self):
        """The three files that name the process of the agent."""
        return {"session": self.read("session.json"), "member": self.read("member.json"), "link": self.link()}

    def all_typed(self):
        """Every line that any agent got, in whatever conversation."""
        return [line for path in sorted(self.root.rglob("*.jsonl")) for line in self.typed(path)]

    def owner_tag(self):
        return self.tmux("show-options", "-s", "-q", "-v", "@parlor_room_owner")

    def end_agent(self):
        os.kill(self.pid, signal.SIGKILL)
        self.until(lambda: member_files.read_stat(self.pid) is None, "the agent did not end")

    def start_again(self, server=True, second=False, **how):
        """Another process in the session of the agent: in its pane, or in a new tmux server at the same path."""
        if not server:
            return self.new_session(tagged=False, **how)
        command, started = self.agent_command(**how)
        self.tmux("respawn-pane", "-k", "-c", str(self.work), "-t", self.pane, command)
        process = self.took(started)
        if second:
            command, started = self.agent_command(**how)
            self.tmux("split-window", "-d", "-h", "-t", self.pane, "-c", str(self.work), command)
            self.until(started.exists, "the second agent did not start")
        return process

    def sockets_below_runtime(self):
        runtime = self.root / "runtime"
        runtime.mkdir(mode=0o700)
        self.enterContext(patch.dict(os.environ, {"XDG_RUNTIME_DIR": str(runtime)}))
        folder = paths.socket_folder()
        folder.mkdir(mode=0o700)
        self.write_socket, self.wake_socket = folder / "rivet-write", folder / "rivet-wake"
        self.write_files()
        return folder

    def wake_alone(self):
        """A wake that did not meet a look of the helper at the input lock."""
        while (answer := self.wake()).get("reason") == "busy":
            time.sleep(0.05)
        return answer

    def restart(self, clock=True, starts=False, server=True, folder=True, config=False, cleared=False, first=False,
                replaced=False, held=False, second=False, poll=False, trial=False, version=False, again=None,
                word=None):
        self.server.then = YES
        pace = 0.2 if clock else 3600
        self.enterContext(patch.multiple(attend, LOOK_SECONDS=pace, AWAY_LOOK_SECONDS=pace))
        if version:
            return self.other_version()
        again = dict(again or {})
        sockets = None if folder else self.sockets_below_runtime()
        if config:
            self.config = self.root / "other-claude"
            self.first_row()
            self.write_files()
            again["config"] = str(self.config)
        if first:
            self.transcript.unlink()
        helper = None if starts and not cleared else self.start_helper()
        if cleared:
            self.clear("session-b")
            self.transcript = self.project / "session-b.jsonl"
            self.until(lambda: self.link()["transcript"] == str(self.transcript), "the helper did not follow the clear")
            self.assertIs(self.send("After the clear.", transcript="new").get("accepted"), True)
            self.until(lambda: self.read("session.json")["transcript"] == str(self.transcript),
                       "the registration did not get the new conversation")
            again["session"] = "session-b"
        value = secrets.token_hex(16)
        generation = value if helper is None else self.ask_gate(self.write_socket, type="status")["generation"]
        before, earlier = self.three(), [] if first else self.typed()

        if starts and helper is not None:
            helper.end()
            helper = None
        self.end_agent()
        if first:
            self.first_row()
        if replaced:
            other = self.transcript.with_suffix(".new")
            shutil.copyfile(self.transcript, other)
            other.replace(self.transcript)
        if not server:
            self.tmux("kill-server")
        if sockets is not None:
            shutil.rmtree(sockets)
        if helper is None:
            # A gate that was killed left the text of a message in a buffer with its process number.
            left = [f"parlor-room-probe-{pid}" for pid in (self.pid, os.getppid())] if server else []
            for name in left:
                self.tmux("set-buffer", "-b", name, "The text of a message.")
            helper = self.start_helper()
            self.until(lambda: self.away()[0], "a helper that started while its session is away said no word")
            # Only the buffer of a process that ended is deleted.
            self.assertEqual(self.tmux("list-buffers", "-F", "#{buffer_name}").split() if server else [], left[1:])
        process = self.start_again(server=server, second=second, **again)

        if poll:
            self.asked_before_the_look(helper, generation, before)
        if trial:
            return self.on_trial(helper, process, before)
        if word is not None:
            return self.not_taken(helper, word, before, again_at_start=first)
        if held:
            self.held_at_the_look(helper, before)
        self.linked(process, before, generation, earlier, by_input=not (clock or poll or held))
        if sockets is not None:
            self.assertEqual(stat.S_IMODE(sockets.stat().st_mode), 0o700)

    def linked(self, process, before, generation, earlier, by_input):
        """The three files name the new process in the form that `join` writes, a message of the generation from
        before is refused, and a new one is typed once."""
        wanted = {"session": {**before["session"], "owner_process": process, "pane": self.pane,
                              "automatic": {**before["session"]["automatic"], **self.pane_process}},
                  "member": {**before["member"], "owner_process": process},
                  "link": {**before["link"], "owner_process": process}}
        if by_input:
            # The page still holds the generation from before, and its send is the first that looks.
            old = self.send("For the process from before.")
        else:
            self.until(lambda: self.three() == wanted, "the three files do not name the new process")
            info = os.stat(self.transcript)
            old = self.ask_gate(self.write_socket, type="send", text="For the process from before.",
                                transcript=f"{info.st_dev}:{info.st_ino}", owner_generation=generation)
        self.assertIsNot(old.get("accepted"), True)
        self.assertEqual((self.three(), self.owner_tag()), (wanted, self.tag))
        sent, woke = self.send("For the new process."), self.wake()
        self.assertEqual((sent.get("accepted"), woke.get("accepted")), (True, True))
        self.assertEqual((self.all_typed(), self.box()), ([*earlier, "For the new process.", WAKE_LINE], ">"))

    def asked_before_the_look(self, helper, generation, before):
        """A question of the page only reads: the search, the files, the tag and the records of the switch are the
        helper's own look."""
        def seen():
            return self.three(), self.owner_tag(), self.log.getvalue().count("helper_switch")

        # The switch of an input would write a record of this change.
        self.server.then = NO
        was = seen()
        status, asked = (self.ask_gate(path, type="status") for path in (self.write_socket, self.wake_socket))
        self.assertEqual((status.get("generation"), status.get("available"), asked.get("available"), seen()),
                         (generation, False, False, was))
        self.assertEqual(was[:2], (before, ""))
        self.server.then = YES
        helper.look()

    def held_at_the_look(self, helper, before):
        """While `join` or `leave` holds the files, a look writes nothing and sends no note. The next one does both, and
        the one after it sends no second note."""
        def notes():
            return self.log.getvalue().count("wake_idle")

        with member_files.locked():
            helper.look()
            self.assertEqual((self.three(), notes()), (before, 0))
        helper.look()
        helper.look()
        self.assertEqual(notes(), 1)

    def not_taken(self, helper, word, before, again_at_start):
        """Nothing is written and nothing is typed, and both sockets say why."""
        helper.look()
        self.assertEqual(self.away(), (word, word))
        sent, woke = self.send("For nobody."), self.wake()
        self.assertEqual((sent.get("accepted"), woke.get("accepted"), self.three(), self.all_typed()),
                         (False, False, before, []))
        if again_at_start:
            # The registration is the file from before, so the next start proves nothing either.
            helper.end()
            self.start_helper()
            self.assertEqual((self.wake().get("accepted"), self.three(), self.all_typed()), (False, before, []))

    def on_trial(self, helper, process, before):
        """No record says which conversation the new process runs. So the relink is on trial: the member file waits,
        one line at most reaches the process, and without its receipt nothing more is typed, whatever starts again."""
        session = {**before["session"], "owner_process": process, "pane": self.pane, "trial": OPEN,
                   "automatic": {**before["session"]["automatic"], **self.pane_process}}
        waiting = {"session": session, "member": before["member"], "link": {**before["link"], "owner_process": process}}
        self.until(lambda: self.three() == waiting, "the relink is not on trial")
        helper.end()
        helper = self.start_helper()
        with member_files.locked():
            # The word `used` cannot reach the disk, so nothing is pasted, and the trial keeps its one input.
            self.assertEqual((self.wake_alone().get("accepted"), self.three(), self.all_typed(), self.box()),
                             (False, waiting, [], ">"))
        # The wake that was refused took a place of the limits.
        (self.folder / "wake.stamp").unlink(missing_ok=True)
        used = {**waiting, "session": {**session, "trial": USED}}
        self.assertEqual((self.wake_alone().get("accepted"), self.three()), (False, used))
        helper.end()
        self.start_helper()
        self.until(lambda: self.away() == (NO_RECEIPT, NO_RECEIPT), "a used trial does not say that no receipt came")
        sent, woke = self.send("A second line."), self.wake()
        self.assertEqual((sent.get("accepted"), woke.get("accepted"), self.three(), self.all_typed()),
                         (False, False, used, [WAKE_LINE]))

    def looks_by_hand(self):
        """No look comes by the clock but the first one of a helper, which is over when `start_helper` returns. Each look
        and each input then counts once, so the short limits of the product for tmux, for the server and for a send do not
        end one on a busy machine: `HelperTests` has the case of a server that is too slow."""
        self.server.then = YES
        self.enterContext(patch.object(attend.Helper, "pause", return_value=None))
        call = Gate.call

        def patient_call(gate, *words, data=None, timeout=None):
            return call(gate, *words, data=data, timeout=WAIT)

        self.enterContext(patch.multiple(Gate, call=patient_call, send_seconds=WAIT))
        self.enterContext(patch.object(ask_server, "ASK_SECONDS", WAIT))

        def wait_for_the_line(handler):
            select.select([handler.request], [], [], WAIT)

        # A gate gives its caller half a second from the connection to the line. Its clock starts at the line here.
        self.enterContext(patch.object(socketserver.BaseRequestHandler, "setup", wait_for_the_line))

    def test_the_pin_of_a_first_file_outlasts_each_write_and_each_start_of_the_helper(self):
        """The conversation got its file after the registration. The file that was pinned then is the only one, also
        after `session.json` was written again and another helper started."""
        self.looks_by_hand()
        self.transcript.unlink()
        helper = self.start_helper()
        self.assertIs(self.send("The first message.", transcript="new").get("accepted"), True)
        helper.look()
        # A second name keeps the pinned file: a disk may give the number of a deleted file to the next copy.
        os.link(self.transcript, self.transcript.with_suffix(".pinned"))
        note = "wake.stamp.first"
        # Whether the helper starts again, whether another file takes the place of the transcript, whether the helper
        # ended between the note and the registration, and whether the new process is linked.
        for name, starts, replaced, between, taken in (
                ("the first start with the file", True, False, False, True),
                ("a relink of a running helper", False, False, False, True),
                ("a start after a relink", True, False, False, True),
                ("a start after a write that broke off", True, False, True, True),
                ("another file", True, True, False, False),
                ("another file after a write that broke off", True, True, True, False)):
            with self.subTest(name):
                self.end_agent()
                if starts:
                    helper.end()
                if replaced:
                    other = self.transcript.with_suffix(".new")
                    shutil.copyfile(self.transcript, other)
                    other.replace(self.transcript)
                if between:
                    held = {key: value for key, value in self.read(note).items() if key != "before"}
                    self.put(note, {**held, "registration": [1, 1, 1], "before": held})
                before = self.three()
                if starts:
                    helper = self.start_helper()
                process = self.start_again()
                helper.look()
                if taken:
                    self.assertEqual([row["owner_process"] for row in self.three().values()], [process] * 3)
                else:
                    self.assertEqual((self.three(), self.away()), (before, (NONE, NONE)))

    def test_a_relink_keeps_its_transcript_pin_across_a_helper_restart(self):
        """A relink that rewrites `session.json` carries the pinned file identity across the rewrite, so a restarted
        helper still relinks with the original file and refuses a copy with the same dated rows."""
        self.looks_by_hand()
        helper = self.start_helper()
        self.end_agent()
        process = self.start_again()
        helper.look()
        self.assertEqual([row["owner_process"] for row in self.three().values()], [process] * 3)

        # The process lives while the helper starts again over a copy: no look takes the copy for the pinned file.
        helper.end()
        before, kept = self.three(), self.transcript.with_suffix(".kept")
        self.transcript.rename(kept)
        shutil.copyfile(kept, self.transcript)
        helper = self.start_helper()
        helper.look()
        self.assertEqual((self.wake().get("reason"), self.three(), self.all_typed()), ("unavailable", before, []))
        helper.end()
        kept.replace(self.transcript)

        # With the pinned file in its place, the next helper links the session again.
        self.end_agent()
        helper = self.start_helper()
        process = self.start_again()
        helper.look()
        self.assertEqual([row["owner_process"] for row in self.three().values()], [process] * 3)

        self.end_agent()
        helper.end()
        other = self.transcript.with_suffix(".new")
        shutil.copyfile(self.transcript, other)
        other.replace(self.transcript)
        before = self.three()
        helper = self.start_helper()
        self.start_again()
        self.not_taken(helper, NONE, before, again_at_start=False)

    def test_a_gemini_relink_keeps_its_transcript_pin_across_a_helper_restart(self):
        self.looks_by_hand()
        self.end_agent()
        self.process = self.start_again(program="gemini", record=False)
        self.write_files()
        self.put("agent.json", {**self.read("agent.json"), "program": "gemini"})
        self.put("session.json", {**self.read("session.json"), "provider": "gemini"})
        helper = self.start_helper()
        self.end_agent()
        process = self.start_again(program="gemini", record=False)
        helper.look()
        self.assertEqual(self.read("session.json")["owner_process"], process)
        self.assertEqual(self.read("session.json")["trial"], OPEN)

        helper.end()
        kept = self.transcript.with_suffix(".kept")
        self.transcript.rename(kept)
        shutil.copyfile(kept, self.transcript)
        helper = self.start_helper()
        self.assertEqual(self.ask_gate(self.wake_socket, type="status")["reason"], "unavailable")
        kept.replace(self.transcript)
        self.assertTrue(helper.pinned())

    def test_a_helper_repairs_a_link_that_was_left_on_the_old_process(self):
        """A helper that stopped after it renamed `session.json` and `member.json` repairs the link at its next start
        and sends one `idle` note."""
        self.looks_by_hand()
        old = self.process
        self.end_agent()
        process = self.start_again()
        session = self.read("session.json")
        self.put("session.json", {**session, "owner_process": process, "pane": self.pane,
                                  "automatic": {**session["automatic"], **self.pane_process}})
        self.put("member.json", {**self.read("member.json"), "owner_process": process})
        wanted = {**self.link(), "owner_process": process}
        self.assertEqual(self.link()["owner_process"], old)

        helper = self.start_helper()
        self.until(lambda: self.link() == wanted and self.log.getvalue().count("wake_idle") == 1,
                   "the helper did not repair the link and send one idle note")
        helper.look()
        self.assertEqual((self.link(), self.log.getvalue().count("wake_idle"), self.server.asks), (wanted, 1, 1))

    def test_the_link_waits_for_the_two_files_of_the_owner(self):
        """`join` or `leave` holds the files while the session comes back and gets another conversation, which has no
        file yet. The link alone is not written; with the file all three are."""
        self.looks_by_hand()
        helper = self.start_helper()
        helper.look()
        before = self.three()
        self.end_agent()
        process = self.start_again()
        with member_files.locked():
            helper.look()
            self.clear("session-b")
            helper.look()
        helper.look()
        self.assertEqual(self.three(), before)
        self.transcript = self.project / "session-b.jsonl"
        self.assertIs(self.send("After the clear.", transcript="new").get("accepted"), True)
        helper.look()
        after = self.three()
        self.assertEqual([row["owner_process"] for row in after.values()], [process] * 3)
        self.assertEqual([after[name]["transcript"] for name in ("session", "link")], [str(self.transcript)] * 2)

    def test_the_link_waits_also_on_a_busy_machine(self):
        """The same course while the first look of the helper's own thread comes late, and while each answer of the
        server takes longer than the product waits for it."""
        look, test, looks = attend.Helper.look, threading.get_ident(), []

        def late_look(helper):
            own = threading.get_ident() == test
            if not own:
                time.sleep(0.5)
            look(helper)
            looks.append("test" if own else "helper")

        self.enterContext(patch.object(attend.Helper, "look", late_look))
        with self.server_is(delay=ask_server.ASK_SECONDS + 0.1):
            self.test_the_link_waits_for_the_two_files_of_the_owner()
        # The one look by the clock was over before the test did anything.
        self.assertEqual((looks[0], looks.count("helper")), ("helper", 1))

    def test_each_delay_of_a_busy_machine_alone_breaks_the_course(self):
        """The counterpart of the test above: what happens without the wait for the first look, and with the limits of
        the product for an answer and for a request. Each delay alone breaks one assert of the course, and nothing
        else differs."""
        limit, begin = ask_server.ASK_SECONDS, socketserver.BaseRequestHandler.setup
        self.looks_by_hand()
        # The first look of the helper's thread comes when the session is back: it writes the three files at once, and
        # the course wants them as they were before.
        hold = threading.Event()
        helper = self.start_helper(hold)
        before = self.three()
        self.end_agent()
        process = self.start_again()
        self.assertEqual(self.three(), before)
        hold.set()
        helper.looked.result(timeout=WAIT)
        self.assertNotEqual(self.three(), before)
        self.assertEqual([row["owner_process"] for row in self.three().values()], [process] * 3)

        # An answer of the server that takes longer than the limit is a no: the message is not typed, so the new
        # conversation gets no file. The same answer with a longer limit is a yes.
        self.clear("session-b")
        helper.look()
        self.transcript = self.project / "session-b.jsonl"
        with self.server_is(delay=limit + 0.1):
            for seconds, typed in ((limit, False), (WAIT, True)):
                with self.subTest(limit=seconds), patch.object(ask_server, "ASK_SECONDS", seconds):
                    sent = self.send("After the clear.", transcript="new")
                    self.assertEqual((sent.get("accepted"), self.transcript.exists()), (typed, typed))

        # A caller that is held between its connection and its line gets a no before it asked anything. A gate that
        # waits for the line is silent until then, and answers it.
        for name, setup, seconds, early in (("the limit of the product", begin, WAIT, True),
                                            ("a wait for the line", socketserver.BaseRequestHandler.setup, 0.8, False)):
            with (self.subTest(name), patch.object(socketserver.BaseRequestHandler, "setup", setup),
                  socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel):
                channel.settimeout(WAIT)
                channel.connect(str(self.write_socket))
                self.assertEqual(bool(select.select([channel], [], [], seconds)[0]), early)
                if not early:
                    channel.sendall(json.dumps({"id": secrets.token_hex(16), "type": "status"}).encode() + b"\n")
                with channel.makefile("rb") as stream:
                    self.assertEqual("generation" in json.loads(stream.readline()), not early)

    def other_version(self):
        """Another version on the disk ends the helper with status 0, and what keeps it starts the new code."""
        value = [secrets.token_hex(4)]
        self.enterContext(patch.object(attend, "version", lambda: value[0]))
        self.enterContext(patch.object(attend, "Log", io.StringIO))
        ended = []
        thread = threading.Thread(target=lambda: ended.append(attend.run(SimpleNamespace(id=AGENT_ID))), daemon=True)
        thread.start()
        self.until(self.answers, "the helper did not start")
        value[0] = secrets.token_hex(5)
        thread.join(WAIT)
        self.assertEqual((ended, list(self.sockets.glob("rivet-*"))), ([0], []))


for name, row in RESTARTS.items():
    setattr(RelinkTests, "test_" + re.sub(r"\W+", "_", name),
            lambda self, row=row: self.restart(**row))


class RuleTests(unittest.TestCase):
    """`permission_rule.add`: what it writes, and what it leaves alone."""

    OTHERS = {"env": {"A": "1"}, "permissions": {"deny": ["Bash(rm:*)"], "allow": ["Bash(ls:*)"]}, "model": "kite"}

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="rule-"))).resolve()
        self.count = 0

    def place(self, text=None, mode=0o644):
        """A working folder of its own, with this text as its settings; the folder, the file and the note."""
        self.count += 1
        work = self.root / f"work-{self.count}"
        (work / ".claude").mkdir(parents=True)
        path = work / ".claude" / "settings.local.json"
        if text is not None:
            path.write_text(text)
            path.chmod(mode)
        return work, path, self.root / f"rule-{self.count}.json"

    def test_the_rule_is_added_once_and_every_other_key_stays(self):
        work, path, note = self.place()
        path.parent.rmdir()  # No file and no folder for it.
        for run, word in (("first", permission_rule.ADDED), ("second", permission_rule.THERE)):
            with self.subTest(run):
                self.assertEqual(permission_rule.add(str(work), note), word)
                self.assertEqual(json.loads(path.read_text()), {"permissions": {"allow": [permission_rule.RULE]}})
                self.assertEqual(json.loads(note.read_text()), {"file": str(path), "rule": permission_rule.RULE})
        self.assertIsNone(permission_rule.fault(str(work)))

        work, path, note = self.place(json.dumps(self.OTHERS), 0o600)
        self.assertEqual(permission_rule.add(str(work), note), permission_rule.ADDED)
        found = json.loads(path.read_text())
        wanted = {**self.OTHERS, "permissions": {"deny": ["Bash(rm:*)"], "allow": ["Bash(ls:*)", permission_rule.RULE]}}
        self.assertEqual((found, list(found), list(found["permissions"])), (wanted, list(self.OTHERS), ["deny", "allow"]))
        self.assertEqual((stat.S_IMODE(path.stat().st_mode), [entry.name for entry in path.parent.iterdir()]),
                         (0o600, [path.name]))
        self.assertTrue(note.exists())

    def test_a_rule_that_was_there_is_not_ours(self):
        text = json.dumps({"permissions": {"allow": [permission_rule.RULE, "Bash(ls:*)"]}})
        work, path, note = self.place(text)
        self.assertEqual(permission_rule.add(str(work), note), permission_rule.THERE)
        self.assertEqual((path.read_text(), note.exists()), (text, False))

    def test_a_damaged_file_and_a_link_stay_as_they_are(self):
        for name, text in (("not JSON", '{"permissions": '), ("a list", "[]"), ("empty", ""),
                           ("permissions of another form", '{"permissions": ["all"]}'),
                           ("an allow of another form", '{"permissions": {"allow": "all"}}')):
            with self.subTest(name):
                work, path, note = self.place(text)
                self.assertEqual(permission_rule.add(str(work), note), permission_rule.DAMAGED)
                self.assertEqual((path.read_text(), note.exists(), [entry.name for entry in path.parent.iterdir()]),
                                 (text, False, [path.name]))
                self.assertIn(str(path), permission_rule.fault(str(work)))

        elsewhere = self.root / "elsewhere.json"
        text = json.dumps(self.OTHERS)
        elsewhere.write_text(text)
        work, path, note = self.place()
        path.symlink_to(elsewhere)
        self.assertEqual(permission_rule.add(str(work), note), permission_rule.LINK)
        self.assertEqual((elsewhere.read_text(), path.is_symlink(), note.exists()), (text, True, False))
        self.assertIsNotNone(permission_rule.fault(str(work)))

        work, path, note = self.place()
        folder = self.root / "folder"
        folder.mkdir()
        path.parent.rmdir()
        path.parent.symlink_to(folder)
        self.assertEqual(permission_rule.add(str(work), note), permission_rule.LINK)
        self.assertEqual((list(folder.iterdir()), note.exists()), ([], False))
        self.assertIsNotNone(permission_rule.fault(str(work)))

    def test_a_rule_that_the_person_added_behind_a_link_is_no_fault(self):
        text = json.dumps({"permissions": {"allow": [permission_rule.RULE]}})
        for name in ("the file", "the folder"):
            with self.subTest(name):
                work, path, _ = self.place()
                target = self.root / f"target-{self.count}"
                target.mkdir()
                if name == "the file":
                    real = target / "other.json"
                    path.symlink_to(real)
                else:
                    real = target / path.name
                    path.parent.rmdir()
                    path.parent.symlink_to(target)
                self.assertIsNotNone(permission_rule.fault(str(work)))
                real.write_text(text)
                self.assertIsNone(permission_rule.fault(str(work)))


class CommandTests(unittest.TestCase):
    def test_the_command_that_join_starts_is_a_command_of_parlor_room(self):
        # `join` starts the helper with this command line. The folder of the agents is empty, so the helper says so.
        with tempfile.TemporaryDirectory() as folder:
            environment = {**os.environ, "HOME": folder, "PYTHONPATH": str(Path(attend.__file__).parents[2])}
            for name in [name for name in environment if name.startswith(("PARLOR_", "XDG_"))]:
                del environment[name]
            command = join.helper_command("moss")
            self.assertEqual(command[-2:], ["attend", "moss"])
            ended = subprocess.run([part for part in command if part != "-P"], env=environment, cwd=folder,
                                   capture_output=True, text=True, timeout=60)
        self.assertEqual(ended.returncode, 1, ended.stderr)
        self.assertNotIn("invalid choice", ended.stderr)
        self.assertIn(attend.NOT_LINKED.format(id="moss"), ended.stderr + ended.stdout)


if __name__ == "__main__":
    unittest.main()
