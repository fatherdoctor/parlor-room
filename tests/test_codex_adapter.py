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

from parlor_room.codex_adapter import CodexAdapter, FrameTooLarge, MAX_FRAME, UnixWebSocket, WEBSOCKET_GUID


THREAD = "known-thread"
MOCK_SOCKET = Path("fixture.sock").resolve()


class ScriptedWebSocket:
    """An app-server with one thread. It has no call that lists the items or the turns of a thread: such a call
    fails the test that made it."""

    def __init__(self, _path):
        self.responses = deque()
        self.writes = []
        self.next_read_events = []
        self.resume_events = []
        self.status = "active"
        self.return_thread = THREAD
        self.settings = {}  # more keys of the thread in `thread/read`, such as its model or the path of its file
        self.turns = []  # The newest first. One that is in progress is the active turn that `thread/read` names.
        self.queue = []
        self.outcomes = {}  # method: "refused", "lost" or a result of its own
        self.closed = False

    def send(self, message):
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
        elif method == "thread/resume":
            self.responses.extend(self.resume_events)
            self.resume_events.clear()
            response = {"thread": {"id": self.return_thread, "status": {"type": self.status}}}
        elif method == "thread/unsubscribe":
            response = {}
        elif method == "thread/read":
            self.responses.extend(self.next_read_events)
            self.next_read_events.clear()
            thread = {"id": self.return_thread, "status": {"type": self.status}, **self.settings}
            if self.turns and self.turns[0].get("status") == "inProgress":
                thread["activeTurn"] = self.turns[0]
            response = {"thread": thread}
        elif method in ("model/list", "permissionProfile/list"):
            response = {"data": []}
        elif method == "thread/queue/list":
            response = {"data": self.queue, "nextCursor": None}
        elif method == "turn/steer":
            response = {"turnId": message["params"]["expectedTurnId"]}
        elif method == "turn/start":
            response = {"turn": {"id": "started"}}
        elif method in {"initialize", "thread/queue/add", "turn/interrupt"}:
            response = {}
        elif method in ("initialized", None):
            return
        else:
            raise AssertionError(f"Unexpected app-server call: {method}")
        self.responses.append({"id": message["id"], "result": response})

    def receive(self, deadline):
        if not self.responses:
            raise OSError("no response")
        # Each message passes the real frame reader, so the size limit of a frame holds for this server too.
        body = json.dumps(self.responses.popleft(), separators=(",", ":")).encode()
        frame = io.BytesIO(b"\x81\x7f" + len(body).to_bytes(8, "big") + body)
        transport = object.__new__(UnixWebSocket)
        transport._take = lambda length, _: frame.read(length)
        return transport.receive(deadline)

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


def completed(item, turn_id="turn-1", **more):
    """The live notification that brings one finished item."""
    return {"method": "item/completed", "params": {"threadId": THREAD, "turnId": turn_id, "item": item, **more}}


