"""Read one registered Codex conversation on Windows. Nothing in this module can write to Codex.

Two connections, both inside one Windows account. The bridge (`python -m parlor_room.windows_codex CONFIG`) reads the
local socket of a Codex app-server that already runs, and serves one conversation on a named pipe. The room opens that
pipe. Codex uses a Unix socket on Windows as well, but Python has no address type for one there, so Winsock opens it and
Python takes over the connected socket.
"""

import argparse
import codecs
import contextlib
import ctypes
import hmac
import json
import math
import os
import re
import select
import socket
import time
from pathlib import Path, PureWindowsPath
from typing import NamedTuple

from . import codex_adapter_third, windows_pipe
from .codex_adapter import CodexAdapter, UnixWebSocket
from .codex_read_bridge import MAX_SNAPSHOT, REQUEST, CodexBridgeAdapter, snapshot_bytes, wire_json
from .messages import MAX_JSON
from .windows_pipe import KERNEL, PipeServer, check, check_handle, check_name, failure


# The only calls that may reach Codex. Each one reads, and none of them loads or resumes a conversation.
READ_METHODS = frozenset({"initialize", "initialized", "thread/read"})
CONFIG_KEYS = {"app_socket", "thread", "read_pipe"}
# How long the room waits for each step on the pipe.
REPLY_SECONDS = 10
# One request, from its arrival to the last byte of its reply. The room waits longer, even with the last wait of a pipe.
# It bounds the waits for Codex and for the room. Work on the local disk has no limit, so no other disk is accepted.
REQUEST_SECONDS = 8
# The end of that time, kept for the reply: Codex gets the rest. So the room still hears that Codex did not answer.
REPLY_RESERVE = 2
OPEN_SECONDS = 4

AF_UNIX = 1
SOCKET_PATH_BYTES = 108
SOCKET_ERROR = -1
WSAEWOULDBLOCK = 10035
SIO_AF_UNIX_GETPEERPID = 0x58000100
SE_FILE_OBJECT = 1
READ_FOLDER = 0x00020000 | 0x1  # READ_CONTROL and FILE_LIST_DIRECTORY
SHARE_READ_WRITE = 0x1 | 0x2
FILE_READ_ATTRIBUTES = 0x80
FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
FILE_ATTRIBUTE_REPARSE_POINT = 0x400
IO_REPARSE_TAG_AF_UNIX = 0x80000023
ATTRIBUTE_TAG_INFO, REMOTE_PROTOCOL_INFO = 9, 13
ERROR_ACCESS_DENIED = 5
ERROR_INVALID_PARAMETER = 87
DRIVE_FIXED = 3
DRIVE_PATH = re.compile(r"[A-Za-z]:\\")
LOCAL_DISK = re.compile(r"\\Device\\HarddiskVolume\d+")
# With this prefix, Windows takes a path as it is: no device names, and no "..".
LITERAL = "\\\\?\\"


class UnixAddress(ctypes.Structure):
    _fields_ = [("family", ctypes.c_ushort), ("path", ctypes.c_char * SOCKET_PATH_BYTES)]


def load_winsock():
    number, pointer, handle = ctypes.c_uint32, ctypes.c_void_p, ctypes.c_size_t
    library = ctypes.WinDLL("ws2_32", use_last_error=True)
    library.connect.argtypes = [handle, pointer, ctypes.c_int]
    library.WSAIoctl.argtypes = [handle, number, pointer, number, pointer, number, pointer, pointer, pointer]
    KERNEL.GetFinalPathNameByHandleW.argtypes = [pointer, pointer, number, number]
    KERNEL.GetFinalPathNameByHandleW.restype = number
    KERNEL.QueryDosDeviceW.argtypes = [ctypes.c_wchar_p, pointer, number]
    KERNEL.GetDriveTypeW.argtypes = [ctypes.c_wchar_p]
    KERNEL.GetFileType.argtypes = [pointer]
    KERNEL.GetFileInformationByHandleEx.argtypes = [pointer, ctypes.c_int, pointer, number]
    return library


WINSOCK = load_winsock() if windows_pipe.WINDOWS else None


