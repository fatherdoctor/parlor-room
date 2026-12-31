"""Turn subscriptions and one-time replies on a synthetic app-server connection."""

import json
import unittest
from pathlib import Path

from parlor_room.codex_adapter import CodexAdapter
from parlor_room.messages import MessageError
from parlor_room.questions import entry_problem
from parlor_room.snapshot import DecisionRefused
from test_codex_adapter import MOCK_SOCKET, THREAD, ScriptedWebSocket, approval_event

CASES = json.loads((Path(__file__).resolve().parent / "fixtures" / "questions.json").read_text(encoding="utf-8"))
FORM = {field["name"]: field for field in CASES["form-each-type"]["entry"]["fields"]}
LINK = CASES["link"]["entry"]["link"]
HIDDEN = "isSecret"
WAITS = "Respond to the dialog in the terminal."
RESOLVED = {"method": "serverRequest/resolved", "params": {"threadId": THREAD, "requestId": 21}}


def request(method, **params):
    return {"id": 21, "method": method, "params": {"threadId": THREAD, "turnId": "turn-1", **params}}


def asked(*questions, **more):
    """`item/tool/requestUserInput`, by default with one question of two options."""
    options = [{"label": "Apricot", "description": "Orange"}, {"label": "Plum", "description": "Purple"}]
    first = {"id": "question-1", "header": "Fruit", "question": "Which fruit?", "isOther": False, HIDDEN: False,
             "options": options, **more}
    return request("item/tool/requestUserInput", itemId="item-3", isBlocking=True, autoResolutionMs=None,
                   questions=[first, *questions])


def elicited(mode="form", **more):
    return request("mcpServer/elicitation/request", **{
        "serverName": "demo", "mode": mode, "message": "Describe the note", "_meta": None, "environmentId": None, **more})


def form(properties, required=(), **more):
    return elicited(requestedSchema={"type": "object", "properties": properties, "required": list(required)}, **more)


def link(address=LINK["address"]):
    return elicited("url", url=address, elicitationId="ask-1")


def tool_call(**meta):
    return elicited(requestedSchema={"type": "object", "properties": {}}, message="Allow the tool?", _meta={
        "codex_approval_kind": "mcp_tool_call", "persist": ["session"], "tool_name": "paint",
        "tool_params": {"color": "Blue", "coats": 2}, **meta})


TYPED = {"id": "question-2", "header": "Why", "question": "Why that one?", "options": None}
NOTE = {
    "words": {"type": "string", "title": FORM["words"]["label"], "description": FORM["words"]["description"]},
    "lines": {"type": "number", "title": FORM["lines"]["label"], "minimum": 1, "maximum": 10},
    "count": {"type": "integer", "title": FORM["count"]["label"], "minimum": 0, "default": 1},
    "again": {"type": "boolean", "title": FORM["again"]["label"]},
}
COLOR = {"color": {"type": "string", "enum": ["Blue", "Green"]}}


def running():
    socket = ScriptedWebSocket(MOCK_SOCKET)
    socket.settings["activeTurnId"] = "turn-1"
    return socket


def calls(socket, method):
    return [row["params"] for row in socket.writes if row.get("method") == method]


def replies(socket):
    return [row for row in socket.writes if "result" in row]


