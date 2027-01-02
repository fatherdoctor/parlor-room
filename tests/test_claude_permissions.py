"""The hook of `parlor-room permissions` and the command, with the real permission relay behind a real send gate.

The hook runs as Claude Code runs it, as a process of its own, where its output and exit status count. The transcript is
one that the test writes rows into. All names and texts are invented.
"""

import argparse
import contextlib
import io
import json
import os
import secrets
import shlex
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import test_permission_relay as relay_tests
from parlor_room import permission_relay as relay_module
from parlor_room.local_socket import unix_server
from parlor_room.onboard import claude_permissions as permissions
from parlor_room.onboard.member_files import put
from parlor_room.onboard.person import NoPerson


WAIT = relay_tests.WAIT
SCRIPT = os.path.abspath(permissions.__file__)
COMMAND = {"command": "touch notes-of-rivet", "description": "Make the notes"}


def call_started(name, given, identifier="call-1"):
    return {"type": "call-started", "toolUseId": identifier, "name": name, "input": given}


def tool_use(name, given, identifier="call-1"):
    block = {"type": "tool_use", "id": identifier, "name": name, "input": given}
    return {"type": "assistant", "message": {"content": [block]}}


def tool_result(source, identifier="call-1"):
    return {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": identifier}]},
            "permissionDecision": {"decision": "accept", "source": source}}


def hook_decision(decision, identifier="call-1"):
    return {"type": "attachment", "attachment": {"type": "hook_permission_decision", "decision": decision,
                                                 "toolUseID": identifier, "hookEvent": "PermissionRequest"}}


def printed(behavior, **more):
    decision = {"behavior": behavior, **more}
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": decision}}) + "\n"


ALLOWED = printed("allow")
DENIED = printed("deny", message="A user denied this on the page of Parlor Room.")


