"""Host route boundaries and durable grant edits."""

import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from parlor_room.remote import interfaces
from parlor_room.remote.hosts import Hosts
from parlor_room.remote.hub import Hub
from parlor_room.routes import REMOTE_PERMISSIONS
from test_remote_flow import Browser, account, serve, site


CONFIGURED = interfaces.Grant("h000000000001", "Configured", ("claude", "gemini"), 4)


class OwnerRoutes(unittest.TestCase):
    def setUp(self):
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="remote-api-")))
        self.settings = site(root)
        self.owner = self.settings.access.redeem(self.settings.access.issue())
        self.viewer = account(self.settings.access, "viewer")
        self.operator = account(self.settings.access, "operator")
        self.state = root / "hosts.json"
        self.service = SimpleNamespace(hosts=Hosts(str(self.state), (CONFIGURED,)).check(), hub=Hub())

    def attach(self):
        self.settings.remote_service = self.service
        return Browser(self.enterContext(serve(self.settings)))

    def test_disabled_routes_are_absent_and_no_state_is_written(self):
        browser = Browser(self.enterContext(serve(self.settings)))
        for method, path in REMOTE_PERMISSIONS:
            data = {} if method == "POST" else None
            self.assertEqual(browser.call(method, path, self.owner, data)[0], 404)
        self.assertFalse(self.state.exists())

    def test_every_route_requires_owner_and_a_live_cookie(self):
        browser = self.attach()
        for method, path in REMOTE_PERMISSIONS:
            data = {} if method == "POST" else None
            for cookie, expected in ((None, 401), (self.viewer, 403), (self.operator, 403)):
                self.assertEqual(browser.call(method, path, cookie, data)[0], expected, (method, path))
        self.assertFalse(self.state.exists())

    def test_configured_override_and_created_grant_survive_restart(self):
        browser = self.attach()
        rows = browser.call("GET", "/api/hosts", self.owner)[1]["hosts"]
        self.assertEqual([(row["id"], row["trust"]) for row in rows], [(CONFIGURED.id, "never_connected")])
        status, creation = browser.call("POST", "/api/hosts", self.owner,
                                        {"label": "Created", "providers": ["claude"]})
        self.assertEqual(status, 201)
        host = creation["id"]
        data = {"id": CONFIGURED.id, "revision": 1, "label": "Updated", "providers": ["gemini"]}
        self.assertEqual(browser.call("POST", "/api/hosts/update", self.owner, data)[0], 200)
        self.assertEqual(browser.call("POST", "/api/hosts/update", self.owner, data),
                         (409, {"error": "stale_revision"}))
        new_store = Hosts(str(self.state), (CONFIGURED,)).check()
        self.assertEqual(new_store.grant(CONFIGURED.id).label, "Updated")
        self.assertEqual(new_store.revision(CONFIGURED.id), 2)
        self.assertEqual(new_store.grant(host).label, "Created")
        changed = interfaces.Grant(CONFIGURED.id, "External change", ("claude",), 4)
        changed_store = Hosts(str(self.state), (changed,)).check()
        self.assertEqual(changed_store.grant(CONFIGURED.id), changed)
        self.assertEqual(changed_store.revision(CONFIGURED.id), 3)
        removed_store = Hosts(str(self.state), ()).check()
        self.assertIsNone(removed_store.grant(CONFIGURED.id))
        self.assertIsNotNone(removed_store.grant(host))

    def test_preview_and_chat_removal_are_scoped(self):
        browser = self.attach()
        _, added = browser.call("POST", "/api/hosts", self.owner, {"label": "Second", "providers": ["claude"]})
        with self.service.hosts.transaction():
            code = self.service.hosts.issue_code(CONFIGURED.id, "claude", chat="configured-chat")
            key = "a" * 64
            self.service.hosts.redeem({"code": code, "key": key, "provider": "claude", "label": "Private chat"})
        status, preview = browser.call("GET", f"/api/hosts/preview?id={CONFIGURED.id}", self.owner)
        self.assertEqual(status, 200)
        self.assertEqual(preview["counts"], {"chats": 1, "room_members": 0, "open_triggers": 0, "open_commands": 0})
        self.assertFalse(code in str(preview) or key in str(preview), "The preview exposed a fixture credential")
        wrong = {"id": added["id"], "revision": 1, "chat": "configured-chat"}
        self.assertEqual(browser.call("POST", "/api/hosts/chat/remove", self.owner, wrong)[0], 404)
        self.assertIsNotNone(self.service.hosts.binding("configured-chat"))
        good = {**wrong, "id": CONFIGURED.id}
        self.assertEqual(browser.call("POST", "/api/hosts/chat/remove", self.owner, good)[0], 200)
        self.assertIsNone(self.service.hosts.binding("configured-chat"))
        self.assertIsNotNone(self.service.hosts.grant(added["id"]))

    def test_a_remote_chat_can_be_moved_hidden_and_renamed(self):
        browser = self.attach()
        for chat in ("kite", "moss", "scout"):
            issued = self.service.hosts.issue_code(CONFIGURED.id, "claude", chat=chat, label=chat.title())
            body = {"code": issued, "provider": "claude", "label": "Bench"}
            auth = self.service.hosts.authenticate(CONFIGURED.id, "a" * 64)
            self.service.hosts.redeem(body if auth else {**body, "key": "a" * 64}, auth)

        def save(name, **data):
            return browser.call("POST", f"/api/settings/{name}", self.owner, data)

        def listed(cookie=self.owner):
            answer = browser.call("GET", "/api/sessions", cookie)[1]
            return {row["id"]: row for row in answer["sessions"]}, answer["site"]

        first, second, third = listed()[0]
        moved = [third, first, second]
        self.assertEqual(save("order", chat=third, before=first), (200, {"order": moved}))
        self.assertEqual(list(listed(self.viewer)[0]), moved)

        given = {"name": "Night desk", "face": "owl", "look": "teal"}
        self.assertEqual(save("chat", chat=first, **given), (200, {"chat": first, "agent": None, "given": given}))
        self.assertEqual(save("chat", chat=first, face=None)[1]["given"], {"name": "Night desk", "look": "teal"})
        self.assertEqual(listed(self.viewer)[0][first]["given"], {"name": "Night desk", "look": "teal"})
        self.assertEqual(save("chat", chat=first, look="pink")[0], 422)

        self.assertEqual(save("hidden", chat=first, hidden=True), (200, {"chat": first, "hidden": True}))
        rows, about = listed()
        self.assertEqual((list(rows), about["hidden"]), ([third, second], [{"id": first, "label": "Night desk"}]))
        self.assertEqual(save("hidden", chat=first, hidden=False)[0], 200)
        self.assertEqual(list(listed()[0]), moved)

        # A chat that was removed is unknown again.
        self.service.hosts.remove_chat(second)
        for name, data in (("order", {"chat": second, "before": first}), ("order", {"chat": first, "before": second}),
                           ("chat", {"chat": second, "name": "Desk"}), ("hidden", {"chat": second, "hidden": True})):
            with self.subTest(name=name, data=data):
                self.assertEqual(save(name, **data), (404, {"error": "unknown_chat"}))

    def test_a_browser_cannot_set_privileges_or_create_credentials(self):
        browser = self.attach()
        base = {"label": "Bench", "providers": ["claude"]}
        for field in ("send", "member", "approvals", "key", "path", "command"):
            self.assertEqual(browser.call("POST", "/api/hosts", self.owner, {**base, field: True})[0], 400)
        self.assertEqual(browser.call("POST", "/api/hosts/code", self.owner, {})[0], 404)
        self.assertFalse(self.state.exists())