def unix_address(path):
    raw = path.encode()
    if len(raw) >= SOCKET_PATH_BYTES:
        raise ValueError(f"The Codex socket path is too long for Windows: it takes {len(raw)} bytes in UTF-8, and at "
                         f"most {SOCKET_PATH_BYTES - 1} fit. Let Codex use a socket with a shorter path on a local "
                         "disk, and set app_socket to that path")
    if b"\0" in raw:
        raise ValueError("The Codex socket path holds a zero byte")
    return UnixAddress(AF_UNIX, raw)


def socket_paths(path):
    """The path for the socket address, and the path for opening the file.

    The address has little room, so it goes without the prefix. But without it, Windows drops a dot or a space at the end
    of a name, and could connect in a folder that nobody checked. A path with such a name keeps the prefix in both.
    """
    plain = path.removeprefix(LITERAL)
    if any(name.endswith((".", " ")) for name in plain.split("\\")):
        return path, path
    return plain, path


class DeadlineSocket(socket.socket):
    """A socket whose waits all end by one deadline, however often a new wait starts."""
    deadline = math.inf

    def settimeout(self, seconds):
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("Codex did not answer in time")
        super().settimeout(min(seconds, left))


def check_local(path):
    """Refuse a path that is not on a fixed disk of this computer. Nothing on that path is opened.

    Windows can wait for a network drive for as long as it likes, so the drive must be known first. QueryDosDevice only
    reads what the drive letter stands for. A network drive, a `subst` drive and a letter without a disk all stop there.
    """
    path = PureWindowsPath(path)
    if not DRIVE_PATH.match(str(path)) or ".." in path.parts:
        raise ValueError(r"Give the Codex socket as a full path on a local disk, such as C:\folder\codex.sock")
    device = ctypes.create_unicode_buffer(1024)
    if (not KERNEL.QueryDosDeviceW(path.drive, device, len(device)) or not LOCAL_DISK.fullmatch(device.value)
            or KERNEL.GetDriveTypeW(path.anchor) != DRIVE_FIXED):
        raise ValueError("The Codex socket must be on a fixed disk of this computer, not on a network or other drive")


def open_unfollowed(path, access):
    """Open a file or a folder itself, even when it is a link."""
    return contextlib.closing(check_handle(KERNEL.CreateFileW(
        path, access, SHARE_READ_WRITE, None, windows_pipe.OPEN_EXISTING,
        FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT, None)))


def link_tag(handle):
    """The kind of link behind a handle, or 0 for a plain file or folder. Refuses a handle that leads to a network."""
    remote = ctypes.create_string_buffer(256)
    if KERNEL.GetFileInformationByHandleEx(handle, REMOTE_PROTOCOL_INFO, remote, len(remote)):
        raise ValueError("The Codex socket is on a network")
    if ctypes.get_last_error() != ERROR_INVALID_PARAMETER:  # This is how Windows says that the file is local.
        raise failure()
    found = (ctypes.c_uint32 * 2)()
    check(KERNEL.GetFileInformationByHandleEx(handle, ATTRIBUTE_TAG_INFO, found, ctypes.sizeof(found)))
    attributes, tag = found
    return (tag or -1) if attributes & FILE_ATTRIBUTE_REPARSE_POINT else 0


class FileStandardInfo(ctypes.Structure):
    _fields_ = [("allocation", ctypes.c_int64), ("size", ctypes.c_int64), ("links", ctypes.c_uint32),
                ("deleting", ctypes.c_ubyte), ("directory", ctypes.c_ubyte)]


class FileIdInfo(ctypes.Structure):
    _fields_ = [("volume", ctypes.c_uint64), ("identifier", ctypes.c_ubyte * 16)]


class RolloutInfo(NamedTuple):
    st_dev: int
    st_ino: int
    st_size: int


def file_owner(handle):
    descriptor, owner, text = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
    api = windows_pipe.ADVAPI
    code = api.GetSecurityInfo(handle, SE_FILE_OBJECT, 1, ctypes.byref(owner), None, None, None,
                               ctypes.byref(descriptor))
    if code:
        raise failure(code)
    try:
        if not owner.value:
            raise PermissionError("Missing Codex history owner")
        check(api.ConvertSidToStringSidW(owner, ctypes.byref(text)))
        try:
            return ctypes.wstring_at(text.value)
        finally:
            KERNEL.LocalFree(text)
    finally:
        KERNEL.LocalFree(descriptor)


