"""The read-only Codex link on Windows. Every conversation is invented, and no test starts or reaches Codex."""

import base64
import contextlib
import ctypes
import hashlib
import io
import json
import math
import os
import select
import socket
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path, PureWindowsPath
from unittest.mock import Mock, patch

from parlor_room import windows_codex, windows_pipe
from parlor_room.codex_adapter import WEBSOCKET_GUID, UnixWebSocket
from parlor_room.messages import MAX_JSON
from parlor_room.windows_codex import PipeCodexAdapter, ReadOnlyWebSocket, WindowsCodexAdapter, answer, serve_one
from test_codex_adapter import THREAD, ScriptedWebSocket
from test_windows_pipe import OTHER_ACCOUNT, unanswered

NAMES = iter(range(10 ** 6))
UNUSED = str(Path(tempfile.gettempdir()) / "unused.sock")
GENERATION, TOKEN = "a" * 32, "b" * 32
HISTORY = b'{"type":"history","generation":"' + GENERATION.encode() + b'","before":"one"}\n'


PIPE_SESSION = {"id": "demo", "label": "Demo", "provider": "codex", "read_pipe": r"\\.\pipe\sample"}


def room_session():
    """The room's own session class. Its module imports fcntl for other work, so Windows gets an empty one."""
    if os.name != "nt":
        from parlor_room.sessions import Session
        return Session
    with patch.dict(sys.modules, fcntl=types.ModuleType("fcntl")):
        from parlor_room.sessions import Session
        return Session


def conversation():
    """An app-server with one finished exchange, a queued message and a running turn."""
    server = ScriptedWebSocket("/unused")
    now = int(time.time())
    server.turns = [{"id": "turn-1", "status": "inProgress", "startedAt": now - 60}]
    server.history = [
        {"turnId": "turn-1", "item": {"id": "two", "type": "agentMessage", "text": "Sample answer"}},
        {"turnId": "turn-1", "item": {"id": "one", "type": "userMessage",
                                      "content": [{"type": "text", "text": "Sample question"}]}}]
    server.queue = [{"id": "queued-1", "input": [{"type": "text", "text": "Sample queued message"}]}]
    return server


