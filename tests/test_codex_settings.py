"""Model changes on an existing Codex connection."""

import unittest
from pathlib import Path

from parlor_room.codex_adapter import CodexAdapter
from parlor_room.codex_read_bridge import CodexBridgeAdapter, HealthCodexAdapter
from parlor_room.windows_codex import PipeCodexAdapter, WindowsCodexAdapter


UPDATE = "thread/settings/update"


class Socket:
    def __init__(self):
        self.calls = []
        self.status = "idle"
        self.model = "a"
        self.pages = {None: {"data": [{"id": "a"}, {"id": "b", "displayName": "Second"}]}}
        self.turns = []
        self.reject = self.lost = self.began = None
        self.notices = []

    def send(self, message):
        method = message["method"]
        if method == "initialized":
            return
        params = message["params"]
        self.calls.append((method, params))
        self.reply = {"id": message["id"]}
        if method == self.reject:
            self.reply["error"] = {"code": -32601}
            return
        if method == "thread/read":
            result = {"thread": {"id": "t", "model": self.model, "status": {"type": self.status}}}
        elif method == "model/list":
            result = self.pages[params.get("cursor")]
        elif method in ("thread/items/list", "thread/turns/list"):
            result = {"data": self.turns if method == "thread/turns/list" else []}
        elif method in ("initialize", "thread/queue/add", UPDATE):
            result = {}
        else:
            raise AssertionError(method)
        self.reply["result"] = result

    def receive(self, deadline):
        if self.calls[-1][0] == self.lost:
            raise TimeoutError
        if self.calls[-1][0] == self.began:
            self.began = None
            self.status = "active"
            self.notices = [{"id": 9, "method": "item/commandExecution/requestApproval",
                             "params": {"threadId": "t", "turnId": "new", "itemId": "i", "command": "ls", "cwd": "/"}},
                            {"method": "turn/started", "params": {"threadId": "t", "turn": {"id": "new"}}}]
            if self.calls[-1][0] == "model/list":  # Its own connection hears nothing of the conversation.
                return self.reply
        if self.notices:
            return self.notices.pop()
        return self.reply

    def close(self):
        pass

    def writes(self, method):
        return [params for name, params in self.calls if name == method]


