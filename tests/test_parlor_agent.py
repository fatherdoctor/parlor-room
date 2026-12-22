"""The way of docs/first-install.md with the real programs: only Claude Code is a stand-in, in a tmux server of the test."""

import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path

if not hasattr(socket, "SO_PEERCRED"):
    raise unittest.SkipTest("the room needs a system that names the owner of a socket")

from parlor_room.access import COOKIE, Access
from test_room_live import AGENT, ROOT, TMUX

HELPER = ROOT / "scripts/parlor-agent"
# The stand-in takes the words of the real command and hands the rest to the agent of test_room_live.py.
CLAUDE = f"""#!{sys.executable}
import os, sys
kind, chat = sys.argv[-2:]
folder = os.path.expanduser("~/.claude/projects/work")
os.makedirs(folder, exist_ok=True)
path = os.path.join(folder, chat + ".jsonl")
assert (kind == "--resume") == os.path.exists(path)
sys.argv = ["claude", path, "/nonexistent", "parlor-room", "member"]
"""


@unittest.skipUnless(os.path.exists(TMUX) and os.geteuid(), "requires non-root tmux")
class FirstInstallTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="first-")
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.base = self.home / ".config/parlor-room"
        (self.home / "bin").mkdir()
        claude = self.home / "bin/claude"
        claude.write_text(CLAUDE + AGENT)
        claude.chmod(0o700)
        self.env = {"HOME": str(self.home), "TMUX_TMPDIR": str(self.home), "TERM": "xterm", "LANG": "C.UTF-8",
                    "PATH": f"{self.home / 'bin'}:/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1"}
        self.addCleanup(self.tmux, "kill-server")
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            self.port = free.getsockname()[1]

    def tmux(self, *words):
        return subprocess.run([TMUX, *words], env=self.env, capture_output=True, text=True).stdout

    def helper(self, *words, status=0):
        done = subprocess.run([sys.executable, str(HELPER), *words], env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, status, done.stdout + done.stderr)
        return done.stdout + done.stderr

    def link(self, *words):
        """What `link` prints in a terminal, as "link for DEVICE. ADDRESS"."""
        main, terminal = os.openpty()
        self.addCleanup(os.close, main)
        done = subprocess.run([sys.executable, str(HELPER), "link", *words], env=self.env, stdout=terminal,
                              stderr=subprocess.PIPE, text=True, timeout=60)
        os.close(terminal)
        self.assertEqual(done.returncode, 0, done.stderr)
        first, second = os.read(main, 4096).decode().split("\r\n")[:2]
        return f"{first[0].lower()}{first[1:].split('.')[0]}. {second}"

    def until(self, look):
        for _ in range(200):
            if found := look():
                return found
            time.sleep(0.1)
        self.fail("it did not happen in 20 seconds")

    def agent(self, name):
        self.helper("start", name, str(self.home / name))
        self.until(lambda: "Ready" in self.tmux("capture-pane", "-p", "-t", name))
        if not list((self.home / ".claude/projects").glob("*/" + (self.base / "agents" / name / "conversation").read_text() + "*")):
            self.assertIn("write hello", self.helper("connect", name, status=1))
            self.tmux("send-keys", "-t", name, "hello", "Enter")
            time.sleep(0.5)
        self.assertIn("is connected", self.helper("connect", name))

    def http(self, path, body=None):
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", None if body is None else json.dumps(body).encode(), {
            "Origin": f"http://127.0.0.1:{self.port}", "Cookie": f"{COOKIE}={self.cookie}", "Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=20) as answer:
            return json.loads(answer.read())

    def ask_the_team(self):
        self.http("/api/room/send", {"room": "team", "text": "@everyone hello", "client_msg_id": secrets.token_hex(16)})

    def answers(self):
        messages = self.http("/api/room/history?room=team&before=999999")["messages"]
        return sorted(message["sender_id"] for message in messages if message["sender_id"] != "operator")

    def test_two_agents_answer_in_a_named_team_chat_also_after_a_restart(self):
        self.helper("page", "--port", str(self.port))
        access = Access(str(self.base / "access/access.json"))
        self.cookie = access.redeem(access.issue())
        for name in ("anna", "ben"):
            self.agent(name)
        self.assertIn("Garden team", self.helper("team", "Garden team", "anna", "ben"))
        self.until(lambda: {("anna", "Anna"), ("ben", "Ben"), ("team", "Garden team")} <= {
            (entry["id"], entry["label"]) for entry in self.http("/api/sessions")["sessions"]})
        self.ask_the_team()
        self.until(lambda: self.answers() == ["anna", "ben"])
        self.tmux("kill-server")
        self.helper("page")
        for name in ("anna", "ben"):
            self.agent(name)
        self.until(lambda: len(self.http("/api/sessions")["sessions"]) == 3)
        self.ask_the_team()
        self.until(lambda: self.answers() == ["anna", "anna", "ben", "ben"])

    def test_a_step_out_of_order_names_the_missing_one(self):
        for words, command in ((("link",), "page"), (("start", "anna", "x"), "page"), (("phone",), "page")):
            self.assertIn(f"./scripts/parlor-agent {command}", self.helper(*words, status=1))
        with socket.create_server(("127.0.0.1", self.port)):
            self.assertIn(f"port {self.port}", self.helper("page", "--port", str(self.port), status=1))
        self.helper("page", "--port", str(self.port))
        self.assertIn("./scripts/parlor-agent start ben", self.helper("connect", "ben", status=1))
        self.assertIn("./scripts/parlor-agent connect ben", self.helper("team", "Team", "ben", status=1))
        self.assertIn("connect NAME", self.helper("team", status=1))

    def test_the_phone_gets_a_certificate_that_it_can_check(self):
        import ssl
        self.helper("page", "--port", str(self.port))
        self.assertIn("not a private address", self.helper("phone", "192.0.2.1", status=1))
        self.assertIn("./scripts/parlor-agent phone", self.helper("link", "phone", status=1))
        self.assertIn(f"link for a browser on this computer. http://127.0.0.1:{self.port}/", self.link())
        said = self.helper("phone", "127.0.0.2")
        self.assertIn(f"old http address stops working. On this computer, use this one: https://127.0.0.1:{self.port}", said)
        self.assertIn(f"link for your phone. https://127.0.0.2:{self.port}/", self.link("phone"))
        self.assertIn(f"link for a browser on this computer. https://127.0.0.1:{self.port}/", self.link())
        self.assertNotIn("old http address", self.helper("phone", "127.0.0.2"))
        trust = ssl.create_default_context(cafile=str(self.base / "https/parlor-ca.crt"))
        with urllib.request.urlopen(f"https://127.0.0.2:{self.port}/", context=trust, timeout=10) as answer:
            self.assertEqual(answer.status, 200)
        self.assertFalse((self.base / "https/ca.key").exists())


if __name__ == "__main__":
    unittest.main()
