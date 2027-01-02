"""The read-only Codex link on Windows. Every conversation is invented, and no test starts or reaches Codex."""

import contextlib
import io
import json
import math
import os
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path, PureWindowsPath
from unittest.mock import MagicMock, Mock, patch

from parlor_room import windows_codex, windows_pipe
from parlor_room.codex_adapter import UnixWebSocket
from parlor_room.messages import MAX_JSON
from parlor_room.windows_codex import PipeCodexAdapter, ReadOnlyWebSocket, WindowsCodexAdapter, answer, serve_one
from test_codex_adapter import THREAD, ScriptedWebSocket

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


class BridgeCommand(unittest.TestCase):
    """Runs the bridge command with an invented configuration. It holds no test of its own."""

    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.folder = Path(holder.name)
        # A test computer may run everything as administrator, and other systems do not have this call.
        self.replace(windows_codex.ctypes, "windll", Mock(**{"shell32.IsUserAnAdmin.return_value": 0}), create=True)
        # The bridge serves for ever, so the first request ends it as Ctrl+C would.
        self.serve = self.replace(windows_codex, "serve_one", Mock(side_effect=KeyboardInterrupt))

    def replace(self, target, name, value, **options):
        change = patch.object(target, name, value, **options)
        change.start()
        self.addCleanup(change.stop)
        return value

    def start_bridge(self, app_socket, pipe=PIPE_SESSION["read_pipe"]):
        """The exit status and what the owner reads. The status is None for a bridge that came to serve."""
        config, errors = self.folder / "owner.json", io.StringIO()
        config.write_text(json.dumps({"app_socket": app_socket, "thread": THREAD, "read_pipe": pipe}), encoding="utf-8")
        with patch.object(sys, "argv", ["windows_codex", str(config)]), contextlib.redirect_stderr(errors):
            try:
                windows_codex.main()
            except KeyboardInterrupt:
                return None, errors.getvalue()
            except SystemExit as stop:
                return stop.code, errors.getvalue()


class BridgeStartTests(BridgeCommand):
    """Every Windows call is replaced, so these run on every host."""

    def setUp(self):
        super().setUp()
        self.replace(windows_codex, "check_name", lambda name: name)
        self.replace(windows_codex, "check_local", lambda path: None)
        self.replace(windows_pipe, "process_identity", Mock())
        self.opened = self.replace(windows_codex, "private_folder", Mock(side_effect=FileNotFoundError))
        self.server = self.replace(windows_codex, "PipeServer", MagicMock())

    @staticmethod
    def folder_for(size, letter, root, separator):
        """A folder below `root` in which the path of `sample.sock` takes this many bytes."""
        room = size - len((root + separator + "sample.sock").encode())
        count, rest = divmod(room, len(letter.encode()))
        return root + letter * count + "a" * rest

    def test_the_length_of_the_real_address_decides_before_the_bridge_serves(self):
        root = Path(tempfile.gettempdir()).anchor
        for letter in ("a", "\u00e9", "\U0001f600"):
            for size, status in ((107, None), (108, 2)):
                # A short name can stand for a long one, and the other way round. A missing folder counts as written.
                for label, written, real in (("missing", size, None), ("longer", 60, size), ("shorter", 150, size)):
                    with self.subTest(letter=letter, size=size, folder=label):
                        self.server.reset_mock()
                        path = self.folder_for(written, letter, root, os.sep) + os.sep + "sample.sock"
                        self.assertEqual(len(path.encode()), written)
                        self.opened.side_effect = FileNotFoundError if real is None else None
                        if real is not None:
                            folder = windows_codex.LITERAL + self.folder_for(real, letter, "C:\\", "\\")
                            self.opened.return_value = contextlib.nullcontext(PureWindowsPath(folder))
                        found, message = self.start_bridge(path)
                        self.assertEqual(found, status, message)
                        self.assertEqual(self.server.called, status is None)
                        if status is not None:
                            self.assertRegex(message, "shorter path")
                            self.assertIn("app_socket", message)

    def test_a_pipe_that_windows_does_not_create_ends_with_advice(self):
        for code, may_be_taken in ((5, True), (231, True), (8, False), (None, False)):
            with self.subTest(code):
                error = OSError("Sample failure")
                error.winerror = code
                self.server.side_effect = error
                status, message = self.start_bridge(UNUSED)
                self.assertEqual(status, 2)
                self.assertIn("Sample failure", message)
                self.assertEqual("another copy" in message, may_be_taken)
                self.assertEqual("read_pipe" in message, may_be_taken)
                self.assertIn("console session" if may_be_taken else "start the bridge again", message)
        self.serve.assert_not_called()

    def test_the_bridge_starts_before_the_conversation_loads(self):
        codex, seen = conversation(), []
        codex.status = "notLoaded"
        self.replace(windows_codex, "ReadOnlyWebSocket", Mock(return_value=codex))

        def serve(_, adapter):
            seen.append(adapter.snapshot()["status"])
            if len(seen) == 2:
                raise KeyboardInterrupt
            codex.status = "active"
        self.serve.side_effect = serve
        self.assertEqual(self.start_bridge(UNUSED), (None, ""))
        self.assertEqual(seen, ["Codex unavailable", "Working"])


@unittest.skipUnless(os.name == "nt", "named pipes need Windows")
class HeldPipeTests(BridgeCommand):
    def test_a_second_bridge_explains_itself_and_the_first_still_answers(self):
        name = rf"\\.\pipe\parlor-room-start-{os.getpid()}"
        path = str(self.folder / "sample.sock")
        first, adapter = windows_pipe.PipeServer(name), Mock()
        self.addCleanup(first.close)
        adapter.snapshot.return_value = {"events": [], "status": "Connected", "generation": GENERATION}
        status, message = self.start_bridge(path, name)
        self.assertEqual(status, 2)
        self.assertIn("another copy", message)
        self.assertIn("read_pipe", message)
        # `serve_one` of the module is replaced for the command. The first bridge uses the real one.
        thread = threading.Thread(target=serve_one, args=(first, adapter, 10))
        thread.start()
        self.addCleanup(thread.join, 15)
        self.assertEqual(PipeCodexAdapter(name).snapshot()["status"], "Connected")
        # The advice works: another name starts beside the first bridge.
        self.assertEqual(self.start_bridge(path, name + "-other"), (None, ""))


if __name__ == "__main__":
    unittest.main()
