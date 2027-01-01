"""`parlor-room join`, `leave` and `stop` with real processes: a tmux server of the test, a stand-in agent in it, the real
rooms service over real links, and a stand-in for the helper that only opens the sockets.

A person runs a command in this process, or in a pane of its own when the command needs a terminal. An agent runs it as
its child. Every name is invented, and only processes with the home folder of the test are looked at.

This file is also the program of the helper (`--helper ID`) and of a command outside this process (`--run ...`).
`ChosenWordTests`, `TakeBackRuleTests` and `LeaveAgainTests` stand in `test_onboard_join_more.py`.
"""

import argparse
import contextlib
import hashlib
import io
import json
import os
import re
import select
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room import registry
from parlor_room.first_setup import new_config
from parlor_room.main import main
from parlor_room.onboard import allow_api, claude_permissions, find, join, member_files, paths, permission_rule, start_agent, units
from parlor_room.onboard.claude_permissions import MARK as PERMISSIONS_MARK
from parlor_room.onboard.person import REFUSAL
from parlor_room.onboard.words import say
from parlor_room.room import service, store
from parlor_room.routes import Request
from parlor_room.sessions import Settings


FILE = Path(__file__).resolve()
WAIT = 20
OWN_VARIABLES = ("XDG_CONFIG_HOME", "XDG_RUNTIME_DIR", "PARLOR_ROOM_HOME", "PARLOR_ROOM_MEMBER", "CLAUDE_CONFIG_DIR",
                 "CODEX_HOME", "TMUX", "TMUX_PANE")
# It keeps the record of its session as Claude Code does, and runs each command that the test puts in its box.
AGENT = r'''
import json, subprocess, sys, time
from pathlib import Path

session, box = sys.argv[1], Path(sys.argv[2])
ticks = Path("/proc/self/stat").read_bytes().rsplit(b")", 1)[1].split()[19].decode()
home = Path.home() / ".claude"
for name in ("projects/work", "sessions"):
    (home / name).mkdir(parents=True, exist_ok=True)
(home / "projects" / "work" / f"{session}.jsonl").touch()


def put(path, value):
    path.with_suffix(".new").write_text(json.dumps(value))
    path.with_suffix(".new").rename(path)


pid = int(Path("/proc/self").resolve().name)
put(home / "sessions" / f"{pid}.json", {"pid": pid, "procStart": ticks, "sessionId": session, "cwd": str(Path.cwd())})
task = box / f"{session}.task"
while True:
    if task.exists():
        words, terminal = json.loads(task.read_text())
        task.unlink()
        with open(box / "out", "wb") as out, open(box / "err", "wb") as err:
            done = subprocess.run(words, stdin=None if terminal else subprocess.DEVNULL, stdout=None if terminal else out,
                                  stderr=err)
        put(box / "done", done.returncode)
    time.sleep(0.02)
'''


# What the commands of these tests do not take from the computer.

real_processes = find.read_processes


def own_processes(proc):
    return {pid: process for pid, process in real_processes(proc).items()
            if (find.environment(proc, pid) or {}).get("HOME") == os.environ["HOME"]}


@contextlib.contextmanager
def prepared():
    # No service manager: the small parent keeps the stand-in for the helper.
    with (patch.object(find, "read_processes", own_processes), patch.object(units, "kind", return_value=units.NO_MANAGER),
          patch.object(units, "parent_command", lambda identifier: [
              sys.executable, "-B", str(FILE), "--run", "unit", identifier, "--keep"]),
          patch.object(join, "helper_command", lambda identifier: [sys.executable, "-B", str(FILE), "--helper", identifier])):
        yield


def serve_as_helper(identifier):
    """Open the sockets that the files name, until the agent ends. Its gate knows the screen, unless a file says no."""
    record = next(record for record in member_files.records() if record.id == identifier)
    session, channels = record.read("session.json"), []
    for path in (session["gate_socket"], record.read("helper.json")["wake"]["wake_socket"]):
        Path(path).unlink(missing_ok=True)
        channels.append(socket.socket(socket.AF_UNIX, socket.SOCK_STREAM))
        channels[-1].bind(path)
        channels[-1].listen()
    while member_files.is_alive(session["owner_process"]):
        for channel in select.select(channels, [], [], 0.1)[0]:
            with channel.accept()[0] as caller, contextlib.suppress(OSError, ValueError):
                caller.settimeout(1)
                if asked := caller.recv(4096):
                    reason = "unknown" if record.path("strange").exists() else None
                    # As the real gate does, it names the question that it answers.
                    caller.sendall(json.dumps({"id": json.loads(asked).get("id"), "reason": reason}).encode() + b"\n")


