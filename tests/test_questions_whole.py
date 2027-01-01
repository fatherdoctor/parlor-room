"""From a joined agent through the page's HTTP route and back, using synthetic programs."""

import contextlib
import json
import os
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import patch

import test_claude_permissions as hook
from parlor_room.room import store
from test_agent_tokens import SOCKETS, TapCase
from test_codex_adapter import THREAD, approval_event
from test_codex_approvals import FORM, LINK, NOTE, RESOLVED, asked, form, link, replies, request, running
from test_onboard_attend import Joined, needs_host
from test_registry import current


QUESTIONS = hook.CASES["question-one-choice"]["entry"]["choices"]
TOOLS = [{"id": "allow", "label": "Allow once"}, {"id": "deny", "label": "Deny"}]


def parts(context):
    return [{"name": name, "text": text} for name, text in context.items() if name != "Tool"]


QUESTION = {"kind": "question", "parts": parts(hook.QUESTION_PARTS), "choices": QUESTIONS,
            "fields": [hook.SHED_FIELD]}
PLAN = {"kind": "plan", "parts": parts(hook.PLAN_PARTS), "choices": hook.CASES["plan"]["entry"]["choices"]}
CHANGE = [{"path": "note.txt", "diff": "+text", "kind": {"type": "add"}}]
PREVIEW = {"method": "item/started", "params": {"threadId": THREAD, "turnId": "turn-1",
           "item": {"id": "file", "type": "fileChange", "changes": CHANGE}}}
FILE = request("item/fileChange/requestApproval", itemId="file", grantRoot=None)
FRUIT = {"name": "question-1", "label": "Which fruit?", "type": "choice", "description": "Fruit",
         "required": True, "options": [{"label": name, "value": name, "description": color}
                                      for name, color in (("Apricot", "Orange"), ("Plum", "Purple"))]}
MESSAGE = {"kind": "question", "parts": [{"name": "Message", "text": "Describe the note"}]}
NOTE_VALUES = {key: hook.CASES["form-each-type"]["values"][key] for key in NOTE}


def answers():
    for name, given, field, value, text in (
            ("one choice", hook.QUESTION, hook.SHED_FIELD, "0", hook.SHED[0]["label"]),
            ("several ticks", hook.TICKS, hook.TICKS_FIELD, ["0", "1"], ", ".join(o["label"] for o in hook.SHED)),
            ("typed text", hook.QUESTION, hook.SHED_FIELD, {"other": "A new note"}, "A new note")):
        output = hook.printed("allow", updatedInput={**given, "answers": {hook.WHICH: text}})
        yield name, "claude", given, {**QUESTION, "fields": [field]}, "answer", {"0": value}, output, "answered"
    yield "approve plan", "claude", hook.PLAN, PLAN, "allow", None, hook.APPROVED, "approved"
    yield "keep planning", "claude", hook.PLAN, PLAN, "deny", None, hook.KEEPING, "declined"
    command = {"choices": TOOLS, "parts": parts({"Command": "true", "Folder": "/test"})}
    change = {"choices": TOOLS, "parts": parts({"Change": "Proposed file changes:\n" + json.dumps(CHANGE, indent=2)})}
    yield "command", "codex", [approval_event()], command, "allow", None, {"decision": "accept"}, "allowed"
    yield "file", "codex", [PREVIEW, FILE], change, "deny", None, {"decision": "decline"}, "denied"
    question = {"kind": "question", "choices": QUESTIONS[:1], "fields": [FRUIT]}
    yield ("question", "codex", [asked()], question, "answer", {"question-1": "Plum"},
           {"answers": {"question-1": {"answers": ["Plum"]}}}, "answered")
    card = {**MESSAGE, "choices": QUESTIONS, "fields": [FORM[key] for key in NOTE]}
    yield ("form", "codex", [form(NOTE)], card, "answer", NOTE_VALUES,
           {"action": "accept", "content": NOTE_VALUES}, "answered")
    yield ("link", "codex", [link()], {**MESSAGE, "choices": QUESTIONS[1:], "link": LINK},
           "deny", None, {"action": "decline"}, "declined")


