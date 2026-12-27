"""The way of docs/first-install.md with the real programs: only Claude Code is a stand-in, in a tmux server of the test."""

import contextlib
import io
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

if not hasattr(socket, "SO_PEERCRED"):
    raise unittest.SkipTest("the room needs a system that names the owner of a socket")

from parlor_room.access import COOKIE, Access
from parlor_room.onboard import join
from parlor_room.onboard.person import agent_above
from test_room_live import AGENT, ROOT, TMUX

HELPER = ROOT / "scripts/parlor-agent"
# The stand-in takes the words of the real command and hands the rest to the agent of test_room_live.py.
CLAUDE = f"""#!{sys.executable}
import os, sys
kind, chat = sys.argv[-2:]
folder = os.path.join(os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude"), "projects/work")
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
        # tmux starts each command with the login shell of the account, and a service account that runs the tests has none.
        self.env = {"HOME": str(self.home), "TMUX_TMPDIR": str(self.home), "TERM": "xterm", "LANG": "C.UTF-8", "SHELL": "/bin/sh",
                    "PATH": f"{self.home / 'bin'}:/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1"}
        self.addCleanup(self.tmux, "kill-server")
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            self.port = free.getsockname()[1]

    def tmux(self, *words):
        return subprocess.run([TMUX, *words], env=self.env, capture_output=True, text=True).stdout

    def helper(self, *words, status=0, answer="", script=HELPER):
        done = subprocess.run([sys.executable, str(script), *words], env=self.env, input=answer, capture_output=True,
                              text=True, timeout=60)
        self.assertEqual(done.returncode, status, done.stdout + done.stderr)
        return done.stdout + done.stderr

    def sign_in(self):
        access = Access(str(self.base / "access/access.json"))
        self.cookie = access.redeem(access.issue())

    def sessions(self):
        return sorted(self.tmux("list-sessions", "-F", "#{session_name}").split())

    def link(self, *words):
        """What `link` prints in a terminal, as "link for DEVICE. ADDRESS"."""
        main, terminal = os.openpty()
        self.addCleanup(os.close, main)
        done = subprocess.run([sys.executable, str(HELPER), "link", *words], env=self.env, stdin=terminal, stdout=terminal,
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
        return sorted(message["sender_id"] for message in messages if message["role"] != "user")

    def test_two_agents_answer_in_a_named_team_chat_also_after_a_restart(self):
        self.helper("page", "--port", str(self.port))
        self.sign_in()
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

    def test_an_agent_is_found_where_claude_config_dir_says(self):
        self.tmux("new-session", "-d", "-s", "older", "sleep 600")  # A tmux server that does not know the variable.
        self.env["CLAUDE_CONFIG_DIR"] = str(self.home / "elsewhere")
        self.helper("page", "--port", str(self.port))
        self.helper("start", "anna", str(self.home / "anna"))
        self.until(lambda: "Ready" in self.tmux("capture-pane", "-p", "-t", "anna"))
        self.tmux("send-keys", "-t", "anna", "hello", "Enter")
        self.until(lambda: list((self.home / "elsewhere/projects").glob("*/*.jsonl")))
        self.assertIn("is connected", self.helper("connect", "anna"))
        self.sign_in()
        self.until(lambda: [entry["id"] for entry in self.http("/api/sessions")["sessions"]] == ["anna"])

    def second_clone(self):
        """Another clone: links to this one's files, and a script of its own, whose place names the clone."""
        clone = self.home / "parlor-next"
        (clone / "scripts").mkdir(parents=True)
        for name in ("parlor_room", "parlor-room", "pyproject.toml"):
            (clone / name).symlink_to(ROOT / name)
        (clone / "scripts/parlor-agent").write_bytes(HELPER.read_bytes())
        return clone / "scripts/parlor-agent"

    def state(self):
        files = {path.relative_to(self.base): (path.read_bytes(), path.stat().st_mtime_ns)
                 for path in self.base.rglob("*") if path.is_file() and path.suffix != ".log"}
        return self.tmux("list-panes", "-a", "-F", "#{session_name} #{pane_pid}"), files

    def test_another_clone_is_refused_and_told_the_one_line(self):
        self.helper("page", "--port", str(self.port))
        self.agent("anna")
        other, before = self.second_clone(), self.state()
        words = (("page",), ("link",), ("start", "anna", "x"), ("start", "ben", "x"), ("connect", "anna"),
                 ("team", "Team", "anna"), ("phone", "127.0.0.2"), ("remove",))
        for each in words:
            said = self.helper(*each, status=1, script=other, answer="yes\n")
            self.assertIn(f"belongs to another copy of Parlor Room: {ROOT}", said)
            self.assertIn(f"export PARLOR_ROOM_HOME={self.home}/.config/parlor-next", said)
        self.assertEqual(self.state(), before)
        # A page of an older version names no clone. While it runs, its process does.
        (self.base / "clone").unlink()
        self.assertIn(f"belongs to another copy of Parlor Room: {ROOT}", self.helper("page", status=1, script=other))
        self.helper("page")
        self.assertEqual((self.base / "clone").read_text().strip(), str(ROOT))
        # After a reboot nothing runs that could tell.
        self.tmux("kill-server")
        (self.base / "clone").unlink()
        self.assertIn("Nothing was changed", self.helper("page", status=1, script=other, answer="no\n"))
        self.assertIn("The page runs", self.helper("page", answer="yes\n"))

    def test_another_name_of_the_everyday_folder_is_the_everyday_folder(self):
        self.helper("page", "--port", str(self.port))
        self.agent("anna")
        (self.home / "alias").symlink_to(self.base)
        everyday, before = self.env, self.sessions()
        self.env = {**everyday, "PARLOR_ROOM_HOME": str(self.home / "alias")}
        self.helper("page")
        self.assertEqual(self.sessions(), before)
        self.assertIn("tmux kill-session -t anna", self.helper("remove", answer="yes\n"))
        self.assertFalse(self.base.exists())
        self.env = {**everyday, "PARLOR_ROOM_HOME": str(self.home / ("x" * 80))}
        self.assertIn("too long for a socket", self.helper("page", status=1))

    def test_a_copy_that_was_moved_is_asked_about_once(self):
        self.helper("page", "--port", str(self.port))
        gone = self.home / "old-place"
        (self.base / "clone").write_text(f"{gone}\n")
        other = self.second_clone()
        for words in (("page",), ("start", "anna", "x"), ("remove",)):
            said = self.helper(*words, status=1, script=other, answer="no\n")
            self.assertIn(f"was at {gone}. Did you move that copy to {self.home}/parlor-next?", said)
            self.assertIn(f"export PARLOR_ROOM_HOME={self.home}/.config/parlor-next", said)
            self.assertEqual((self.base / "clone").read_text().strip(), str(gone))
        self.assertIn("The page runs", self.helper("page", answer="yes\n"))
        self.assertNotIn("Did you move", self.helper("page"))

    def test_a_second_copy_lives_beside_the_first_with_one_setting(self):
        self.helper("page", "--port", str(self.port))
        self.agent("anna")
        other, before, first = self.second_clone(), self.state(), self.env
        second = self.home / ".config/parlor-next"
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            port = free.getsockname()[1]
        # Also from inside a tmux of the first copy, where an agent that builds would stand.
        inside = self.tmux("display-message", "-p", "#{socket_path},#{pid},0").strip()
        self.env = {**first, "PARLOR_ROOM_HOME": str(second), "TMUX": inside}
        self.addCleanup(subprocess.run, [TMUX, "-S", str(second / "tmux.sock"), "kill-server"], capture_output=True)
        self.helper("page", "--port", str(port), script=other)
        self.assertEqual(json.loads((second / "config.json").read_text())["hosts"],
                         [f"localhost:{port}", f"127.0.0.1:{port}", f"parlor.localhost:{port}"])
        self.assertIn(f"tmux -S {second}/tmux.sock attach -t anna", self.helper("start", "anna", str(self.home / "a2"), script=other))
        self.assertEqual(self.state(), before)
        self.assertIn("The agents of this copy end", self.helper("remove", script=other, answer="yes\n"))
        self.assertFalse(second.exists())
        self.assertEqual(self.state(), before)
        self.env = first
        self.sign_in()
        self.until(lambda: [entry["id"] for entry in self.http("/api/sessions")["sessions"]] == ["anna"])

    def test_a_step_out_of_order_names_the_missing_one(self):
        for words, command in ((("link",), "page"), (("start", "anna", "x"), "page"), (("phone",), "page")):
            self.assertIn(f"./scripts/parlor-agent {command}", self.helper(*words, status=1))
        with socket.create_server(("127.0.0.1", self.port)):
            self.assertIn(f"port {self.port}", self.helper("page", "--port", str(self.port), status=1))
        self.helper("page", "--port", str(self.port))
        self.assertIn("./scripts/parlor-agent start ben", self.helper("connect", "ben", status=1))
        self.assertIn("./scripts/parlor-agent connect ben", self.helper("team", "Team", "ben", status=1))
        self.assertIn("connect NAME", self.helper("team", status=1))

    @unittest.skipIf(agent_above(os.getppid()), "an agent runs the tests, and only a person gets a sign-in link")
    def test_the_phone_gets_a_certificate_that_it_can_check(self):
        import ssl
        self.helper("page", "--port", str(self.port))
        self.assertIn("not a private address", self.helper("phone", "192.0.2.1", status=1))
        self.assertIn("./scripts/parlor-agent phone", self.helper("link", "phone", status=1))
        # The one canonical origin of the site. `phone` takes the name away, and the addresses count again.
        self.assertIn(f"link for a browser on this computer. http://parlor.localhost:{self.port}/", self.link())
        said = self.helper("phone", "127.0.0.2")
        self.assertIn("The old http address stops working", said)
        self.assertIn(f"the address is https://127.0.0.1:{self.port}. For a link, run ./scripts/parlor-agent link", said)
        with self.assertRaises(urllib.error.HTTPError) as old:
            urllib.request.urlopen(f"http://127.0.0.1:{self.port}/", timeout=10)
        self.assertEqual(old.exception.read().decode(), f"This address moved to https://127.0.0.1:{self.port}\n")
        self.sign_in()
        said = self.helper("page")
        self.assertIn(f"still signed in, and needs no new link. On this computer, open https://127.0.0.1:{self.port}", said)
        self.assertIn(f"On your phone, open https://127.0.0.2:{self.port}", said)
        self.assertIn("the browser stays signed in", self.helper("phone", "127.0.0.2"))
        self.assertIn(f"link for your phone. https://127.0.0.2:{self.port}/", self.link("phone"))
        self.assertIn(f"link for a browser on this computer. https://127.0.0.1:{self.port}/", self.link())
        # Again for the same address: the phone goes on trusting the file that it has.
        trusted = (self.base / "https/parlor-ca.crt").read_bytes()
        self.assertNotIn("old http address", self.helper("phone", "127.0.0.2"))
        self.assertIn("Nothing was changed", self.helper("phone", "127.0.0.3", status=1))
        self.assertEqual((self.base / "https/parlor-ca.crt").read_bytes(), trusted)
        self.assertIn("must then trust a new file", self.helper("phone", "127.0.0.3", answer="yes\n"))
        self.assertNotEqual((self.base / "https/parlor-ca.crt").read_bytes(), trusted)
        self.helper("phone", "127.0.0.2", answer="yes\n")
        trust = ssl.create_default_context(cafile=str(self.base / "https/parlor-ca.crt"))
        with urllib.request.urlopen(f"https://127.0.0.2:{self.port}/", context=trust, timeout=10) as answer:
            self.assertEqual(answer.status, 200)
        self.assertFalse((self.base / "https/ca.key").exists())

    def test_a_certificate_run_that_breaks_off_changes_no_file(self):
        self.helper("page", "--port", str(self.port))
        https, stub, calls = self.base / "https", self.home / "bin/openssl", self.home / "calls"

        def files():
            return {str(path.relative_to(https)): path.is_file() and path.read_bytes() for path in https.rglob("*")}

        for earlier in (False, True):
            if earlier:
                (https / "ca.key").write_text("left by an older version")
                self.helper("phone", "127.0.0.2")
                self.assertNotIn("ca.key", files())
            before = files()
            self.assertEqual(bool(before), earlier)
            for broken in (1, 2, 3):
                with self.subTest(earlier=earlier, broken=broken):
                    # The real program writes its files, and then this call says that it failed.
                    calls.write_text("")
                    stub.write_text(f'#!/bin/sh\necho call >> "{calls}"\nPATH=/usr/bin:/bin\nopenssl "$@"\n'
                                    f'[ "$(wc -l < "{calls}")" -ne {broken} ]\n')
                    stub.chmod(0o700)
                    self.assertIn("openssl says", self.helper("phone", "127.0.0.3", status=1, answer="yes\n"))
                    self.assertEqual(len(calls.read_text().splitlines()), broken)
                    self.assertEqual(files(), before)
            stub.unlink()
            self.assertIn("The page runs", self.helper("page"))

    def test_a_tmux_session_of_the_person_is_left_alone(self):
        self.helper("page", "--port", str(self.port))
        self.tmux("new-session", "-d", "-s", "ben", "sleep 600")
        self.tmux("new-session", "-d", "-s", "parlor-anna-send", "sleep 600")
        for words in (("start", "ben", str(self.home / "ben")), ("connect", "ben")):
            self.assertIn("session ben of your own", self.helper(*words, status=1))
        self.helper("start", "anna", str(self.home / "anna"))
        self.until(lambda: "Ready" in self.tmux("capture-pane", "-p", "-t", "anna"))
        self.tmux("send-keys", "-t", "anna", "hello", "Enter")
        time.sleep(0.5)
        self.assertIn("parlor-anna-send of your own", self.helper("connect", "anna", status=1))
        self.helper("remove", answer="yes\n")
        self.assertEqual(self.sessions(), ["anna", "ben", "parlor-anna-send"])

    def test_remove_asks_and_takes_away_only_what_was_made(self):
        self.assertIn("nothing was removed", self.helper("remove", status=1))
        self.helper("page", "--port", str(self.port))
        self.agent("anna")
        grant = json.loads((self.base / "config.json").read_text())["registrations"][0]
        self.assertEqual(grant["roots"], [str(self.home / ".claude/projects"), str(self.base / "sockets")])
        self.assertEqual(sorted(path.name for path in (self.base / "sockets").iterdir()), ["anna-send", "anna-wake"])
        (self.base / "mine.txt").write_text("a file of the person")
        self.tmux("set-option", "-s", "@other", "stays")
        self.assertIn("Nothing was removed", self.helper("remove", answer="no\n", status=1))
        self.assertEqual(self.sessions(), ["anna", "parlor-anna-send", "parlor-anna-wake", "parlor-page"])
        self.assertIn("tmux kill-session -t anna", self.helper("remove", answer="yes\n"))
        self.assertEqual(self.sessions(), ["anna"])
        self.assertEqual([path.name for path in self.base.iterdir()], ["mine.txt"])
        self.assertEqual(self.tmux("show-options", "-s", "-q", "-v", "@parlor_room_owner"), "")
        self.assertEqual(self.tmux("show-options", "-s", "-q", "-v", "@other").strip(), "stays")
        self.assertTrue(list((self.home / ".claude/projects").glob("*/*.jsonl")))
        # A tag that was there before belongs to something else.
        (self.base / "mine.txt").unlink()
        self.base.rmdir()
        self.tmux("set-option", "-s", "@parlor_room_owner", "a" * 32)
        self.helper("page", "--port", str(self.port))
        for words in (("start", "anna", str(self.home / "anna")), ("connect", "anna")):
            self.assertIn("tmux kill-session -t anna", self.helper(*words, status=1))
        self.tmux("new-session", "-d", "-s", "keep", "sleep 600")
        self.tmux("kill-session", "-t", "anna")
        self.agent("anna")
        self.assertIn(".config is empty now. It was there before", self.helper("remove", answer="yes\n"))
        self.assertEqual(self.tmux("show-options", "-s", "-q", "-v", "@parlor_room_owner").strip(), "a" * 32)
        self.assertTrue(self.base.parent.exists())
        self.base.parent.rmdir()
        self.helper("page", "--port", str(self.port))
        self.helper("remove", answer="yes\n")
        self.assertFalse(self.base.parent.exists())
        (self.base / "data").mkdir(parents=True)
        (self.base / "data/notes.txt").write_text("the person's own")
        self.assertRegex(self.helper("page", "--port", str(self.port)), r"with Parlor Room \d+\.\d+\.\d+(-beta\.\d+)?\.")
        self.assertIn("stays in", self.helper("remove", answer="yes\n"))
        self.assertEqual([path.name for path in self.base.rglob("*")], ["data", "notes.txt"])

    def test_remove_names_every_room_and_waits_for_what_setup_and_join_started(self):
        self.helper("page", "--port", str(self.port))
        self.sign_in()
        self.agent("rivet")
        self.helper("team", "Garden team", "rivet")
        made = self.http("/api/rooms", {"label": "Kitchen plans", "agents": ["rivet"]})
        said = self.helper("remove", answer="no\n", status=1)
        for label in ("Garden team", "Kitchen plans"):
            self.assertIn(label, said)
        self.assertTrue((self.base / f"access/rooms/{made['id']}.sqlite").exists())
        # What `join` and `setup` leave behind.
        joined, service = self.base / "agents/moss-1", self.home / ".config/systemd/user/parlor-room.service"
        joined.mkdir(mode=0o700)
        service.parent.mkdir(parents=True)
        about = {"id": "moss-1", "program": "claude", "name": "Moss", "folder": "/work"}
        for name, value in (("agent.json", about), ("helper.json", {"id": "moss-1", "page_decides": True})):
            (joined / name).write_text(json.dumps(value))
            (joined / name).chmod(0o600)
        service.write_text(f'ExecStart="python3" "serve" "{self.base}/config.json"\n')

        def leave():
            # In this process, because an agent can run the tests, and then `leave` is for that agent only.
            with (patch.dict(os.environ, self.env, clear=True), patch.object(join, "under_agent", return_value=False),
                  contextlib.redirect_stdout(io.StringIO())):
                self.assertEqual(join.run(SimpleNamespace(command="leave", name="moss-1")), 0)

        before = self.sessions()
        for command, follow in (("systemctl --user disable --now parlor-room", service.unlink),
                                ("parlor-room leave moss-1", leave)):
            with self.subTest(command):
                self.assertIn(command, self.helper("remove", answer="yes\n", status=1))
                self.assertEqual(self.sessions(), before)
                self.assertTrue((self.base / "config.json").exists() and (joined / "helper.json").exists())
                follow()
        self.assertTrue((joined / "agent.json").exists())
        self.helper("remove", answer="yes\n")
        self.assertFalse(self.base.exists())

    def test_a_switch_that_the_owner_removed_stays_away(self):
        self.helper("page", "--port", str(self.port))
        self.agent("rivet")
        switches = [self.base / "agents/rivet" / name for name in ("wake.enabled", "send.enabled")]
        self.assertTrue(all(switch.exists() for switch in switches))
        for switch in switches:
            with self.subTest(switch.name):
                switch.unlink()
                self.assertIn(str(switch), self.helper("connect", "rivet"))
                self.assertFalse(switch.exists())
        self.tmux("kill-session", "-t", "=rivet")
        self.agent("rivet")
        self.assertFalse(any(switch.exists() for switch in switches))

    def test_inside_a_tmux_of_the_person_it_says_how_to_come_back(self):
        self.helper("page", "--port", str(self.port))
        self.tmux("new-session", "-d", "-s", "own", "sleep 600")
        self.env["TMUX"] = self.tmux("display-message", "-p", "#{socket_path},#{pid},0").strip()
        said = self.helper("start", "anna", str(self.home / "anna"))
        self.assertIn("tmux switch-client -t anna", said)
        self.assertIn("Ctrl-b and then L", said)


if __name__ == "__main__":
    unittest.main()