@unittest.skipUnless(shutil.which("tmux") and os.path.exists("/proc/self/stat") and hasattr(socket, "SO_PEERCRED")
                     and os.geteuid(), "requires non-root tmux, /proc and SO_PEERCRED")
class JoinTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="join-"))).resolve()
        self.home, self.box = self.root / "home", self.root / "box"
        for folder in (self.home, self.box):
            folder.mkdir(mode=0o700)
        environ = {key: value for key, value in os.environ.items() if key not in OWN_VARIABLES}
        environ.update(HOME=str(self.home), TMUX_TMPDIR=str(self.root), SHELL="/bin/sh", PYTHONPATH=str(FILE.parents[1]),
                       PYTHONDONTWRITEBYTECODE="1")
        self.enterContext(patch.dict(os.environ, environ, clear=True))
        self.enterContext(prepared())
        self.enterContext(patch.object(registry, "SCAN_SECONDS", 0))
        self.log = self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.count = 0
        self.agents = []
        (self.root / "claude").symlink_to(os.path.realpath(sys.executable))
        (self.root / "agent.py").write_text(AGENT)
        self.tmux("new-session", "-d", "-s", "hold", "sleep 600")
        self.addCleanup(self.end_all)

        path = paths.site_file()
        (path.parent / "access").mkdir(mode=0o700, parents=True)
        path.parent.chmod(0o700)
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            config = new_config(path, free.getsockname()[1], None)
        self.links = paths.link_folder()
        self.links.mkdir(mode=0o700)
        config["registrations"] = [{"uid": os.geteuid(), "dir": str(self.links), "providers": ["claude"],
                                    "roots": [str(self.home)], "max_sessions": 8, "send": True}]
        path.write_text(json.dumps(config))
        path.chmod(0o600)
        self.addCleanup(store.configure, ())
        self.settings = Settings(config)
        self.server = contextlib.ExitStack()
        self.server.enter_context(service.running(self.settings))
        self.addCleanup(self.server.close)

    # The terminal and the agents.

    def tmux(self, *words):
        return subprocess.run(["tmux", "-S", str(self.root / "tmux"), "-f", "/dev/null", *words], capture_output=True,
                              text=True, timeout=10, check=True).stdout.strip()

    def until(self, look, what):
        deadline = time.monotonic() + WAIT
        while not (found := look()):
            self.assertLess(time.monotonic(), deadline, what)
            time.sleep(0.02)
        return found

    def agent(self, folder, plain=False):
        """Start a stand-in agent in this folder of the home folder, in a pane or with no terminal of its own."""
        self.count += 1
        session, work = f"session-{self.count}", self.home / folder
        work.mkdir(parents=True, exist_ok=True)
        words = shlex.join([str(self.root / "claude"), str(self.root / "agent.py"), session, str(self.box)])
        if plain:
            self.tmux("run-shell", "-b", f"cd {shlex.quote(str(work))} && exec {words}")
        else:
            self.tmux("new-session", "-d", "-s", session, "-c", str(work), words)

        def record():
            for path in (self.home / ".claude" / "sessions").glob("*.json"):
                if json.loads(path.read_text())["sessionId"] == session:
                    return int(path.stem)
            return None

        started = SimpleNamespace(session=session, pid=self.until(record, "the agent did not start"))
        self.agents.append(started)
        return started

    def end(self, agent):
        with contextlib.suppress(ProcessLookupError):
            os.kill(agent.pid, signal.SIGKILL)
        self.until(lambda: member_files.read_stat(agent.pid) is None, "the agent did not end")

    def end_all(self):
        for agent in self.agents:
            self.end(agent)
        for record in member_files.records():
            join.end_helper(record.id)
        self.tmux("kill-server")

    # The commands.

    def checked(self, code, out, err):
        """The result of a command, when no output and no log holds what an agent must keep to itself."""
        shown = out + err + self.log.getvalue()
        for record in member_files.records():
            log = record.path("helper.log")
            text = shown + (log.read_text() if log.exists() else "")
            hidden = [record.read("tag.json").get("tag")]
            if record.path("token").exists():
                value = record.path("token").read_text().strip()
                hidden += [value, hashlib.sha256(value.encode()).hexdigest()]
            for value in filter(None, hidden):
                self.assertFalse(value in text, "a secret stands in an output")
        return code, out.splitlines(), err

    def run_command(self, *words):
        """A person runs it, with no terminal."""
        code, out, err = 0, io.StringIO(), io.StringIO()
        with (contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), patch.object(sys, "stdin", io.StringIO()),
              patch.object(join, "under_agent", return_value=False)):
            try:
                main(list(map(str, words)))
            except SystemExit as end:
                code = end.code
        return self.checked(code, out.getvalue(), err.getvalue())

    def finished(self):
        done = self.box / "done"
        self.until(done.exists, "the command did not end")
        code = json.loads(done.read_text())
        done.unlink()
        out = self.box / "out"
        return self.checked(code, out.read_text() if out.exists() else "", (self.box / "err").read_text())

    def in_agent(self, agent, *words, terminal=False):
        """The agent runs it. With `terminal` it has the terminal of the agent, and its output is not read."""
        new = self.box / "task.new"
        new.write_text(json.dumps([[sys.executable, "-B", str(FILE), "--run", *map(str, words)], terminal]))
        new.rename(self.box / f"{agent.session}.task")
        return self.finished()

    def at_terminal(self, *words):
        """A person runs it in a pane of their own."""
        command = shlex.join([sys.executable, "-B", str(FILE), "--run", *map(str, words)])
        box = shlex.quote(str(self.box))
        self.tmux("new-window", "-d", "-t", "hold:", f"{command} 2>{box}/err; echo $? >{box}/new; mv {box}/new {box}/done")
        return self.finished()

    # What they left.

    def record(self, identifier):
        return next(record for record in member_files.records() if record.id == identifier)

    def link(self, identifier):
        return json.loads((self.links / f"{identifier}.json").read_text())

    def powers(self, identifier):
        tap = self.settings.powers.look().taps.get(identifier)
        return None if tap is None else (tap.state, tap.write, tap.wake)

    def tap(self, word, identifier, **fields):
        handler = allow_api.ROUTES["POST", f"/api/agents/{word}"].handler
        answer = handler(Request(self.settings, {}, {"agent": identifier, **fields}, SimpleNamespace(allowed=lambda: True)))
        self.assertEqual(answer.code, 200, answer.data)

    def join(self, *words, identifier="claude-rivet", name="Rivet"):
        """A run that links an agent which waits: it has no power after it."""
        code, out, err = self.run_command("join", *words)
        self.assertEqual(code, 0, err)
        self.assertIn(say("join_asks", name=name), out)
        self.assertEqual(self.powers(identifier), ("asks", False, False))
        return out

    # The tests.

    def test_a_first_run_a_second_and_a_new_start(self):
        agent = self.agent("rivet")
        self.join()
        link = self.link("claude-rivet")
        self.assertEqual((link["asks"], link["send"], link["handle"], link["owner_process"]["pid"]),
                         ({"program": "claude", "folder": "~/rivet", "wake": True}, True, "rivet", agent.pid))
        record = self.record("claude-rivet")
        files = {path.name: path.read_bytes() for path in record.folder.iterdir()}
        helper, = join.helpers(record.id)
        self.join("rivet")
        self.assertEqual({path.name: path.read_bytes() for path in record.folder.iterdir()}, files)
        self.assertEqual((self.link(record.id), [process.pid for process in join.helpers(record.id)]), (link, [helper.pid]))

        self.end(agent)
        again = self.agent("rivet")
        self.join()
        after = self.link(record.id)
        self.assertEqual((after["token_sha256"], after["owner_process"]["pid"]), (link["token_sha256"], again.pid))
        self.assertEqual(len(member_files.records()), 1)

    def test_a_run_goes_on_after_one_that_broke_off(self):
        self.agent("rivet")
        steps = [(join.Join, name) for name in join.Join.STEPS[1:]] + [(join, "report")]
        for owner, step in steps:
            with self.subTest(before=step):
                with patch.object(owner, step, side_effect=join.Stop("It broke off.")):
                    self.assertEqual(self.run_command("join")[0], 1)
                record = self.record("claude-rivet")
                path = record.path("token")
                value = path.read_text() if path.exists() else None
                self.join()
                self.assertEqual([record.id for record in member_files.records()], ["claude-rivet"])
                if value is not None:
                    self.assertTrue(path.read_text() == value, "the value of the agent was replaced")
                self.assertEqual(self.run_command("leave")[0], 0)
                shutil.rmtree(record.folder)

    def test_two_agents_in_one_folder(self):
        first, second = self.agent("rivet"), self.agent("rivet")
        code, out, err = self.run_command("join")
        self.assertEqual((code, len(out), say("several", command="join") in err), (1, 2, True))
        self.assertEqual(list(self.links.glob("*.json")), [])
        for _ in range(2):
            self.join("rivet")
            self.join("rivet-2", identifier="claude-rivet-2", name="Rivet 2")
        links = [self.link(identifier) for identifier in ("claude-rivet", "claude-rivet-2")]
        self.assertEqual([link["owner_process"]["pid"] for link in links], [first.pid, second.pid])
        self.assertNotEqual(links[0]["token_sha256"], links[1]["token_sha256"])

    def test_an_agent_acts_for_itself_alone_and_gives_no_power(self):
        rivet, _ = self.agent("rivet"), self.agent("moss")
        code, out, err = self.in_agent(rivet, "join")
        self.assertEqual((code, say("join_asks", name="Rivet") in out, "Moss" in "".join(out)), (0, True, False), err)
        self.assertEqual([record.id for record in member_files.records()], ["claude-rivet"])
        self.assertEqual(self.powers("claude-rivet"), ("asks", False, False))
        # Its member command finds its own file. The room knows it, and lets nobody in who waits.
        code, _, err = self.in_agent(rivet, "member", "read")
        self.assertEqual((code, "member_not_active" in err), (1, True), err)

        self.join("moss", identifier="claude-moss", name="Moss")
        for command in ("join", "leave"):
            code, _, err = self.in_agent(rivet, command, "moss")
            self.assertEqual((code, say("own_only") in err), (1, True), err)
        self.assertTrue((self.links / "claude-moss.json").exists())

        # Anybody stops an agent, and only a person at a terminal ends that or lets another account in.
        moss = self.record("claude-moss")
        self.assertEqual(self.in_agent(rivet, "stop", "moss")[0], 0)
        for words in (("stop", "moss", "--off"), ("join", "--site", self.links, "--write"),
                      ("join", "--site", self.links, "--wake")):
            for who, (code, _, err) in (("an agent with a terminal", self.in_agent(rivet, *words, terminal=True)),
                                        ("no terminal", self.run_command(*words))):
                with self.subTest(who, words=words[0]):
                    self.assertEqual((code, REFUSAL in err), (1, True), err)
        self.assertEqual((moss.stopped("write"), moss.stopped("wake")), (True, True))
        self.assertEqual(list(member_files.agents_folder().glob("*/*.enabled")), [])
        self.assertEqual(self.at_terminal("stop", "moss", "--wake", "--off")[0], 0)
        self.assertEqual((moss.stopped("write"), moss.stopped("wake")), (True, False))

    def test_the_line_of_each_state(self):
        self.agent("rivet")
        name = "claude-rivet"
        self.join()
        cases = [("asks", None, {}, False), ("not_now", "not-now", {}, False),
                 ("allowed", "allow", {"handle": "rivet", "write": False, "wake": True}, True),
                 ("taken_back", "take-back", {}, False)]
        for state, word, fields, wakes in cases:
            if word:
                self.tap(word, name, **fields)
            for run in ("again", "once more", "after leave"):
                with self.subTest(state, run=run):
                    if run == "after leave":
                        self.assertEqual(self.run_command("leave")[0], 0)
                        self.assertIsNone(self.powers(name))
                    code, out, err = self.run_command("join")
                    anew = (state, run) == ("allowed", "after leave")
                    now, wakes_now = ("asks", False) if anew else (state, wakes)
                    self.assertEqual((code, say(f"join_{now}", name="Rivet") in out), (0, True), err)
                    off = say("switch_off", switch="You can write to it")
                    self.assertEqual((off in out, self.powers(name)), (now == "allowed", (now, False, wakes_now)))
                    if anew:
                        self.tap(word, name, **fields)  # The next case takes it back.

        self.assertEqual(self.run_command("leave")[0], 0)
        with patch.object(registry, "link"):
            code, out, _ = self.run_command("join")
        self.assertEqual((code, say("join_unknown", name="Rivet") in out), (1, True))
        self.server.close()
        code, out, _ = self.run_command("join")
        self.assertEqual((code, say("server_down") in out), (1, True))

    def test_after_leave_an_allowed_agent_asks_anew_and_a_refusal_stays(self):
        self.agent("rivet")
        self.join()
        name = "claude-rivet"
        allow = ("allow", {"handle": "rivet", "write": True, "wake": True})
        cases = [("not_now", [("not-now", {})], "not_now"), ("allowed", [allow], "asks"),
                 ("taken_back", [allow, ("take-back", {})], "taken_back")]
        for state, taps, after in cases:
            for broken in (False, True):
                with self.subTest(state, broken=broken):
                    for word, fields in taps:
                        self.tap(word, name, **fields)
                    self.assertEqual(self.powers(name)[0], state)
                    if broken:
                        with patch.object(join, "take_back_sockets", side_effect=join.Stop("It broke off.")):
                            self.assertEqual(self.run_command("leave")[0], 1)
                        self.assertFalse((self.links / f"{name}.json").exists())
                    self.assertEqual(self.run_command("leave", "rivet")[0], 0)
                    code, out, err = self.run_command("join")
                    self.assertEqual((code, say(f"join_{after}", name="Rivet") in out), (0, True), err)
                    self.assertEqual(self.powers(name), (after, False, False))

    def test_leave_with_no_server_takes_the_token(self):
        self.agent("rivet")
        self.join()
        self.server.close()
        code, _, err = self.run_command("leave")
        self.assertEqual((code, self.record("claude-rivet").path("token").exists()), (0, False), err)
        self.assertEqual(list(self.links.iterdir()), [])

    def test_a_refusal_that_join_noted_stays_after_leave_with_no_answer(self):
        self.agent("rivet")
        self.join()
        name = "claude-rivet"
        allow = ("allow", {"handle": "rivet", "write": True, "wake": True})
        cases = [("not_now", [("not-now", {})], "not_now"), ("allowed", [allow], "asks"),
                 ("taken_back", [allow, ("take-back", {})], "taken_back")]
        for state, taps, after in cases:
            for silent in (None, {"answer": join.UNKNOWN}):
                with self.subTest(state, silent=silent):
                    for word, fields in taps:
                        self.tap(word, name, **fields)
                    _, out, err = self.run_command("join")
                    self.assertIn(say(f"join_{state}", name="Rivet"), out, err)
                    with patch.object(join, "ask", return_value=silent):
                        # Also a join that hears nothing does not forget it.
                        for command, code in (("leave", 0), ("join", 1), ("leave", 0)):
                            self.assertEqual(self.run_command(command, "rivet")[0], code)
                            if command == "leave":
                                self.assertEqual(self.record(name).path("token").exists(), after != "asks")
                    code, out, err = self.run_command("join")
                    self.assertEqual((code, say(f"join_{after}", name="Rivet") in out), (0, True), err)
                    self.assertEqual(self.powers(name), (after, False, False))

    def test_named_leave_with_no_helper_file_takes_the_token(self):
        self.agent("rivet")
        self.join()
        record = self.record("claude-rivet")
        self.tap("allow", record.id, handle="rivet", write=True, wake=True)
        record.path("helper.json").unlink()
        code, _, err = self.run_command("leave", "rivet")
        self.assertEqual((code, record.path("token").exists()), (0, False), err)

    def test_another_folder_with_the_same_name_is_another_agent(self):
        first = self.agent("one/rivet")
        self.join()
        self.tap("allow", "claude-rivet", handle="rivet", write=True, wake=True)
        self.assertEqual(self.run_command("leave")[0], 0)
        self.end(first)
        self.agent("two/rivet")
        self.join(identifier="claude-rivet-2", name="Rivet 2")
        self.assertFalse((self.links / "claude-rivet.json").exists())

    def test_leave_takes_back_only_what_was_made(self):
        agent = self.agent("rivet")
        path = self.home / "rivet" / ".claude" / "settings.local.json"
        path.parent.mkdir()
        others = ["Bash(ls:*)"]
        own_tag = "a" * 32
        (self.links / "kite.json").write_text("{}")
        for name, tag, noted in (("ours", None, True), ("the person's own", own_tag, False)):
            with self.subTest(name):
                if tag:
                    self.tmux("set-option", "-s", join.TAG_OPTION, tag)
                path.write_text(json.dumps({"permissions": {"allow": [*others, permission_rule.RULE]}, "other": 1}))
                self.join()
                record = self.record("claude-rivet")
                if noted:
                    # As the helper notes it when it adds the rule.
                    member_files.put(record.path("rule.json"), {"file": str(path), "rule": permission_rule.RULE})
                # As `permissions on` leaves it: a later link starts with the answers off.
                record.path(PERMISSIONS_MARK).write_text("on\n")
                self.assertEqual(self.run_command("leave")[0], 0)
                self.assertFalse(record.path(PERMISSIONS_MARK).exists())
                self.assertEqual(json.loads(path.read_text()),
                                 {"permissions": {"allow": others if noted else [*others, permission_rule.RULE]}, "other": 1})
                self.assertEqual(self.tmux("show-options", "-s", "-q", "-v", join.TAG_OPTION), tag or "")
                self.assertEqual([left.name for left in self.links.iterdir()], ["kite.json"])
                self.assertEqual(join.helpers(record.id), [])
                self.assertIsNotNone(member_files.read_stat(agent.pid))
                self.assertFalse(record.path("token").exists())

    def test_a_plain_terminal_is_only_read(self):
        self.agent("rivet", plain=True)
        out = self.join()
        self.assertIn(say("plain_terminal", name="Rivet", program="claude"), out)
        link = self.link("claude-rivet")
        self.assertEqual((link["send"], link["asks"]["wake"], join.helpers("claude-rivet")), (False, False, []))

    def test_the_site_of_another_account_looks_for_the_file_of_antigravity(self):
        log = self.home / ".gemini" / "brain" / "chat.jsonl"
        log.parent.mkdir(parents=True)
        output = io.StringIO()

        def answer(_prompt):
            phrase = output.getvalue().strip().split()[-1]
            log.write_text(json.dumps({"content": phrase}) + "\n")
            return ""
        agent = find.Agent("agy", os.getpid(), 1, str(self.home), "Rivet", None, find.NOT_NAMED, None, None, None, True)
        with (patch.object(join, "at_terminal", return_value=True), patch.object(join, "under_agent", return_value=False),
              patch("builtins.input", answer), contextlib.redirect_stdout(output)):
            # No root: that is what `--site` gives.
            self.assertEqual(join.with_conversation(agent, [agent], []).conversation, str(log))

    def test_the_site_of_another_account_gets_what_the_flags_say(self):
        self.agent("rivet")
        where = ("join", "--site", self.links, "--socket", self.settings.site.agent_socket)
        for run, flags in ((self.run_command, ()), (self.at_terminal, ("--write",)), (self.at_terminal, ("--wake",)),
                           (self.at_terminal, ("--write", "--wake")), (self.run_command, ())):
            with self.subTest(flags=flags):
                code, _, err = run(*where, *flags)
                self.assertEqual(code, 0, err)
                record, link = self.record("claude-rivet"), self.link("claude-rivet")
                write, wake = "--write" in flags, "--wake" in flags
                self.assertEqual((link["send"], link["asks"]["wake"]), (write, wake))
                self.assertEqual((record.path("write.enabled").exists(), record.path("wake.enabled").exists()), (write, wake))
                self.assertNotIn("page_decides", record.read("helper.json"))
                self.assertEqual(self.powers("claude-rivet"), ("asks", False, False))

    def test_a_join_to_another_site_leaves_no_link_behind(self):
        self.agent("rivet")
        self.join()
        other = self.root / "other"
        other.mkdir(mode=0o700)
        # The server of this test does not read that folder.
        _, out, err = self.run_command("join", "--site", other)
        self.assertIn(say("join_unknown", name="Rivet"), out, err)
        self.assertEqual(([path.name for path in other.iterdir()], list(self.links.iterdir())), (["claude-rivet.json"], []))
        self.assertEqual(self.run_command("leave")[0], 0)
        self.assertEqual(list(other.iterdir()), [])

    def test_page_answers_follow_the_owners_consent_for_each_site(self):
        self.agent("rivet")
        with patch.object(join, "under_agent", return_value=False):
            agent, found = join.choose_agent(None)
        agent = join.with_conversation(agent, found, [])
        other = self.root / "other"
        other.mkdir(mode=0o700)
        site = join.Place(self.links, str(self.root / "member"), os.geteuid() + 1, page_decides=False)
        cases = (
            ("same site", site.links, site.socket, site.uid, True),
            ("folder", other, site.socket, site.uid, False),
            ("socket", site.links, str(self.root / "other-member"), site.uid, False),
            ("account", site.links, site.socket, site.uid + 1, False),
        )
        with (patch.object(join.Join, "start"), patch.object(claude_permissions, "need_person")):
            for case, folder, endpoint, uid, kept in cases:
                with self.subTest(case=case):
                    record = join.Join(agent, found, site).run()
                    self.assertEqual(self.run_command("permissions", "on", record.id)[0], 0)
                    target = join.Place(folder, endpoint, uid, page_decides=False)
                    if not kept:
                        # A run that breaks off at its first write has cleared the consent and changed nothing else.
                        names = ("member.json", "session.json", "helper.json")
                        before = [record.read(name) for name in names]
                        with (patch.object(join, "put", side_effect=join.Stop("It broke off.")),
                              self.assertRaises(join.Stop)):
                            join.Join(agent, found, target).run()
                        self.assertFalse(record.path(PERMISSIONS_MARK).exists())
                        self.assertEqual([record.read(name) for name in names], before)
                        self.assertEqual(self.run_command("permissions", "on", record.id)[0], 0)
                    joined = join.Join(agent, found, target).run()
                    self.assertEqual(joined.id, record.id)
                    self.assertEqual(joined.path(PERMISSIONS_MARK).exists(), kept)
                    if not kept:
                        self.assertEqual(self.run_command("permissions", "on", joined.id)[0], 0)
                        self.assertTrue(joined.path(PERMISSIONS_MARK).exists())

    def test_doctor_says_what_is_true_of_a_linked_agent(self):
        agent = self.agent("rivet")
        self.join()
        record = self.record("claude-rivet")
        rivet = {"name": "Rivet", "short": "rivet"}

        cases = [
            ("waits", lambda: None),
            ("no_messages", lambda: self.tap("allow", record.id, handle="rivet", write=False, wake=True)),
            (None, lambda: self.tap("powers", record.id, write=True)),
            ("stopped", lambda: self.run_command("stop", "rivet", "--write")),
            ("strange_screen", lambda: record.path("strange").touch()),
            ("join_taken_back", lambda: self.tap("take-back", record.id)),
            ("restarted", lambda: join.end_helper(record.id)),
        ]
        for key, change in cases:
            with self.subTest(key):
                change()
                _, out, err = self.run_command("doctor")
                if key is None:
                    self.assertEqual([line for line in out if "Rivet" in line and not line.startswith("ok: ")], [], err)
                    self.assertIn("ok: Rivet, rooms", out)
                else:
                    self.assertIn(say(key, **rivet), out, err)
        self.end(agent)
        self.agent("rivet")
        self.assertIn(say("restarted", **rivet), self.run_command("doctor")[1])