class ReadOnlyTests(unittest.TestCase):
    """These need no Windows call, so they run on every host."""

    def setUp(self):
        self.server = conversation()
        opened = patch.object(windows_codex, "ReadOnlyWebSocket", return_value=self.server)
        opened.start()
        self.addCleanup(opened.stop)
        self.adapter = WindowsCodexAdapter(UNUSED, THREAD)
        self.addCleanup(self.adapter.close)

    def methods(self):
        return {message.get("method") for message in self.server.writes}

    def test_a_snapshot_uses_only_read_calls(self):
        state = self.adapter.snapshot()
        self.assertEqual([event["text"] for event in state["events"]], ["Sample question", "Sample answer"])
        self.assertEqual(state["status"], "Working")
        self.assertFalse(state["send"])
        self.assertNotIn("controls", state)
        self.assertEqual(self.methods(), windows_codex.READ_METHODS)

    def test_the_adapter_has_no_way_to_write(self):
        generation = self.adapter.snapshot()["generation"]
        self.server.writes.clear()
        for action in (lambda: self.adapter.send("Sample", generation),
                       lambda: self.adapter.control("stop", TOKEN, generation),
                       lambda: self.adapter.control("steer", TOKEN, generation, "Sample"),
                       lambda: self.adapter.decide("sample", "accept")):
            with self.assertRaises((RuntimeError, ValueError)):
                action()
        self.assertEqual(self.server.writes, [])
        for option in ("allow_send", "allow_controls", "allow_approvals"):
            with self.subTest(option), self.assertRaises(TypeError):
                WindowsCodexAdapter(UNUSED, THREAD, **{option: True})

    def test_the_transport_refuses_every_call_that_does_not_read(self):
        channel = object.__new__(ReadOnlyWebSocket)
        with patch.object(UnixWebSocket, "send") as sent:
            for method in ("thread/queue/add", "thread/queue/start", "thread/queue/update", "thread/queue/delete",
                           "thread/resume", "thread/start", "turn/start", "turn/steer", "turn/interrupt", None):
                with self.subTest(method), self.assertRaises(PermissionError):
                    channel.send({"id": 1, "method": method, "params": {}})
            # An answer to an approval prompt has no method.
            with self.assertRaises(PermissionError):
                channel.send({"id": 1, "result": {"decision": "accept"}})
            sent.assert_not_called()
            # A batch, and a method that is not even a name.
            for message in ([{"id": 1, "method": "turn/start"}], {"id": 1, "method": ["thread/read"]}, None):
                with self.subTest(message), self.assertRaises(PermissionError):
                    channel.send(message)
            sent.assert_not_called()
            channel.send({"id": 1, "method": "thread/read", "params": {}})
            sent.assert_called_once()

    def test_a_conversation_that_is_not_loaded_stays_so(self):
        self.server.status = "notLoaded"
        state = self.adapter.snapshot()
        self.assertEqual((state["status"], state["events"]), ("Codex unavailable", []))
        self.assertEqual(self.methods(), {"initialize", "initialized", "thread/read"})

    def test_the_bridge_answers_reads_and_nothing_else(self):
        adapter = Mock()
        adapter.snapshot.return_value = {
            "events": [{"id": "one", "text": "Sample"}], "status": "Working", "generation": GENERATION, "send": True,
            "controls": {"stop": TOKEN}, "pending": [{"id": "hidden"}], "turn_started_at": 1700000000}
        self.assertEqual(json.loads(answer(adapter, b"snapshot\n")), {
            "events": [{"id": "one", "text": "Sample"}], "status": "Working", "generation": GENERATION, "send": False,
            "turn_started_at": 1700000000})
        adapter.earlier_page.return_value = {"events": [], "earlier": None}
        self.assertEqual(json.loads(answer(adapter, HISTORY)), {"events": [], "earlier": None})
        adapter.earlier_page.assert_called_once_with(GENERATION, "one")
        adapter.reset_mock()
        for request in (b"", b"snapshot", b"snapshot other-thread\n", HISTORY[:-1], HISTORY[:-2] + b',"thread":"x"}\n',
                        b'{"type":"send","text":"Sample","generation":"' + GENERATION.encode() + b'"}\n',
                        b'{"type":"stop","token":"x","generation":"y"}\n', b"[]\n", b"{\n", b"[" * 60_000 + b"\n",
                        b" " * MAX_JSON + HISTORY):
            with self.subTest(request[:60]):
                self.assertIsNone(answer(adapter, request))
        self.assertEqual(adapter.mock_calls, [])

    def test_the_bridge_refuses_a_byte_order_mark_and_a_carriage_return(self):
        adapter = Mock()
        adapter.earlier_page.return_value = {"events": [], "earlier": None}
        mark = b"\xef\xbb\xbf"
        for request in (mark + b"snapshot\n", b"snapshot\r\n", mark + HISTORY, HISTORY[:-1] + b"\r\n", b"\r" + HISTORY,
                        HISTORY.replace(b",", b",\r", 1)):
            with self.subTest(request[:60]):
                self.assertIsNone(answer(adapter, request))
        self.assertEqual(adapter.mock_calls, [])

    def test_the_room_refuses_a_byte_order_mark_and_a_carriage_return(self):
        good = json.dumps({"events": [], "status": "Connected", "generation": GENERATION}).encode() + b"\n"
        self.enterContext(patch.object(windows_codex, "check_name", side_effect=lambda name: name))
        for reply in (b"\xef\xbb\xbf" + good, good[:-1] + b"\r\n", b"\r" + good):
            channel = Mock()
            channel.readline.return_value = reply
            with (self.subTest(reply[:20]),
                  patch.object(windows_pipe, "connect", return_value=contextlib.nullcontext(channel))):
                with self.assertRaisesRegex(RuntimeError, "invalid response"):
                    PipeCodexAdapter(PIPE_SESSION["read_pipe"]).exchange(b"snapshot\n", 1024)
        channel.readline.return_value = good
        with patch.object(windows_pipe, "connect", return_value=contextlib.nullcontext(channel)):
            self.assertEqual(PipeCodexAdapter(PIPE_SESSION["read_pipe"]).exchange(b"snapshot\n", 1024)["events"], [])

    def test_the_room_takes_no_pictures_or_files_over_a_pipe(self):
        with patch.object(windows_codex, "check_name", lambda name: name):
            room = PipeCodexAdapter(PIPE_SESSION["read_pipe"])
        # A session reads both before the first snapshot.
        self.assertEqual((room.picture_evidence, room.generated), ({}, {}))
        raw = json.dumps({"events": [], "status": "Connected", "generation": GENERATION, "send": True,
                          "pictures": True, "files": True}).encode() + b"\n"
        with patch.object(room, "round_trip", return_value=raw):
            state = room.snapshot()
        self.assertNotIn("pictures", state)
        self.assertNotIn("files", state)
        self.assertEqual((room.pictures, room.files), (False, False))

    def test_the_configuration_cannot_ask_for_more_than_reading(self):
        config = {"app_socket": UNUSED, "thread": THREAD, "read_pipe": r"\\.\pipe\sample"}
        self.assertEqual(windows_codex.check_config(dict(config)), config)
        for changed in (dict(config, send_enable_file="x"), dict(config, send=True), {"thread": THREAD}, [], None):
            with self.subTest(changed), self.assertRaisesRegex(ValueError, "only reads"):
                windows_codex.check_config(changed)

    def test_the_room_refuses_a_session_that_asks_for_more(self):
        for options in ({"send": True}, {"approvals": True}, {"send": True, "approvals": True}):
            with self.subTest(options), self.assertRaisesRegex(ValueError, "only reads"):
                room_session()(dict(PIPE_SESSION, **options))

    def test_the_room_refuses_every_action_in_a_read_only_session(self):
        with patch.object(windows_codex, "check_name", lambda name: name):
            session = room_session()(PIPE_SESSION)
        description = session.description()
        self.assertEqual((description["send"], description["approvals"]), (False, False))
        # The adapter would refuse as well. The room must not even ask it.
        with patch.object(session, "adapter") as adapter:
            with self.assertRaisesRegex(ValueError, "Send from the terminal"):
                session.send("Sample", GENERATION)
            for action in ("stop", "run", "edit", "delete", "steer"):
                with self.subTest(action), self.assertRaisesRegex(ValueError, "Use the terminal controls"):
                    session.control(action, TOKEN, GENERATION, "Sample")
            for decision in ("accept", "decline"):
                with self.subTest(decision), self.assertRaisesRegex(ValueError, "Answer in the terminal"):
                    session.decide("sample", decision)
        self.assertEqual(adapter.mock_calls, [])


