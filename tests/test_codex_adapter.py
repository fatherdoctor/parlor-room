"""Check thread isolation and approval correlation without a live agent."""

import base64
import hashlib
import io
import json
import os
import socket
import tempfile
import threading
import time
import unittest
from collections import deque
from pathlib import Path
from unittest.mock import patch

from parlor_room.codex_adapter import (CodexAdapter, FrameTooLarge, MAX_FRAME, MAX_ITEM_REPLY, TOO_LARGE_ID,
                                       TOO_LARGE_TEXT,
                                       UnixWebSocket, WEBSOCKET_GUID)


THREAD = "known-thread"
MOCK_SOCKET = Path("fixture.sock").resolve()


class ScriptedWebSocket:
    def __init__(self, _path):
        self.responses = deque()
        self.writes = []
        self.next_read_events = []
        self.status = "active"
        self.return_thread = THREAD
        self.settings = {}  # more keys of the thread in `thread/read`, such as its model
        self.history = []
        self.turns = []
        self.queue = []
        self.outcomes = {}  # method: "refused", "lost" or a result of its own
        self.closed = False
        self.opaque = False  # The cursors are no counts, and any other cursor is refused.

    def send(self, message, *, deadline=None):
        self.writes.append(message)
        method = message.get("method")
        outcome = self.outcomes.get(method)
        if outcome == "lost":
            return
        if outcome == "refused":
            self.responses.append({"id": message["id"], "error": {"code": -32600, "message": "refused"}})
            return
        if outcome is not None:
            response = outcome
        elif method == "thread/read":
            self.responses.extend(self.next_read_events)
            self.next_read_events.clear()
            response = {"thread": {"id": self.return_thread, "status": {"type": self.status}, **self.settings}}
        elif method in {"thread/items/list", "thread/turns/list"}:
            source = self.history if method == "thread/items/list" else self.turns
            mark = "at-" if self.opaque else ""
            cursor = message["params"].get("cursor", f"{mark}0")
            if not cursor.startswith(mark):
                self.responses.append({"id": message["id"], "error": {"code": -32602, "message": "invalid cursor"}})
                return
            start = int(cursor.removeprefix(mark))
            end = start + message["params"]["limit"]
            rows = source[start:end]
            response = {"data": rows, "nextCursor": f"{mark}{end}" if end < len(source) else None}
        elif method in ("model/list", "permissionProfile/list"):
            response = {"data": []}
        elif method == "thread/queue/list":
            response = {"data": self.queue, "nextCursor": None}
        elif method == "turn/steer":
            response = {"turnId": message["params"]["expectedTurnId"]}
        elif method in {"initialize", "thread/queue/add", "turn/interrupt"}:
            response = {}
        elif method in ("initialized", None):
            return
        else:
            raise AssertionError(f"Unexpected app-server call: {method}")
        self.responses.append({"id": message["id"], "result": response})

    def receive(self, deadline, *, item_reply=None):
        if not self.responses:
            raise OSError("no response")
        reply = self.responses.popleft()
        if self.writes[-1].get("method") not in {"thread/items/list", "thread/turns/list"}:
            return reply
        body = json.dumps(reply, separators=(",", ":")).encode()
        frame = io.BytesIO(b"\x81\x7f" + len(body).to_bytes(8, "big") + body)
        transport = object.__new__(UnixWebSocket)
        transport._take = lambda length, _: frame.read(length)
        return transport.receive(deadline, item_reply=item_reply)

    def close(self):
        self.closed = True


def approval_event(thread_id=THREAD, **options):
    return {
        "id": "provider-approval", "method": "item/commandExecution/requestApproval",
        "params": {"threadId": thread_id, "itemId": "command-1", "turnId": "turn-1",
                   "command": "true", "cwd": "/test", **options},
    }


def started(turn_id="turn-1"):
    return {"method": "turn/started", "params": {"threadId": THREAD, "turn": {"id": turn_id}}}


