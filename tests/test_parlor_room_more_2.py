"""The delivery, queue and gate tests moved whole from tests/test_parlor_room_more.py, so each file stays at 600 working lines or fewer.

The `event` helper stays in tests/test_parlor_room.py and this file imports it.
"""

import json
import os
import socket
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from parlor_room.sessions import Session
from parlor_room.transcript import TranscriptAdapter, display, matches_receipt
from test_parlor_room import event


class TranscriptDeliveryTests(unittest.TestCase):
    def receipt_session(self, directory, replies):
        path = Path(directory) / "conversation.jsonl"
        path.write_text(event("assistant", "start"), encoding="utf-8")
        adapter = TranscriptAdapter(path, "test.sock", input_uid=1234)
        return path, adapter, patch.object(adapter, "exchange", side_effect=replies)

    @staticmethod
    def append(path, row):
        row = {**row, "timestamp": datetime.now(timezone.utc).isoformat()}
        with path.open("a", encoding="utf-8") as target:
            target.write(json.dumps(row) + "\n")

    def test_idle_send_confirms_at_once(self):
        idle = {"generation": "owner", "ready": True, "phase": "idle"}
        with tempfile.TemporaryDirectory() as directory:
            path, adapter, gate = self.receipt_session(directory, [idle, {"accepted": True}, idle])
            with gate:
                adapter.send("hello", adapter.snapshot()["generation"])
                self.assertEqual(adapter.snapshot()["delivery"], "confirmed")

    def test_registered_session_accepts_new_input_while_receipt_is_pending(self):
        busy = {"generation": "owner", "ready": True, "phase": "busy", "owner_process": {"pid": 1, "start_ticks": 2}}
        with tempfile.TemporaryDirectory() as directory:
            replies = [busy, {"reason": "unconfirmed"}, busy, {"accepted": True}, busy]
            _, adapter, gate = self.receipt_session(directory, replies)
            with gate as exchange:
                generation = adapter.snapshot()["generation"]
                adapter.send("first", generation)
                self.assertTrue(adapter.snapshot()["send"])
                adapter.send("second", generation)
                self.assertEqual(adapter.snapshot()["delivery"], "confirmed")
                requests = [call.args[0] for call in exchange.call_args_list]
                self.assertEqual([r["text"] for r in requests if r["type"] == "send"], ["first", "second"])

    def test_what_a_running_turn_took_in_belongs_to_the_one_who_wrote_it(self):
        def shown(prompt, **extra):
            row = {"type": "attachment", "attachment": {"type": "queued_command", "prompt": prompt, "commandMode": "prompt", **extra}}
            return [(entry.kind, entry.role, entry.text) for entry in display(row)]

        words, block = "Second thought", [{"type": "text", "text": "Second thought"}]
        his = [("message", "user", words)]
        # The forms of Claude Code 2.1.355: from its app, from the terminal, and from an older version that names nobody.
        self.assertEqual(shown(block, origin={"kind": "human"}, humanTurn=True), his)
        self.assertEqual(shown(words, origin={"kind": "human"}), his)
        self.assertEqual(shown(words), his)
        # A colleague's message is never the person's, also when the turn takes it in.
        peer = shown(words, origin={"kind": "peer", "from": "uds:/invented.sock", "name": "Moss"}, isMeta=True)
        self.assertEqual([entry[:2] for entry in peer], [("peer", "system")])
        for extra in ({"origin": {"kind": "task-notification"}}, {"origin": {"kind": "something new"}}, {"isMeta": True},
                      {"origin": {"kind": "human"}, "commandMode": "task-notification"}):
            with self.subTest(extra=extra):
                self.assertEqual(shown(words, **extra), [])

    def test_mid_turn_send_confirms_from_queued_command(self):
        busy = {"generation": "owner", "ready": True, "phase": "busy"}
        with tempfile.TemporaryDirectory() as directory:
            path, adapter, gate = self.receipt_session(directory, [busy, {"reason": "unconfirmed"}, busy, busy])
            with gate:
                adapter.send("mid-turn note", adapter.snapshot()["generation"])
                self.assertEqual(adapter.snapshot()["delivery"], "pending")
                self.append(path, {"type": "attachment", "attachment": {
                    "type": "queued_command", "prompt": "mid-turn note", "commandMode": "prompt"}})
                self.assertEqual(adapter.snapshot()["delivery"], "confirmed")

    def test_the_word_on_a_delivery_names_the_message_of_the_page(self):
        from parlor_room import sessions
        adapter = Mock(supports_approvals=False, multiline=False)
        with patch.dict(sessions.ADAPTERS, {"sample": lambda config: adapter}):
            session = sessions.Session({"id": "one", "label": "One", "provider": "sample", "send": True})
        session.adapter.snapshot.side_effect = lambda: {**Session.unavailable(), "delivery": "confirmed"}
        session.adapter.send.return_value = "confirmed"
        self.assertIsNone(session.read()["delivery_id"], "a message from before this server, or from a terminal")
        session.send("Hello", "g", "ab" * 16)
        self.assertEqual(session.read()["delivery_id"], "ab" * 16)
        session.adapter.send.side_effect = ValueError
        with self.assertRaises(ValueError):
            session.send("Refused", "g", "cd" * 16)
        self.assertEqual(session.read()["delivery_id"], "ab" * 16, "a refused message has no delivery")
        session.adapter.snapshot.side_effect = Session.unavailable
        self.assertNotIn("delivery_id", session.read())
        # This session shows no approvals, so its read carries no open question and no line of one that was answered.
        request = {"id": "b" * 32, "summary": "Claude wants to run a command", "choices": [{"id": "deny"}]}
        session.adapter.snapshot.side_effect = lambda: {**Session.unavailable(), "pending": [request],
                                                        "answered": [request]}
        shown = session.read()
        self.assertEqual(shown["pending"], [])
        self.assertNotIn("answered", shown)

    def test_a_message_in_the_queue_of_claude_code_is_confirmed_while_the_turn_runs(self):
        # The rows of Claude Code 2.1.355: the queue at Enter, and the prompt when the turn before it ends.
        busy = {"generation": "owner", "ready": True, "phase": "busy"}
        text = "A note about the tides.  \n\nCheck it again when the turn ends."
        marked = f'<pasted_content id="d616">\n{text}\n</pasted_content id="d616">'
        with tempfile.TemporaryDirectory() as directory:
            path, adapter, gate = self.receipt_session(directory, [busy, {"reason": "unconfirmed"}] + [busy] * 5)
            with gate:
                adapter.send(text, adapter.snapshot()["generation"])
                self.append(path, {"type": "queue-operation", "operation": "enqueue", "content": "another text"})
                self.append(path, {"type": "queue-operation", "operation": "remove", "content": text})
                self.assertEqual(adapter.snapshot()["delivery"], "pending")
                self.append(path, {"type": "queue-operation", "operation": "enqueue", "content": marked})
                snapshot = adapter.snapshot()
                self.assertEqual(snapshot["delivery"], "confirmed")
                self.assertEqual([event["text"] for event in snapshot["events"]], ["start"], "the queue is no part of the conversation")
                self.append(path, {"type": "queue-operation", "operation": "dequeue"})
                self.append(path, {"type": "user", "message": {"role": "user", "content": marked}})
                self.assertEqual([event["text"] for event in adapter.snapshot()["events"]], ["start", text])

    def queue_session(self, directory, looks):
        """A busy session whose gate confirms each message, with the rows of Claude Code 2.1.355 for its queue."""
        busy = {"generation": "owner", "ready": True, "phase": "busy", "owner_process": {"pid": 1, "start_ticks": 2}}
        path, adapter, gate = self.receipt_session(directory, looks(busy, {"accepted": True}))
        self.enterContext(gate)
        return path, adapter

    def test_a_message_that_leaves_the_queue_unread_is_taken_back(self):
        with tempfile.TemporaryDirectory() as directory:
            path, adapter = self.queue_session(directory, lambda busy, yes: [busy, yes, yes, busy, busy, busy, busy, busy])
            generation = adapter.snapshot()["generation"]
            for name, message in (("a" * 32, "First"), ("b" * 32, "Second")):
                adapter.send(message, generation, name)
                self.append(path, {"type": "queue-operation", "operation": "enqueue", "content": message})
            self.assertNotIn("taken_back", adapter.snapshot())
            # A turn takes one in: the queue loses it, and the entry shows it.
            self.append(path, {"type": "queue-operation", "operation": "remove", "content": "First", "reason": "absorbed_mid_turn"})
            taken_in = {"type": "attachment", "attachment": {"type": "queued_command", "prompt": "First", "commandMode": "prompt",
                                                             "source_uuid": "9a67e2eb-2d74-46a3-bb5d-6e6f515c12e5"}}
            self.append(path, taken_in)
            self.append(path, taken_in)
            snapshot = adapter.snapshot()
            self.assertNotIn("taken_back", snapshot)
            [shown] = [event for event in snapshot["events"] if event["role"] == "user"]
            self.assertEqual((shown["kind"], shown["text"]), ("message", "First"), "once, at the place where the turn took it in")
            self.assertEqual(snapshot["sent_as"], {shown["id"]: "a" * 32})
            # The person takes the other one back into the box of the terminal, and sends it from there.
            self.append(path, {"type": "queue-operation", "operation": "popAll", "content": "Second"})
            self.assertEqual(adapter.snapshot()["taken_back"], ["b" * 32])
            self.append(path, {"type": "queue-operation", "operation": "enqueue", "content": "Second"})
            self.assertNotIn("taken_back", adapter.snapshot())
            self.append(path, {"type": "user", "message": {"role": "user", "content": "Second"}})
            snapshot = adapter.snapshot()
            self.assertEqual(sorted(snapshot["sent_as"].values()), ["a" * 32, "b" * 32])

    def test_the_rows_after_a_second_send_are_about_the_second_message(self):
        first, second = "a" * 32, "b" * 32
        with tempfile.TemporaryDirectory() as directory:
            path, adapter = self.queue_session(directory, lambda busy, yes: [busy, yes, busy, yes, busy, busy, busy])
            generation = adapter.snapshot()["generation"]
            adapter.send("Ship it", generation, first)
            self.append(path, {"type": "queue-operation", "operation": "enqueue", "content": "Ship it"})
            self.append(path, {"type": "queue-operation", "operation": "popAll", "content": "Ship it"})
            self.assertEqual(adapter.snapshot()["taken_back"], [first])
            adapter.send("Ship it", generation, second)
            self.append(path, {"type": "queue-operation", "operation": "enqueue", "content": "Ship it"})
            self.assertEqual(adapter.snapshot()["taken_back"], [first], "the queue has the second one")
            self.append(path, {"type": "queue-operation", "operation": "dequeue"})
            self.append(path, {"type": "user", "message": {"role": "user", "content": "Ship it"}})
            self.assertEqual(list(adapter.snapshot()["sent_as"].values()), [second])
            self.append(path, {"type": "queue-operation", "operation": "popAll"})
            self.assertEqual(adapter.snapshot()["taken_back"], [first], "a message that was read is not taken back")

    def test_an_emptied_queue_takes_back_what_it_held_in_each_form(self):
        a, b, c = "a" * 32, "b" * 32, "c" * 32
        for content, taken in ((None, [a, b, c]), ("First\nSecond", [a, b]), ("Second", [b]), ("First Second", []), ("Firstly", [])):
            with self.subTest(content=content), tempfile.TemporaryDirectory() as directory:
                path, adapter = self.queue_session(directory, lambda busy, yes: [busy, yes, yes, yes, busy, busy])
                generation = adapter.snapshot()["generation"]
                for name, message in ((a, "First"), (b, "Second"), (c, "Third")):
                    adapter.send(message, generation, name)
                    self.append(path, {"type": "queue-operation", "operation": "enqueue", "content": message})
                self.append(path, {"type": "queue-operation", "operation": "popAll", **({"content": content} if content else {})})
                self.assertEqual(adapter.snapshot().get("taken_back", []), taken)

    def test_a_session_that_ends_or_changes_takes_its_queue_back(self):
        for end in ("process", "conversation"):
            with self.subTest(end=end), tempfile.TemporaryDirectory() as directory:
                path, adapter = self.queue_session(directory, lambda busy, yes: [busy, yes, busy] + [busy] * 3)
                adapter.send("Waits", adapter.snapshot()["generation"], "a" * 32)
                self.append(path, {"type": "queue-operation", "operation": "enqueue", "content": "Waits"})
                self.assertNotIn("taken_back", adapter.snapshot())
                if end == "process":
                    with patch.object(adapter, "owner_current", return_value=False), patch.object(adapter, "refresh_owner"):
                        self.assertEqual(adapter.snapshot()["taken_back"], ["a" * 32])
                else:
                    path.rename(path.with_suffix(".old"))
                    path.write_text(event("assistant", "new"), encoding="utf-8")
                    self.assertEqual(adapter.snapshot()["taken_back"], ["a" * 32])

    def test_a_message_that_holds_the_marks_of_a_paste_itself_is_confirmed(self):
        now = datetime.now(timezone.utc).isoformat()
        message = 'What is <pasted_content id="x">\none\n</pasted_content id="x"> in the log?'
        row = {"type": "user", "timestamp": now, "message": {"role": "user", "content": message}}
        self.assertTrue(matches_receipt(row, "claude", message, 0))
        self.assertFalse(matches_receipt(row, "claude", message + "!", 0))
        row["message"]["content"] = "What is one in the log?"
        self.assertFalse(matches_receipt(row, "claude", message, 0))

    def test_the_marks_of_a_paste_are_no_part_of_a_message(self):
        from parlor_room.transcript import claude_typed
        self.assertEqual(claude_typed('See <pasted_content id="a1">\none\ntwo\n</pasted_content id="a1"> and '
                                      '<pasted_content id="a2">\nthree\n</pasted_content id="a2">'), "See one\ntwo and three")
        for text in ('<pasted_content id="a1">\none\n</pasted_content id="a2">', "<pasted_content> in a question", None, [1]):
            self.assertEqual(claude_typed(text), text)

    def timed_out(self, directory, clock):
        """A send whose receipt ran out while the session sat idle; returns the transcript and adapter."""
        idle = {"generation": "owner", "ready": True, "phase": "idle"}
        path, adapter, gate = self.receipt_session(directory, [idle, {"reason": "unconfirmed"}] + [idle] * 20)
        self.enterContext(gate)
        adapter.send("slow note", adapter.snapshot()["generation"])
        for _ in range(4):
            clock[0] += 2
            snapshot = adapter.snapshot()
        self.assertEqual(snapshot["delivery"], "unconfirmed")
        self.assertIsNone(adapter.receipt)
        self.assertTrue(snapshot["send"])
        return path, adapter

    def test_late_match_turns_the_warning_into_delivered(self):
        clock = [1000.0]
        with tempfile.TemporaryDirectory() as directory, \
                patch("parlor_room.transcript.time.monotonic", lambda: clock[0]):
            path, adapter = self.timed_out(directory, clock)
            clock[0] += 30
            self.assertEqual(adapter.snapshot()["delivery"], "unconfirmed", "truly absent so far: warn")
            self.append(path, {"type": "user", "message": {"role": "user", "content": "slow note"}})
            self.assertEqual(adapter.snapshot()["delivery"], "confirmed")

    def test_warning_expires_without_a_later_match(self):
        from parlor_room.transcript import LATE_RECEIPT_SECONDS
        clock = [1000.0]
        with tempfile.TemporaryDirectory() as directory, \
                patch("parlor_room.transcript.time.monotonic", lambda: clock[0]):
            path, adapter = self.timed_out(directory, clock)
            clock[0] += LATE_RECEIPT_SECONDS - 1
            self.assertEqual(adapter.snapshot()["delivery"], "unconfirmed")
            clock[0] += 2
            self.assertIsNone(adapter.snapshot()["delivery"])
            self.assertIsNone(adapter.late)
            # A match after the watch ended does not bring back a status.
            self.append(path, {"type": "user", "message": {"role": "user", "content": "slow note"}})
            self.assertIsNone(adapter.snapshot()["delivery"])

    def test_late_watch_does_not_follow_a_replacement_transcript(self):
        clock = [1000.0]
        with tempfile.TemporaryDirectory() as directory, \
                patch("parlor_room.transcript.time.monotonic", lambda: clock[0]):
            path, adapter = self.timed_out(directory, clock)
            path.rename(path.with_suffix(".old"))
            path.write_text(event("assistant", "start") + event("user", "slow note"), encoding="utf-8")
            self.assertEqual(adapter.snapshot()["delivery"], "unconfirmed")
            self.assertIsNone(adapter.late)

    def test_console_rejects_wrong_gate_peer_before_sending(self):
        with tempfile.TemporaryDirectory() as directory, socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
            endpoint = str(Path(directory) / "gate.sock")
            listener.bind(endpoint)
            listener.listen()
            adapter = TranscriptAdapter(Path(directory) / "conversation.jsonl", endpoint, input_uid=os.getuid() + 1)
            try:
                adapter.exchange({"type": "status"}, timeout=0.1)
            except (RuntimeError, OSError) as exc:
                self.assertIsInstance(exc, RuntimeError)
                self.assertIn("different user", str(exc))
            else:
                self.fail("The adapter accepted a socket owned by a different user")
            peer, _ = listener.accept()
            with peer:
                self.assertEqual(peer.recv(1), b"")

    def test_bound_transcript_hides_history_after_owner_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "conversation.jsonl"
            path.write_text(event("assistant", "Current history"), encoding="utf-8")
            adapter = TranscriptAdapter(path, owner_process={"pid": 123, "start_ticks": 456})
            with patch("parlor_room.transcript.process_start", return_value=456):
                self.assertEqual(adapter.snapshot()["events"][0]["text"], "Current history")
            for other in (None, 457):
                with patch("parlor_room.transcript.process_start", return_value=other):
                    moved = adapter.snapshot()
                self.assertEqual(moved["events"], [])
                self.assertIsNone(moved["generation"])
                self.assertFalse(moved["send"])
                self.assertIn("Session moved", moved["status"])

    def test_gemini_display_allowlist(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "transcript.jsonl"
            records = [
                {"step_index": 1, "source": "SYSTEM", "type": "SYSTEM_MESSAGE", "content": "internal"},
                {"step_index": 2, "source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "Hello"},
                {"step_index": 3, "source": "MODEL", "type": "PLANNER_RESPONSE", "content": "Hi", "thinking": "private"},
                {"step_index": 4, "source": "MODEL", "type": "GENERIC", "status": "ERROR", "content": "No such file"},
            ]
            path.write_text("".join(json.dumps(row) + "\n" for row in records), encoding="utf-8")
            result = TranscriptAdapter(path, provider="gemini").snapshot()["events"]
            self.assertEqual([row["text"] for row in result], ["Hello", "Hi", "No such file"])
            self.assertTrue(result[2]["failed"])
            self.assertEqual([row["role"] for row in result], ["user", "assistant", "system"])

    @unittest.skipUnless(hasattr(socket, "SO_PEERCRED") and os.geteuid() != 0,
                         "requires Linux peer credentials and an unprivileged owner user")
    def test_operator_gate_uses_current_generation_and_receipt(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "conversation"
            path.write_text(event("user", "Hello"), encoding="utf-8")
            endpoint = str(root / "gate")
            received = []
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
                listener.bind(endpoint)
                listener.listen(1)

                def gate():
                    for _ in range(3):
                        with listener.accept()[0] as client, client.makefile("rb") as stream:
                            request = json.loads(stream.readline())
                            if request["type"] == "status":
                                reply = {"ready": True}
                            else:
                                received.append(request)
                                reply = {"accepted": True}
                            client.sendall(json.dumps({"id": request["id"], **reply}).encode() + b"\n")

                adapter = TranscriptAdapter(path, endpoint, input_uid=os.getuid())
                worker = threading.Thread(target=gate, daemon=True)
                worker.start()
                first = adapter.snapshot()["generation"]
                adapter.send("To the owner", first)
                self.assertEqual(received[0]["transcript"], adapter.generation)
                self.assertEqual(received[0]["text"], "To the owner")
                path.rename(path.with_suffix(".old"))
                path.touch()
                self.assertNotEqual(adapter.snapshot()["generation"], first)
                worker.join(2)
                with self.assertRaises(ValueError):
                    adapter.send("Stale", first)