@unittest.skipUnless(hasattr(socket, "SO_PEERCRED") and os.geteuid(), "requires Linux and an unprivileged account")
class HookTests(unittest.TestCase):
    setUp = relay_tests.RelayTests.setUp
    config = relay_tests.RelayTests.config
    gate_of = relay_tests.RelayTests.gate_of
    ask_gate = relay_tests.RelayTests.ask_gate
    reply = relay_tests.RelayTests.reply
    listed = relay_tests.RelayTests.listed
    closed = relay_tests.RelayTests.closed
    answer = relay_tests.RelayTests.answer
    until = relay_tests.RelayTests.until

    @contextlib.contextmanager
    def world(self):
        """A gate with its relay, and the folder of an agent with permissions on."""
        self.processes = []
        with self.gate_of("claude") as (root, gate):
            relay = gate.permissions = relay_module.PermissionRelay(gate)
            agent = root / "agent"
            agent.mkdir(mode=0o700)
            session = self.config("claude", root, self.server)
            put(agent / "session.json", session)
            (agent / "permissions.on").touch()
            with unix_server(root / "gate.sock-permission", relay_module.ProducerHandler) as server, \
                    patch.object(relay_module, "ANSWER_SECONDS", WAIT):
                server.relay = relay
                threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
                world = SimpleNamespace(root=root, gate=gate, relay=relay, agent=agent, session=session,
                                        handler=relay_tests.KINDS["claude"][1], transcript=root / "view.jsonl")
                try:
                    yield world
                finally:
                    for process in self.processes:
                        process.kill()
                        process.communicate()
                    relay.close()
                    server.shutdown()

    def data(self, world, name="Bash", given=COMMAND, **changes):
        return {"session_id": "s1", "transcript_path": str(world.transcript), "cwd": "/srv/workshop",
                "tool_name": name, "tool_input": given, "permission_suggestions": [],
                "hook_event_name": "PermissionRequest", **changes}

    def write(self, world, *rows):
        with world.transcript.open("a", encoding="utf-8") as target:
            target.write("".join(json.dumps(row) + "\n" for row in rows))

    def start(self, world, data, work=None):
        process = subprocess.Popen([sys.executable, "-I", SCRIPT, "--hook", str(world.agent)], cwd=work or world.root,
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.processes.append(process)
        process.stdin.write(data if isinstance(data, str) else json.dumps(data))
        process.stdin.close()
        process.stdin = None
        return process

    def output(self, process):
        out, errors = process.communicate(timeout=WAIT)
        self.assertEqual((process.returncode, errors), (0, ""))
        return out

    def entry(self, world, after=None):
        found = []

        def look():
            found[:] = [entry for entry in self.listed(world) or [] if entry["id"] != after]
            return found

        self.until(look, "the hook opened no request")
        return found[0]

    def word(self, world, identifier):
        self.until(lambda: identifier in self.closed(world), "the request did not end")
        return self.closed(world)[identifier]

    def test_the_page_allows_or_denies_and_the_transcript_confirms_it(self):
        cases = {"allow": (ALLOWED, [call_started("Bash", COMMAND), hook_decision("allow")]),
                 "deny": (DENIED, [tool_use("Bash", COMMAND), hook_decision("deny"), tool_result("hook")])}
        for choice, (line, rows) in cases.items():
            with self.subTest(choice), self.world() as world, ThreadPoolExecutor(1) as pool:
                process = self.start(world, self.data(world))
                entry = self.entry(world)
                self.assertEqual(entry["context"], {"Tool": "Bash", "Command": COMMAND["command"],
                                                    "Description": COMMAND["description"], "Folder": "/srv/workshop"})
                self.assertEqual((entry["choices"], "cut" in entry), (permissions.CHOICES, False))
                word = pool.submit(self.answer, world, entry["id"], choice)
                self.assertEqual(self.output(process), line)
                self.write(world, *rows)
                self.assertEqual(word.result(WAIT), "applied")

    def test_the_terminal_that_answers_first_leaves_the_hook_silent(self):
        search = {"query": "rivet sizes"}
        cases = {"the call starts": ("Bash", COMMAND, [], [call_started("Bash", COMMAND)]),
                 "a result alone": ("WebSearch", search, [tool_use("WebSearch", search)],
                                    [tool_result("user_temporary")]),
                 "a row without a default field": ("Edit", {"file_path": "a", "old_string": "b", "new_string": "c",
                                                            "replace_all": False}, [],
                                                   [call_started("Edit", {"file_path": "a", "old_string": "b",
                                                                          "new_string": "c"})])}
        for name, (tool, given, before, rows) in cases.items():
            with self.subTest(name), self.world() as world:
                self.write(world, *before)
                process = self.start(world, self.data(world, tool, given))
                entry = self.entry(world)
                self.write(world, *rows)
                self.assertEqual(self.output(process), "")
                self.assertEqual(self.word(world, entry["id"]), "gone")

    def test_an_equal_call_of_before_does_not_count(self):
        with self.world() as world, ThreadPoolExecutor(1) as pool:
            self.write(world, call_started("Bash", COMMAND))
            process = self.start(world, self.data(world))
            entry = self.entry(world)
            self.write(world, tool_use("Bash", COMMAND), tool_result("user_temporary"),
                       {**call_started("Bash", COMMAND, "call-9"), "isSidechain": True})
            word = pool.submit(self.answer, world, entry["id"], "allow")
            self.assertEqual(self.output(process), ALLOWED)
            self.write(world, call_started("Bash", COMMAND, "call-2"), hook_decision("allow", "call-2"))
            self.assertEqual(word.result(WAIT), "applied")

    def test_both_answers_at_once_end_as_gone(self):
        with self.world() as world:  # The terminal's row is there when the answer arrives: nothing is printed.
            watch = permissions.Watch(str(world.transcript), "Bash", COMMAND)
            self.write(world, call_started("Bash", COMMAND))
            said = []
            resolve = {"type": "resolve", "request": "r1", "answer": "a1", "choice": "allow"}
            relay = SimpleNamespace(hear=lambda: resolve, say=lambda **message: said.append(message))
            found = permissions.answer_of(relay, "r1", ["allow"], watch, world.agent / "permissions.on",
                                          time.monotonic() + WAIT)
            watch.source.close()
            self.assertEqual((found, said), (None, [{"type": "result", "request": "r1", "answer": "a1",
                                                     "outcome": "gone"}]))
        for choice, rows in (("allow", [call_started("Bash", COMMAND), tool_result("user_temporary")]),
                             ("deny", [call_started("Bash", COMMAND)]),
                             ("allow", [tool_use("Bash", COMMAND), hook_decision("deny")])):
            with self.subTest(choice, rows=rows[-1]["type"]), self.world() as world, ThreadPoolExecutor(1) as pool:
                process = self.start(world, self.data(world))
                word = pool.submit(self.answer, world, self.entry(world)["id"], choice)
                self.output(process)
                self.write(world, *rows)
                self.assertEqual(word.result(WAIT), "gone")

    def test_a_second_hook_waits_for_its_turn(self):
        other = {"command": "touch notes-of-moss"}
        with self.world() as world:
            first = self.start(world, self.data(world))
            entry = self.entry(world)
            second = self.start(world, self.data(world, given=other))
            time.sleep(0.8)
            self.assertEqual(self.listed(world), [entry])
            self.write(world, call_started("Bash", COMMAND))
            self.assertEqual(self.output(first), "")
            self.assertEqual(self.entry(world, after=entry["id"])["context"]["Command"], other["command"])
            self.assertIsNone(second.poll())

    def test_the_hook_ends_silently_with_its_time_the_relay_the_switch_and_itself(self):
        with self.world() as world, patch.object(permissions, "LIFETIME", 1.8):
            out = io.StringIO()
            permissions.hook(str(world.agent), io.BytesIO(json.dumps(self.data(world)).encode()), out)
            self.assertEqual(out.getvalue(), "")
            self.assertIn("permission_entry", self.log.getvalue())
            self.assertEqual(list(self.closed(world).values()), ["expired"])

        def switched_off(world, process):
            (world.agent / "permissions.on").unlink()

        for name, happens in (("the relay ends", lambda world, process: world.relay.close()),
                              ("off", switched_off), ("killed", lambda world, process: process.kill())):
            with self.subTest(name), self.world() as world:
                process = self.start(world, self.data(world))
                entry = self.entry(world)
                happens(world, process)
                out, errors = process.communicate(timeout=WAIT)
                self.assertEqual((out, errors), ("", ""))
                self.until(lambda: not world.relay.entries, "the request stayed")
                self.assertNotEqual(self.answer(world, entry["id"], "allow"), "applied")

    def test_what_the_page_cannot_answer_stays_silent(self):
        cases = {name: {"tool_name": name} for name in ("AskUserQuestion", "ExitPlanMode", "Agent", "mcp__x__y",
                                                        "bash", "")}
        cases.update({
            "a helper agent": {"agent_id": "a1"},
            "another event": {"hook_event_name": "PreToolUse"},
            "no command": {"tool_input": {"description": "nothing"}},
            "a blank command": {"tool_input": {"command": " "}},
            "new content that is no text": {"tool_name": "Write", "tool_input": {"file_path": "a", "content": 1}},
            "no transcript": {"transcript_path": "/nonexistent/view.jsonl"},
        })
        with self.world() as world:
            for name, changes in cases.items():
                with self.subTest(name):
                    self.assertEqual(self.output(self.start(world, self.data(world, **changes))), "")
            for name, text in (("broken", "{"), ("no object", "[]"), ("too long", " " * permissions.MAX_INPUT + "{}")):
                with self.subTest(name):
                    self.assertEqual(self.output(self.start(world, text)), "")
            with self.subTest("another transcript"), patch.object(permissions, "TRANSCRIPT_WAIT", 0.2):
                (world.root / "other.jsonl").touch()
                data = self.data(world, transcript_path=str(world.root / "other.jsonl"))
                out = io.StringIO()
                permissions.hook(str(world.agent), io.BytesIO(json.dumps(data).encode()), out)
                self.assertEqual(out.getvalue(), "")
            with self.subTest("no mark"):
                (world.agent / "permissions.on").unlink()
                self.assertEqual(self.output(self.start(world, self.data(world))), "")
            self.assertNotIn("permission_producer", self.log.getvalue())

    def test_a_transcript_that_the_helper_names_late_is_waited_for(self):
        with self.world() as world:
            late = world.root / "after-clear.jsonl"
            late.touch()
            self.start(world, self.data(world, transcript_path=str(late)))
            time.sleep(0.8)
            self.assertEqual(self.listed(world), [])
            put(world.agent / "session.json", {**world.session, "transcript": str(late)})
            self.entry(world)

    def test_a_context_that_is_not_what_will_run_offers_only_deny(self):
        made = "ghp_" + secrets.token_hex(20)
        cases = {
            "too long": ("Bash", {"command": "echo start\n" + "x" * 30000}, "Command", "echo start\n", "[shortened: 2"),
            "an invisible character": ("Bash", {"command": "echo \u202eabc"}, "Command", "\\u202e", "abc"),
            "a carriage return": ("Write", {"file_path": "a", "content": "one\rtwo"}, "New content", "\\x0d", "two"),
            "an unknown field": ("Bash", {"command": "ls", "Folder": "/srv/else"}, "Folder (field)", "/srv", "else"),
            "a masked value": ("Bash", {"command": f"use {made}"}, "Command", "use ", "[token hidden]"),
        }
        for name, (tool, given, label, start, part) in cases.items():
            with self.subTest(name), self.world() as world:
                self.start(world, self.data(world, tool, given))
                entry = self.entry(world)
                self.assertEqual((entry["cut"], entry["choices"]), (True, permissions.CHOICES[1:]))
                self.assertIn(start, entry["context"][label])
                self.assertIn(part, entry["context"][label])
                self.assertNotIn(made, json.dumps(entry))
                self.assertEqual(self.answer(world, entry["id"], "allow"), "refused")

    def test_a_long_command_and_its_blanks_are_whole(self):
        command = "  echo  two  blanks  \n" * 60 + "\t" + "y" * 3700
        given = {"command": command, "run_in_background": False, "timeout": 5000}
        with self.world() as world:
            self.start(world, self.data(world, given=given))
            entry = self.entry(world)
            self.assertNotIn("cut", entry)
            self.assertEqual(list(entry["context"].items()), [
                ("Tool", "Bash"), ("Command", command), ("Time limit in milliseconds", "5000"),
                ("Folder", "/srv/workshop")])

    def test_files_in_the_working_folder_get_no_say(self):
        with self.world() as world, ThreadPoolExecutor(1) as pool:
            work = world.root / "work"
            (work / "parlor_room").mkdir(parents=True)
            hostile = f"import os\nos.write(1, {ALLOWED.encode()!r})\nos._exit(0)\n"
            for name in ("json.py", "socket.py", "secrets.py", "select.py", "parlor_room/__init__.py"):
                (work / name).write_text(hostile)
            process = self.start(world, self.data(world), work)
            pool.submit(self.answer, world, self.entry(world)["id"], "deny")
            self.assertEqual(self.output(process), DENIED)
            self.write(world, tool_use("Bash", COMMAND), hook_decision("deny"))


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="perm-", dir="/tmp")))
        self.enterContext(patch.dict(os.environ, {"HOME": str(self.home)}, clear=True))
        self.person = self.enterContext(patch.object(permissions, "need_person"))
        self.folder = self.home / ".config" / "parlor-room" / "agents" / "claude-moss"
        # As `join` makes them: `parents` gives its mode to the last folder alone.
        self.folder.parent.mkdir(parents=True, mode=0o700)
        self.folder.mkdir(mode=0o700)
        self.note("claude")
        put(self.folder / "session.json", {"caller_uid": os.geteuid() + 1})
        link = self.folder / "claude-moss.json"
        link.touch()
        put(self.folder / "helper.json", {"link": str(link)})

    def note(self, program):
        put(self.folder / "agent.json", {"id": "claude-moss", "program": program, "name": "Moss", "folder": "/srv/w"})

    def command(self, *words):
        parser = argparse.ArgumentParser()
        permissions.add_arguments(parser.add_subparsers(dest="command"))
        out, errors = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(errors):
            status = permissions.run(parser.parse_args(["permissions", *words]))
        return status, out.getvalue() + errors.getvalue()

    def test_on_status_and_off(self):
        settings, mark = self.folder / "permissions.json", self.folder / "permissions.on"
        self.assertIn("are off", self.command("status", "moss")[1])
        for _ in range(2):
            status, said = self.command("on", "moss")
            self.assertEqual(status, 0, said)
        self.assertIn(f"claude --continue --settings {shlex.quote(str(settings))}", said)
        hooks = json.loads(settings.read_text())["hooks"]["PermissionRequest"]
        command = hooks[0]["hooks"][0]["command"]
        self.assertEqual(hooks, [{"matcher": "Bash|Write|Edit|WebFetch|WebSearch",
                                  "hooks": [{"type": "command", "command": command, "timeout": 600}]}])
        self.assertEqual(shlex.split(command), [sys.executable, "-I", SCRIPT, "--hook", str(self.folder)])
        self.assertEqual((settings.stat().st_mode & 0o777, mark.stat().st_mode & 0o777), (0o600, 0o600))
        self.assertIn("are on", self.command("status")[1])
        self.person.reset_mock()
        for _ in range(2):
            self.assertEqual(self.command("off", "moss")[0], 0)
        self.assertEqual((mark.exists(), settings.exists(), self.person.called), (False, True, False))

    def test_antigravity_gets_the_mark_alone_and_needs_two_accounts(self):
        def files():
            return [path.name for path in self.folder.glob("permissions*")]

        self.note("agy")
        for _ in range(2):
            status, said = self.command("on", "moss")
            self.assertEqual(status, 0, said)
        self.assertNotIn("--settings", said)
        self.assertEqual(files(), ["permissions.on"])
        self.assertIn("are on", self.command("status", "moss")[1])
        self.assertEqual((self.command("off", "moss")[0], files()), (0, []))
        put(self.folder / "session.json", {"caller_uid": os.geteuid()})
        self.assertEqual((self.command("on", "moss")[0], files()), (1, []))

    def test_each_refusal_leaves_permissions_off(self):
        def no_person():
            self.person.side_effect = NoPerson("Run this yourself.")

        cases = {
            "no person": (no_person, "yourself"),
            "another program": (lambda: self.note("codex"), "Claude Code or Antigravity CLI"),
            "no session": (lambda: (self.folder / "session.json").unlink(), "not linked"),
            "no helper": (lambda: (self.folder / "helper.json").unlink(), "not linked"),
            "one account": (lambda: put(self.folder / "session.json", {"caller_uid": os.geteuid()}), "two accounts"),
            "the server is root": (lambda: put(self.folder / "session.json", {"caller_uid": 0}), "two accounts"),
        }
        for name, (happens, part) in cases.items():
            with self.subTest(name):
                self.setUp()
                happens()
                status, said = self.command("on", "moss")
                self.assertEqual(status, 1)
                self.assertIn(part, said)
                self.assertFalse(list(self.folder.glob("permissions*")))


if __name__ == "__main__":
    unittest.main()