class SocketPathTests(unittest.TestCase):
    """The two forms of the socket path. Every Windows call is replaced, so these run on every host."""

    @staticmethod
    def long_path(size):
        start, end = "C:\\parlor\\", "\\sample.sock"
        return start + "a" * (size - len(start) - len(end)) + end

    def test_only_the_file_open_gets_the_prefix(self):
        plain = self.long_path(104)
        literal = windows_codex.LITERAL + plain
        self.assertEqual(len(plain.encode()), 104)
        self.assertEqual(windows_codex.socket_paths(literal), (plain, literal))
        self.assertEqual(windows_codex.unix_address(plain).path, plain.encode())
        with self.assertRaisesRegex(ValueError, "too long for Windows"):
            windows_codex.unix_address(literal)

    def test_a_name_that_windows_would_change_keeps_the_prefix(self):
        for plain in ("C:\\parlor\\control.\\sample.sock", "C:\\parlor \\control\\sample.sock",
                      "C:\\parlor\\sample.sock."):
            with self.subTest(plain):
                literal = windows_codex.LITERAL + plain
                self.assertEqual(windows_codex.socket_paths(literal), (literal, literal))

    def test_the_connection_uses_both_forms_while_the_folder_is_held(self):
        plain, held, connected = self.long_path(104), [], []
        literal = PureWindowsPath(windows_codex.LITERAL + plain)

        @contextlib.contextmanager
        def private_folder(*_):
            held.append(True)
            try:
                yield literal.parent
            finally:
                held.clear()

        def connect(_, address):
            connected.append((address.path, list(held)))
        with (patch.object(windows_pipe, "process_identity"), patch.object(windows_codex, "DeadlineSocket"),
              patch.object(windows_codex, "private_folder", private_folder),
              patch.object(windows_codex, "open_unfollowed") as opened,
              patch.object(windows_codex, "link_tag", return_value=windows_codex.IO_REPARSE_TAG_AF_UNIX),
              patch.object(windows_codex, "connect_socket", connect), patch.object(windows_codex, "check_server")):
            windows_codex.open_socket(Path("control") / literal.name, math.inf)
        opened.assert_called_once_with(windows_codex.LITERAL + plain, windows_codex.FILE_READ_ATTRIBUTES)
        self.assertEqual(connected, [(plain.encode(), [True])])
        self.assertEqual(held, [])