class CodexApprovals(unittest.TestCase):
    def connect(self, *sockets, enabled=True):
        adapter = CodexAdapter(MOCK_SOCKET, THREAD, allow_approvals=enabled)
        adapter._open = iter(sockets).__next__
        self.addCleanup(adapter.close)
        return adapter

    def test_only_an_enabled_running_turn_joins(self):
        for enabled, state in ((False, "active"), (True, "notLoaded"), (True, "idle")):
            with self.subTest(enabled=enabled, state=state):
                socket = running()
                socket.status = state
                socket.next_read_events = [approval_event()]
                view = self.connect(socket, enabled=enabled).snapshot()
                self.assertFalse(view["pending"])
                self.assertEqual([row["method"] for row in socket.writes],
                                 ["initialize", "initialized", "thread/read"])

    def test_each_turn_gets_its_own_subscription(self):
        socket = running()
        adapter = self.connect(socket)
        adapter.snapshot()
        adapter.snapshot()
        socket.next_read_events = [{"method": "turn/completed",
                                    "params": {"threadId": THREAD, "turn": {"id": "turn-1"}}}]
        adapter.snapshot()
        self.assertEqual(calls(socket, "thread/unsubscribe"), [{"threadId": THREAD}])
        socket.settings["activeTurnId"] = "turn-2"
        adapter.snapshot()
        socket.next_read_events = [{"method": "thread/closed", "params": {"threadId": THREAD}}]
        adapter.snapshot()
        self.assertEqual(calls(socket, "thread/resume"), [{"threadId": THREAD, "excludeTurns": True}] * 2)
        self.assertEqual(calls(socket, "thread/unsubscribe"), [{"threadId": THREAD}] * 2)
        self.assertFalse(replies(socket))

    def test_a_failed_unsubscribe_does_not_undo_a_confirmed_send(self):
        for outcome in ("refused", "lost"):
            with self.subTest(outcome=outcome):
                socket = running()
                adapter = self.connect(socket)
                adapter.allow_send = True
                generation = adapter.snapshot()["generation"]
                socket.outcomes["thread/unsubscribe"] = outcome
                send = socket.send

                def end_turn(message, socket=socket, send=send):
                    if message.get("method") == "turn/steer":
                        socket.responses.append({"method": "turn/completed",
                                                 "params": {"threadId": THREAD, "turn": {"id": "turn-1"}}})
                    send(message)

                socket.send = end_turn
                self.assertEqual(adapter.send("Sample", generation), "turn")
                self.assertEqual(len(calls(socket, "turn/steer")), 1)
                self.assertEqual(calls(socket, "thread/unsubscribe"), [{"threadId": THREAD}])
                self.assertFalse(calls(socket, "thread/queue/add"))
                self.assertTrue(socket.closed)

    def test_owner_leaves_during_resume(self):
        for state in ("notLoaded", "idle"):
            with self.subTest(state=state):
                socket = running()
                send = socket.send

                def change(message):
                    send(message)
                    if message.get("method") == "thread/resume":
                        socket.status = state

                socket.send = change
                socket.resume_events = [approval_event()]
                view = self.connect(socket).snapshot()
                self.assertFalse(view["pending"])
                self.assertEqual(calls(socket, "thread/unsubscribe"), [{"threadId": THREAD}])
                self.assertFalse(replies(socket))

    def test_requests_answers_and_history(self):
        amend = {"acceptWithExecpolicyAmendment": {"execpolicy_amendment": ["touch"]}}
        command = dict(approval_event(command="touch marker.txt", proposedExecpolicyAmendment=["touch"],
                                      availableDecisions=["accept", amend, "decline"]), id=7)
        change = {"path": "marker.txt", "diff": "+text", "kind": {"type": "add"}}
        item = {"id": "file", "type": "fileChange", "changes": [change]}
        params = {"threadId": THREAD, "turnId": "turn-1"}
        preview = {"method": "item/started", "params": {**params, "item": item}}
        file = {"method": "item/fileChange/requestApproval", "id": 8,
                "params": {**params, "itemId": "file", "grantRoot": None}}
        for events, choice, decision, word in (
                ([command], "allow", "accept", "allowed"),
                ([command], "deny", "decline", "denied"),
                ([preview, file], "accept", "accept", "allowed"),
                ([preview, file], "decline", "decline", "denied")):
            with self.subTest(choice=choice):
                socket = running()
                socket.resume_events = [dict(approval_event("other"), id=10), *events]
                adapter = self.connect(socket)
                card, = adapter.snapshot()["pending"]
                self.assertEqual([choice["id"] for choice in card["choices"]], ["allow", "deny"])
                self.assertTrue(card["summary"])
                self.assertNotIn("cut", card)
                self.assertIn("marker.txt", card["parts"][0]["text"])
                adapter.decide(card["id"], choice, by="Moss")
                self.assertEqual(replies(socket), [{"id": events[-1]["id"], "result": {"decision": decision}}])
                view = adapter.snapshot()
                self.assertFalse(view["pending"])
                line, = view["answered"]
                self.assertEqual((line["word"], line["by"]), (word, "Moss"))
                self.assertTrue(line["short"])
                self.assertIsInstance(line["at"], int)
                for key in ("id", "summary", "parts"):
                    self.assertEqual(line[key], card[key])

    def test_extra_permissions_wait_in_the_terminal(self):
        socket = running()
        socket.resume_events = [dict(approval_event(additionalPermissions={"fileSystem": {"write": ["/other"]}}), id=9)]
        adapter = self.connect(socket)
        view = adapter.snapshot()
        self.assertFalse(view["pending"])
        self.assertEqual(view["status"], "Respond to the dialog in the terminal.", "the words that the page shows")
        socket.next_read_events = [{"method": "serverRequest/resolved", "params": {"threadId": THREAD, "requestId": 9}}]
        self.assertNotEqual(adapter.snapshot()["status"], view["status"])
        self.assertFalse(replies(socket))

    def offered(self, event):
        socket = running()
        socket.resume_events = [event]
        adapter = self.connect(socket)
        view = adapter.snapshot()
        self.assertEqual(view["status"], "Working")
        card, = view["pending"]
        return socket, adapter, card

    def test_a_request_becomes_an_entry(self):
        fruit = {"name": "question-1", "label": "Which fruit?", "type": "choice", "required": True,
                 "description": "Fruit", "options": [
                     {"value": "Apricot", "label": "Apricot", "description": "Orange"},
                     {"value": "Plum", "label": "Plum", "description": "Purple"}]}
        why = {"name": "question-2", "label": "Why that one?", "type": "text", "required": True, "description": "Why"}
        titled = {"color": {"type": "string", "oneOf": [{"const": "blue", "title": "Blue"}]}}
        color = {"name": "color", "label": "color", "type": "choice", "required": True}
        for name, event, choices, expected in (
                ("two questions", asked(TYPED), ["answer"], {"fields": [fruit, why]}),
                ("a typed alternative", asked(isOther=True), ["answer"], {"fields": [{**fruit, "other": True}]}),
                ("a form", form(NOTE), ["answer", "deny"], {"fields": [FORM[key] for key in NOTE]}),
                ("a choice", form(COLOR, ["color"]), ["answer", "deny"], {"fields": [{**color, "options": [
                    {"value": "Blue", "label": "Blue"}, {"value": "Green", "label": "Green"}]}]}),
                ("a choice with titles", form(titled, ["color"]), ["answer", "deny"],
                 {"fields": [{**color, "options": [{"value": "blue", "label": "Blue"}]}]}),
                ("a link", link(), ["deny"], {"link": LINK}),
                ("a tool call", tool_call(), ["allow", "deny"], {"parts": [
                    {"name": "Tool", "text": "paint"}, {"name": "color", "text": "Blue"},
                    {"name": "coats", "text": "2"}]})):
            with self.subTest(name):
                _, _, card = self.offered(event)
                self.assertIsNone(entry_problem(card))
                self.assertEqual([choice["id"] for choice in card["choices"]], choices)
                self.assertEqual({key: card[key] for key in expected}, expected)
                self.assertEqual(card.get("kind"), None if name == "a tool call" else "question")
                if "serverName" in event["params"]:
                    self.assertIn("demo", card["summary"])

    def test_an_answer_becomes_the_reply_of_its_kind(self):
        note = {"words": "One line", "lines": 3.5, "count": 7, "again": True}
        for name, event, decision, values, result, word in (
                ("two questions", asked(TYPED), "answer", {"question-1": "Plum", "question-2": "It is ripe"},
                 {"answers": {"question-1": {"answers": ["Plum"]}, "question-2": {"answers": ["It is ripe"]}}},
                 "answered"),
                ("a typed alternative", asked(isOther=True), "answer", {"question-1": {"other": "Fig"}},
                 {"answers": {"question-1": {"answers": ["Fig"]}}}, "answered"),
                ("a form", form(NOTE), "answer", note, {"action": "accept", "content": note}, "answered"),
                ("a form with nothing filled in", form(NOTE), "answer", None, {"action": "accept", "content": {}},
                 "answered"),
                ("a form, declined", form(NOTE), "deny", None, {"action": "decline"}, "declined"),
                ("a link", link(), "deny", None, {"action": "decline"}, "declined"),
                ("a tool call", tool_call(), "allow", None, {"action": "accept", "content": {}}, "allowed"),
                ("a tool call, denied", tool_call(), "deny", None, {"action": "decline"}, "denied")):
            with self.subTest(name):
                socket, adapter, card = self.offered(event)
                adapter.decide(card["id"], decision, values, by="Moss")
                sent, = replies(socket)
                # As JSON, where a number is no text and a tick is no number.
                self.assertEqual(json.dumps(sent), json.dumps({"id": 21, "result": result}))
                view = adapter.snapshot()
                self.assertFalse(view["pending"])
                line, = view["answered"]
                self.assertEqual((line["word"], line["by"]), (word, "Moss"))
                self.assertTrue(line["parts"] and line["short"])

    def test_a_request_that_is_not_taken_waits_in_the_terminal(self):
        value = "gh" + "p_" + "x" * 40
        text = {"type": "string"}
        for name, event, waits in (
                ("a secret", asked({**TYPED, HIDDEN: True}), True),
                ("a date", form({"day": {**text, "format": "date"}}), True),
                ("a limit that is not checked", form({"words": {**text, "maxLength": 5}}), True),
                ("a form in a form", form({"inner": {"type": "object", "properties": {}}}), True),
                ("13 fields", form({f"field-{index}": text for index in range(13)}), True),
                ("a masked text", form(COLOR, message=f"Use {value}"), True),
                ("a masked argument", tool_call(tool_params={"note": value}), True),
                ("an unknown kind of approval", tool_call(codex_approval_kind="value"), True),
                ("a tool call without its arguments", tool_call(tool_params=None), True),
                ("the words of Codex", form(COLOR, message='Allow the demo MCP server to run tool "paint"?'), True),
                ("a link without https", link("http://notes.example.test/ask-link"), True),
                ("an unknown mode", elicited("value"), True),
                ("more permissions", request("item/permissions/requestApproval", itemId="item-3"), True),
                ("a command with a network grant", dict(approval_event(networkApprovalContext={"host": "other"}), id=21),
                 True),
                ("no turn", form(COLOR, turnId=None), True),
                ("another turn", form(COLOR, turnId="turn-2"), False)):
            with self.subTest(name):
                socket = running()
                socket.resume_events = [event]
                adapter = self.connect(socket)
                view = adapter.snapshot()
                self.assertFalse(view["pending"])
                self.assertEqual(view["status"], WAITS if waits else "Working")
                socket.next_read_events = [RESOLVED]
                view = adapter.snapshot()
                self.assertEqual((view["status"], view["answered"]), ("Working", []))
                self.assertFalse(replies(socket))

    def test_the_wait_shows_beside_a_card_and_ends_with_the_turn_or_the_connection(self):
        over = {"method": "turn/completed", "params": {"threadId": THREAD, "turn": {"id": "turn-1"}}}
        for name, events, outcomes in (("turn", [over], {}), ("connection", [], {"thread/read": "lost"})):
            with self.subTest(name):
                first = running()
                first.resume_events = [approval_event(), elicited("value")]
                adapter = self.connect(first, running())
                view = adapter.snapshot()
                self.assertEqual((len(view["pending"]), view["status"]), (1, WAITS))
                first.next_read_events, first.outcomes = events, outcomes
                for _ in range(2):
                    view = adapter.snapshot()
                    self.assertFalse(view["pending"])
                    self.assertNotEqual(view["status"], WAITS)

    def test_a_wrong_value_leaves_the_request_open(self):
        for name, event, wrong, right in (
                ("an option that is not offered", asked(), {"question-1": "Fig"}, {"question-1": "Plum"}),
                ("a question without an answer", asked(TYPED), {"question-1": "Plum"},
                 {"question-1": "Plum", "question-2": "It is ripe"}),
                ("a number as text", form(NOTE), {"count": "7"}, {"count": 7}),
                ("a number over its limit", form(NOTE), {"lines": 11}, {"lines": 10}),
                ("a field that is not asked", form(COLOR), {"size": "Big"}, {"color": "Blue"})):
            with self.subTest(name):
                socket, adapter, card = self.offered(event)
                with self.assertRaises(MessageError):
                    adapter.decide(card["id"], "answer", wrong)
                self.assertFalse(replies(socket))
                self.assertEqual(adapter.snapshot()["pending"], [card])
                adapter.decide(card["id"], "answer", right)
                self.assertEqual(len(replies(socket)), 1)

    def test_a_choice_that_was_not_offered_sends_nothing(self):
        for name, event, decision in (("no refusal", asked(), "deny"), ("a link", link(), "answer"),
                                      ("a form", form(COLOR), "allow"), ("a tool call", tool_call(), "answer")):
            with self.subTest(name):
                socket, adapter, card = self.offered(event)
                with self.assertRaises(ValueError):
                    adapter.decide(card["id"], decision)
                self.assertFalse(replies(socket))
                self.assertEqual(adapter.snapshot()["pending"], [card])

    def test_a_question_resolved_elsewhere_closes_its_card(self):
        for name, event in (("a question", asked()), ("a form", form(COLOR)), ("a link", link()),
                            ("a tool call", tool_call())):
            with self.subTest(name):
                socket, adapter, card = self.offered(event)
                socket.next_read_events = [RESOLVED]
                view = adapter.snapshot()
                self.assertFalse(view["pending"])
                line, = view["answered"]
                self.assertEqual((line["id"], line["word"]), (card["id"], "terminal"))
                self.assertTrue(line["parts"])
                with self.assertRaises(DecisionRefused):
                    adapter.decide(card["id"], card["choices"][0]["id"])
                self.assertFalse(replies(socket))

    def test_reconnect_replaces_the_request_and_rejects_the_old_card(self):
        first, second = running(), running()
        first.next_read_events = [dict(approval_event(), id=1)]
        second.resume_events = [dict(approval_event(), id=2)]
        adapter = self.connect(first, second)
        old, = adapter.snapshot()["pending"]
        first.outcomes["thread/read"] = "lost"
        self.assertFalse(adapter.snapshot()["pending"])
        new, = adapter.snapshot()["pending"]
        self.assertNotEqual(old["id"], new["id"])
        with self.assertRaises(DecisionRefused) as refused:
            adapter.decide(old["id"], "allow")
        self.assertEqual(refused.exception.word, "closed")
        adapter.decide(new["id"], "deny")
        self.assertEqual(replies(second), [{"id": 2, "result": {"decision": "decline"}}])

    def test_history_discards_the_oldest_lines_at_both_limits(self):
        for size, count, kept in ((10, 21, 20), (15000, 5, 4)):
            with self.subTest(size=size):
                socket = running()
                for i in range(count):
                    params = {"threadId": THREAD, "turnId": "turn-1"}
                    item = {"type": "fileChange", "id": str(i),
                            "changes": [{"path": "marker.txt", "diff": "x" * size}]}
                    socket.resume_events.extend([
                        {"method": "item/started", "params": {**params, "item": item}},
                        {"method": "item/fileChange/requestApproval", "id": i,
                         "params": {**params, "itemId": str(i)}},
                    ])
                adapter = self.connect(socket)
                ids = [card["id"] for card in adapter.snapshot()["pending"]]
                self.assertEqual(len(ids), count)
                for identifier in ids:
                    adapter.decide(identifier, "deny")
                self.assertEqual([line["id"] for line in adapter.snapshot()["answered"]], ids[-kept:])

    def test_failed_reply_is_never_repeated(self):
        first, second = running(), running()
        first.resume_events = [approval_event()]
        send = first.send

        def fail(message):
            send(message)
            if "result" in message:
                raise BrokenPipeError

        first.send = fail
        adapter = self.connect(first, second)
        card, = adapter.snapshot()["pending"]
        for word in ("unsure", "closed"):
            with self.assertRaises(DecisionRefused) as refused:
                adapter.decide(card["id"], "allow", by="Kite")
            self.assertEqual(refused.exception.word, word)
        line, = adapter.snapshot()["answered"]
        self.assertEqual((line["word"], line["by"]), ("unsure", "Kite"))
        self.assertEqual(len(replies(first) + replies(second)), 1)
