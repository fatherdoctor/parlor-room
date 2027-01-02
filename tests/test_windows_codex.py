"""The read-only Codex link on Windows. Every conversation is invented, and no test starts or reaches Codex."""

import contextlib
import ctypes
import io
import json
import math
import os
import subprocess
import sys
import tempfile
import time
import types
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PureWindowsPath
from unittest.mock import MagicMock, Mock, patch
from uuid import UUID

from parlor_room import windows_codex, windows_pipe
from parlor_room.codex_adapter import UnixWebSocket
from parlor_room.messages import MAX_JSON
from parlor_room.windows_codex import PipeCodexAdapter, ReadOnlyWebSocket, WindowsCodexAdapter, answer, serve_one
from test_codex_adapter import ScriptedWebSocket

# The paired fixtures import the room, which imports fcntl for unrelated Unix work.
with patch.dict(sys.modules, fcntl=types.ModuleType("fcntl")) if os.name == "nt" else contextlib.nullcontext():
    from test_codex_rollout import paired, shown
    from test_transcript_codex import THREAD, encode, meta, said, told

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
    """An app-server with a saved exchange and a running turn."""
    server = ScriptedWebSocket(None)
    server.return_thread = THREAD
    root = Path(os.environ["CODEX_HOME"]) / "sessions"
    root.mkdir(exist_ok=True)
    path = root / "rollout.jsonl"
    path.write_bytes(encode(meta()) + encode(told("Sample question", "user", id="one"))
                     + encode(told("Sample answer", id="two")))
    server.settings = dict(path=str(path), activeTurnId="turn-1")
    return server


# What Python on Windows does not have, taken away in a new process, so each host can run this check.
BARE_IMPORT = """
import os, socket, socketserver, sys
for name in ("fcntl", "pwd", "grp", "termios", "resource"):
    sys.modules[name] = None
bare = {socketserver: [name for name in dir(socketserver) if "Unix" in name], socket: ["AF_UNIX", "SO_PEERCRED"],
        os: ["geteuid", "getuid", "O_NOFOLLOW", "O_DIRECTORY", "O_CLOEXEC", "O_NONBLOCK"]}
for owner, names in bare.items():
    for name in names:
        if hasattr(owner, name):
            delattr(owner, name)
import parlor_room.windows_codex
"""


class StartTests(unittest.TestCase):
    def test_the_bridge_is_imported_without_the_parts_that_windows_lacks(self):
        done = subprocess.run([sys.executable, "-B", "-c", BARE_IMPORT], cwd=Path(__file__).resolve().parents[1],
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)


class ReadOnlyTests(unittest.TestCase):
    """These need no Windows call, so they run on every host."""

    def setUp(self):
        home = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, CODEX_HOME=home))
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
        self.assertEqual(self.methods(), {"initialize", "initialized", "thread/read"})
        for message in self.server.writes:
            if message["method"] == "thread/read":
                self.assertIs(message["params"]["includeTurns"], False)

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

    def test_only_reads_can_leave_the_pipe_client(self):
        with patch.object(windows_codex, "check_name", lambda name: name):
            room = PipeCodexAdapter(PIPE_SESSION["read_pipe"])
        with patch.object(windows_pipe, "connect") as connect:
            for action in ("send", "stop", "steer", "edit_queued", "remove_queued", "wake", "put_file"):
                request = json.dumps(dict(type=action, generation=GENERATION, before="one")).encode() + b"\n"
                with self.subTest(action), self.assertRaises(ValueError):
                    room.round_trip(request, 1024)
            connect.assert_not_called()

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
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        # A test computer may run everything as administrator, and other systems do not have this call.
        self.replace(windows_codex.ctypes, "windll", Mock(**{"shell32.IsUserAnAdmin.return_value": 0}), create=True)
        # The bridge serves for ever, so the first request ends it as Ctrl+C would.
        self.serve = self.replace(windows_codex, "serve_one", Mock(side_effect=KeyboardInterrupt))

    def replace(self, target, name, value, **options):
        return self.enterContext(patch.object(target, name, value, **options))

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
                        self.assertEqual("app_socket" in message, status is not None)

    def test_a_pipe_that_windows_does_not_create_ends_with_advice(self):
        for code, may_be_taken in ((5, True), (231, True), (8, False), (None, False)):
            with self.subTest(code):
                error = OSError("Sample failure")
                error.winerror = code
                self.server.side_effect = error
                status, message = self.start_bridge(UNUSED)
                self.assertEqual(status, 2)
                self.assertIn("Sample failure", message)
                self.assertEqual("read_pipe" in message, may_be_taken)
        self.serve.assert_not_called()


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
        self.assertIn("read_pipe", message)
        # `serve_one` of the module is replaced for the command. The first bridge uses the real one.
        worker = self.enterContext(ThreadPoolExecutor(1)).submit(serve_one, first, adapter, 10)
        self.assertEqual(PipeCodexAdapter(name).snapshot()["status"], "Connected")
        worker.result()
        # The advice works: another name starts beside the first bridge.
        self.assertEqual(self.start_bridge(path, name + "-other"), (None, ""))