def file_info(handle, kind, result):
    check(KERNEL.GetFileInformationByHandleEx(handle, kind, ctypes.byref(result), ctypes.sizeof(result)))
    return result


@contextlib.contextmanager
def binary_reader(handle):
    import msvcrt
    fd = msvcrt.open_osfhandle(handle.value, os.O_RDONLY | os.O_BINARY)
    handle.value = None  # The descriptor now owns this very handle.
    try:
        with os.fdopen(fd, "rb", closefd=False) as source:
            yield source
    finally:
        os.close(fd)


@contextlib.contextmanager
def open_rollout(root, path, owner):
    """Hold the whole walk without sharing deletion, including during the reader's final check."""
    root, target = (PureWindowsPath(str(name).removeprefix(LITERAL)) for name in (root, path))
    if (not root.is_absolute() or not target.is_relative_to(root) or target == root
            or any(":" in part or "\x00" in part for part in target.parts[1:])):
        raise ValueError("Outside the Codex session directory")
    # Use the configured spelling even where a directory allows distinct names that differ only by case.
    target = root / target.relative_to(root)
    check_local(target)
    with contextlib.ExitStack() as stack:
        for step in (*reversed(target.parents), target):
            leaf = step == target
            # Windows ignores the share mode of a handle that only reads attributes: it would not hold the folder.
            access = windows_pipe.GENERIC_READ if leaf else READ_FOLDER
            handle = stack.enter_context(open_unfollowed(LITERAL + str(step), access))
            if link_tag(handle) or KERNEL.GetFileType(handle) != 1:  # FILE_TYPE_DISK
                raise ValueError("Invalid Codex history path")
            info = file_info(handle, 1, FileStandardInfo())
            if info.deleting or bool(info.directory) == leaf:
                raise ValueError("Invalid Codex history component")
        if info.links != 1 or file_owner(handle) != owner:
            raise PermissionError("Invalid Codex history file")
        identity = file_info(handle, 18, FileIdInfo())
        number = int.from_bytes(identity.identifier, "little")
        if not number:
            raise ValueError("Missing Codex history identity")
        with binary_reader(handle) as source:
            yield source, RolloutInfo(identity.volume, number, info.size)


# Rollout.read looks up its opener in codex_adapter_third on both passes. Select it once per
# Windows process, never around an individual request that might overlap another reader.
if windows_pipe.WINDOWS:
    codex_adapter_third.open_rollout = open_rollout


@contextlib.contextmanager
def private_folder(folder, sid):
    """Hold a folder that only `sid` owns and may open, and yield its real path.

    The folders on the way to it are opened one by one from the top, and each is held before the next is opened. The
    handles do not share deletion. So no link is followed, and nobody can put one in place of a folder in the meantime.
    """
    check_local(folder)
    with contextlib.ExitStack() as handles:
        for step in (*reversed(folder.parents), folder):
            held = handles.enter_context(open_unfollowed(LITERAL + str(step), READ_FOLDER))
            if link_tag(held):
                raise ValueError("The path of the Codex socket goes through a link. Give the real path")
        path = ctypes.create_unicode_buffer(32768)
        check(KERNEL.GetFinalPathNameByHandleW(held, path, len(path), 0))
        check_local(path.value.removeprefix(LITERAL))
        with windows_pipe.private_descriptor(sid, inherit="OICI") as expected:
            # AI only records how the list was written, not who has access.
            found = windows_pipe.object_security(held, SE_FILE_OBJECT).replace("D:PAI(", "D:P(", 1)
            if found != windows_pipe.security_text(expected):
                raise PermissionError("Another account owns the folder of the Codex socket, or may open it")
        yield Path(path.value)


def check_server(channel, sid):
    """Refuse a server process of another account. As with a pipe, the process ID can refuse but never prove."""
    pid, size = ctypes.c_uint32(), ctypes.c_uint32()
    if WINSOCK.WSAIoctl(channel.fileno(), SIO_AF_UNIX_GETPEERPID, None, 0, ctypes.byref(pid), ctypes.sizeof(pid),
                        ctypes.byref(size), None, None) == SOCKET_ERROR:
        raise failure()
    if not pid.value or not hmac.compare_digest(windows_pipe.process_identity(pid.value).sid, sid):
        raise PermissionError("The Codex socket belongs to another account")


