"""Changes of the model and the permissions on an existing Codex connection."""

import unittest
from pathlib import Path

from parlor_room.codex_adapter import CodexAdapter, is_wider
from parlor_room.codex_read_bridge import CodexBridgeAdapter, HealthCodexAdapter
from parlor_room.windows_codex import PipeCodexAdapter, WindowsCodexAdapter


UPDATE = "thread/settings/update"
# In a change of a setting: the read of the thread after the list, which is the last look before the write.
AFTER_LIST = "thread/read after the list"
LISTS = ("model/list", "permissionProfile/list")


def report(profile, thread="t"):
    return {"method": "thread/settings/updated", "params": {"threadId": thread, "threadSettings": {
        "activePermissionProfile": profile and {"id": profile, "extends": None}}}}


class Socket:
    def __init__(self):
        self.calls = []
        self.status = "idle"
        self.model = "a"
        self.profiles = []
        self.sent = []
        self.pages = {None: {"data": [{"id": "a"}, {"id": "b", "displayName": "Second"}]}}
        self.reject = self.lost = self.began = self.asks = self.reports = self.unread = None
        self.notices = []

    def send(self, message):
        self.sent.append(message)
        method = message["method"]
        if method == "initialized":
            return
        params = message["params"]
        self.calls.append((method, params))
        self.reply = {"id": message["id"]}
        if method == self.reject:
            self.reply["error"] = {"code": -32601}
            return
        if method in ("thread/read", "thread/resume"):
            result = {"thread": {"id": "t", "model": self.model, "cwd": "/demo", "status": {"type": self.status}}}
        elif method == "model/list":
            result = self.pages[params.get("cursor")]
        elif method == "permissionProfile/list":
            result = {"data": self.profiles}
        elif method in ("initialize", "thread/unsubscribe", "thread/queue/add", "turn/start", UPDATE):
            result = {}
        else:
            raise AssertionError(method)  # Also each read of the turns or the items of the thread.
        self.reply["result"] = result

    def last(self):
        """The last call, as the name that `reports`, `unread`, `began` and `asks` use for it."""
        names = [name for name, _ in self.calls[-2:]]
        return AFTER_LIST if len(names) == 2 and names[0] in LISTS and names[1] == "thread/read" else names[-1]

    def receive(self, deadline):
        if self.reports and self.last() == self.reports[0]:  # A report of the permissions before the reply.
            _, profile = self.reports
            self.reports = None
            return report(profile)
        if self.unread and self.last() == self.unread[0]:  # A report behind the reply, for the next read.
            self.notices.append(report(self.unread[1]))
            self.unread = None
            return self.reply
        if self.calls[-1][0] == self.lost:
            raise TimeoutError
        if self.last() == self.began:
            self.began = None
            self.status = "active"
            self.notices = [{"id": 9, "method": "item/commandExecution/requestApproval",
                             "params": {"threadId": "t", "turnId": "new", "itemId": "i", "command": "ls", "cwd": "/"}},
                            {"method": "turn/started", "params": {"threadId": "t", "turn": {"id": "new"}}}]
        if self.last() == self.asks:  # An approval request alone, with no other sign of a turn.
            self.asks = None
            return {"id": 9, "method": "item/fileChange/requestApproval",
                    "params": {"threadId": "t", "turnId": "new", "itemId": "i"}}
        # The lists have a connection of their own, which hears nothing of the conversation.
        if self.notices and self.calls[-1][0] not in ("initialize", "model/list", "permissionProfile/list"):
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
        self.assertEqual(len(self.ws.writes("turn/start")), 1)
        self.ws.lost = None
        adapter._listed_after.clear()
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

    def test_a_waiting_approval_blocks_a_change_until_a_live_event_ends_it(self):
        adapter = self.adapter()
        adapter.allow_approvals = True
        token = self.offer(adapter)["id"]
        self.ws.began = "thread/read"
        self.assertEqual(len(adapter.snapshot()["pending"]), 1)
        self.ws.status = "idle"
        self.assertEqual(adapter.snapshot()["pending"], [], "no turn runs that could take the answer")
        self.assertEqual(adapter.change_setting("model", token, "b"), "busy")
        self.assertFalse(self.ws.writes(UPDATE))
        self.ws.notices = [{"method": "serverRequest/resolved", "params": {"threadId": "t", "requestId": 9}}]
        self.assertEqual(adapter.change_setting("model", token, "b"), "sent")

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
                ("began", "busy"), ("late", "refused"), ("pending", "busy"), ("disabled", "refused"),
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
                if case == "turn":  # The thread still says idle, and a live event names the turn that runs.
                    self.ws.notices = [{"method": "turn/started",
                                        "params": {"threadId": "t", "turn": {"id": "running"}}}]
                if case == "began":
                    self.ws.began = AFTER_LIST
                if case == "unreadable":
                    self.ws.lost = "thread/read"
                if case == "pending":
                    adapter._pending["one"] = (1, "item", "turn", "Approve")
                word = adapter.change_setting("effort" if case == "field" else "model",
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


READ, WORK, FULL, OWN = ":read-only", ":workspace", ":danger-full-access", "own"


class PermissionTests(unittest.TestCase):
    def adapter(self):
        adapter = SettingsTests.adapter(self)
        self.ws.profiles = [{"id": name, "description": None, "allowed": True} for name in (READ, WORK, FULL, OWN)]
        return adapter

    def report(self, adapter, profile, thread="t"):
        adapter._event(report(profile, thread))

    def permissions(self, adapter):
        return adapter.snapshot()["setting_offers"]["permission_mode"]

    def test_the_list(self):
        adapter = self.adapter()
        self.ws.profiles += [None, {"id": "x"}, {"id": "no", "allowed": False}, {"id": "bad\nid", "allowed": True},
                             {"id": OWN, "allowed": True}, {"id": "mine", "description": "Mine.", "allowed": True}]
        self.assertEqual([(row["id"], row["label"], row["full_access"], row.get("description"))
                          for row in self.permissions(adapter)["choices"]], [
            (READ, "Read only", False, "The agent can read files."),
            (WORK, "Workspace", False, "The agent can also change the files of its workspace."),
            (FULL, "Full access", True, "The agent can reach every file and the network."),
            (OWN, OWN, True, None), ("mine", "mine", True, "Mine.")])
        self.assertEqual(self.ws.writes("permissionProfile/list"), [{"limit": 100, "cwd": "/demo"}])
        warnings = [row.get("warning") for row in self.permissions(adapter)["choices"]]
        self.assertEqual(warnings[:2], [None, None])
        self.assertIn("reach every file", warnings[2])
        self.assertIn("not known", warnings[3])
        for text in warnings[2:]:
            self.assertIn("approval setting stays", text)
            self.assertLessEqual(len(text), 120, "the page leaves out a longer one")

    def test_an_older_server_has_no_list_of_permissions(self):
        adapter = self.adapter()
        self.ws.reject = "permissionProfile/list"
        for _ in range(2):
            self.assertEqual(list(adapter.snapshot()["setting_offers"]), ["model"])
        self.assertEqual(len(self.ws.writes("permissionProfile/list")), 1)

    def test_a_report_that_nobody_read_yet(self):
        """Another client made the permissions narrower, and that report waits behind the last reply before the write."""
        for confirmed in (False, True):
            with self.subTest(confirmed=confirmed):
                adapter = self.adapter()
                adapter.snapshot()
                self.report(adapter, FULL)
                offer = self.permissions(adapter)
                self.assertFalse(offer["choices"][1]["wider"])
                self.ws.unread = (AFTER_LIST, READ)
                self.assertEqual(adapter.change_setting("permission_mode", offer["id"], WORK, confirmed=confirmed),
                                 "sent" if confirmed else "refused")
                self.assertIsNone(self.ws.unread)
                self.assertEqual(self.ws.notices, [] if confirmed else [report(READ)])
                self.assertEqual(self.ws.writes(UPDATE), [{"threadId": "t", "permissions": WORK}] if confirmed else [])

    def test_each_change_needs_the_confirmation(self):
        for now, wider in ((None, {READ, WORK, FULL, OWN}), (READ, {WORK, FULL, OWN}), (WORK, {FULL, OWN}),
                           (FULL, {OWN}), (OWN, {READ, WORK, FULL})):
            for choice in (READ, WORK, FULL, OWN):
                for confirmed in (False, 1, True):
                    with self.subTest(now=now, choice=choice, confirmed=confirmed):
                        adapter = self.adapter()
                        adapter.snapshot()
                        self.report(adapter, now)
                        offer = self.permissions(adapter)
                        self.assertEqual(adapter.snapshot().get("context", {}).get("permission_mode"), now)
                        self.assertEqual({row["id"] for row in offer["choices"] if row["wider"]}, wider)
                        allowed = confirmed is True
                        self.assertEqual(adapter.change_setting("permission_mode", offer["id"], choice, confirmed=confirmed),
                                         "sent" if allowed else "refused")
                        self.assertEqual(self.ws.writes(UPDATE), [{"threadId": "t", "permissions": choice}] if allowed else [])

    def test_a_change_ends_what_was_known(self):
        for lost, reject, old in ((None, None, None), (UPDATE, None, None), (None, None, FULL), (UPDATE, None, FULL),
                                  (None, UPDATE, FULL)):
            with self.subTest(lost=lost, reject=reject, old=old):
                adapter = self.adapter()
                adapter.snapshot()
                self.report(adapter, FULL)
                token = self.permissions(adapter)["id"]
                self.ws.lost, self.ws.reject = lost, reject
                self.ws.reports = old and (UPDATE, old)  # From before the change, read while the change waits.
                self.assertEqual(adapter.change_setting("permission_mode", token, READ, confirmed=True),
                                 "refused" if reject else "uncertain" if lost else "sent")
                self.assertIsNone(self.ws.reports)
                self.ws.lost = self.ws.reject = None
                offer = self.permissions(adapter)
                self.assertTrue(all(row["wider"] for row in offer["choices"]))
                self.assertEqual(adapter.change_setting("permission_mode", offer["id"], WORK), "refused")
                self.assertEqual(len(self.ws.writes(UPDATE)), 1)
                self.report(adapter, READ)
                self.assertFalse(self.permissions(adapter)["choices"][0]["wider"], "a new report counts again")

    def test_the_page_sees_the_permissions_that_decide(self):
        for status in ("active", "idle"):
            for before, after in ((READ, FULL), (FULL, None), (None, READ)):
                with self.subTest(status=status, before=before, after=after):
                    adapter = self.adapter()
                    adapter.snapshot()
                    self.report(adapter, before)
                    self.ws.reports = ("thread/read", after)  # A live report, in front of the status of this look.
                    self.ws.status = status
                    view = adapter.snapshot()
                    self.assertIsNone(self.ws.reports)
                    self.assertEqual(view["context"].get("permission_mode"), after)
                    self.assertEqual([row["wider"] for row in view["setting_offers"]["permission_mode"]["choices"]],
                                     [is_wider(name, after) for name in (READ, WORK, FULL, OWN)])

    def test_a_reported_change_retires_the_offer(self):
        adapter = self.adapter()
        adapter.snapshot()
        self.report(adapter, FULL)
        token = self.permissions(adapter)["id"]
        self.report(adapter, READ, thread="other")
        self.assertEqual(self.permissions(adapter)["id"], token)
        self.report(adapter, READ)
        self.assertEqual(adapter.change_setting("permission_mode", token, WORK, confirmed=True), "gone")
        self.assertFalse(self.ws.writes(UPDATE))

    def test_a_change_there_and_back_retires_the_offer(self):
        for before, between in ((None, READ), (READ, FULL)):
            with self.subTest(before=before, between=between):
                adapter = self.adapter()
                adapter.snapshot()
                self.report(adapter, before)
                token = self.permissions(adapter)["id"]
                self.ws.notices = [report(before), report(between)]  # The last one comes first.
                self.assertEqual(adapter.change_setting("permission_mode", token, FULL, confirmed=True), "gone")
                self.assertEqual(self.ws.notices, [])
                self.assertFalse(self.ws.writes(UPDATE))

    def test_the_same_checks_as_for_the_model(self):
        for case, word, updates in (("active", "busy", 0), ("began", "busy", 0), ("not allowed", "gone", 0),
                                    ("invented", "refused", 0), ("late", "refused", 0), ("rejected", "refused", 1),
                                    ("lost", "uncertain", 1), ("sent", "sent", 1)):
            with self.subTest(case=case):
                adapter = self.adapter()
                token = self.permissions(adapter)["id"]
                if case == "active":
                    self.ws.status = "active"
                if case == "began":
                    self.ws.began = AFTER_LIST
                if case == "not allowed":
                    self.ws.profiles[1]["allowed"] = False
                if case == "rejected":
                    self.ws.reject = UPDATE
                if case == "lost":
                    self.ws.lost = UPDATE
                self.assertEqual(adapter.change_setting(
                    "permission_mode", token, "missing" if case == "invented" else WORK,
                    deadline=0 if case == "late" else float("inf"), confirmed=True), word)
                self.assertEqual(len(self.ws.writes(UPDATE)), updates)
                if updates:  # A second press.
                    self.assertEqual(adapter.change_setting("permission_mode", token, WORK, confirmed=True), "gone")
                    self.assertEqual(len(self.ws.writes(UPDATE)), 1)

    def test_the_permissions_of_a_lost_connection_are_not_known(self):
        for lose in ("close", "_drop"):
            with self.subTest(lose=lose):
                adapter = self.adapter()
                adapter.snapshot()
                self.report(adapter, FULL)
                getattr(adapter, lose)()
                self.assertTrue(all(row["wider"] for row in self.permissions(adapter)["choices"]))
                self.assertNotIn("permission_mode", adapter.snapshot()["context"])

    def test_an_approval_request_stops_the_change(self):
        for approvals in (False, True):
            for asks, word, updates in (("thread/read", "busy", 0), (AFTER_LIST, "busy", 0), (UPDATE, "sent", 1)):
                with self.subTest(approvals=approvals, asks=asks):
                    adapter = self.adapter()
                    adapter.allow_approvals = approvals
                    token = self.permissions(adapter)["id"]
                    self.ws.asks = asks
                    self.assertEqual(adapter.change_setting("permission_mode", token, WORK, confirmed=True), word)
                    self.assertIsNone(self.ws.asks)
                    self.assertEqual(len(self.ws.writes(UPDATE)), updates)
                    self.assertFalse([row for row in self.ws.sent if "method" not in row], "an answer")

    def test_the_terminal_keeps_its_approval_requests(self):
        """Changing a setting never joins or answers. A later snapshot joins only for approvals."""
        for approvals in (False, True):
            for began in ("thread/read", "permissionProfile/list", AFTER_LIST, UPDATE):
                with self.subTest(approvals=approvals, began=began):
                    adapter = self.adapter()
                    adapter.allow_approvals = approvals
                    token = self.permissions(adapter)["id"]
                    self.ws.began = began
                    adapter.change_setting("permission_mode", token, WORK, confirmed=True)
                    self.assertFalse(self.ws.writes("thread/resume"))
                    adapter.snapshot()
                    self.assertIsNone(self.ws.began)
                    self.assertEqual(len(self.ws.writes("thread/resume")), int(approvals))
                    self.assertFalse([row for row in self.ws.sent if "method" not in row], "an answer")
                    adapter.close()