class LiveConnectionTests(unittest.TestCase):
    """What a frame over the limit and an outage do to a live thread. No look here reads a history from Codex."""

    def setUp(self):
        self.fakes = []
        self.server = {}  # more attributes of each fake server

        def stand_in(path, owner_uid=None):
            fake = ScriptedWebSocket(path)
            vars(fake).update(self.server)
            self.fakes.append(fake)
            return fake

        self.replace = patch("parlor_room.codex_adapter.UnixWebSocket", side_effect=stand_in)
        self.replace.start()
        self.addCleanup(self.replace.stop)
        self.adapter = CodexAdapter(MOCK_SOCKET, THREAD, allow_send=True, allow_approvals=True)
        self.addCleanup(self.adapter.close)

    def test_a_live_frame_over_the_limit_ends_its_connection_alone(self):
        reply = {"id": "one", "type": "agentMessage", "text": "Hello"}
        self.server = {"next_read_events": [started(), approval_event(), completed(reply)]}
        first = self.adapter.snapshot()
        self.assertEqual(([row["id"] for row in first["events"]], len(first["pending"])), (["one"], 1))
        # The picture is made at run time: one notification over the frame limit.
        huge = {"id": "huge", "type": "imageGeneration", "result": "x" * (MAX_FRAME + 1)}
        self.fakes[0].next_read_events = [completed(huge)]
        self.server = {}
        view = self.adapter.snapshot()
        self.assertEqual([fake.closed for fake in self.fakes], [True, False])
        self.assertEqual([view[key] for key in ("status", "send", "generation", "events")],
                         [first[key] for key in ("status", "send", "generation", "events")],
                         "a new generation would make the typed text an old draft")
        # A request of the app-server can be answered only on the connection that brought it.
        self.assertEqual(view["pending"], [])
        self.assertEqual(self.adapter.send("Sample", first["generation"]), "queue")

    def test_an_outage_shows_no_thread_and_the_next_answer_brings_it_back(self):
        for name, server in (("no answer", {"outcomes": {"thread/read": "lost"}}),
                             ("a refused read", {"outcomes": {"thread/read": "refused"}}),
                             ("another thread", {"return_thread": "other"}),
                             ("not loaded", {"status": "notLoaded"})):
            for connected in (False, True):
                with self.subTest(name, connected=connected):
                    self.adapter.close()
                    self.server = {}
                    if connected:
                        self.assertTrue(self.adapter.snapshot()["send"])
                        vars(self.fakes[-1]).update(server)
                    self.server = server
                    view = self.adapter.snapshot()
                    self.assertEqual((view["status"], view["send"], view["events"]), ("Codex unavailable", False, []))
                    for fake in self.fakes[-2:]:
                        fake.outcomes, fake.status, fake.return_thread = {}, "active", THREAD
                    self.server = {}
                    view = self.adapter.snapshot()
                    self.assertEqual((view["status"], view["send"]), ("Working", True))

    def test_a_thread_whose_last_answer_failed_still_takes_a_message(self):
        reply = {"id": "one", "type": "agentMessage", "text": "Hello"}
        inputs = {"turn/start", "turn/steer", "thread/queue/add"}
        for status, live, taken in (("systemError", False, True), ("systemError", True, True),
                                    ("notLoaded", False, False), ("another word", False, False),
                                    (None, False, False)):
            with self.subTest(status=status, live=live):
                self.adapter.close()
                self.fakes.clear()
                self.server = {"next_read_events": [started(), completed(reply)]}
                first = self.adapter.snapshot()
                self.assertEqual(first["status"], "Working")
                wire = self.fakes[0]
                wire.status = status
                if live:  # The word also comes as a notification, in front of the answer to the read.
                    wire.next_read_events = [{"method": "thread/status/changed", "params": {
                        "threadId": THREAD, "status": {"type": status}}}]
                if taken:
                    self.assertEqual(self.adapter.send("Sample", first["generation"]), "turn")
                else:
                    with self.assertRaises(ValueError):
                        self.adapter.send("Sample", first["generation"])
                sent = [row["method"] for row in wire.writes if row.get("method") in inputs]
                self.assertEqual(sent, ["thread/queue/add"] if taken else [], "one message, once")
                self.server = {"status": status}
                expected = ("Connected", True) if taken else ("Codex unavailable", False)
                view = self.adapter.snapshot()
                self.assertEqual((view["status"], view["send"]), expected)
                self.assertEqual([row["text"] for row in view["events"]], ["Hello"] if taken else [])
                self.adapter.close()
                view = self.adapter.snapshot()  # A first look at a thread that is already in this status.
                self.assertEqual((view["status"], view["send"]), expected)

    def test_an_answer_that_fails_while_the_page_joins_its_turn_keeps_the_chat_open(self):
        for status, expected in (("systemError", ("Connected", True)), ("notLoaded", ("Codex unavailable", False))):
            word = {"type": status}
            for name, server in (
                    ("the reply", {"outcomes": {"thread/resume": {"thread": {"id": THREAD, "status": word}}}}),
                    ("a notification", {"resume_events": [{"method": "thread/status/changed", "params": {
                        "threadId": THREAD, "status": word}}]})):
                with self.subTest(name, status=status):
                    self.adapter.close()
                    self.server = {"next_read_events": [started()], **server}
                    view = self.adapter.snapshot()
                    self.assertEqual((view["status"], view["send"]), expected)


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
        # the connection alone and keep the thread.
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