def connect_socket(channel, address):
    """Connect before the deadline of the channel. A plain connect could wait for as long as the server likes."""
    channel.settimeout(OPEN_SECONDS)
    if WINSOCK.connect(channel.fileno(), ctypes.byref(address), ctypes.sizeof(address)) == SOCKET_ERROR:
        # A socket with a timeout never blocks, so a connection that is still under way ends here too.
        if ctypes.get_last_error() != WSAEWOULDBLOCK:
            raise failure()
        _, connected, refused = select.select([], [channel], [channel], channel.gettimeout())
        if refused:
            raise ConnectionError("The Codex socket refused the connection")
        if not connected:
            raise TimeoutError("The Codex socket did not connect in time")


def open_socket(path, deadline):
    """Connect to a Unix socket in a private folder of this account. Nothing is sent before the checks pass.

    Only this account can create a socket in such a folder, so the folder proves the account. Codex makes its socket
    folder this way and refuses to use any other.
    """
    path = Path(path)
    sid = windows_pipe.process_identity(os.getpid()).sid
    with private_folder(path.parent, sid) as folder:
        address_path, file_path = socket_paths(str(folder / path.name))
        address = unix_address(address_path)
        with open_unfollowed(file_path, FILE_READ_ATTRIBUTES) as entry:
            if link_tag(entry) != IO_REPARSE_TAG_AF_UNIX:
                raise ValueError("The path of the Codex socket does not point to a socket")
        channel = DeadlineSocket(AF_UNIX, socket.SOCK_STREAM)
        try:
            channel.deadline = deadline
            connect_socket(channel, address)
            check_server(channel, sid)
            channel.settimeout(OPEN_SECONDS)
            return channel
        except BaseException:
            channel.close()
            raise


def check_address(path):
    """Refuse a path that cannot fit into a socket address, before the bridge serves. Loading Codex cannot repair that.

    The address holds the real path, as in `open_socket`, and that can be longer or shorter than the path as written.
    Codex may make the folder later, and its other faults can be repaired while the bridge runs. So a folder that does
    not open now is no reason to stop: the path then counts as written, and each connection checks it again.
    """
    path = Path(path)
    real = LITERAL + str(path)
    with contextlib.suppress(OSError, ValueError):
        with private_folder(path.parent, windows_pipe.process_identity(os.getpid()).sid) as folder:
            real = str(folder / path.name)
    unix_address(socket_paths(real)[0])


class ReadOnlyWebSocket(UnixWebSocket):
    """The app-server transport, limited to READ_METHODS whatever its caller asks for."""

    def __init__(self, path, deadline=math.inf):
        self.buffer = bytearray()
        opening = min(deadline, time.monotonic() + OPEN_SECONDS)
        self.socket = open_socket(path, opening)
        try:
            self._upgrade(opening)
            self.socket.deadline = deadline
        except BaseException:
            self.close()
            raise

    def send(self, message):
        method = message.get("method") if isinstance(message, dict) else None
        if not isinstance(method, str) or method not in READ_METHODS:
            raise PermissionError("The Windows Codex link only reads")
        super().send(message)


class WindowsCodexAdapter(CodexAdapter):
    """The owner's side. It takes no option that allows a send, a control or an approval."""
    supports_approvals = False
    supports_settings = False
    deadline = math.inf

    def __init__(self, path, thread):
        home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
        super().__init__(path, thread, rollout_root=home / "sessions")
        if windows_pipe.WINDOWS:
            self._file_owner = windows_pipe.process_identity(os.getpid()).sid

    def _keep_made(self, images, thread):
        # The pipe carries no picture receipts and must not store image files.
        return {}

    def start_request(self, deadline):
        """Every wait for Codex ends by this deadline until the next call: connecting, each answer and each retry."""
        self.deadline = deadline
        if self._ws is not None:
            self._ws.socket.deadline = deadline

    def _open(self):
        return ReadOnlyWebSocket(self.socket_path, self.deadline)


def plain_line(raw):
    """Whether these bytes are framed as this link writes them: no byte order mark and no carriage return.

    `json.loads` accepts both. They mean that something else wrote or rewrote the line, so it is refused, not repaired.
    A carriage return inside a JSON string is written as an escape, so its byte never appears.
    """
    return not raw.startswith(codecs.BOM_UTF8) and b"\r" not in raw


