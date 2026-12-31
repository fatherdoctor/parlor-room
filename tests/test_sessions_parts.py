import os
import secrets
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

from parlor_room import codex_read_bridge as bridge, sessions
from parlor_room.messages import MessageError
from parlor_room.snapshot import DecisionRefused
from test_codex_adapter import THREAD, approval_event
from test_codex_approvals import NOTE, asked, calls, form, link, replies, running, tool_call


class SessionPartsCompatibilityTest(unittest.TestCase):
    def test_replacements_on_original_module_reach_moved_functions(self):
        cases = [
            ("PipeCodexAdapter", sessions.codex_session, {"read_pipe": "pipe"}),
            ("CodexBridgeAdapter", sessions.codex_session, {"read_socket": "socket", "owner_uid": 1}),
            ("CodexAdapter", sessions.codex_session, {"socket": "socket", "thread": "thread"}),
            ("TranscriptAdapter", sessions.transcript_session, {"transcript": "path", "provider": "test"}),
        ]
        for name, function, config in cases:
            with self.subTest(name=name), patch.object(sessions, name) as replacement:
                self.assertIs(function(config), replacement.return_value)
                replacement.assert_called_once()

        with patch.object(sessions, "remote_views", return_value={"item": 1}) as replacement:
            settings = Mock(remote_service=object(), all_sessions={}, rooms=[])
            self.assertEqual(sessions.listed_remote(settings, {}, []), {"item": 1})
            replacement.assert_called_once()

        with patch.object(sessions, "replies", return_value=[{"timestamp": 4}]) as replacement:
            with patch.object(sessions, "seconds", return_value=5) as clock:
                self.assertEqual(sessions.new_replies([], "missing", 4), 1)
                replacement.assert_called_once()
                clock.assert_called_once()

        lock = MagicMock()
        lock.__enter__ = Mock()
        lock.__exit__ = Mock(return_value=False)
        with patch.object(sessions, "_remote_views_lock", lock):
            with patch("parlor_room.remote.adapter.views", return_value={}) as views:
                self.assertEqual(sessions.remote_views(Mock(remote_service=object())), {})
                lock.__enter__.assert_called_once()
                views.assert_called_once()