class AppServer:
    """A stand-in for a Codex app-server: the real socket and WebSocket upgrade, with an invented conversation."""

    def __init__(self, path, server):
        self.server = server
        self.received = b""
        self.listener = socket.socket(windows_codex.AF_UNIX, socket.SOCK_STREAM)
        address = windows_codex.unix_address(str(path))
        if windows_codex.WINSOCK.bind(ctypes.c_size_t(self.listener.fileno()), ctypes.byref(address),
                                      ctypes.sizeof(address)):
            raise windows_pipe.failure()
        self.listener.listen(5)

    def accept(self):
        # Python cannot accept on this address type either.
        accept = windows_codex.WINSOCK.accept
        accept.restype, accept.argtypes = ctypes.c_size_t, [ctypes.c_size_t, ctypes.c_void_p, ctypes.c_void_p]
        handle = accept(self.listener.fileno(), None, None)
        if handle == ctypes.c_size_t(-1).value:
            raise windows_pipe.failure()
        return socket.socket(windows_codex.AF_UNIX, socket.SOCK_STREAM, 0, fileno=handle)

    def run(self):
        """Serve one connection until the client leaves."""
        with contextlib.suppress(OSError, EOFError), self.accept() as channel:
            channel.settimeout(10)
            with channel.makefile("rb") as stream:
                key = b""
                while (line := stream.readline().strip()):
                    if line.lower().startswith(b"sec-websocket-key:"):
                        key = line.split(b":", 1)[1].strip()
                channel.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                                b"Sec-WebSocket-Accept: "
                                + base64.b64encode(hashlib.sha1(key + WEBSOCKET_GUID).digest()) + b"\r\n\r\n")
                while True:
                    self.server.send(json.loads(self.frame(stream)))
                    while self.server.responses:
                        data = json.dumps(self.server.responses.popleft()).encode()
                        channel.sendall(b"\x81\x7f" + len(data).to_bytes(8, "big") + data)

    @staticmethod
    def frame(stream):
        def take(size):
            data = stream.read(size)
            if len(data) != size:
                raise EOFError
            return data
        size = take(2)[1] & 127
        if size >= 126:
            size = int.from_bytes(take(2 if size == 126 else 8), "big")
        mask = take(4)
        return bytes(value ^ mask[index % 4] for index, value in enumerate(take(size)))


