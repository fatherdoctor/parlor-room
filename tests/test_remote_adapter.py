"""Synthetic browser views through the production host store and hub."""

import contextlib
import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room import sessions, sessions_api
from parlor_room.remote import hub as hub_module, protocol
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

    def test_the_list_of_a_chat_without_a_snapshot_has_no_last_reply(self):
        """The list row of a chat that holds no accepted snapshot says nothing about its last reply: the field is
        left out, not null, so the page sets no mark of it and the history of the first snapshot is no news. A chat
        the host confirmed empty keeps the explicit null, and the first reply of the chat is news."""
        def listed():
            return sessions_api.list_sessions(self.request()).data["sessions"][0]["summary"]

        def the_host_confirms_the_chat_empty():
            # The host comes back: its hello is a new start once its views are gone, and one snapshot with no
            # reply of the agent confirms the chat empty.
            self.hub.hello(self.hosts.authenticate(self.host, self.key), "b" * 32, 1000, "test")
            self.hub.put_state(self.binding, "b" * 32, 1, {"status": "Ready", "phase": "idle", "events": []}, True)

        for what, make, status, keeps_null in (
            ("waiting for the remote session", lambda: self.hub.drop_chat(self.binding),
             "Waiting for remote session", False),
            ("the remote host disconnected", lambda: self.hub.drop(self.host),
             "Remote host disconnected", False),
            ("the host confirmed the chat empty", the_host_confirms_the_chat_empty, "Ready", True),
        ):
            with self.subTest(chat=what):
                make()
                summary = listed()
                self.assertEqual(summary["status"], status)
                if keeps_null:
                    self.assertIn("lastReply", summary)
                    self.assertIsNone(summary["lastReply"])
                else:
                    self.assertNotIn("lastReply", summary)

    def test_a_picture_row_never_crosses_to_the_browser(self):
        """The family's rule for a chat served to a remote host, the one `local_chats` applies too: a picture
        row stays out of the bytes, the activity, the last reply and the new-reply count."""
        self.hub.drop_chat(self.binding)  # the fixture holds n=1; the rate record goes with the dropped row
        self.hub.put_state(self.binding, "b" * 32, 1,
                           {"status": "Ready", "phase": "busy", "events": [
                               {"id": "said", "kind": "message", "role": "assistant", "text": "Hello",
                                "timestamp": 900},
                               {"id": "shot", "kind": "picture", "role": "assistant", "text": "see",
                                "timestamp": 950}]}, True)
        view = sessions.remote_views(self.settings)[self.binding.id]
        row = json.loads(view.snapshot())
        self.assertEqual([event["id"] for event in row["events"]], ["said"])
        self.assertNotIn(b"shot", view.snapshot())
        self.assertEqual(row["last_activity"], 900)
        self.assertEqual(row["last_reply"], {"id": "said", "at": 900})
        summary = view.summary()
        self.assertEqual(summary["lastActivity"], 900)
        self.assertEqual(summary["lastReply"], {"id": "said", "at": 900})
        # A picture is no reply of the agent, so it is never news, however the device marked what it saw.
        self.assertEqual(view.summary(("said", 900))["newReplies"], 0)
        self.assertEqual(view.summary(("shot", 950))["newReplies"], 0)

    def test_a_read_shares_no_object_of_the_held_row_with_its_caller(self):
        """The hub keeps the artifacts of the accepted snapshot; a row a read answers shares no object with
        them, so a caller that changes what it got cannot change what the next read answers."""
        view = sessions.remote_views(self.settings)[self.binding.id]
        first = view.summary()
        self.assertEqual(first["lastReply"], {"id": "one", "at": 900})
        first["lastReply"]["id"] = "changed"
        first["lastReply"]["at"] = 0
        second = view.summary()
        self.assertEqual(second["lastReply"], {"id": "one", "at": 900})