@unittest.skipUnless(hasattr(socket, "SO_PEERCRED") and os.geteuid(), "requires an unprivileged account")
class SocketFolderTests(unittest.TestCase):
    """The folder of the sockets that `join` chooses, for a Claude link that can offer page permissions: the room
    for the producer socket of the hook, the longest path of the link, must fit. A folder of the grant that cannot
    hold it gives way to a shorter one that the grant covers; the folder of a `--site` link is the one the person
    named, so there `join` stops. Each failure names the too-long path and the cure."""

    LONG, SHORT = 85, 40  # the lengths of the folders below; the producer name adds eleven more bytes

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="socket-", dir="/tmp"))).resolve()

    def folder(self, length):
        """A folder of exactly `length` characters, owned by this account and no one else."""
        path = self.root / ("f" * (length - len(str(self.root)) - 1))
        path.mkdir(mode=0o700, exist_ok=True)
        return path

    def choose(self, program, offset, first, roots, identifier):
        """The folder that `Join.sockets_folder` chooses: the default socket folder and the links lie in the folder
        of `first` characters, and each of `roots` is a further folder of the grant."""
        first, roots = self.folder(first), [self.folder(length) for length in roots]
        uid = os.geteuid() + offset
        grant = registry.Grant({"uid": uid, "dir": str(first), "providers": ["claude", "gemini"],
                                "roots": [str(folder) for folder in [first, *roots]], "max_sessions": 4, "send": True})
        agent = find.Agent(program, os.getpid(), 1, str(self.root), "Rivet", str(self.root / "c.jsonl"),
                           None, None, "%1", None, True)
        joined = join.Join(agent, [], join.Place(first, str(first / "member"), uid, grant))
        joined.record = member_files.Record(first, identifier, program, "Rivet", str(self.root))
        with patch.object(join, "socket_folder", return_value=first):
            return joined.sockets_folder()

    def test_the_folder_holds_the_whole_producer_path(self):
        cases = (
            # the name, the program, the account of the page, the first folder, further roots, the ID, what fits
            ("the producer path fits", "claude", 1, self.SHORT, [], "claude-rivet", self.SHORT),
            ("a shorter eligible folder comes after a long one", "claude", 1, self.LONG, [self.SHORT],
             "claude-rivet", self.SHORT),
            ("no folder fits the producer path", "claude", 1, self.LONG, [], "claude-rivet", None),
            ("a non-Claude link at the same base path length", "gemini", 1, self.LONG, [], "gemini-rivet", self.LONG),
            ("a Claude link of the same account", "claude", 0, self.LONG, [], "claude-rivet", self.LONG),
        )
        for name, program, offset, first, roots, identifier, wanted in cases:
            with self.subTest(name):
                if wanted is None:
                    with self.assertRaises(join.Stop) as stopped:
                        self.choose(program, offset, first, roots, identifier)
                    text = str(stopped.exception)
                    self.assertIn(str(self.folder(self.LONG) / "claude-rivet-write-permission"), text)
                    self.assertIn("shorter", text)
                else:
                    self.assertEqual(self.choose(program, offset, first, roots, identifier), self.folder(wanted))

    def test_the_site_folder_holds_the_whole_producer_path(self):
        """The `--site` link of a Claude agent whose page is another account is the one that really binds the
        producer socket, and its folder is the one the person named: no grant gives a shorter one to fall back on.
        When the producer path does not fit, `join` stops and names the path and the cure; a link that cannot offer
        page permissions keeps its folder as it is."""
        cases = (
            # the name, the program, the account of the page, the folder length, what happens
            ("the producer path fits", "claude", 1, self.SHORT, self.SHORT),
            ("the folder is too long for the producer path", "claude", 1, self.LONG, None),
            ("a non-Claude link at the same base path length", "gemini", 1, self.LONG, self.LONG),
            ("a Claude link of the same account", "claude", 0, self.LONG, self.LONG),
        )
        for name, program, offset, length, wanted in cases:
            with self.subTest(name):
                folder = self.folder(length)
                agent = find.Agent(program, os.getpid(), 1, str(self.root), "Rivet", str(self.root / "c.jsonl"),
                                   None, None, "%1", None, True)
                joined = join.Join(agent, [], join.Place(folder, str(self.root / "member"), os.geteuid() + offset,
                                                         page_decides=False))
                joined.record = member_files.Record(folder, f"{program}-rivet", program, "Rivet", str(self.root))
                if wanted is None:
                    with self.assertRaises(join.Stop) as stopped:
                        joined.sockets_folder()
                    text = str(stopped.exception)
                    self.assertIn(str(self.folder(self.LONG) / "claude-rivet-write-permission"), text)
                    self.assertIn("shorter", text)
                else:
                    self.assertEqual(joined.sockets_folder(), folder)

    def test_permissions_on_names_a_producer_path_that_is_too_long(self):
        """The same limit for a link already on disk: `permissions on` refuses, names the path and the shorter
        folder, and writes nothing."""
        record = member_files.Record(self.root / "agent", "claude-rivet", "claude", "Rivet", str(self.root))
        record.folder.mkdir(mode=0o700)
        member_files.put(record.path("session.json"), {"caller_uid": os.geteuid() + 1,
                                                       "gate_socket": str(self.folder(self.LONG) / "claude-rivet-write")})
        member_files.put(record.path("helper.json"), {"link": str(self.root / "claude-rivet.json")})
        with self.assertRaises(ValueError) as refused:
            claude_permissions.turn_on(record)
        text = str(refused.exception)
        self.assertIn(str(self.folder(self.LONG) / "claude-rivet-write-permission"), text)
        self.assertIn("shorter", text)
        self.assertFalse(record.path(PERMISSIONS_MARK).exists())
        self.assertFalse(record.path(claude_permissions.SETTINGS).exists())