@unittest.skipUnless(os.name == "posix", "requires POSIX file locking")
class PictureReceiptWaitTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.owner = self.root / "owner"
        from parlor_room import pictures
        self.enterContext(patch.dict(os.environ, {pictures.FOLDER_VARIABLE: str(self.owner)}))

    def test_picture_receipt_wait(self):
        from datetime import datetime, timezone
        from types import SimpleNamespace
        from picture_delivery_rig import batch, value
        from test_transcript_codex import THREAD as SAVED_THREAD, encode, item, meta

        cases = (
            ("third look, live", False, "delivered", 0.4, 1),
            ("third look, saved file", True, "delivered", 0.4, 1),
            ("no receipt, live", False, "unsure", 3, 1),
            ("no receipt, saved file", True, "unsure", 3, 1),
            ("read during wait", False, "delivered", 0.4, 1),
            ("generation changes", False, "unsure", 0.2, 1),
            ("read fails, live", False, "unsure", 0.2, 1),
            ("read fails, saved file", True, "unsure", 0.2, 1),
            ("send refused", False, "unsent", 0, 1),
            ("picture later", False, "unsent", 0, 0),
        )
        for case, saved, expected, seconds, sends in cases:
            with self.subTest(case=case):
                thread = SAVED_THREAD if saved else THREAD
                wire = ScriptedWebSocket(None)
                wire.return_thread = thread
                wire.status = "idle"
                wire.outcomes["turn/start"] = {"turn": {"id": "Kite"}}
                rollout = self.root / f"rollout-{value()}.jsonl"
                if saved:
                    rollout.write_bytes(encode(meta()))
                    wire.settings = {"path": str(rollout)}
                adapter = CodexAdapter(self.root / "socket", thread, allow_send=True,
                                       rollout_root=self.root if saved else None)
                self.addCleanup(adapter.close)
                adapter._open = lambda wire=wire: wire
                generation = adapter.snapshot()["generation"]
                records = batch()
                path = self.owner / (records[0][0]["id"] + ".png")
                elapsed = 0
                now = time.time()
                snapshots = []
                wrote = False
                delivered_event = completed({
                    "type": "userMessage", "id": "Moss", "startedAtMs": int(now * 1000),
                    "content": [{"type": "localImage", "path": str(path)}],
                }, "Kite")

                def wait(step):
                    nonlocal elapsed, wrote
                    elapsed += step
                    if case in ("read during wait", "generation changes") and not snapshots:
                        def read():
                            if case == "generation changes":
                                adapter.close()
                            snapshots.append(adapter.snapshot())

                        reader = threading.Thread(target=read, daemon=True)
                        reader.start()
                        reader.join(1)
                        self.assertEqual(len(snapshots), 1)
                        if case == "generation changes":
                            self.assertNotEqual(snapshots[0]["generation"], generation)
                        else:
                            self.assertEqual(snapshots[0]["generation"], generation)
                    if case == "read fails, live":
                        wire.outcomes["thread/read"] = "lost"
                    if case == "read fails, saved file":
                        rollout.unlink(missing_ok=True)
                    if case == "generation changes" or (
                            elapsed >= 0.4 and case in ("third look, live", "read during wait")):
                        wire.next_read_events = [delivered_event]
                    if not wrote and elapsed >= 0.4 and case == "third look, saved file":
                        wrote = True
                        row = item("UserMessage", hours=0, id="Moss",
                                   content=[{"type": "localImage", "path": str(path)}])
                        row["timestamp"] = datetime.fromtimestamp(now, timezone.utc).isoformat()
                        row["payload"]["turn_id"] = "Kite"
                        with rollout.open("ab") as stream:
                            stream.write(encode(row))

                if case == "send refused":
                    wire.outcomes["turn/start"] = "refused"
                if case == "picture later":
                    wire.status = "active"
                clock = SimpleNamespace(monotonic=lambda: elapsed, sleep=wait, time=lambda: now + elapsed)
                with patch("parlor_room.codex_adapter.time", clock):
                    answer = adapter.send_pictures("", generation, value(), records)
                self.assertEqual(answer["state"], expected)
                self.assertAlmostEqual(elapsed, seconds)
                if case in ("send refused", "picture later"):
                    self.assertEqual(answer.get("reason"), "picture_later")
                if saved:
                    self.assertEqual(wire.writes[-1]["method"], "turn/start")
                self.assertEqual(sum(row.get("method") in ("turn/start", "turn/steer", "thread/queue/add")
                                     for row in wire.writes), sends)

    def test_a_look_cut_off_by_the_limit_keeps_the_conversation(self):
        from types import SimpleNamespace
        from picture_delivery_rig import batch, value

        wire = ScriptedWebSocket(None)
        wire.status = "idle"
        wire.outcomes["turn/start"] = {"turn": {"id": "Kite"}}
        adapter = CodexAdapter(self.root / "socket", THREAD, allow_send=True)
        self.addCleanup(adapter.close)
        adapter._open = lambda: wire
        generation = adapter.snapshot()["generation"]
        elapsed = 0
        receive = wire.receive

        def wait(step):
            nonlocal elapsed
            elapsed += step

        def late(deadline):
            if elapsed and wire.writes[-1].get("method") == "thread/read":
                raise TimeoutError
            return receive(deadline)

        clock = SimpleNamespace(monotonic=lambda: elapsed, sleep=wait, time=time.time)
        with patch("parlor_room.codex_adapter.time", clock), patch.object(wire, "receive", late):
            answer = adapter.send_pictures("", generation, value(), batch())
        self.assertEqual(answer["state"], "unsure")
        self.assertEqual(adapter.snapshot()["generation"], generation)
        self.assertEqual(sum(row.get("method") == "turn/start" for row in wire.writes), 1)


if __name__ == "__main__":
    unittest.main()
