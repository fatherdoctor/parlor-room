"""Turn subscriptions and one-time replies on a synthetic app-server connection."""

import unittest

from parlor_room.codex_adapter import CodexAdapter
from parlor_room.snapshot import DecisionRefused
from test_codex_adapter import MOCK_SOCKET, THREAD, ScriptedWebSocket, approval_event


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