class PreparationTests(unittest.TestCase):
    """Sixteen large chats: the text of a snapshot is cleaned once, when it is accepted, and no lock is
    held for that work. Every read after the acceptance - the list, the summary and the stream - answers
    from the held artifacts and prepares nothing, counted by the calls of `hub.prepare`."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        os.chmod(self.tmp.name, 0o700)
        self.host = "h000000000001"
        self.key = "a" * 64
        self.hosts = Hosts(os.path.join(self.tmp.name, "hosts.json"),
                           (Grant(self.host, "Bench", ("claude",), protocol.MAX_CHATS_PER_GRANT),),
                           now=lambda: 1000)
        self.bindings = []
        auth = None
        for number in range(protocol.MAX_CHATS_PER_GRANT):
            value = self.hosts.issue_code(self.host, "claude", chat=f"chat-{number}")
            body = {"code": value, "provider": "claude", "label": "Lab", "release": "test",
                    "protocol": {"low": 1, "high": 1}}
            if not self.bindings:
                body["key"] = self.key  # the first enrollment presents the key; the rest prove it with the auth
            self.bindings.append(self.hosts.redeem(body, auth))
            auth = self.hosts.authenticate(self.host, self.key)
        self.hub = Hub(mono=lambda: 10, wall=lambda: 1000)
        self.hub.hello(auth, "b" * 32, 1000, "test")
        self.service = SimpleNamespace(hosts=self.hosts, hub=self.hub)

    @staticmethod
    def large(number):
        """One large chat: the most events the family shows, each with a long text."""
        return {"status": "Ready", "phase": "busy", "events": [
            {"id": f"e-{number}-{index}", "kind": "message", "role": "assistant",
             "text": f"{number}:{index}:" + "x" * 1500, "timestamp": 900 + index}
            for index in range(protocol.MAX_EVENTS)]}

    def settings_for(self):
        access = SimpleNamespace(locked=contextlib.nullcontext, path=os.path.join(self.tmp.name, "access.json"))
        settings = SimpleNamespace(sessions={}, all_sessions={}, remote_service=self.service, access=access,
                                   site=SimpleNamespace(description=dict))
        for name, value in (("open_rooms", ()), ("described", (None, {}, {})), ("read_person", {}),
                            ("read_hidden", ()), ("read_links", None), ("kept_order", ())):
            self.enterContext(patch.object(sessions_api, name, return_value=value))
        return settings

    def test_preparation_is_once_per_accepted_snapshot_and_no_read_prepares(self):
        made = []
        real = hub_module.prepare
        preparing = Event()
        resume = Event()
        update = self.large(0)

        def counted(snapshot):
            # The work runs with no lock held: the hub's lock is free at this moment, and this direct path
            # holds no store lock (the listener test covers the store lock on the accept path).
            self.assertTrue(self.hub._lock.acquire(blocking=False))
            self.hub._lock.release()
            made.append(snapshot)
            if snapshot is update:
                preparing.set()
                self.assertTrue(resume.wait(5))
            return real(snapshot)

        self.enterContext(patch.object(hub_module, "prepare", counted))
        for number, binding in enumerate(self.bindings):
            self.hub.put_state(binding, "b" * 32, 1, self.large(number), True)
        self.assertEqual(len(made), protocol.MAX_CHATS_PER_GRANT)  # once per accepted snapshot

        made.clear()
        settings = self.settings_for()
        views = sessions.remote_views(settings)
        self.assertEqual(len(views), protocol.MAX_CHATS_PER_GRANT)
        for _ in range(2):  # however many reads run, none prepares again
            for view in views.values():
                view.description()
                self.assertEqual(view.summary(("e-0-0", 900))["newReplies"], protocol.MAX_EVENTS - 1)
                self.assertIn(b"Ready", view.snapshot())
        self.assertEqual(made, [])  # a read does no new preparation

        # And the chat list answers from the same held artifacts, with no preparation of its own.
        request = SimpleNamespace(
            settings=settings,
            query={"summary": ["1"], "seen": [json.dumps(["chat-0", "e-0-0", 900])]},
            body={}, device=SimpleNamespace(role="viewer", allowed=lambda: True))
        rows = sessions_api.list_sessions(request).data["sessions"]
        self.assertEqual(len(rows), protocol.MAX_CHATS_PER_GRANT)
        self.assertEqual(rows[0]["summary"]["newReplies"], protocol.MAX_EVENTS - 1)
        self.assertEqual(rows[0]["summary"]["working"], True)
        self.assertEqual(made, [])

        # A list can also read all sixteen held rows while another snapshot is being prepared.
        with patch.object(self.hub, "_mono", return_value=12), ThreadPoolExecutor(max_workers=2) as pool:
            writer = pool.submit(self.hub.put_state, self.bindings[0], "b" * 32, 2, update, True)
            try:
                self.assertTrue(preparing.wait(5))
                reader = pool.submit(sessions_api.list_sessions, request)
                self.assertEqual(len(reader.result(timeout=3).data["sessions"]), len(self.bindings))
                self.assertEqual(len(made), 1)
            finally:
                resume.set()
            self.assertEqual(writer.result(timeout=5), 2)


if __name__ == "__main__":
    unittest.main()