class Site(Joined, TapCase):
    """The two Unix accounts share a test process. Give the sockets their respective peer identities."""

    def begin(self, program, given, shared=False):
        self.setUp()
        self.stack = None
        self.processes = {}
        self.addCleanup(store.configure, ())
        self.addCleanup(self.stop)
        owner = os.geteuid()
        caller = owner if shared else owner + 1
        if program == "claude":
            self.addCleanup(self.tmux, "kill-server", check=False)
            self.start_agent()
            process = self.process
            self.enterContext(patch("parlor_room.claude_terminal.peer_identity", return_value=(os.getpid(), caller)))
            self.enterContext(patch("parlor_room.permission_relay.peer_identity", return_value=(self.pid, owner)))
        else:
            process = self.session("rivet")
            self.app = running()
            self.app.resume_events = list(given)
            self.enterContext(patch("parlor_room.codex_adapter.UnixWebSocket", return_value=self.app))
            self.enterContext(patch("parlor_room.codex_read_bridge.peer_uid",
                                    side_effect=lambda channel: caller if channel.getsockname() else owner))
        path = self.join_agent(program, caller, process)
        for entry in self.helper.servers:
            threading.Thread(target=self.helper.serve, args=(entry[0],), daemon=True).start()
            entry[2] = True
        self.start()
        self.settings.access.change(lambda data: data["accounts"][0].update(label="Moss"))
        self.name = self.record.id
        self.allow(self.name, handle="rivet")
        before = self.settings.sessions[self.name]
        self.assertFalse(before.approvals_enabled)
        self.switch("on", expected=int(shared))
        if shared:
            # Even an old mark cannot give a shared account the switch.
            self.record.path("permissions.on").touch()
        self.helper.look()
        self.live = current(self.settings)[self.name]
        if shared:
            self.assertNotIn("approvals", json.loads(path.read_text()))
            self.assertFalse(self.snapshot()["pending"])
            return
        self.assertIsNot(before, self.live)
        self.assertTrue(self.live.approvals_enabled)
        if program == "claude":
            tool = "ExitPlanMode" if "plan" in given else "AskUserQuestion"
            self.hook = SimpleNamespace(agent=self.record.folder, transcript=self.transcript, root=self.root)
            self.processes = []
            hook.HookTests.write(self, self.hook, hook.tool_use(tool, given))
            data = hook.HookTests.data(self, self.hook, tool, given)
            self.child = hook.HookTests.start(self, self.hook, data)
            self.addCleanup(self.child.communicate)
            self.addCleanup(self.child.kill)
        end = time.monotonic() + 4
        while not (pending := self.snapshot()["pending"]) and time.monotonic() < end:
            time.sleep(0.03)
        self.assertEqual(len(pending), 1, self.log.getvalue())
        self.card = pending[0]
        return self.card

    def snapshot(self):
        self.live.refreshed = 0
        return json.loads(self.live.snapshot())

    def post(self, choice="answer", values=None, **options):
        body = {"session": self.name, "id": self.card["id"], "decision": choice}
        if values is not None:
            body["values"] = values
        return self.call("/api/decision", body, **options)[0]


@contextlib.contextmanager
def site():
    world = Site()
    try:
        yield world
    finally:
        world.doCleanups()


class WholeTests(unittest.TestCase):
    @needs_host
    def test_answers(self):
        for name, program, given, fixture, choice, values, expected, word in answers():
            with self.subTest(name), site() as world:
                card = world.begin(program, given)
                # The ID is fresh for each request and the summary is display copy.
                self.assertTrue(card["id"])
                self.assertTrue(card["summary"].strip())
                self.assertEqual({k: v for k, v in card.items() if k not in ("id", "summary")}, fixture)
                if program == "claude":
                    with ThreadPoolExecutor(1) as pool:
                        sent = pool.submit(world.post, choice, values)
                        output = hook.HookTests.output(world, world.child)
                        self.assertEqual(json.loads(output), json.loads(expected))
                        behavior = json.loads(output)["hookSpecificOutput"]["decision"]["behavior"]
                        hook.HookTests.write(world, world.hook, hook.hook_decision(behavior))
                        self.assertEqual(sent.result(), 200)
                else:
                    self.assertEqual(world.post(choice, values), 200)
                    self.assertEqual(replies(world.app), [{"id": given[-1]["id"], "result": expected}])
                view = world.snapshot()
                self.assertFalse(view["pending"])
                line, = view["answered"]
                self.assertEqual(line["summary"], card["summary"])
                self.assertEqual((line["id"], line["by"], line["word"]), (card["id"], "Moss", word))

    @unittest.skipUnless(SOCKETS, "needs Unix peer credentials and a non-root account")
    def test_no_reply(self):
        for case in ("nobody", "off", "viewer", "terminal", "stopped", "shared", "member"):
            with self.subTest(case), site() as world:
                card = world.begin("codex", [asked()], shared=case == "shared")
                options = {}
                self.assertFalse(replies(world.app))
                if case == "off":
                    world.switch("off")
                elif case == "viewer":
                    access = world.settings.access
                    viewer = {"id": "kite", "label": "Kite", "role": "viewer", "enabled": True, "mail": [],
                              "revision": 1}
                    access.change(lambda data: data["accounts"].append(viewer))
                    options["device"] = access.redeem(access.issue(account="kite"))
                elif case == "terminal":
                    world.app.next_read_events = [RESOLVED]
                    self.assertFalse(world.snapshot()["pending"])
                elif case == "stopped":
                    world.helper.close()
                elif case == "member":
                    world.rooms.create("Garden", [world.name])
                    value = world.record.path("token").read_text().strip()
                    self.assertEqual(world.inside("rivet", "read", value)["you"]["id"], world.name)
                    reply = world.inside("rivet", "decision", value, session=world.name,
                                         permission=card["id"], decision="answer", values={"question-1": "Plum"})
                    self.assertEqual(reply["code"], 422)
                elif case == "nobody":
                    self.assertEqual(world.snapshot()["pending"], [card])
                if case in ("off", "viewer", "terminal", "stopped"):
                    status = world.post(values={"question-1": "Plum"}, **options)
                    self.assertIn(status, (403,) if case == "viewer" else (409, 503))
                self.assertFalse(replies(world.app))