class FrameLimitTests(unittest.TestCase):
    """A history page over the frame limit: the same cursor with a smaller page on a new connection, then a short
    line for one item that is still too big. A failed history keeps a live thread live."""

    def setUp(self):
        self.history = []
        self.turns = []
        self.outcomes = {}
        self.fakes = []
        self.server = {}  # more attributes of each fake server

        def stand_in(path, owner_uid=None):
            fake = ScriptedWebSocket(path)
            vars(fake).update(self.server)
            fake.history, fake.turns, fake.outcomes = self.history, self.turns, self.outcomes
            self.fakes.append(fake)
            return fake

        self.replace = patch("parlor_room.codex_adapter.UnixWebSocket", side_effect=stand_in)
        self.replace.start()
        self.addCleanup(self.replace.stop)
        self.adapter = CodexAdapter(MOCK_SOCKET, THREAD, allow_send=True)
        self.addCleanup(self.adapter.close)

    def asks(self, method="thread/items/list"):
        """The (limit, cursor) of every ask of `method`, across all connections of the test."""
        return [(row["params"]["limit"], row["params"].get("cursor"))
                for fake in self.fakes for row in fake.writes if row.get("method") == method]

    def test_an_ordinary_page_asks_for_forty(self):
        self.history = [{"turnId": "turn-1", "item": {"id": "one", "type": "agentMessage", "text": "Hello"}}]
        view = self.adapter.snapshot()
        self.assertEqual((view["status"], view["send"]), ("Working", True))
        self.assertEqual(self.asks(), [(40, None)])
        self.assertEqual(len(self.fakes), 1)

    def test_three_large_pictures_read_one_at_a_time(self):
        # Each picture is made at run time: about 3 MB of text, and three of them are over the frame limit.
        big = "x" * 3_000_000
        self.history = [{"turnId": "turn-1", "item": {"id": key, "type": "imageGeneration", "result": big}}
                        for key in ("pic-1", "pic-2", "pic-3")]
        self.history.append({"turnId": "turn-1",
                             "item": {"id": "plain", "type": "agentMessage", "text": "Example"}})
        view = self.adapter.snapshot()
        self.assertEqual((view["status"], view["send"]), ("Working", True))
        self.assertEqual([row["id"] for row in view["events"]], ["plain", "pic-3", "pic-2", "pic-1"])
        asks = self.asks()
        self.assertEqual(asks[:3], [(40, None), (10, None), (1, None)],
                         "the same cursor with a smaller page, on a connection of its own each time")
        self.assertEqual(asks, [(40, None), (10, None), (1, None),
                                (40, "1"), (10, "1"), (1, "1"),
                                (40, "2")],
                         "each new cursor starts at 40 again; the last page holds one picture and the short "
                         "message, fits a frame, and ends the walk")
        # Five connections: the one for the status read, plus a new one after each of the four pages that were
        # over the limit and ended a connection; the last fitting page needs no new one.
        self.assertEqual(len(self.fakes), 5)

    def test_one_item_over_the_limit_shows_a_short_line_and_hides_nothing(self):
        huge = "x" * (MAX_FRAME + 1_000_000)
        self.history = [
            {"turnId": "turn-1", "item": {"id": "huge", "type": "imageGeneration", "result": huge}},
            {"turnId": "turn-1", "item": {"id": "after", "type": "agentMessage", "text": "Older line"}},
        ]
        view = self.adapter.snapshot()
        self.assertEqual((view["status"], view["send"]), ("Working", True))
        self.assertEqual([(row["id"], row["kind"], row["text"]) for row in view["events"]],
                         [("after", "message", "Older line"), ("huge", "notice", TOO_LARGE_TEXT)])
        self.assertEqual(self.asks(), [(40, None), (10, None), (1, None), (1, None), (40, "1")])
        self.assertEqual(len(self.fakes), 4)

    def test_an_item_over_the_limit_is_passed_whatever_the_cursors_are(self):
        def message(name):
            return {"turnId": "turn-1", "item": {"id": name, "type": "agentMessage", "text": name}}

        huge = {"turnId": "turn-1", "item": {"id": "huge", "type": "imageGeneration",
                                             "result": "x" * (MAX_FRAME + 1_000_000)}}
        placed = ("huge", TOO_LARGE_TEXT)
        old, new = ("old", "old"), ("new", "new")
        middle, first = [message("new"), huge, message("old")], [huge, message("old")]
        for name, server, history, expected in (
                ("counts", {}, middle, [old, placed, new]),
                ("opaque", {"opaque": True}, middle, [old, placed, new]),
                ("opaque, the first item", {"opaque": True}, first, [old, placed])):
            with self.subTest(name):
                self.adapter.close()
                self.server, self.history = server, history
                view = self.adapter.snapshot()
                self.assertEqual((view["status"], view["send"]), ("Working", True))
                self.assertEqual([(row["id"], row["text"]) for row in view["events"]], expected)

    def test_a_large_item_at_the_end_of_a_page_does_not_end_the_history(self):
        now = int(time.time())
        self.turns = [{"id": "turn-1", "status": "completed", "startedAt": now - 3 * 3600}]
        self.history = [{"turnId": "turn-1", "item": {"id": f"message-{n}", "type": "agentMessage", "text": "Example"}}
                        for n in range(82)]
        self.history.insert(79, {"turnId": "turn-1", "item": {"id": "huge", "type": "imageGeneration",
                                                              "result": "x" * (MAX_FRAME + 1_000_000)}})
        for name, server in (("counts", {}), ("opaque", {"opaque": True})):
            with self.subTest(name):
                self.adapter.close()
                self.server = server
                view = self.adapter.snapshot()
                page = self.adapter.earlier_page(view["generation"], view["earlier"])
                rows = page["events"] + view["events"]
                self.assertEqual([row["id"] for row in rows if row["kind"] == "message"],
                                 [f"message-{n}" for n in reversed(range(82))])
                self.assertEqual([row["text"] for row in rows if row["kind"] == "notice"], [TOO_LARGE_TEXT])
                self.assertIsNone(page["earlier"])

    def test_a_frame_over_the_limit_closes_the_connection_it_poisoned(self):
        huge = "x" * (MAX_FRAME + 1_000_000)
        self.history = [{"turnId": "turn-1", "item": {"id": "huge", "type": "imageGeneration", "result": huge}},
                        {"turnId": "turn-1", "item": {"id": "after", "type": "agentMessage", "text": "Older line"}}]
        view = self.adapter.snapshot()
        self.assertEqual([(row["id"], row["kind"]) for row in view["events"]],
                         [("after", "message"), ("huge", "notice")])
        # The status read and each page over the limit ended on a connection that `_drop` then closes; the
        # connection that read the last fitting page is the one left open.
        self.assertEqual([fake.closed for fake in self.fakes], [True, True, True, False])

    def test_a_frame_limit_recovery_keeps_the_generation(self):
        huge = "x" * (MAX_FRAME + 1_000_000)
        self.history = [{"turnId": "turn-1", "item": {"id": "huge", "type": "imageGeneration", "result": huge}}]
        first = self.adapter.snapshot()
        self.assertEqual([(row["id"], row["kind"]) for row in first["events"]], [("huge", "notice")])
        second = self.adapter.snapshot()
        self.assertEqual(second["generation"], first["generation"], "a recovery is not a new conversation")
        self.assertEqual([(row["id"], row["kind"]) for row in second["events"]], [("huge", "notice")])

    def test_an_approval_of_a_closed_connection_is_not_offered(self):
        self.adapter.allow_approvals = True
        self.history = [{"turnId": "turn-1", "item": {"id": "huge", "type": "imageGeneration",
                                                      "result": "x" * (MAX_FRAME + 1_000_000)}}]
        # Only the first connection brings the prompt, and the history then closes that connection.
        self.server = {"next_read_events": [started(), approval_event()]}
        stand_in = self.adapter._open

        def once():
            fake = stand_in()
            self.server = {}
            return fake

        self.adapter._open = once
        view = self.adapter.snapshot()
        self.assertEqual((view["status"], view["pending"]), ("Working", []))

    def test_a_failed_history_keeps_the_thread_live(self):
        self.history = [{"turnId": "turn-1", "item": {"id": "one", "type": "agentMessage", "text": "Hello"}}]
        for name, outcome in (("no answer", "lost"), ("refused", "refused")):
            with self.subTest(name):
                self.adapter.close()
                self.fakes.clear()
                self.outcomes["thread/items/list"] = outcome
                view = self.adapter.snapshot()
                self.assertEqual(view["status"], "Working", "a failed history is not an unavailable thread")
                self.assertTrue(view["send"], "the message box stays")
                self.outcomes.clear()
                view = self.adapter.snapshot()
                self.assertEqual(view["status"], "Working")
                self.assertTrue(view["send"])
                self.assertEqual([row["id"] for row in view["events"]], ["one"])

    def test_a_failed_history_keeps_the_rows_and_the_draft(self):
        self.history = [{"turnId": "turn-1", "item": {"id": "one", "type": "agentMessage", "text": "Hello"}}]
        items, turns = "thread/items/list", "thread/turns/list"
        for status, method, outcome in (("idle", items, "lost"), ("idle", items, "refused"),
                                        ("active", items, "lost"), ("active", turns, "lost")):
            with self.subTest(status=status, method=method, outcome=outcome):
                self.adapter.close()
                self.outcomes.clear()
                self.server = {"status": status}
                first = self.adapter.snapshot()
                self.outcomes[method] = outcome
                for _ in range(2):
                    view = self.adapter.snapshot()
                    # The page can send only with a generation, and a new one makes the typed text an old draft.
                    self.assertEqual([view[key] for key in ("status", "send", "generation", "events")],
                                     [first[key] for key in ("status", "send", "generation", "events")])
                if status == "idle":
                    self.assertEqual(self.adapter.send("Sample", first["generation"]), "turn")
                    with self.assertRaises(RuntimeError):
                        self.adapter.earlier_page(first["generation"], "one")
                    self.assertEqual(self.adapter.snapshot()["generation"], first["generation"])

    def test_history_disconnect_and_failed_status_retry_keep_the_last_view(self):
        self.history = [{"item": {"id": "one", "type": "agentMessage", "text": "Hello"}}]
        before = self.adapter.snapshot()
        self.fakes[-1].outcomes = {"thread/items/list": "lost"}
        self.outcomes = {"thread/read": "lost"}
        view = self.adapter.snapshot()
        self.assertEqual(view, before)

    def test_a_thread_that_is_gone_after_a_failed_history_is_unavailable(self):
        self.server = {"status": "idle"}
        self.adapter.snapshot()
        self.outcomes["thread/items/list"] = "lost"
        self.server = {"status": "notLoaded"}  # for the connection after the failed read
        view = self.adapter.snapshot()
        self.assertEqual((view["status"], view["send"]), ("Codex unavailable", False))

    def test_send_after_a_failed_turn(self):
        self.server = {"status": "idle"}
        idle = self.adapter.snapshot()
        for status, can_send in (("systemError", True), ("notLoaded", False)):
            with self.subTest(status=status):
                self.server["status"] = status
                for fake in self.fakes:
                    fake.status = status
                queued_before = sum(row.get("method") == "thread/queue/add"
                                    for fake in self.fakes for row in fake.writes)
                if can_send:
                    self.assertEqual(self.adapter.send("Try again", idle["generation"]), "turn")
                else:
                    with self.assertRaises(ValueError):
                        self.adapter.send("Try again", idle["generation"])
                queued_after = sum(row.get("method") == "thread/queue/add"
                                   for fake in self.fakes for row in fake.writes)
                self.assertEqual(queued_after - queued_before, int(can_send))
                view = self.adapter.snapshot()
                self.assertEqual(view["send"], can_send)
                self.assertEqual(view["status"] == idle["status"], can_send)

    def test_single_item_recovery_has_a_size_limit(self):
        self.history = [
            {"item": {"id": "huge", "type": "imageGeneration", "result": "x" * (MAX_ITEM_REPLY + 1)}},
        ]
        view = self.adapter.snapshot()
        self.assertTrue(view["send"])
        self.assertEqual([row["id"] for row in view["events"]], [TOO_LARGE_ID])

    def test_earlier_page_does_not_add_a_notice_before_its_position(self):
        huge = "x" * (MAX_FRAME + 1_000_000)
        self.history = [
            {"turnId": "turn-1", "item": {"id": "big", "type": "imageGeneration", "result": huge}},
            {"turnId": "turn-1", "item": {"id": "target", "type": "agentMessage", "text": "Target"}},
        ]
        view = self.adapter.snapshot()
        # The too-large item is older than the position being read, so the walk has not reached it yet; the short
        # line belongs to the position read, not to the items before it.
        page = self.adapter.earlier_page(view["generation"], "target")
        self.assertEqual(page["events"], [])