class SettingsTests(unittest.TestCase):
    def adapter(self, cls=CodexAdapter, send=True):
        self.ws = Socket()
        adapter = cls.__new__(cls)
        CodexAdapter.__init__(adapter, Path("fixture.sock").resolve(), "t", allow_send=send)
        adapter._open = lambda: self.ws
        self.addCleanup(adapter.close)
        return adapter

    def offer(self, adapter):
        return adapter.snapshot()["setting_offers"]["model"]

    def test_cache_and_reconnect(self):
        adapter = self.adapter()
        first = self.offer(adapter)
        self.assertEqual(first, self.offer(adapter))
        self.assertEqual(len(self.ws.writes("model/list")), 1)
        adapter.close()
        self.assertNotEqual(self.offer(adapter)["id"], first["id"])
        self.assertEqual(len(self.ws.writes("model/list")), 2)

    def test_only_listed_choices(self):
        adapter = self.adapter()
        self.ws.pages[None] = {"data": [None, {}, {"id": "a", "hidden": True}, {"id": "x" * 121}, {"id": "b"}, {"id": "b"},
                                        {"id": "bad\nid"}]}
        self.assertEqual(self.offer(adapter)["choices"], [{"id": "b", "label": "b", "full_access": False}])
        self.ws.model = None
        self.assertNotIn("setting_offers", adapter.snapshot())

    def test_old_server(self):
        adapter = self.adapter()
        self.ws.reject = "model/list"
        for _ in range(2):
            view = adapter.snapshot()
            self.assertNotIn("setting_offers", view)
            self.assertEqual((view["status"], view["send"]), ("Connected", True))
        self.assertEqual(len(self.ws.writes("model/list")), 1)

    def test_a_working_agent_is_not_asked_for_the_list(self):
        adapter = self.adapter()
        self.ws.status = "active"
        self.assertNotIn("setting_offers", adapter.snapshot())
        self.assertFalse(self.ws.writes("model/list"))
        self.ws.status = "idle"
        first = self.offer(adapter)
        self.ws.status = "active"
        self.assertEqual(self.offer(adapter), first)

    def test_a_change_in_the_terminal_retires_the_offer(self):
        adapter = self.adapter()
        token = self.offer(adapter)["id"]
        self.ws.model = "b"
        self.assertEqual(adapter.change_setting("model", token, "a"), "gone")
        self.assertFalse(self.ws.writes(UPDATE))
        self.assertNotEqual(self.offer(adapter)["id"], token)

    def test_a_list_that_does_not_come(self):
        adapter = self.adapter()
        self.ws.status = "active"
        generation = adapter.snapshot()["generation"]
        self.ws.status, self.ws.lost = "idle", "model/list"
        for _ in range(3):
            view = adapter.snapshot()
            self.assertNotIn("setting_offers", view)
            self.assertEqual((view["status"], view["send"], view["generation"]), ("Connected", True, generation))
        self.assertEqual(len(self.ws.writes("model/list")), 1)
        adapter.send("typed while the agent worked", generation)
        self.assertEqual(len(self.ws.writes("thread/queue/add")), 1)
        self.ws.lost = None
        adapter._models_after = 0
        self.assertTrue(self.offer(adapter))

    def test_a_press_whose_list_does_not_come(self):
        adapter = self.adapter()
        view = adapter.snapshot()
        self.ws.lost = "model/list"
        self.assertEqual(adapter.change_setting("model", view["setting_offers"]["model"]["id"], "b"), "refused")
        self.assertEqual(adapter.snapshot()["generation"], view["generation"])
        self.assertFalse(self.ws.writes(UPDATE))

    def test_an_approval_that_comes_during_the_list(self):
        adapter = self.adapter()
        adapter.allow_approvals = True
        self.ws.began = "model/list"
        self.assertEqual(len(adapter.snapshot()["pending"]), 1)

    def test_an_approval_that_overtakes_the_status(self):
        adapter = self.adapter()
        adapter.allow_approvals = True
        adapter.snapshot()
        self.ws.began = "thread/read"
        self.assertEqual(len(adapter.snapshot()["pending"]), 1)

    def test_a_press_while_the_agent_waits_costs_no_approval(self):
        adapter = self.adapter()
        adapter.allow_approvals = True
        token = self.offer(adapter)["id"]
        self.ws.began = "thread/read"
        self.ws.lost = "model/list"
        self.assertEqual(adapter.change_setting("model", token, "b"), "busy")
        self.assertEqual(len(adapter.snapshot()["pending"]), 1)

    def test_a_thread_that_is_gone_after_the_list(self):
        adapter = self.adapter()
        self.ws.lost = "model/list"
        self.ws.close = lambda: setattr(self.ws, "status", "notLoaded")
        view = adapter.snapshot()
        self.assertEqual((view["status"], view["send"]), ("Codex unavailable", False))

    def test_no_update(self):
        for case, expected in (
                ("field", "refused"), ("old", "gone"), ("removed", "gone"), ("invented", "refused"),
                ("active", "busy"), ("turn", "busy"), ("unreadable", "refused"),
                ("odd turns", "refused"), ("odd turn", "refused"), ("began", "busy"), ("late", "refused"), ("pending", "busy"), ("disabled", "refused"),
                (HealthCodexAdapter, "refused"), (WindowsCodexAdapter, "refused")):
            with self.subTest(case=case):
                adapter = self.adapter(case if isinstance(case, type) else CodexAdapter, case != "disabled")
                view = CodexAdapter.snapshot(adapter)
                if case == "disabled" or isinstance(case, type):
                    self.assertNotIn("setting_offers", view)
                    self.assertFalse(self.ws.writes("model/list"))
                    token = "0" * 32
                else:
                    token = view["setting_offers"]["model"]["id"]
                if case == "removed":
                    self.ws.pages[None]["data"].pop()
                if case == "active":
                    self.ws.status = "active"
                if case == "turn":
                    self.ws.turns = [{"id": "running", "status": "inProgress"}]
                if case == "odd turns":
                    self.ws.turns = None
                if case == "odd turn":
                    self.ws.turns = [{}]
                if case == "began":
                    self.ws.began = "thread/turns/list"
                if case == "unreadable":
                    self.ws.lost = "thread/turns/list"
                if case == "pending":
                    adapter._pending["one"] = (1, "item", "turn", "Approve")
                word = adapter.change_setting("permission_mode" if case == "field" else "model",
                                              "old" if case == "old" else token,
                                              "missing" if case == "invented" else "b",
                                              **({"deadline": 0} if case == "late" else {}))
                self.assertEqual(word, expected)
                self.assertFalse(self.ws.writes(UPDATE))
                if case == "removed":
                    self.assertNotEqual(self.offer(adapter)["id"], token)
        for cls in (CodexBridgeAdapter, PipeCodexAdapter):
            self.assertFalse(cls.supports_settings)

    def test_one_update(self):
        for outcome in ("sent", "refused", "uncertain"):
            with self.subTest(outcome=outcome):
                adapter = self.adapter()
                token = self.offer(adapter)["id"]
                if outcome == "refused":
                    self.ws.reject = UPDATE
                if outcome == "uncertain":
                    self.ws.lost = UPDATE
                self.assertEqual(adapter.change_setting("model", token, "b"), outcome)
                self.assertEqual(adapter.change_setting("model", token, "b"), "gone")
                self.assertEqual(len(self.ws.writes("model/list")), 2)
                self.assertEqual(self.ws.writes(UPDATE), [{"threadId": "t", "model": "b"}])