@unittest.skipUnless(os.name == "nt", "the link needs Windows")
class WindowsLinkTests(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.sid = windows_pipe.process_identity(os.getpid()).sid
        self.folder = Path(holder.name) / "control"
        self.make_folder(self.folder)
        self.path = self.folder / "sample.sock"

    def make_folder(self, folder):
        """The folder that Codex makes for its socket: this account only, passed on to the contents."""
        with windows_pipe.private_descriptor(self.sid, inherit="OICI") as descriptor:
            attributes = windows_pipe.SecurityAttributes(
                ctypes.sizeof(windows_pipe.SecurityAttributes), descriptor, False)
            windows_pipe.check(windows_pipe.KERNEL.CreateDirectoryW(ctypes.c_wchar_p(str(folder)),
                                                                   ctypes.byref(attributes)))

    def app_server(self, path=None):
        server = AppServer(path or self.path, conversation())
        self.addCleanup(server.listener.close)
        return server

    def socket_file(self):
        """The file of a server that has ended."""
        self.app_server().listener.close()

    def start(self, target, *arguments):
        thread = threading.Thread(target=target, args=arguments)
        thread.start()
        self.addCleanup(thread.join, 15)

    def assert_nothing_sent(self, server):
        """The client connected at most, and left without one byte."""
        if not select.select([server.listener], [], [], 5)[0]:
            return
        with server.accept() as channel:
            channel.settimeout(5)
            try:
                self.assertEqual(channel.recv(1), b"")
            except ConnectionError:
                pass  # Windows may report an early close as a reset.

    def test_the_room_reads_an_invented_conversation_through_both_connections(self):
        server = self.app_server()
        self.start(server.run)
        adapter = WindowsCodexAdapter(str(self.path), THREAD)
        self.addCleanup(adapter.close)
        name = rf"\\.\pipe\parlor-room-codex-{os.getpid()}-{next(NAMES)}"
        pipe = windows_pipe.PipeServer(name)
        self.addCleanup(pipe.close)
        self.start(lambda: [serve_one(pipe, adapter, 10) for _ in range(2)])
        room = PipeCodexAdapter(name)
        state = room.snapshot()
        self.assertEqual([event["text"] for event in state["events"]], ["Sample question", "Sample answer"])
        self.assertEqual((state["status"], state["send"], state["pending"]), ("Working", False, []))
        self.assertNotIn("controls", state)
        page = room.earlier_page(state["generation"], "two")
        self.assertEqual([event["text"] for event in page["events"]], ["Sample question"])
        self.assertLessEqual({message["method"] for message in server.server.writes}, windows_codex.READ_METHODS)

    def test_the_room_refuses_to_write_before_it_connects(self):
        room = PipeCodexAdapter(r"\\.\pipe\parlor-room-sample")
        with patch.object(windows_pipe, "connect") as connect:
            for action in (lambda: room.send("Sample", GENERATION), lambda: room.control("stop", TOKEN, GENERATION),
                           lambda: room.control("steer", TOKEN, GENERATION, "Sample"),
                           lambda: room.decide("sample", "accept")):
                with self.assertRaises(ValueError):
                    action()
            connect.assert_not_called()

    def test_the_room_ignores_a_bridge_that_claims_it_can_send(self):
        room = PipeCodexAdapter(r"\\.\pipe\parlor-room-sample")
        raw = json.dumps({"events": [], "status": "Connected", "generation": GENERATION, "send": True,
                          "controls": {"stop": TOKEN}}).encode() + b"\n"
        with patch.object(room, "round_trip", return_value=raw):
            state = room.snapshot()
        self.assertFalse(state["send"])
        self.assertNotIn("controls", state)

    def test_one_bad_request_does_not_stop_the_bridge(self):
        name = rf"\\.\pipe\parlor-room-codex-{os.getpid()}-{next(NAMES)}"
        pipe, adapter = windows_pipe.PipeServer(name), Mock()
        self.addCleanup(pipe.close)
        adapter.snapshot.return_value = {"events": [], "status": "Connected", "generation": GENERATION}
        adapter.earlier_page.side_effect = ValueError("The conversation changed")
        self.start(lambda: [serve_one(pipe, adapter, 10) for _ in range(4)])
        for request in (b"{\n", HISTORY, b'{"type":"send","text":"Sample","generation":"x"}\n'):
            with windows_pipe.connect(name, 5) as channel:
                channel.sendall(request, 5)
                self.assertEqual(channel.readline(100, 5), b"")
        self.assertEqual(PipeCodexAdapter(name).snapshot()["status"], "Connected")

    def bridge(self, requests):
        """Serve this many requests on another thread, and return the room's side."""
        name = rf"\\.\pipe\parlor-room-codex-{os.getpid()}-{next(NAMES)}"
        pipe, adapter = windows_pipe.PipeServer(name), WindowsCodexAdapter(str(self.path), THREAD)
        self.addCleanup(adapter.close)
        self.addCleanup(pipe.close)
        self.start(lambda: [serve_one(pipe, adapter, 10) for _ in range(requests)])
        return PipeCodexAdapter(name), adapter

    def assert_stall_then_answer(self, bridge, most, end_stall):
        """The room hears in time that Codex did not answer, and the next request is served."""
        room, adapter = bridge
        started = time.monotonic()
        self.assertEqual(room.snapshot()["status"], "Codex unavailable")
        self.assertLess(time.monotonic() - started, most)
        end_stall()
        state = room.snapshot()
        self.assertEqual((state["status"], len(state["events"])), ("Working", 2))
        # The stand-in serves its connection until the client leaves.
        adapter.close()

    def short_waits(self, **seconds):
        for name, value in seconds.items():
            change = patch.object(windows_codex, name, value)
            change.start()
            self.addCleanup(change.stop)

    @staticmethod
    def under_way(*_):
        """Windows reports a connection that has begun. Nothing was begun, so it never completes."""
        ctypes.set_last_error(windows_codex.WSAEWOULDBLOCK)
        return windows_codex.SOCKET_ERROR

    def test_a_connection_that_is_refused_later_is_refused(self):
        self.socket_file()
        with (patch.object(windows_codex.WINSOCK, "connect", self.under_way),
              patch.object(windows_codex.select, "select", lambda _, __, sockets, wait: ([], [], sockets)),
              self.assertRaisesRegex(ConnectionError, "refused")):
            windows_codex.open_socket(self.path, math.inf)

    def test_every_wait_ends_by_the_deadline(self):
        with windows_codex.DeadlineSocket() as channel:
            channel.settimeout(5)
            self.assertEqual(channel.gettimeout(), 5)
            channel.deadline = time.monotonic() + 1
            channel.settimeout(5)
            self.assertLessEqual(channel.gettimeout(), 1)
            channel.deadline = time.monotonic() - 1
            with self.assertRaisesRegex(TimeoutError, "in time"):
                channel.settimeout(5)

    def test_a_server_that_stalls_the_connection_does_not_hold_the_bridge(self):
        self.short_waits(OPEN_SECONDS=0.4)
        self.socket_file()
        with (patch.object(windows_codex.WINSOCK, "connect", self.under_way),
              self.assertRaisesRegex(TimeoutError, "did not connect in time")):
            windows_codex.open_socket(self.path, math.inf)
        self.path.unlink()
        server = self.app_server()
        self.start(server.run)
        stall = patch.object(windows_codex.WINSOCK, "connect", self.under_way)
        stall.start()
        self.addCleanup(patch.stopall)
        self.assert_stall_then_answer(self.bridge(2), 2, stall.stop)

    def test_a_server_that_never_accepts_does_not_hold_the_bridge(self):
        # Windows completes the connection by itself, so the stall comes with the WebSocket upgrade.
        self.short_waits(OPEN_SECONDS=0.4)
        server = self.app_server()
        self.assert_stall_then_answer(self.bridge(2), 2,
                                      lambda: self.start(lambda: [server.run() for _ in range(2)]))

    def test_many_slow_answers_do_not_add_up_past_the_deadline(self):
        # Each answer comes well within the time for one call.
        self.short_waits(REQUEST_SECONDS=1.5, REPLY_RESERVE=0.5)
        server, delay = self.app_server(), [0.4]
        real = server.server.send

        def slow(message):
            time.sleep(delay[0])
            real(message)
        server.server.send = slow
        self.start(lambda: [server.run() for _ in range(2)])
        self.assert_stall_then_answer(self.bridge(2), 2, lambda: delay.__setitem__(0, 0))

    def test_an_open_connection_gets_the_deadline_of_each_request(self):
        server = self.app_server()
        self.start(server.run)
        adapter = WindowsCodexAdapter(str(self.path), THREAD)
        self.addCleanup(adapter.close)
        adapter.start_request(time.monotonic() + 5)
        self.assertEqual(adapter.snapshot()["status"], "Working")
        adapter.start_request(time.monotonic() - 1)
        self.assertEqual(adapter.snapshot()["status"], "Codex unavailable")

    def test_a_folder_that_others_may_open_is_refused(self):
        # A plain folder inherits its access list. It never has the protected, single-entry list.
        folder = self.folder.parent / "plain"
        folder.mkdir()
        self.app_server(folder / "sample.sock")
        with patch.object(windows_codex.WINSOCK, "connect") as connect:
            with self.assertRaisesRegex(PermissionError, "or may open it"):
                windows_codex.open_socket(folder / "sample.sock", math.inf)
            connect.assert_not_called()

    def test_a_folder_of_another_account_is_refused(self):
        security = f"O:{OTHER_ACCOUNT}D:P(A;OICI;FA;;;{self.sid})"
        with (patch.object(windows_pipe, "object_security", return_value=security),
              self.assertRaisesRegex(PermissionError, "Another account owns")):
            windows_codex.open_socket(self.path, math.inf)

    def test_the_folder_cannot_be_replaced_while_the_bridge_connects(self):
        # No server listens here: its open socket could hold the folder too, and hide a missing check.
        self.socket_file()
        refused = []

        def swap(*_):
            self.assertRaises(PermissionError, self.folder.rename, self.folder.with_name("moved"))
            refused.append(True)
            ctypes.set_last_error(10061)
            return windows_codex.SOCKET_ERROR
        with patch.object(windows_codex.WINSOCK, "connect", swap), self.assertRaises(ConnectionRefusedError):
            windows_codex.open_socket(self.path, math.inf)
        self.assertEqual(refused, [True])
        self.folder.rename(self.folder.with_name("moved"))

    def test_a_folder_on_the_way_cannot_be_replaced_between_two_steps(self):
        # While the parent is checked and the folder is not yet open, nobody may put a link in place of the parent.
        real, opened, parent = windows_pipe.KERNEL.CreateFileW, [], self.folder.parent

        def spy(path, *arguments):
            if path == windows_codex.LITERAL + str(self.folder):
                self.assertRaises(PermissionError, parent.rename, parent.with_name(parent.name + "-moved"))
            opened.append(path)
            return real(path, *arguments)
        with patch.object(windows_pipe.KERNEL, "CreateFileW", spy), windows_codex.private_folder(self.folder, self.sid):
            pass
        steps = [*reversed(self.folder.parents), self.folder]
        self.assertEqual(opened, [windows_codex.LITERAL + str(step) for step in steps])

    def assert_refused_unopened(self, path, message):
        """The path is refused when the bridge starts and at every connection, before Windows opens anything."""
        with (patch.object(windows_pipe.KERNEL, "CreateFileW") as opened,
              patch.object(windows_pipe, "process_identity", return_value=Mock(sid=self.sid))):
            for action in (lambda: windows_codex.check_local(path), lambda: windows_codex.open_socket(path, math.inf)):
                with self.assertRaisesRegex(ValueError, message):
                    action()
            self.assertEqual(WindowsCodexAdapter(path, THREAD).snapshot()["status"], "Codex unavailable")
            opened.assert_not_called()

    def test_a_path_without_a_drive_is_refused_before_windows_hears_of_it(self):
        with (patch.object(windows_pipe.KERNEL, "QueryDosDeviceW") as device,
              patch.object(windows_pipe.KERNEL, "GetDriveTypeW") as kind):
            for path in (r"\\example\share\sample.sock", "//example/share/sample.sock", r"\\?\UNC\example\share\a.sock",
                         r"\\?\C:\folder\a.sock", r"\\.\C:\folder\a.sock",
                         r"\\?\GLOBALROOT\Device\Mup\example\share\a.sock", r"C:\folder\..\a.sock"):
                with self.subTest(path):
                    self.assert_refused_unopened(path, "full path on a local disk")
            device.assert_not_called()
            kind.assert_not_called()

    def test_a_drive_that_is_not_a_fixed_local_disk_is_refused(self):
        def stands_for(device):
            def query(drive, buffer, size):
                self.assertEqual((drive, size), ("Z:", len(buffer)))
                buffer.value = device or ""
                return len(buffer.value)
            return patch.object(windows_pipe.KERNEL, "QueryDosDeviceW", query)
        path, removable, remote = r"Z:\folder\sample.sock", 2, 4
        for device in (r"\Device\LanmanRedirector\;Z:0000000000000001\example\share", r"\Device\Mup\example\share",
                       r"\Device\WebDavRedirector\;Z:1\example\share", r"\??\UNC\example\share", r"\??\C:\folder",
                       r"\Device\CdRom0", r"\Device\HarddiskVolume1\..\Mup", None):
            # Windows is not even asked for the type of these drives.
            with (self.subTest(device), stands_for(device),
                  patch.object(windows_pipe.KERNEL, "GetDriveTypeW") as kind):
                self.assert_refused_unopened(path, "fixed disk of this computer")
                kind.assert_not_called()
        for number in (0, 1, removable, remote):
            with (self.subTest(number), stands_for(r"\Device\HarddiskVolume1"),
                  patch.object(windows_pipe.KERNEL, "GetDriveTypeW", return_value=number)):
                self.assert_refused_unopened(path, "fixed disk of this computer")

    def test_a_path_through_a_link_is_refused_without_following_it(self):
        import _winapi  # Only Windows has it, and it makes a junction without administrator rights.
        self.socket_file()
        link = self.folder.with_name("link")
        _winapi.CreateJunction(str(self.folder), str(link))
        self.addCleanup(link.rmdir)
        self.assertTrue((link / self.path.name).parent.is_dir(), "The link works")
        nested = self.folder.with_name("outer")
        _winapi.CreateJunction(str(self.folder.parent), str(nested))
        self.addCleanup(nested.rmdir)
        for path in (link / self.path.name, nested / self.folder.name / self.path.name):
            real, opened = windows_pipe.KERNEL.CreateFileW, []

            def spy(name, *arguments):
                opened.append(name)
                return real(name, *arguments)
            with (self.subTest(path.name), patch.object(windows_pipe.KERNEL, "CreateFileW", spy),
                  self.assertRaisesRegex(ValueError, "goes through a link")):
                windows_codex.open_socket(path, math.inf)
            first_link = link if link in path.parents else nested
            self.assertEqual(opened[-1], windows_codex.LITERAL + str(first_link))

    def test_a_file_that_is_not_a_socket_is_refused(self):
        self.path.write_text("sample")
        with (patch.object(windows_codex.WINSOCK, "connect") as connect,
              self.assertRaisesRegex(ValueError, "does not point to a socket")):
            windows_codex.open_socket(self.path, math.inf)
        connect.assert_not_called()

    def test_a_folder_that_turns_out_to_be_remote_is_refused_before_its_details_are_read(self):
        real = windows_pipe.KERNEL.GetFileInformationByHandleEx

        def remote(handle, kind, *arguments):
            return 1 if kind == windows_codex.REMOTE_PROTOCOL_INFO else real(handle, kind, *arguments)

        def unknown(handle, kind, *arguments):
            if kind != windows_codex.REMOTE_PROTOCOL_INFO:
                return real(handle, kind, *arguments)
            ctypes.set_last_error(5)
            return 0

        def moved(handle, buffer, size, flags):
            buffer.value = r"\\?\UNC\example\share\control"
            return len(buffer.value)
        for name, call, error in (("GetFileInformationByHandleEx", remote, "on a network"),
                                  ("GetFileInformationByHandleEx", unknown, None),
                                  ("GetFinalPathNameByHandleW", moved, "full path on a local disk")):
            with (self.subTest(error), patch.object(windows_pipe.KERNEL, name, call),
                  patch.object(windows_pipe, "object_security") as details):
                with (self.assertRaisesRegex(ValueError, error) if error else self.assertRaises(PermissionError)):
                    windows_codex.open_socket(self.path, math.inf)
                details.assert_not_called()

    def test_the_bridge_does_not_start_with_a_network_path(self):
        config = self.folder.with_name("owner.json")
        config.write_text(json.dumps({"app_socket": r"\\example\share\sample.sock", "thread": THREAD,
                                      "read_pipe": r"\\.\pipe\sample"}))
        errors = io.StringIO()
        with (patch.object(sys, "argv", ["windows_codex", str(config)]), contextlib.redirect_stderr(errors),
              patch.object(windows_codex, "PipeServer") as server, self.assertRaises(SystemExit)):
            windows_codex.main()
        self.assertIn("full path on a local disk", errors.getvalue())
        server.assert_not_called()

    def test_a_server_process_of_another_account_is_refused_before_anything_is_sent(self):
        server = self.app_server()
        real, calls = windows_pipe.process_identity, []

        def lookup(pid):
            calls.append(pid)
            identity = real(pid)
            return identity if len(calls) == 1 else windows_pipe.PeerIdentity(pid, identity.started, OTHER_ACCOUNT)
        with patch.object(windows_pipe, "process_identity", lookup):
            with self.assertRaisesRegex(PermissionError, "belongs to another account"):
                ReadOnlyWebSocket(str(self.path))
        self.assertEqual(calls, [os.getpid()] * 2)
        self.assert_nothing_sent(server)

    def test_a_server_process_that_windows_does_not_name_is_refused(self):
        real = windows_codex.WINSOCK.WSAIoctl

        def failed(*arguments):
            real(*arguments)
            ctypes.set_last_error(10045)
            return windows_codex.SOCKET_ERROR
        for label, call in (("failed", failed), ("no process", lambda *_: 0)):
            with self.subTest(label):
                path = self.folder / f"{label}.sock"
                server = self.app_server(path)
                with patch.object(windows_codex.WINSOCK, "WSAIoctl", call), self.assertRaises(OSError):
                    ReadOnlyWebSocket(str(path))
                self.assert_nothing_sent(server)

    def test_an_unanswered_path_or_owner_lookup_is_refused(self):
        self.app_server()
        for library, name in ((windows_pipe.KERNEL, "GetFinalPathNameByHandleW"),
                              (windows_pipe.ADVAPI, "ConvertSecurityDescriptorToStringSecurityDescriptorW")):
            with self.subTest(name), unanswered(library, name), self.assertRaises(OSError):
                windows_codex.open_socket(self.path, math.inf)

    def test_a_missing_server_is_unavailable(self):
        adapter = WindowsCodexAdapter(str(self.path), THREAD)
        self.assertEqual(adapter.snapshot()["status"], "Codex unavailable")

    def test_a_path_that_windows_would_cut_off_is_refused(self):
        # The path needs a final zero byte, so the longest one is a byte shorter than the field.
        longest = "a" * (windows_codex.SOCKET_PATH_BYTES - 1)
        self.assertEqual(windows_codex.unix_address(longest).path, longest.encode())
        with self.assertRaisesRegex(ValueError, "too long for Windows"):
            windows_codex.unix_address(longest + "a")
        with self.assertRaisesRegex(ValueError, "zero byte"):
            windows_codex.unix_address("sample\0.sock")


if __name__ == "__main__":
    unittest.main()