class UnixWebSocketTests(unittest.TestCase):
    def test_wrong_local_owner_refuses_before_websocket_upgrade(self):
        with tempfile.TemporaryDirectory() as directory, socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
            path = str(Path(directory) / "provider.sock")
            server.bind(path)
            server.listen()
            with self.assertRaisesRegex(ConnectionError, "different user"):
                UnixWebSocket(path, owner_uid=os.geteuid() + 1)
            peer, _ = server.accept()
            with peer:
                self.assertEqual(peer.recv(1), b"")

    def test_upgrade_and_masked_client_message(self):
        with tempfile.TemporaryDirectory() as directory, socket.socket(socket.AF_UNIX) as listener:
            path = str(Path(directory) / "ws")
            listener.bind(path)
            listener.listen()
            messages = deque()
            failures = deque()

            def server():
                try:
                    with listener.accept()[0] as connection, connection.makefile("rb") as stream:
                        connection.settimeout(4)
                        key = b""
                        while (line := stream.readline()) not in (b"\r\n", b""):
                            if line.startswith(b"Sec-WebSocket-Key: "):
                                key = line.split(b":", 1)[1].strip()
                        accept = base64.b64encode(hashlib.sha1(key + WEBSOCKET_GUID).digest())
                        connection.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                                           b"Connection: Upgrade\r\nSec-WebSocket-Accept: " + accept + b"\r\n\r\n")
                        op, length = stream.read(2)
                        if op != 0x81 or not length & 0x80:
                            raise AssertionError("invalid client frame")
                        mask = stream.read(4)
                        data = stream.read(length & 127)
                        messages.append(json.loads(bytes(byte ^ mask[i % 4] for i, byte in enumerate(data))))
                        first, last = b'{"result":', b'{}}'
                        connection.sendall(bytes((0x01, len(first))) + first + bytes((0x80, len(last))) + last)
                except BaseException as exc:
                    failures.append(exc)

            worker = threading.Thread(target=server, daemon=True)
            worker.start()
            websocket = UnixWebSocket(path)
            try:
                websocket.send({"method": "initialize"})
                self.assertEqual(websocket.receive(time.monotonic() + 3), {"result": {}})
            finally:
                websocket.close()
                worker.join(4)
            self.assertFalse(failures)
            self.assertEqual(list(messages), [{"method": "initialize"}])

    def test_a_frame_over_the_limit_is_raised_as_frame_too_large(self):
        # The real transport, not a stand-in: a peer sends one final text frame whose declared length is over
        # MAX_FRAME. receive must stop at the length and raise FrameTooLarge, which is what tells `_call` to drop
        # the connection alone so `_pages` can ask the same cursor for a smaller page.
        with tempfile.TemporaryDirectory() as directory, socket.socket(socket.AF_UNIX) as listener:
            path = str(Path(directory) / "ws")
            listener.bind(path)
            listener.listen()
            failures = deque()

            def server():
                try:
                    with listener.accept()[0] as connection, connection.makefile("rb") as stream:
                        connection.settimeout(4)
                        key = b""
                        while (line := stream.readline()) not in (b"\r\n", b""):
                            if line.startswith(b"Sec-WebSocket-Key: "):
                                key = line.split(b":", 1)[1].strip()
                        accept = base64.b64encode(hashlib.sha1(key + WEBSOCKET_GUID).digest())
                        connection.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                                           b"Connection: Upgrade\r\nSec-WebSocket-Accept: " + accept + b"\r\n\r\n")
                        # A final text frame (0x81) with the 8-byte length code 127 and a length over the limit.
                        connection.sendall(bytes((0x81, 127)) + (MAX_FRAME + 1).to_bytes(8, "big"))
                except BaseException as exc:
                    failures.append(exc)

            worker = threading.Thread(target=server, daemon=True)
            worker.start()
            websocket = UnixWebSocket(path)
            try:
                with self.assertRaises(FrameTooLarge):
                    websocket.receive(time.monotonic() + 3)
            finally:
                websocket.close()
                worker.join(4)
            self.assertFalse(failures)


if __name__ == "__main__":
    unittest.main()
