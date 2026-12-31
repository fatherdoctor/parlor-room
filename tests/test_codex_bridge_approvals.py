"""Approval decisions across the owner's Unix socket with a synthetic Codex app-server."""

import contextlib
import os
import socket
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from parlor_room import codex_read_bridge as bridge
from parlor_room.codex_read_bridge import CodexBridgeAdapter
from parlor_room.messages import MessageError
from parlor_room.snapshot import DecisionRefused
from test_codex_adapter import THREAD, approval_event
from test_codex_approvals import asked, calls, form, replies, running


@unittest.skipUnless(hasattr(socket, "AF_UNIX"), "requires Unix sockets")
class BridgeApprovalTests(unittest.TestCase):
    def test_approval_entries_and_decisions_over_the_bridge(self):
        command = approval_event(proposedExecpolicyAmendment=["true"])
        extra = approval_event(additionalPermissions={"fileSystem": {"write": ["/other"]}})
        fruit = {"question-1": "Plum"}
        note = {"color": "Blue"}

        for case, event, choices, decision, values, result, word in (
                ("allow once", command, ["allow", "deny"], "allow", None, {"decision": "accept"}, "allowed"),
                ("deny", command, ["allow", "deny"], "deny", None, {"decision": "decline"}, "denied"),
                ("question", asked(), ["answer"], "answer", fruit,
                 {"answers": {"question-1": {"answers": ["Plum"]}}}, "answered"),
                ("form", form({"color": {"type": "string"}}), ["answer", "deny"], "answer", note,
                 {"action": "accept", "content": note}, "answered"),
                ("extra permissions", extra, [], None, None, None, None),
                ("idle", command, [], None, None, None, None),
                ("off before read", command, [], None, None, None, None),
                ("same account", command, [], None, None, None, None),
                ("off before answer", command, ["allow", "deny"], "allow", None, None, "disabled"),
                ("foreign caller", command, ["allow", "deny"], "allow", None, None, "unsure"),
                ("old generation", command, ["allow", "deny"], "allow", None, None, "closed"),
                ("lost reply", command, ["allow", "deny"], "allow", None, {"decision": "accept"}, "unsure")):
            with self.subTest(case=case), contextlib.ExitStack() as stack:
                folder = stack.enter_context(tempfile.TemporaryDirectory())
                path = str(Path(folder) / "snapshot.sock")
                owner = 101
                caller = owner if case == "same account" else 102
                peer = caller
                enabled = case != "off before read"
                provider = running()
                provider.resume_events = [event]
                if case == "idle":
                    provider.status = "idle"
                next_provider = running()
                next_provider.resume_events = [event]
                stack.enter_context(patch.object(bridge, "os", Mock(wraps=os, geteuid=lambda: owner)))
                stack.enter_context(patch.object(
                    bridge, "peer_uid", side_effect=lambda channel: peer if channel.getsockname() else owner))
                stack.enter_context(patch("parlor_room.codex_adapter.UnixWebSocket",
                                          side_effect=[provider, next_provider]))
                config = {"app_socket": str(Path(folder) / "app.sock"), "read_socket": path,
                          "thread": THREAD, "caller_uid": caller}
                server = stack.enter_context(bridge.open_bridge(
                    config, send_switch=lambda: True, approvals_switch=lambda: enabled))
                stack.callback(server.adapter.close)
                thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
                thread.start()
                stack.callback(thread.join, 2)
                stack.callback(server.shutdown)
                client = CodexBridgeAdapter(path, owner, allow_approvals=True)

                state = client.snapshot()
                if not choices:
                    self.assertFalse(state["pending"])
                    if case != "extra permissions":
                        self.assertFalse(calls(provider, "thread/resume"))
                    self.assertFalse(replies(provider))
                    continue

                card, = state["pending"]
                self.assertEqual([choice["id"] for choice in card["choices"]], choices)
                if case == "question":
                    with self.assertRaises(MessageError):
                        client.decide(card["id"], decision, {"question-1": "Fig"})
                    self.assertFalse(replies(provider))
                    self.assertEqual(client.snapshot()["pending"], [card])
                if case in ("off before answer", "old generation"):
                    enabled = False
                if case == "old generation":
                    other = CodexBridgeAdapter(path, owner, allow_approvals=True)
                    self.assertFalse(other.snapshot()["pending"])
                    enabled = True
                    self.assertNotEqual(other.snapshot()["generation"], state["generation"])
                if case == "foreign caller":
                    peer = 103
                if case == "lost reply":
                    trip = client.round_trip

                    def lose_reply(packet, limit):
                        trip(packet, limit)
                        return b""

                    stack.enter_context(patch.object(client, "round_trip", side_effect=lose_reply))

                if case in ("off before answer", "foreign caller", "old generation", "lost reply"):
                    with self.assertRaises(DecisionRefused) as refused:
                        client.decide(card["id"], decision, values, by="Moss")
                    self.assertEqual(refused.exception.word, word)
                    if case == "off before answer":
                        self.assertTrue(provider.closed)
                        self.assertFalse(client.snapshot()["pending"])
                        self.assertFalse(calls(next_provider, "thread/resume"))
                else:
                    client.decide(card["id"], decision, values, by="Moss")
                    view = client.snapshot()
                    self.assertFalse(view["pending"])
                    answered, = view["answered"]
                    self.assertEqual((answered["word"], answered["by"]), (word, "Moss"))

                self.assertEqual(replies(provider), [] if result is None else [{"id": event["id"], "result": result}])
                self.assertFalse(replies(next_provider))