@unittest.skipUnless(getattr(os, "geteuid", lambda: 0)(), "requires an unprivileged socket peer")
class JoinedCodexTests(unittest.TestCase):
    def start(self, same=False):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        path = str(Path(directory) / "read.sock")
        owner = os.geteuid()
        self.caller = owner if same else owner + 1
        self.enabled = self.sends = True
        self.provider = running()
        self.next_provider = running()
        self.enterContext(patch("parlor_room.codex_adapter.UnixWebSocket",
                                side_effect=[self.provider, self.next_provider]))
        # The real socket has one account at both ends. Supply distinct peer credentials for the two ends.
        self.enterContext(patch.object(bridge, "peer_uid", lambda sock: owner if sock.getpeername() else self.caller))
        config = {"caller_uid": self.caller, "read_socket": path, "app_socket": "/unused", "thread": THREAD}
        server = bridge.open_bridge(config, send_switch=lambda: self.sends, approvals_switch=lambda: self.enabled)
        server.service_actions = lambda: None
        self.addCleanup(server.adapter.close)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        self.session = sessions.Session({"provider": "codex", "id": "demo", "label": "Scout", "owner_uid": owner,
                                         "read_socket": path, "send": True, "approvals": True})
        self.client = self.session.adapter

    def test_entries_and_answers(self):
        self.start()
        self.provider.status = "idle"
        self.assertFalse(self.client.snapshot()["pending"])
        self.assertFalse(calls(self.provider, "thread/resume"))
        self.provider.status = "active"
        self.provider.next_read_events = [dict(approval_event(additionalPermissions={}), id=99)]
        cases = (
            (approval_event(proposedExecpolicyAmendment=["true"]), ["allow", "deny"], "allow", None,
             {"decision": "accept"}),
            (asked(), ["answer"], "answer", {"question-1": "Plum"}, {"answers": {"question-1": {"answers": ["Plum"]}}}),
            (form(NOTE), ["answer", "deny"], "answer", {"lines": 3}, {"action": "accept", "content": {"lines": 3}}),
            (link(), ["deny"], "deny", None, {"action": "decline"}),
            (tool_call(), ["allow", "deny"], "deny", None, {"action": "decline"}),
        )
        for number, (event, choices, decision, values, result) in enumerate(cases):
            with self.subTest(event=number):
                self.provider.next_read_events.append(dict(event, id=number))
                card, = self.client.snapshot()["pending"]
                self.assertEqual([choice["id"] for choice in card["choices"]], choices)
                if values and "lines" in values:
                    with self.assertRaises(MessageError):
                        self.session.decide(card["id"], decision, {"lines": 20})
                    self.assertEqual(self.client.snapshot()["pending"], [card])
                self.session.decide(card["id"], decision, values, by="Moss")
                self.assertEqual(replies(self.provider)[number], {"id": number, "result": result})
                view = self.client.snapshot()
                self.assertFalse(view["pending"])
                line = view["answered"][-1]
                self.assertEqual((line["id"], line["by"]), (card["id"], "Moss"))
        self.provider.status = "idle"
        self.client.snapshot()
        self.assertEqual(len(calls(self.provider, "thread/unsubscribe")), 1)
        self.assertEqual(len(replies(self.provider)), len(cases))

    def test_same_account(self):
        self.start(same=True)
        self.provider.next_read_events = [approval_event()]
        self.assertFalse(self.client.snapshot()["pending"])
        self.assertFalse(calls(self.provider, "thread/resume"))
        with self.assertRaises(DecisionRefused) as caught:
            self.session.decide("unknown", "allow")
        self.assertEqual(caught.exception.word, "disabled")

    def test_switch_changes(self):
        self.start()
        self.enabled = False
        self.assertFalse(self.client.snapshot()["pending"])
        self.assertFalse(calls(self.provider, "thread/resume"))
        self.enabled = True
        self.provider.resume_events = [approval_event()]
        card, = self.client.snapshot()["pending"]
        self.enabled = False
        with self.assertRaises(DecisionRefused) as caught:
            self.session.decide(card["id"], "allow")
        self.assertEqual(caught.exception.word, "disabled")
        self.assertTrue(self.provider.closed)
        self.assertFalse(replies(self.provider))
        self.assertFalse(self.client.snapshot()["pending"])
        self.assertFalse(calls(self.next_provider, "thread/resume"))

    def test_switch_off_while_confirming_the_turn(self):
        self.start()
        self.provider.resume_events = [approval_event()]
        card, = self.client.snapshot()["pending"]
        send = self.provider.send

        def revoke(message):
            if message.get("method") == "thread/read":
                self.enabled = False
            send(message)

        self.provider.send = revoke
        with self.assertRaises(DecisionRefused) as caught:
            self.session.decide(card["id"], "allow")
        self.assertEqual(caught.exception.word, "disabled")
        self.assertFalse(replies(self.provider))

    def test_only_current_generation_and_caller_with_sends(self):
        self.start()
        self.provider.resume_events = [approval_event()]
        view = self.client.snapshot()
        card, = view["pending"]
        packet = {"type": "decide", "id": card["id"], "generation": secrets.token_hex(16), "decision": "deny"}
        with self.assertRaises(DecisionRefused) as caught:
            self.client.submit(packet)
        self.assertEqual(caught.exception.word, "closed")
        self.caller += 1
        with self.assertRaises(DecisionRefused):
            self.session.decide(card["id"], "deny")
        self.caller -= 1
        self.sends = False
        with self.assertRaises(DecisionRefused) as caught:
            self.session.decide(card["id"], "deny")
        self.assertEqual(caught.exception.word, "disabled")
        self.assertFalse(replies(self.provider))

    def test_lost_reply(self):
        self.start()
        self.provider.resume_events = [approval_event()]
        card, = self.client.snapshot()["pending"]
        submit = bridge.SnapshotRequest.submit

        def lose(handler, packet):
            submit(handler, packet)
            raise OSError

        with patch.object(bridge.SnapshotRequest, "submit", lose), self.assertRaises(DecisionRefused) as caught:
            self.session.decide(card["id"], "allow")
        self.assertEqual(caught.exception.word, "unsure")
        self.assertFalse(self.client.snapshot()["pending"])
        self.assertEqual(len(replies(self.provider)), 1)

    def test_only_eight_whole_entries(self):
        self.start()
        large = asked(question="🌿" * 4000, header="x" * 1000)
        self.provider.resume_events = [large] + [dict(approval_event(), id=i) for i in range(9)]
        cards = self.client.snapshot()["pending"]
        self.assertEqual(len(cards), 8)
        self.assertTrue(all(len(bridge.wire_json(card)) <= 16 * 1024 for card in cards))
        self.provider.next_read_events = [asked()]
        self.assertEqual(self.client.snapshot()["pending"], cards)


if __name__ == "__main__":
    unittest.main()