class StartWordsTests(unittest.TestCase):
    """The line that `join` prints for an agent that runs in a plain terminal, for each of the four programs that
    `find` sees. `parlor-room start-agent` takes `start_agent.PROGRAMS` alone, which is what its parser holds as its
    choices; Gemini CLI is not one of them, and it is not Antigravity either."""

    def test_a_plain_terminal_names_a_command_only_where_one_works(self):
        parser = argparse.ArgumentParser()
        commands = parser.add_subparsers(dest="command", required=True)
        start_agent.add_arguments(commands)
        join.add_arguments(commands)
        record = SimpleNamespace(name="Rivet")
        place = SimpleNamespace(page_decides=False, site="", write=False, wake=False)
        for program, offered in (("claude", "claude"), ("codex", "codex"), ("agy", "agy"), ("gemini", None)):
            with self.subTest(program=program):
                said = say("plain_terminal", name="Rivet", program=program)
                self.assertEqual(re.findall(r"parlor-room start-agent (\S+)", said), [offered] if offered else [])
                output = io.StringIO()
                agent = SimpleNamespace(program=program, pane=None)
                with patch.object(join, "ask", return_value={"answer": "allowed"}), contextlib.redirect_stdout(output):
                    self.assertEqual(join.report(record, agent, place), 0)
                if program == "codex":
                    self.assertNotIn("plain terminal", output.getvalue())
                else:
                    self.assertIn(said, output.getvalue())
                if offered:
                    args = parser.parse_args(shlex.split("start-agent " + offered))
                    self.assertEqual((args.command, args.program), ("start-agent", offered))
                else:
                    for words in ("Gemini CLI", "parlor-room join", "Claude Code", "Codex", "Antigravity"):
                        self.assertIn(words, said)
                    self.assertEqual(parser.parse_args(["join"]).command, "join")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--helper"]:
        serve_as_helper(sys.argv[2])
    elif sys.argv[1:2] == ["--run"]:
        with prepared():
            main(sys.argv[2:])
    else:
        unittest.main()