class SavedPipeTests(unittest.TestCase):
    """The recorded rows in paired() are also checked against RPC in test_codex_read_bridge."""

    def setUp(self):
        self.data, _, _, self.expected = paired(int(time.time()))
        self.wire = ScriptedWebSocket(None)
        self.wire.socket = Mock()
        self.wire.return_thread = THREAD
        self.wire.status = "idle"

    def owner(self, home, path):
        self.wire.settings = dict(path=str(path))
        with patch.dict(os.environ, CODEX_HOME=str(home)):
            owner = WindowsCodexAdapter(UNUSED, THREAD)
        owner._open = lambda: self.wire
        self.addCleanup(owner.close)
        return owner

    def fake_disk(self):
        self.home = PureWindowsPath(r"C:\sample")
        self.path = self.home / "sessions" / "folder" / "rollout.jsonl"
        self.drive, self.volume, self.number = 3, 5, 7
        self.link, self.account, self.links = None, "Moss", 1
        self.held = []
        kernel = Mock()

        def device(drive, buffer, size):
            buffer.value = r"\Device\HarddiskVolume1"
            return 1

        kernel.QueryDosDeviceW.side_effect = device
        kernel.GetDriveTypeW.side_effect = lambda drive: self.drive
        kernel.GetFileType.return_value = 1

        @contextlib.contextmanager
        def opened(name, access):
            path = PureWindowsPath(name.removeprefix(windows_codex.LITERAL))
            self.assertTrue(all(parent in self.held for parent in path.parents))
            # Without a right to the data, Windows would let anyone rename what this handle should hold.
            self.assertEqual(access, windows_pipe.GENERIC_READ if path == self.path else windows_codex.READ_FOLDER)
            self.held.append(path)
            try:
                yield path
            finally:
                self.assertEqual(self.held.pop(), path)

        def information(handle, kind, result):
            if isinstance(result, windows_codex.FileStandardInfo):
                result.directory = handle != self.path
                result.links, result.size = self.links, len(self.data)
            else:
                result.volume = self.volume
                result.identifier[-1] = self.number
            return result

        def reader(handle):
            self.assertEqual(handle, self.path)
            self.assertIn(handle, self.held)
            return io.BytesIO(self.data)

        self.enterContext(patch.multiple(windows_codex, KERNEL=kernel, open_unfollowed=opened,
                                         link_tag=lambda handle: int(handle == self.link),
                                         file_owner=lambda handle: self.account, file_info=information,
                                         binary_reader=reader, check_name=lambda name: name))
        self.enterContext(patch.object(windows_codex.codex_adapter_third, "open_rollout", windows_codex.open_rollout))
        self.enterContext(patch.object(windows_pipe, "process_identity", return_value=Mock(sid="Moss")))
        with patch.object(windows_pipe, "WINDOWS", True):
            owner = self.owner(self.home, self.path)

        @contextlib.contextmanager
        def connect(name, seconds):
            client, channel, server = Mock(), MagicMock(), Mock()
            client.readline.return_value = b""
            channel.sendall.side_effect = lambda data, timeout: setattr(client.readline, "return_value", data)
            server.accept.return_value = channel

            def send(data, timeout):
                channel.readline.return_value = data
                windows_codex.serve_one(server, owner)
                self.assertFalse(self.held)
            client.sendall.side_effect = send
            yield client

        self.enterContext(patch.object(windows_pipe, "connect", connect))
        return PipeCodexAdapter(PIPE_SESSION["read_pipe"])

    def replay(self, room):
        first = room.snapshot()
        self.assertEqual(shown(first), self.expected[0])
        self.assertFalse(first["send"])
        page = room.earlier_page(first["generation"], first["earlier"])
        self.assertEqual(shown(page), self.expected[1])
        self.assertIsNone(page["earlier"])
        self.assertEqual({m["method"] for m in self.wire.writes}, {"initialize", "initialized", "thread/read"})
        return first

    def split_copy(self):
        records = self.data.splitlines(keepends=True)
        index = next(i for i, row in enumerate(records) if json.loads(row)["payload"].get("item", {}).get("id")
                     == "item-5")
        records.insert(index, encode(said("answer 1", hours=5)))
        self.data = b"".join(records)

    def test_saved_pages_and_split_copy(self):
        self.split_copy()
        room = self.fake_disk()
        for root in (self.home, PureWindowsPath(str(self.home).upper())):
            path = root / self.path.relative_to(self.home)
            with self.subTest(path=path), patch.dict(self.wire.settings, path=str(path)):
                first = self.replay(room)
                page = room.earlier_page(first["generation"], "item-5")
                self.assertEqual(shown(page), self.expected[1] + self.expected[0][:1])

    def test_unverified_paths_give_no_rows(self):
        room = self.fake_disk()
        original = self.data
        for field, value in (("drive", 2), ("drive", 4), ("account", "Kite"), ("links", 2),
                             ("link", self.path.parent), ("link", self.path), ("link", self.home),
                             ("data", original.replace(THREAD.encode(), str(UUID(int=8)).encode(), 1))):
            with self.subTest(field, value=str(value)[:20]), patch.object(self, field, value):
                self.assertFalse(room.snapshot()["events"])
        for path in (self.home / "other", self.path.parent / ".." / "other", str(self.path) + ":other"):
            with self.subTest(path=path), patch.dict(self.wire.settings, path=str(path)):
                self.assertFalse(room.snapshot()["events"])
        with patch.object(self.wire, "return_thread", str(UUID(int=8))):
            self.assertFalse(room.snapshot()["events"])
        self.replay(room)

    def test_volume_file_id_size_and_append(self):
        room = self.fake_disk()
        for field, value in (("volume", 6), ("number", 8), ("data", self.data[:-1])):
            first = room.snapshot()
            with self.subTest(field), patch.object(self, field, value), self.assertRaises(RuntimeError):
                room.earlier_page(first["generation"], first["earlier"])
        first = room.snapshot()
        self.data += encode(told("next"))
        self.assertEqual(shown(room.earlier_page(first["generation"], first["earlier"])), self.expected[1])
        newest = room.snapshot()
        self.assertEqual(newest["generation"], first["generation"])
        self.assertEqual(newest["events"][-1]["text"], "next")

    def test_unknown_version_keeps_verified_rows(self):
        room = self.fake_disk()
        verified = room.snapshot()
        self.assertTrue(verified["events"])
        self.data = self.data.replace(b"0.130.0", b"unknown", 1)
        unknown = room.snapshot()
        self.assertEqual(unknown["events"], verified["events"])
        self.assertIn("version", unknown["status"].lower())
        self.assertNotIn(str(self.path), unknown["status"])
        self.assertFalse(unknown["send"])

    @unittest.skipUnless(os.name == "nt", "requires a standard Windows account")
    def test_standard_user_saved_file_and_pipe(self):
        import _winapi
        self.assertFalse(ctypes.windll.shell32.IsUserAnAdmin())
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        root = home / "sessions"
        root.mkdir()
        path = root / "rollout.jsonl"
        self.split_copy()
        path.write_bytes(self.data)
        owner = self.owner(home, path)
        real, tried = windows_codex.KERNEL.CreateFileW, []

        def opening(target, *arguments):
            if target == windows_codex.LITERAL + str(path):
                self.assertRaises(PermissionError, root.rename, home / "moved")
                tried.append(target)
            return real(target, *arguments)
        with (patch.object(windows_codex.KERNEL, "CreateFileW", opening),
              windows_codex.open_rollout(root, path, owner._file_owner) as (source, _)):
            self.assertEqual(source.read(), self.data)
        self.assertEqual(len(tried), 1)
        name = rf"\\.\pipe\parlor-room-saved-{os.getpid()}"
        server = self.enterContext(windows_pipe.PipeServer(name))
        pool = self.enterContext(ThreadPoolExecutor(1))
        room = PipeCodexAdapter(name)

        def serve(count):
            return pool.submit(lambda: [windows_codex.serve_one(server, owner, 5) for _ in range(count)])

        from test_windows_pipe import process_replaced
        with windows_pipe.connect(name, 5) as channel:
            channel.sendall(b"snapshot\n", 5)
            with process_replaced(), self.assertRaises(TimeoutError):
                windows_codex.serve_one(server, owner, 0.5)
            self.assertEqual(channel.readline(100, 5), b"")
            self.assertFalse(self.wire.writes)
        worker = serve(3)
        first = self.replay(room)
        split = room.earlier_page(first["generation"], "item-5")
        self.assertEqual(shown(split), self.expected[1] + self.expected[0][:1])
        worker.result()
        replacement = root / "new"
        replacement.write_bytes(self.data)
        replacement.replace(path)
        worker = serve(1)
        with self.assertRaises(RuntimeError):
            room.earlier_page(first["generation"], first["earlier"])
        worker.result()
        link = root / "link"
        _winapi.CreateJunction(str(root), str(link))
        self.addCleanup(link.rmdir)
        for target in (link, link / path.name):
            with self.subTest(target=target), patch.dict(self.wire.settings, path=str(target)):
                worker = serve(1)
                self.assertFalse(room.snapshot()["events"])
                worker.result()
        for drive in (2, 4):
            with self.subTest(drive=drive), patch.object(windows_codex.KERNEL, "GetDriveTypeW", return_value=drive):
                worker = serve(1)
                self.assertFalse(room.snapshot()["events"])
                worker.result()
        for action in ("send", "stop", "edit_queued", "wake"):
            worker = serve(1)
            with windows_pipe.connect(name, 5) as channel:
                channel.sendall(json.dumps(dict(type=action)).encode() + b"\n", 5)
                self.assertEqual(channel.readline(100, 5), b"")
            worker.result()


if __name__ == "__main__":
    unittest.main()