class PipeCodexAdapter(CodexBridgeAdapter):
    """The room's side of the bridge."""
    carries_files = False

    def __init__(self, name):
        # The base takes a socket path and an owner UID, and a pipe has neither.
        self.path = check_name(name)
        self.picture_evidence = {}
        self.generated = {}

    def round_trip(self, request, limit):
        if request != REQUEST and history_request(request) is None:
            raise ValueError("The Windows Codex link only reads")
        with windows_pipe.connect(self.path, REPLY_SECONDS) as channel:
            channel.sendall(request, REPLY_SECONDS)
            reply = channel.readline(limit, REPLY_SECONDS)
        if not plain_line(reply):
            raise RuntimeError("The Codex connection returned an invalid response")
        return reply

    def snapshot(self):
        result = super().snapshot()
        result["send"] = False
        self.edits = False
        result.pop("controls", None)
        return result

    def submit(self, request):
        raise ValueError("The Windows Codex link only reads")


def answer(adapter, request):
    """The reply to one request line, or None for a request that is not a read."""
    if request == REQUEST:
        state = adapter.snapshot()
        data = {key: state[key] for key in ("events", "status", "generation", "earlier", "turn_started_at")
                if key in state}
        return snapshot_bytes(dict(data, send=False), MAX_SNAPSHOT)
    payload = history_request(request)
    if payload is not None:
        return wire_json(adapter.earlier_page(payload["generation"], payload["before"])) + b"\n"
    return None


def history_request(request):
    if len(request) > MAX_JSON or not request.endswith(b"\n") or not plain_line(request):
        return None
    try:
        payload = json.loads(request.decode("utf-8"))
    except (ValueError, RecursionError):
        return None
    if (isinstance(payload, dict) and set(payload) == {"type", "generation", "before"}
            and payload["type"] == "history" and isinstance(payload["generation"], str)
            and isinstance(payload["before"], str) and 0 < len(payload["before"]) <= 256):
        return payload
    return None


def serve_one(server, adapter, timeout=None):
    channel = server.accept(timeout)
    deadline = time.monotonic() + REQUEST_SECONDS
    # One bad or lost request ends its own connection. A failure of the pipe itself, in `accept`, ends the bridge.
    with contextlib.suppress(OSError, RuntimeError, ValueError, RecursionError), channel:
        request = channel.readline(MAX_JSON + 1, 1)
        adapter.start_request(deadline - REPLY_RESERVE)
        reply = answer(adapter, request)
        if reply is not None:
            channel.sendall(reply, deadline - time.monotonic())


def check_config(config):
    if not isinstance(config, dict) or set(config) != CONFIG_KEYS:
        raise ValueError("The Windows bridge only reads. Configure exactly " + ", ".join(sorted(CONFIG_KEYS)))
    return config


def pipe_advice(error):
    """What the owner can do when Windows does not create the pipe."""
    problem = f"Could not create the pipe of the bridge: {error}. "
    # Windows reports a taken name as one of these, but it can deny access for other reasons too.
    if getattr(error, "winerror", None) in (ERROR_ACCESS_DENIED, windows_pipe.ERROR_PIPE_BUSY):
        return problem + ("The name may be in use. Check whether another copy of the bridge already runs. If you need "
                          "both, set another read_pipe here and the same one in the console session")
    return problem + "Correct the problem that Windows reports, and start the bridge again"


def main():
    parser = argparse.ArgumentParser(description="Share one Codex conversation, read-only, on a named pipe.")
    parser.add_argument("config", type=Path)
    args = parser.parse_args()
    try:
        config = check_config(json.loads(args.config.read_text(encoding="utf-8")))
        check_name(config["read_pipe"])
        check_local(config["app_socket"])
        check_address(config["app_socket"])
        adapter = WindowsCodexAdapter(config["app_socket"], config["thread"])
    except (OSError, TypeError, ValueError) as exc:
        parser.error(str(exc))
    if ctypes.windll.shell32.IsUserAnAdmin():
        parser.error("Run the bridge without administrator rights")
    with contextlib.closing(adapter):
        try:
            pipe = PipeServer(config["read_pipe"])
        except OSError as exc:
            parser.error(pipe_advice(exc))
        with pipe as server:
            while True:
                serve_one(server, adapter)


if __name__ == "__main__":
    main()
