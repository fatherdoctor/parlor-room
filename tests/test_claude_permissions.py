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
# The cards of the two tools that are not a tool permission, as `tests/fixtures/questions.json` shapes them.
CASES = json.loads((Path(__file__).parent / "fixtures" / "questions.json").read_text(encoding="utf-8"))
# The start of a text that has the shape of a key. The whole text is made at run time and never written out.
KEY_LIKE = "ghp_"
WHICH = "Which note comes first?"
SHED = [{"label": "The one about the shed", "description": "Two lines about the shed"},
        {"label": "The one about the gate"}]
QUESTION = {"questions": [{"question": WHICH, "options": SHED}]}
TICKS = {"questions": [{"question": WHICH, "options": SHED, "multiSelect": True}]}
FOUR = {"questions": [{"question": f"Which of the four is number {number}?", "options": [{"label": f"N{number}"}]}
                      for number in range(4)]}
PLAN = {"plan": "Write the note, then check it."}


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
ASKED = printed("allow", updatedInput={**QUESTION, "answers": {WHICH: "The one about the shed"}})
DECLINED = printed("deny", message="A user declined to answer this question on the page of Parlor Room.")
# What an approved plan grants, written out and not taken from the hook: the session goes back to the mode that asks
# before each change, the plan goes back as it came, and no rule is added.
APPROVED = printed("allow", updatedInput=PLAN,
                   updatedPermissions=[{"type": "setMode", "mode": "default", "destination": "session"}])
KEEPING = printed("deny", message="A user chose to keep planning on the page of Parlor Room. Go on planning.")
# The parts of the context of each of the two tools, with the folder of the test. The plan card says beside the plan
# that Claude asks before each change afterwards, written out and not taken from the hook.
QUESTION_PARTS = {"Tool": "AskUserQuestion", "Question": WHICH, "Folder": "/srv/workshop"}
PLAN_PARTS = {"Tool": "ExitPlanMode", "Plan": PLAN["plan"], "Afterwards": "Claude asks before each change.",
              "Folder": "/srv/workshop"}
SHED_FIELD = {"name": "0", "label": WHICH, "type": "choice", "required": True,
              "options": [{"value": "0", "label": "The one about the shed",
                           "description": "Two lines about the shed"},
                          {"value": "1", "label": "The one about the gate"}],
              "other": True}
TICKS_FIELD = {"name": "0", "label": WHICH, "type": "choices", "required": True,
               "options": SHED_FIELD["options"]}  # Beside ticks there is no "Something else": the page reads a list.
FOUR_FIELDS = [{"name": str(number), "label": f"Which of the four is number {number}?", "type": "choice",
                # The value of an option is its place in the options of its own question, and every one of these
                # questions offers one option: the place is "0" for each of them.
                "required": True, "options": [{"value": "0", "label": f"N{number}"}], "other": True}
               for number in range(4)]
FOUR_PARTS = {"Tool": "AskUserQuestion", "Question": "Which of the four is number 0?",
              "Question 2": "Which of the four is number 1?", "Question 3": "Which of the four is number 2?",
              "Question 4": "Which of the four is number 3?", "Folder": "/srv/workshop"}


