import base64
import hashlib
import json
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from parlor_room.codex_adapter import WEBSOCKET_GUID
from parlor_room.onboard import find


SESSION = "11111111-2222-4333-8444-555555555555"


class House(unittest.TestCase):
    """An invented /proc and home folder."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="pr-find-")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.proc, self.home = self.root / "proc", self.root / "home"
        self.proc.mkdir()
        self.home.mkdir()

    def process(self, pid, *argv, parent=1, uid=None, folder="Rivet", comm=None, **environment):
        entry = self.proc / str(pid)
        entry.mkdir()
        uid = os.geteuid() if uid is None else uid
        # The start ticks are ten times the number of the process.
        fields = ["S", str(parent), *["0"] * 17, str(pid * 10)]
        (entry / "stat").write_text(f"{pid} (a (name) {pid}) {' '.join(fields)}\n")
        (entry / "status").write_text(f"Name:\tx\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\n")
        (entry / "comm").write_text((comm or Path(argv[0]).name) + "\n")
        (entry / "cmdline").write_bytes(b"".join(os.fsencode(part) + b"\0" for part in argv))
        (entry / "environ").write_bytes(b"".join(os.fsencode(f"{k}={v}") + b"\0" for k, v in environment.items()))
        (entry / "cwd").symlink_to(self.work(folder))

    def work(self, name):
        return str(self.root / "work" / name)

    def session(self, pid, record):
        path = self.home / ".claude" / "sessions" / f"{pid}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(record if isinstance(record, str) else json.dumps(record))

    def transcript(self, project, name=SESSION):
        path = self.home / ".claude" / "projects" / project / f"{name}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}\n")
        return path

    def agents(self, tmux=()):
        return find.agents(self.proc, self.home, tmux)


class FindTests(House):
    def test_which_processes_are_agents(self):
        command = self.root / "bin" / "parlor-room"
        command.parent.mkdir()
        command.write_text("")
        command.chmod(0o755)
        self.process(20, "bash", folder="Rivet")
        self.process(21, "claude", parent=20, folder="Rivet", PATH=str(command.parent))
        self.process(22, "sh", "-c", "codex exec", parent=21)
        self.process(23, "codex", "exec", parent=22)
        self.process(24, "node", "/usr/bin/codex", folder="moss", PATH="/nowhere")
        self.process(25, "/opt/codex", parent=24, folder="moss")
        self.process(26, "agy", folder="kite")
        self.process(27, "node", "/usr/bin/gemini", folder="scout")
        self.process(28, "codex", "app-server", folder="moss")
        self.process(29, "claude", uid=os.geteuid() + 1, folder="juniper")
        self.process(30, "claude", folder="Rivet")
        self.process(31, "bash", "/opt/claude", comm="claude", folder="pebble")
        self.process(32, "claude", parent=31, folder="pebble")
        self.process(33, "vim", "claude")
        before = sorted(self.root.rglob("*"))
        found = self.agents()
        self.assertEqual([(a.program, a.pid, a.start_ticks, a.name) for a in found], [
            ("claude", 21, 210, "Rivet"), ("codex", 24, 240, "Moss"), ("agy", 26, 260, "Kite"),
            ("gemini", 27, 270, "Scout"), ("claude", 30, 300, "Rivet 2"), ("claude", 32, 320, "Pebble")])
        self.assertEqual(found[0].folder, self.work("Rivet"))
        self.assertEqual([agent.on_path for agent in found[:3]], [True, False, None])
        for agent in found:
            self.assertIsNone(agent.conversation)
            self.assertTrue(agent.reason)
            self.assertIsNone(agent.pane)
        self.assertEqual(sorted(self.root.rglob("*")), before)

    def test_the_conversation_of_claude_code(self):
        self.process(40, "claude")
        good = {"pid": 40, "sessionId": SESSION, "cwd": self.work("Rivet"), "procStart": "400"}
        for what, record, known in (
                ("start ticks as text", good, True),
                ("start ticks as a number", {**good, "procStart": 400}, True),
                ("a wrong start time", {**good, "procStart": "399"}, False),
                ("no start time", {key: good[key] for key in ("pid", "sessionId", "cwd")}, False),
                ("a damaged file", '{"pid": 40, "sess', False),
                ("another form", [good], False),
                ("nested too deeply", "[" * 60_000, False),
                ("an ID that is a path", {**good, "sessionId": "../../elsewhere"}, False),
                ("an ID of another kind", {**good, "sessionId": 7}, False)):
            with self.subTest(what):
                self.session(40, record)
                agent, = self.agents()
                self.assertEqual(agent.conversation is not None, known)
                self.assertEqual(agent.reason is None, known)

        # Before the first message the file is not there: its place comes from the folder.
        self.session(40, good)
        planned = Path(self.agents()[0].conversation.transcript)
        self.assertEqual(planned.name, f"{SESSION}.jsonl")
        self.assertFalse(planned.exists())
        # A file that is there wins, in whatever project folder.
        actual = self.transcript("-another-place")
        self.assertEqual(self.agents()[0].conversation, find.Conversation(SESSION, transcript=str(actual)))

    def test_the_file_that_grows(self):
        self.process(50, "agy", folder="kite")
        logs = [self.home / ".gemini/antigravity-cli/brain" / name / ".system_generated/logs/transcript.jsonl"
                for name in ("one", "two")]
        for path in logs:
            path.parent.mkdir(parents=True)
            path.write_text("{}\n")
        files = find.candidates(self.agents()[0], self.home)
        self.assertEqual(files, logs)
        new = self.root / "new.jsonl"
        for growing, expected in (((), None), (logs[:1], logs[0]), (logs, None), ((new,), new)):
            def write(_seconds, growing=growing):
                for path in growing:
                    with open(path, "a") as out:
                        out.write("{}\n")
            with self.subTest(growing=len(growing)), patch.object(find.time, "sleep", side_effect=write):
                self.assertEqual(find.grows([*files, new], 1), expected)


class AppServer:
    """A stand-in for the app-server of Codex: it answers by a table and keeps the methods it was asked."""

    def __init__(self, path, threads):
        self.threads, self.methods = threads, []
        path.parent.mkdir(parents=True)
        self.listener = socket.socket(socket.AF_UNIX)
        self.listener.bind(str(path))
        self.listener.listen()
        threading.Thread(target=self.serve, daemon=True).start()

    def close(self):
        self.listener.close()

    def serve(self):
        while True:
            try:
                connection = self.listener.accept()[0]
            except OSError:
                return
            with connection, connection.makefile("rb") as stream:
                connection.settimeout(5)
                try:
                    self.talk(connection, stream)
                except OSError:
                    pass

    def talk(self, connection, stream):
        key = b""
        while (line := stream.readline()) not in (b"\r\n", b""):
            if line.lower().startswith(b"sec-websocket-key:"):
                key = line.split(b":", 1)[1].strip()
        accept = base64.b64encode(hashlib.sha1(key + WEBSOCKET_GUID).digest())
        connection.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                           b"Sec-WebSocket-Accept: " + accept + b"\r\n\r\n")
        while len(head := stream.read(2)) == 2:
            length = head[1] & 127
            if length == 126:
                length = int.from_bytes(stream.read(2), "big")
            mask = stream.read(4)
            message = json.loads(bytes(byte ^ mask[i % 4] for i, byte in enumerate(stream.read(length))))
            self.methods.append(message["method"])
            if "id" in message:
                answer = {"id": message["id"], **self.answer(message["method"], message.get("params") or {})}
                data = json.dumps(answer).encode()
                connection.sendall(b"\x81\x7e" + len(data).to_bytes(2, "big") + data)

    def answer(self, method, params):
        if method == "initialize":
            return {"result": {}}
        if method == "thread/loaded/list":
            # Two pages: the first thread, then the others.
            names = list(self.threads)
            return {"result": {"data": names[1:], "nextCursor": None} if params.get("cursor")
                    else {"data": names[:1], "nextCursor": "more"}}
        thread = self.threads.get(params.get("threadId")) if method == "thread/read" else None
        return {"result": {"thread": thread}} if thread else {"error": {"code": -1, "message": "refused"}}


class CodexTests(House):
    def test_the_loaded_thread_of_the_folder(self):
        base = self.root / "codex"
        path = base / "app-server-control" / "app-server-control.sock"
        rows = [("t-moss", "moss", {}), ("t-kite", "kite", {}), ("t-kite-2", "kite", {}), ("t-scout", "scout", {}),
                ("t-below", "moss", {"source": {"subAgent": "review"}}), ("t-juniper", "juniper", {})]
        server = AppServer(path, {name: {"id": name, "cwd": self.work(folder), **more} for name, folder, more in rows}
                           | {"t-closed": None})
        self.addCleanup(server.close)
        for pid, folder, options in ((60, "moss", ()), (61, "kite", ()), (62, "scout", ()), (63, "scout", ()),
                                     (64, "pebble", ()), (65, "juniper", ("--no-daemon",))):
            self.process(pid, "codex", *options, folder=folder, CODEX_HOME=str(base))
        self.process(66, "codex", folder="moss")  # Its home folder is another one, with no app-server.
        found = {agent.pid: agent for agent in self.agents()}
        self.assertEqual(found[60].conversation, find.Conversation("t-moss", app_socket=str(path)))
        for pid, what in ((61, "two threads"), (62, "two processes"), (63, "two processes"), (64, "no thread"),
                          (65, "no app-server of its own"), (66, "no socket")):
            with self.subTest(what):
                self.assertIsNone(found[pid].conversation)
                self.assertTrue(found[pid].reason)
        self.assertEqual(set(server.methods), {"initialize", "initialized", "thread/loaded/list", "thread/read"})


@unittest.skipUnless(shutil.which("tmux"), "requires tmux")
class TmuxTests(House):
    def test_the_pane_above_the_agent(self):
        path = self.root / "tmux.sock"

        def tmux(*arguments, check=True):
            return subprocess.run(["tmux", "-S", str(path), "-f", "/dev/null", *arguments], check=check,
                                  capture_output=True, text=True, timeout=5).stdout.strip()

        self.addCleanup(tmux, "kill-server", check=False)
        tmux("new-session", "-d", "-s", "juniper", "sleep 60")
        pane, pid = tmux("list-panes", "-a", "-F", "#{pane_id} #{pane_pid}").split()
        shell = int(pid)
        self.process(shell, "bash")
        self.process(shell + 1, "claude", parent=shell, folder="juniper", TMUX=f"{path},1,0")
        self.process(shell + 2, "claude", folder="pebble")
        for what, sockets in (("a socket that is given", [path]), ("the socket that the agent names", [])):
            with self.subTest(what):
                inside, outside = self.agents(sockets)
                self.assertEqual((inside.pane, inside.tmux_socket), (pane, str(path)))
                self.assertEqual((outside.pane, outside.tmux_socket), (None, None))


if __name__ == "__main__":
    unittest.main()
