"""Synthetic browser views through the production host store and hub."""

import contextlib
import json
import os
import tempfile
import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room import sessions, sessions_api
from parlor_room.remote.hosts import Hosts
from parlor_room.remote.hub import Hub
from parlor_room.remote.interfaces import Grant


class RemoteAdapterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        os.chmod(self.tmp.name, 0o700)
        self.host = "h000000000001"
        self.key = "a" * 64
        self.hosts = Hosts(os.path.join(self.tmp.name, "hosts.json"),
                           (Grant(self.host, "Bench", ("claude",)),), now=lambda: 1000)
        code = self.hosts.issue_code(self.host, "claude", chat="chat-one", label="Example")
        self.binding = self.hosts.redeem({"code": code, "provider": "claude", "label": "Example", "key": self.key})
        self.hub = Hub(mono=lambda: 10, wall=lambda: 1000)
        auth = self.hosts.authenticate(self.host, self.key)
        self.hub.hello(auth, "b" * 32, 1000, "test")
        self.hub.put_state(self.binding, "b" * 32, 1,
                           {"status": "Ready", "phase": "busy", "events": [
                               {"id": "one", "kind": "message", "role": "assistant", "text": "Hello",
                                "timestamp": 900, "secret": "hidden"}],
                            "earlier": "hidden", "controls": {"stop": "hidden"}}, True)
        self.service = SimpleNamespace(hosts=self.hosts, hub=self.hub)
        access = SimpleNamespace(locked=contextlib.nullcontext, path=os.path.join(self.tmp.name, "access.json"))
        self.settings = SimpleNamespace(sessions={}, all_sessions={}, remote_service=self.service, access=access,
                                        site=SimpleNamespace(description=dict))
        for name, value in (("open_rooms", ()), ("described", (None, {}, {})), ("read_person", {}),
                            ("read_hidden", ()), ("read_links", None), ("kept_order", ())):
            self.enterContext(patch.object(sessions_api, name, return_value=value))

    def request(self, role="viewer"):
        return SimpleNamespace(settings=self.settings, query={"session": [self.binding.id], "summary": ["1"]},
                               body={"session": self.binding.id},
                               device=SimpleNamespace(role=role, allowed=lambda: True))

    def test_list_stream_projection_and_revoke(self):
        row = sessions_api.list_sessions(self.request()).data["sessions"][0]
        self.assertEqual(row["host"], {"label": "Bench", "state": "connected"})
        self.assertEqual(set(row), {"id", "label", "provider", "send", "approvals", "multiline", "kind", "host", "summary"})
        self.assertTrue(row["summary"]["working"])
        owner = sessions_api.list_sessions(self.request("owner")).data["sessions"][0]
        self.assertEqual(set(owner["host"]), {"id", "label", "state", "last_contact", "release", "clock_differs"})
        first = sessions_api.browser_sessions(self.settings)[self.binding.id]
        self.assertIs(first, sessions_api.browser_sessions(self.settings)[self.binding.id])
        stream = sessions_api.events(self.request()).snapshots
        snapshot = json.loads(next(stream))
        self.assertEqual(set(snapshot), {"events", "status", "phase", "send", "pending", "last_activity", "last_reply"})
        self.assertEqual(snapshot["events"][0]["text"], "Hello")
        self.assertNotIn("secret", snapshot["events"][0])
        self.hosts.remove_chat(self.binding.id)
        self.assertEqual(list(stream), [])
        self.assertEqual(sessions_api.events(self.request()).code, 404)

    def test_disabled_collisions_and_other_surfaces(self):
        self.assertEqual(sessions_api.history(self.request()).code, 404)
        self.assertEqual(sessions_api.send(self.request("operator")).code, 404)
        self.assertEqual(sessions_api.control(self.request("operator")).code, 404)
        view = sessions.remote_views(self.settings)[self.binding.id]
        for name in ("send", "decide", "earlier_page", "owner", "adapter", "send_pictures"):
            self.assertFalse(hasattr(view, name))
        self.settings.all_sessions = {self.binding.id: object()}
        self.assertEqual(sessions.remote_views(self.settings, self.settings.all_sessions), {})
        self.assertEqual(sessions_api.browser_remote(self.settings), {})
        self.settings.all_sessions = {}
        with patch.object(self.hosts, "bindings", return_value=(self.binding, replace(self.binding, host="h000000000002"))):
            self.assertEqual(sessions.remote_views(self.settings), {})
        self.settings.remote_service = None
        self.assertEqual(sessions.remote_views(self.settings), {})

    def test_waiting_disconnected_and_unreadable(self):
        self.hub.drop_chat(self.binding)
        view = sessions.remote_views(self.settings)[self.binding.id]
        self.assertIn("Waiting", json.loads(view.snapshot())["status"])
        self.hub.drop(self.host)
        self.assertIn("disconnected", json.loads(view.snapshot())["status"])
        os.chmod(self.hosts._path, 0o644)
        self.assertEqual(sessions.remote_views(self.settings), {})
        with self.assertRaises(ValueError):
            view.snapshot()


if __name__ == "__main__":
    unittest.main()