@unittest.skipUnless(hasattr(socket, "SO_PEERCRED") and os.geteuid(), "requires Linux and an unprivileged account")
class HookTests(unittest.TestCase):
    setUp = relay_tests.RelayTests.setUp
    config = relay_tests.RelayTests.config
    gate_of = relay_tests.RelayTests.gate_of
    attach = relay_tests.RelayTests.attach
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
        cases = {name: {"tool_name": name} for name in ("Agent", "mcp__x__y", "bash", "")}
        cases.update({
            "a question that is no shape": {"tool_name": "AskUserQuestion",
                                            "tool_input": {"questions": [{"question": WHICH}]}},
            "a plan that is no shape": {"tool_name": "ExitPlanMode", "tool_input": {"plan": "Write it",
                                                                                   "mode": "default"}},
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
            "too long": ("Bash", {"command": "echo start\n" + "x" * (48 * 1024)}, "Command", "echo start\n", "[shortened: 2"),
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
        command = "  echo  two  blanks  \n" * 60 + "\t" + "y" * 47000
        given = {"command": command, "run_in_background": False, "timeout": 5000}
        with self.world() as world:
            self.start(world, self.data(world, given=given))
            entry = self.entry(world)
            self.assertNotIn("cut", entry)
            self.assertEqual(entry["choices"], permissions.CHOICES)
            self.assertEqual(list(entry["context"].items()), [
                ("Tool", "Bash"), ("Command", command), ("Time limit in milliseconds", "5000"),
                ("Folder", "/srv/workshop")])

    def test_a_second_large_tool_request_leaves_the_first_in_place(self):
        with relay_tests.RelayTests.world(self, "claude") as world:
            for request, result in (("first", None), ("second", "full")):
                parts = {"Tool": "Bash", "Command": request + "x" * 40000}
                message = permissions.opening(request, parts, False, 60)
                world.provider.say(**message)
                self.assertEqual(world.provider.hear("opened", "rejected").get("reason"), result)
                if result is None:
                    first, = self.listed(world)
                    self.assertEqual(first["context"], parts)
                self.assertEqual(self.listed(world), [first])

    def test_each_card_of_the_two_tools_comes_out_of_the_hook_input(self):
        """The card of each of the two tools, in the shape of `tests/fixtures/questions.json`: the buttons of its kind,
        one field per question named by its place, the value of an option as its place in the list, and every question
        required, for Claude Code takes a half answer. The plan card also says what follows the plan, and in the parts
        of the order the card draws them in."""
        asked, planned = CASES["question-one-choice"]["entry"]["choices"], CASES["plan"]["entry"]["choices"]
        cases = {
            "one question": ("AskUserQuestion", QUESTION,
                             {"context": QUESTION_PARTS, "kind": "question", "choices": asked,
                              "fields": [SHED_FIELD]}),
            "many ticks": ("AskUserQuestion", TICKS,
                           {"context": QUESTION_PARTS, "kind": "question", "choices": asked,
                            "fields": [TICKS_FIELD]}),
            "four questions": ("AskUserQuestion", FOUR,
                               {"context": FOUR_PARTS, "kind": "question", "choices": asked,
                                "fields": FOUR_FIELDS}),
            "a question with its header": (
                "AskUserQuestion", {"questions": [{"question": WHICH, "header": "Notes", "options": SHED}]},
                {"context": QUESTION_PARTS, "kind": "question", "choices": asked,
                 "fields": [{**SHED_FIELD, "description": "Notes"}]}),
            "a plan": ("ExitPlanMode", PLAN, {"context": PLAN_PARTS, "kind": "plan", "choices": planned}),
            "a plan with its file": (
                "ExitPlanMode", {**PLAN, "planFilePath": "/srv/plans/note.md"},
                {"context": {"Tool": "ExitPlanMode", "Plan": PLAN["plan"], "Plan file": "/srv/plans/note.md",
                             "Afterwards": PLAN_PARTS["Afterwards"], "Folder": "/srv/workshop"},
                 "kind": "plan", "choices": planned}),
            "a plan that is too long": ("ExitPlanMode", {"plan": PLAN["plan"] + "y" * 30000}, "cut"),
        }
        for name, (tool, given, expected) in cases.items():
            with self.subTest(name), self.world() as world:
                self.start(world, self.data(world, tool, given))
                entry = self.entry(world)
                if expected == "cut":  # A plan that is too long is shortened, and then only "Keep planning" stays.
                    self.assertEqual((entry["cut"], entry["kind"], entry["choices"]),
                                     (True, "plan", CASES["cut-plan"]["entry"]["choices"]))
                    self.assertIn("[shortened:", entry["context"]["Plan"])
                    continue
                self.assertEqual({key: value for key, value in entry.items() if key != "id"}, expected)
                # The order of the parts is the order of the card: the page draws the first under the summary and the
                # rest by their own name, so the plan comes first and what follows it comes after.
                self.assertEqual(list(entry["context"]), list(expected["context"]))

    def test_each_answer_prints_its_decision(self):
        def said(tool, given, behavior, answers=None):
            """The rows of the transcript after the hook answered: the call with the answer, and what was decided."""
            return [tool_use(tool, {**given, "answers": answers} if answers else given), hook_decision(behavior)]

        cases = {
            "a question": ("AskUserQuestion", QUESTION, "answer", {"0": "0"}, ASKED,
                           said("AskUserQuestion", QUESTION, "allow", {WHICH: "The one about the shed"})),
            "typed words": ("AskUserQuestion", QUESTION, "answer", {"0": {"other": "Something of my own"}},
                            printed("allow", updatedInput={**QUESTION, "answers": {WHICH: "Something of my own"}}),
                            said("AskUserQuestion", QUESTION, "allow", {WHICH: "Something of my own"})),
            "two ticks": ("AskUserQuestion", TICKS, "answer", {"0": ["0", "1"]},
                          printed("allow", updatedInput={**TICKS, "answers": {
                              WHICH: "The one about the shed, The one about the gate"}}),
                          said("AskUserQuestion", TICKS, "allow",
                               {WHICH: "The one about the shed, The one about the gate"})),
            "declined": ("AskUserQuestion", QUESTION, "deny", None, DECLINED,
                         said("AskUserQuestion", QUESTION, "deny")),
            "a plan": ("ExitPlanMode", PLAN, "allow", None, APPROVED, said("ExitPlanMode", PLAN, "allow")),
            "keep planning": ("ExitPlanMode", PLAN, "deny", None, KEEPING, said("ExitPlanMode", PLAN, "deny")),
        }
        for name, (tool, given, choice, values, line, rows) in cases.items():
            with self.subTest(name), self.world() as world, ThreadPoolExecutor(1) as pool:
                process = self.start(world, self.data(world, tool, given))
                entry = self.entry(world)
                extra = {} if values is None else {"values": values}
                word = pool.submit(self.answer, world, entry["id"], choice, **extra)
                self.assertEqual(self.output(process), line)
                self.write(world, *rows)
                self.assertEqual(word.result(WAIT), "applied")

    def test_a_question_is_never_allowed_with_one_question_unanswered(self):
        """The lock of the hook itself: `updatedInput` of a question always carries an answer to every one of its
        questions, for it would close the menu with none. The relay refuses a short answer at the door
        (`permission_relay.py:548`), so no row of the page can reach this lock, and it is tried here."""
        gate = {"question": "And the gate?", "options": SHED}
        two = {"questions": [{"question": WHICH, "options": SHED}, gate]}
        fields = [SHED_FIELD, {**SHED_FIELD, "name": "1", "label": gate["question"]}]
        cases = {
            "one of two answered": ({"0": "0"}, None),
            "an answer that is no option": ({"0": "no", "1": "1"}, None),
            "ticks with nothing ticked": ({"0": [], "1": "1"}, None),
            "typed words that are blank": ({"0": {"other": " "}, "1": "1"}, None),
            "both answered": ({"0": "1", "1": "0"},
                              {"behavior": "allow", "updatedInput": {**two, "answers": {
                                  WHICH: "The one about the gate", gate["question"]: "The one about the shed"}}}),
        }
        for name, (values, expected) in cases.items():
            with self.subTest(name):
                self.assertEqual(permissions.decision_of("AskUserQuestion", "answer", two, values, fields), expected)

    def test_what_prints_nothing_for_the_two_tools(self):
        """Every one of these leaves the terminal asking: no answer and no print, and a card that was opened is gone by
        the end. `first` runs before the hook starts, `before` are the rows of the transcript before it, `after` comes
        once the card is on the page."""
        asked = {"tool_name": "AskUserQuestion", "tool_input": QUESTION}
        one = [{"question": WHICH, "options": SHED}]
        value = KEY_LIKE + "x" * 40

        def question(**more):
            return {"tool_name": "AskUserQuestion", "tool_input": {"questions": [{**one[0], **more}]}}

        cases = {
            "no questions at all": {"changes": {"tool_name": "AskUserQuestion", "tool_input": {"questions": []}}},
            "an unknown field": {"changes": question(hint="Where")},
            "a header that is no text": {"changes": question(header=1)},
            "an unknown field beside `questions`": {"changes": {"tool_name": "AskUserQuestion",
                                                                "tool_input": {**QUESTION, "header": "Where"}}},
            "an unknown field of an option": {"changes": question(options=[{"label": SHED[0]["label"],
                                                                            "hint": "Where"}])},
            "a `multiSelect` that is no true or false": {"changes": question(multiSelect="yes")},
            "two questions of one text": {"changes": {"tool_name": "AskUserQuestion", "tool_input": {
                "questions": one * 2}}},
            "an option without a label": {"changes": question(options=[*SHED, {"description": "and one more"}])},
            "a masked text": {"changes": question(question=f"use {value}")},
            "a masked header": {"changes": question(header=value)},
            "a masked label": {"changes": question(options=[*SHED, {"label": f"use {value}"}])},
            "a masked description": {"changes": question(options=[{**SHED[0], "description": f"use {value}"}])},
            "a description with a hidden character": {"changes": question(options=[
                {**SHED[0], "description": "one\u202etwo"}])},
            "a question that is too long": {"changes": question(question="x" * 5000)},
            "a helper agent": {"changes": {**asked, "agent_id": "a1"}},
            "the switch off": {"changes": asked, "first": lambda world: (world.agent / "permissions.on").unlink()},
            "the terminal first": {"changes": asked, "before": [tool_use("AskUserQuestion", QUESTION)],
                                   "after": lambda world, entry: self.write(world, tool_result("user_temporary"))},
            "the terminal first with a default filled in": {
                "changes": asked,
                "before": [tool_use("AskUserQuestion", {"questions": [{**one[0], "multiSelect": False}]})],
                "after": lambda world, entry: self.write(world, tool_result("user_temporary"))},
            "a timeout": {"changes": {"tool_name": "ExitPlanMode", "tool_input": PLAN}, "lifetime": 1.8},
        }
        for name, case in cases.items():
            with self.subTest(name), self.world() as world:
                if "first" in case:
                    case["first"](world)
                self.write(world, *case.get("before", []))
                given, lifetime = case["changes"], case.get("lifetime")
                if lifetime is None:
                    process = self.start(world, self.data(world, **given))
                    if "after" in case:
                        case["after"](world, self.entry(world))
                    self.assertEqual(self.output(process), "")
                else:  # The hook ends by itself while the page says nothing.
                    with patch.object(permissions, "LIFETIME", lifetime):
                        out = io.StringIO()
                        permissions.hook(str(world.agent),
                                         io.BytesIO(json.dumps(self.data(world, **given)).encode()), out)
                    self.assertEqual(out.getvalue(), "")
                    self.until(lambda: list(self.closed(world).values()) == ["expired"], "the request did not end")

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
        self.assertEqual(hooks, [{"matcher": "Bash|Write|Edit|WebFetch|WebSearch|AskUserQuestion|ExitPlanMode",
                                  "hooks": [{"type": "command", "command": command, "timeout": 600}]}])
        self.assertEqual(shlex.split(command), [sys.executable, "-I", SCRIPT, "--hook", str(self.folder)])
        self.assertEqual((settings.stat().st_mode & 0o777, mark.stat().st_mode & 0o777), (0o600, 0o600))
        self.assertIn("are on", self.command("status")[1])
        self.person.reset_mock()
        for _ in range(2):
            self.assertEqual(self.command("off", "moss")[0], 0)
        self.assertEqual((mark.exists(), settings.exists(), self.person.called), (False, True, False))

    def test_a_session_that_was_switched_on_before_keeps_the_old_file(self):
        settings, mark = self.folder / "permissions.json", self.folder / "permissions.on"
        self.assertEqual(self.command("on", "moss")[0], 0)
        put(settings, {"hooks": {"PermissionRequest": [{"matcher": "Bash|Write|Edit|WebFetch|WebSearch",
                                                        "hooks": [{"type": "command", "command": "true"}]}]}})
        status, said = self.command("status", "moss")
        self.assertEqual((status, "are on" in said), (0, False))
        self.assertIn("parlor-room permissions on Moss", said)  # The name of the agent, as `note` gives it.
        self.assertIn("start the session again", said)
        self.assertTrue(mark.exists())  # Nothing breaks until the session starts again with the new file.
        self.assertEqual(self.command("on", "moss")[0], 0)
        hooks = json.loads(settings.read_text())["hooks"]["PermissionRequest"]
        self.assertEqual(hooks[0]["matcher"], "Bash|Write|Edit|WebFetch|WebSearch|AskUserQuestion|ExitPlanMode")
        self.assertIn("are on", self.command("status")[1])

    def test_a_settings_file_with_no_hook_of_this_kind_says_on_once_more(self):
        """A `hooks` that is no object, or one that holds no `PermissionRequest`, has no hook of this kind, so `status`
        says what it says of a file of an older day instead of dying on it. The switch stays on: the session keeps
        asking in its terminal."""
        settings, mark = self.folder / "permissions.json", self.folder / "permissions.on"
        self.assertEqual(self.command("on", "moss")[0], 0)
        cases = {"no hooks at all": {"hooks": None}, "hooks that are a list": {"hooks": []},
                 "hooks that are a word": {"hooks": "Bash"}, "no PermissionRequest at all": {"hooks": {}}}
        for name, file in cases.items():
            with self.subTest(name):
                put(settings, file)
                status, said = self.command("status", "moss")
                self.assertEqual((status, "Questions and plans are not in the settings file" in said), (0, True))
                self.assertIn("parlor-room permissions on Moss", said)
        self.assertTrue(mark.exists())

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
            "another program": (lambda: self.note("gemini"), "Claude Code, Codex or Antigravity CLI"),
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
