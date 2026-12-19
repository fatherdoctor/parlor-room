"""Serve and reach one owner's local named pipe on Windows, and prove who is at the other end.

This is the Windows counterpart of a Unix socket with SO_PEERCRED (`local_socket.py`). The kernel, not the peer, says
who may open the pipe and who owns it, so the account is proved by the pipe itself. The process at the other end is
looked up too, as one more reason to refuse. It is never the proof, because Windows can reuse a process ID. Every failed
lookup raises, and nothing is read from that peer or sent to it.
"""

import contextlib
import ctypes
import hmac
import os
import re
import time
from dataclasses import dataclass

from .audit import audit


WINDOWS = os.name == "nt"
PIPE_NAME = re.compile(r"\\\\\.\\pipe\\[A-Za-z0-9._-]{1,200}")
BUFFER = 64 * 1024
# How long a closing server waits for the client to take the last reply. Disconnecting throws unread bytes away.
LINGER_SECONDS = 1

GENERIC_READ, GENERIC_WRITE = 0x80000000, 0x40000000
OPEN_EXISTING = 3
FILE_FLAG_OVERLAPPED = 0x40000000
FILE_FLAG_FIRST_PIPE_INSTANCE = 0x00080000
# The server learns nothing but the process ID: it can never act as the client.
SECURITY_SQOS_PRESENT_ANONYMOUS = 0x00100000
PIPE_ACCESS_DUPLEX = 0x3
PIPE_REJECT_REMOTE_CLIENTS = 0x8
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
TOKEN_QUERY = 0x8
TOKEN_USER = 1
SDDL_REVISION = 1
SE_KERNEL_OBJECT = 6
OWNER_AND_DACL = 0x1 | 0x4
WAIT_OBJECT_0, WAIT_TIMEOUT = 0, 258
# Wait in short steps, so that Ctrl+C reaches Python.
WAIT_STEP_MS = 250

ERROR_BROKEN_PIPE = 109
ERROR_PIPE_BUSY = 231
ERROR_NO_DATA = 232
ERROR_PIPE_NOT_CONNECTED = 233
ERROR_PIPE_CONNECTED = 535
ERROR_IO_PENDING = 997
STATUS_PENDING = 0x103
CLOSED_BY_PEER = (ERROR_BROKEN_PIPE, ERROR_NO_DATA, ERROR_PIPE_NOT_CONNECTED)
INVALID_HANDLE = ctypes.c_void_p(-1).value
# The calls that Windows may still be working on. Each entry keeps the call's record, its event and its buffers alive.
UNFINISHED = {}


class Overlapped(ctypes.Structure):
    _fields_ = [("internal", ctypes.c_size_t), ("internal_high", ctypes.c_size_t), ("offset", ctypes.c_uint64),
                ("event", ctypes.c_void_p)]


class OwnedHandle(ctypes.c_void_p):
    """A handle that is closed with its last reference, unless `close` came first.

    Python looks for Ctrl+C as soon as a Windows call returns, before the result has a name. ctypes has made this object
    by then, so the handle is closed even when its caller never sees it.
    """

    def close(self):
        value, self.value = self.value, None
        if value not in (None, INVALID_HANDLE):
            KERNEL.CloseHandle(value)

    def __del__(self):
        self.close()


class SecurityAttributes(ctypes.Structure):
    _fields_ = [("length", ctypes.c_uint32), ("descriptor", ctypes.c_void_p), ("inherit", ctypes.c_int)]


def load_libraries():
    handle, text, flag, number = ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int, ctypes.c_uint32
    pointer, number_out = ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    for library, name, result, arguments in (
            (kernel, "CreateNamedPipeW", OwnedHandle, [text, number, number, number, number, number, number, pointer]),
            (kernel, "ConnectNamedPipe", flag, [handle, pointer]),
            (kernel, "DisconnectNamedPipe", flag, [handle]),
            (kernel, "WaitNamedPipeW", flag, [text, number]),
            (kernel, "GetNamedPipeClientProcessId", flag, [handle, number_out]),
            (kernel, "GetNamedPipeServerProcessId", flag, [handle, number_out]),
            (kernel, "CreateFileW", OwnedHandle, [text, number, number, pointer, number, number, handle]),
            (kernel, "ReadFile", flag, [handle, pointer, number, pointer, pointer]),
            (kernel, "WriteFile", flag, [handle, pointer, number, pointer, pointer]),
            (kernel, "CreateEventW", OwnedHandle, [pointer, flag, flag, text]),
            (kernel, "WaitForSingleObject", number, [handle, number]),
            (kernel, "CancelIoEx", flag, [handle, pointer]),
            (kernel, "GetOverlappedResult", flag, [handle, pointer, number_out, flag]),
            (kernel, "OpenProcess", handle, [number, flag, number]),
            (kernel, "GetCurrentProcessId", number, []),
            (kernel, "GetProcessTimes", flag, [handle, pointer, pointer, pointer, pointer]),
            (kernel, "CloseHandle", flag, [handle]),
            (kernel, "LocalFree", handle, [handle]),
            (advapi, "OpenProcessToken", flag, [handle, number, ctypes.POINTER(handle)]),
            (advapi, "GetTokenInformation", flag, [handle, flag, pointer, number, number_out]),
            (advapi, "ConvertSidToStringSidW", flag, [pointer, ctypes.POINTER(handle)]),
            (advapi, "ConvertStringSecurityDescriptorToSecurityDescriptorW", flag,
             [text, number, ctypes.POINTER(handle), number_out]),
            (advapi, "ConvertSecurityDescriptorToStringSecurityDescriptorW", flag,
             [handle, number, number, ctypes.POINTER(handle), number_out]),
            (advapi, "GetSecurityInfo", number,
             [handle, flag, number, pointer, pointer, pointer, pointer, ctypes.POINTER(handle)])):
        function = getattr(library, name)
        function.restype, function.argtypes = result, arguments
    return kernel, advapi


# The module imports everywhere, so that callers can choose a transport. Only Windows can use it.
KERNEL, ADVAPI = load_libraries() if WINDOWS else (None, None)


@dataclass(frozen=True)
class PeerIdentity:
    """What Windows reported about the process that opened the other end, when the connection was made.

    `sid` is proved. `pid` and `started` (the creation time in 100 ns ticks) are not: after that process ended, they may
    describe a later one. Never use them to decide which process may do something.
    """
    pid: int
    started: int
    sid: str


def failure(code=None):
    return ctypes.WinError(ctypes.get_last_error() if code is None else code)


def check(result):
    if not result:
        raise failure()
    return result


def check_handle(handle):
    if getattr(handle, "value", handle) in (None, INVALID_HANDLE):
        raise failure()
    return handle


@contextlib.contextmanager
def closing(handle):
    try:
        yield handle
    finally:
        KERNEL.CloseHandle(handle)


def token_sid(token):
    """The string SID of the account that a process token belongs to."""
    # TOKEN_USER is a pointer to the SID and its attributes; the SID, at most 68 bytes, follows in the same buffer.
    buffer = (ctypes.c_void_p * 32)()
    check(ADVAPI.GetTokenInformation(token, TOKEN_USER, buffer, ctypes.sizeof(buffer), ctypes.c_uint32()))
    text = ctypes.c_void_p()
    check(ADVAPI.ConvertSidToStringSidW(buffer[0], ctypes.byref(text)))
    try:
        return ctypes.wstring_at(text.value)
    finally:
        KERNEL.LocalFree(text)


def process_identity(pid):
    """The identity of the process with this ID. Raises OSError when Windows does not answer any part of it."""
    with closing(check_handle(KERNEL.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid))) as process:
        started, *others = [ctypes.c_uint64() for _ in range(4)]
        check(KERNEL.GetProcessTimes(process, ctypes.byref(started), *map(ctypes.byref, others)))
        token = ctypes.c_void_p()
        check(ADVAPI.OpenProcessToken(process, TOKEN_QUERY, ctypes.byref(token)))
        with closing(token):
            return PeerIdentity(pid, started.value, token_sid(token))


def security_text(descriptor):
    """The owner and the access list of a security descriptor, in the one form that Windows writes."""
    text = ctypes.c_void_p()
    check(ADVAPI.ConvertSecurityDescriptorToStringSecurityDescriptorW(
        descriptor, SDDL_REVISION, OWNER_AND_DACL, ctypes.byref(text), None))
    try:
        return ctypes.wstring_at(text.value)
    finally:
        KERNEL.LocalFree(text)


@contextlib.contextmanager
def private_descriptor(sid, inherit=""):
    """Owned by one account, and closed to every other one. P stops inherited entries.

    `inherit` holds the flags that pass the entry on to what a folder contains.
    """
    descriptor = ctypes.c_void_p()
    check(ADVAPI.ConvertStringSecurityDescriptorToSecurityDescriptorW(
        f"O:{sid}D:P(A;{inherit};FA;;;{sid})", SDDL_REVISION, ctypes.byref(descriptor), None))
    try:
        yield descriptor
    finally:
        KERNEL.LocalFree(descriptor)


def pipe_security(pipe):
    """The owner and the access list of the pipe behind a handle, at either end."""
    return object_security(pipe, SE_KERNEL_OBJECT)


def object_security(handle, kind):
    """The owner and the access list of the object behind a handle."""
    descriptor = ctypes.c_void_p()
    # This call returns its error code instead of setting the last error.
    code = ADVAPI.GetSecurityInfo(handle, kind, OWNER_AND_DACL, None, None, None, None,
                                  ctypes.byref(descriptor))
    if code:
        raise failure(code)
    try:
        return security_text(descriptor)
    finally:
        KERNEL.LocalFree(descriptor)


def prove_peer(pipe, lookup, sid):
    """The identity of the peer. Raises OSError unless the pipe proves that the other end was opened as `sid`.

    The proof belongs to the pipe, not to a process ID. Windows checks the access list when either end is opened, and
    without a special privilege nobody can make a pipe that another account owns. So only `sid` can have opened either
    end of a pipe that it owns and that is closed to everyone else.

    `lookup` is GetNamedPipeClientProcessId on the server and GetNamedPipeServerProcessId on the client. The process it
    names must run as `sid` too. That can refuse a peer, but never prove one.
    """
    with private_descriptor(sid) as expected:
        if pipe_security(pipe) != security_text(expected):
            raise PermissionError("The pipe belongs to another account, or another account may open it")
    pid = ctypes.c_uint32()
    check(lookup(pipe, ctypes.byref(pid)))
    peer = process_identity(pid.value)
    if not hmac.compare_digest(peer.sid, sid):
        raise PermissionError("The process at the other end of the pipe belongs to another account")
    return peer


def check_name(name):
    if not WINDOWS:
        raise OSError("Named pipes need Windows; use a Unix socket here")
    if not isinstance(name, str) or not PIPE_NAME.fullmatch(name):
        raise ValueError(r"Name the pipe \\.\pipe\ and then letters, digits, dots, dashes or underscores")
    return name


def deadline_after(timeout):
    return None if timeout is None else time.monotonic() + timeout


def overlapped(pipe, start, deadline):
    """Run one overlapped call to its end and return the byte count, or raise TimeoutError at the deadline.

    Windows writes to the buffers until the call has ended, so an interrupted call is canceled and waited for too.
    Ctrl+C can arrive during that cleanup as well. Until Windows confirms the end, UNFINISHED keeps the memory and the
    event for good, because a small leak is safer than memory that Windows still writes to. The connection must be
    closed then. A timeout of 0 always raises.
    """
    if deadline is not None and time.monotonic() >= deadline:
        # A call that ends at once would succeed even now, and a busy peer could hold its caller for ever.
        raise TimeoutError("The pipe did not answer in time")
    event = check_handle(KERNEL.CreateEventW(None, True, False, None))
    call, count = Overlapped(event=event.value), ctypes.c_uint32()
    # None while it is unknown whether Windows has the call: Ctrl+C can arrive as `start` returns.
    pending = None
    done = ended = False
    # `start` refers to the buffers.
    UNFINISHED[id(call)] = call, event, start
    try:
        started = start(ctypes.byref(call))
        code = ctypes.get_last_error()
        pending = bool(started) or code == ERROR_IO_PENDING
        if not pending:
            raise failure(code)
        while not ended and (deadline is None or time.monotonic() < deadline):
            left = WAIT_STEP_MS if deadline is None else (deadline - time.monotonic()) * 1000
            waited = KERNEL.WaitForSingleObject(event, max(0, min(WAIT_STEP_MS, int(left) + 1)))
            if waited not in (WAIT_OBJECT_0, WAIT_TIMEOUT):
                raise failure()
            ended = waited == WAIT_OBJECT_0
    finally:
        canceled = pending is not False and not ended and KERNEL.CancelIoEx(pipe, ctypes.byref(call))
        if pending or canceled:
            # A call that ended just before the cancel still counts.
            done = KERNEL.GetOverlappedResult(pipe, ctypes.byref(call), ctypes.byref(count), True)
            code = ctypes.get_last_error()
        # Windows replaces this status when the call ends. A refused call never began, and can leave the status behind.
        # An interrupt above skips these lines, and the entry stays.
        if pending is False or call.internal != STATUS_PENDING:
            UNFINISHED.pop(id(call))
            event.close()
    if done:
        return count.value
    if not ended:
        raise TimeoutError("The pipe did not answer in time")
    raise failure(code)


class Channel:
    """One connection to a proved peer, for one thread at a time. `release` gets the pipe when the connection ends."""

    def __init__(self, pipe, peer, release):
        self.pipe, self.peer, self.release = pipe, peer, release
        self.buffered = b""

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def opened(self):
        """The server reuses its pipe, so a closed connection must never reach the next peer."""
        if self.pipe is None:
            raise ValueError("The connection is closed")
        return self.pipe

    def receive(self, deadline):
        """The next bytes, or b"" when the peer closed the connection."""
        pipe, buffer = self.opened(), ctypes.create_string_buffer(BUFFER)
        try:
            count = overlapped(pipe, lambda call: KERNEL.ReadFile(pipe, buffer, BUFFER, None, call), deadline)
        except OSError as exc:
            if getattr(exc, "winerror", None) in CLOSED_BY_PEER:
                return b""
            raise
        return buffer.raw[:count]

    def readline(self, limit, timeout):
        """At most `limit` bytes of one line. Like a file, it lacks the newline when the line is longer or cut off."""
        self.opened()
        deadline = deadline_after(timeout)
        while b"\n" not in self.buffered and len(self.buffered) < limit:
            data = self.receive(deadline)
            if not data:
                break
            self.buffered += data
        end = self.buffered.find(b"\n") + 1 or len(self.buffered)
        line, self.buffered = self.buffered[:min(end, limit)], self.buffered[min(end, limit):]
        return line

    def sendall(self, data, timeout):
        pipe, deadline = self.opened(), deadline_after(timeout)
        while data:
            part = data[:BUFFER]
            sent = overlapped(pipe, lambda call: KERNEL.WriteFile(pipe, part, len(part), None, call), deadline)
            data = data[sent:]

    def close(self):
        if self.pipe is not None:
            try:
                self.release(self)
            finally:
                self.pipe, self.buffered = None, b""


class PipeServer:
    """One pipe that only this account can open. It serves one connection at a time, as the Unix socket gates do."""

    def __init__(self, name):
        check_name(name)
        self.pipe = self.channel = None
        self.sid = process_identity(KERNEL.GetCurrentProcessId()).sid
        try:
            with private_descriptor(self.sid) as descriptor:
                attributes = SecurityAttributes(ctypes.sizeof(SecurityAttributes), descriptor, False)
                # FIRST_PIPE_INSTANCE fails when the name is taken, and one instance is the limit. So no other program
                # can share the name while this server runs.
                self.pipe = KERNEL.CreateNamedPipeW(
                    name, PIPE_ACCESS_DUPLEX | FILE_FLAG_OVERLAPPED | FILE_FLAG_FIRST_PIPE_INSTANCE,
                    PIPE_REJECT_REMOTE_CLIENTS, 1, BUFFER, BUFFER, 0, ctypes.byref(attributes))
                check_handle(self.pipe)
        except BaseException:
            # The caller never gets this server, so nothing else would give up the name.
            self.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        if self.pipe is not None:
            try:
                if self.channel is not None:
                    self.channel.close()
            finally:
                # Ctrl+C can arrive while the connection waits for its client. The name must be given up even so.
                pipe, self.pipe = self.pipe, None
                pipe.close()

    def accept(self, timeout=None):
        """The next connection of this account. A peer that cannot be proved is disconnected, unread, and audited."""
        if self.pipe is None or self.channel is not None:
            raise ValueError("The server is closed, or its last connection is still open")
        deadline = deadline_after(timeout)
        try:
            while True:
                if self.wait_for_client(deadline):
                    channel = self.prove_client()
                    if channel is not None:
                        return channel
        except BaseException as exc:
            if not isinstance(exc, OSError):
                # Ctrl+C can arrive when a client is already connected. The next call must not inherit that client.
                KERNEL.DisconnectNamedPipe(self.pipe)
                self.channel = None
            raise

    def wait_for_client(self, deadline):
        """Whether a client is connected. False when one left before the server looked."""
        try:
            overlapped(self.pipe, lambda call: KERNEL.ConnectNamedPipe(self.pipe, call), deadline)
        except OSError as exc:
            code = getattr(exc, "winerror", None)
            if code == ERROR_NO_DATA:
                KERNEL.DisconnectNamedPipe(self.pipe)
                return False
            if code != ERROR_PIPE_CONNECTED:
                raise
        return True

    def prove_client(self):
        """The connection, or None for a client that was refused."""
        try:
            peer = prove_peer(self.pipe, KERNEL.GetNamedPipeClientProcessId, self.sid)
        except OSError:
            KERNEL.DisconnectNamedPipe(self.pipe)
            audit("pipe_request", "peer_refused")
            return None
        self.channel = Channel(self.pipe, peer, self.disconnect)
        return self.channel

    def disconnect(self, channel):
        try:
            deadline = deadline_after(LINGER_SECONDS)
            while channel.receive(deadline):
                pass
        except OSError:
            pass
        finally:
            KERNEL.DisconnectNamedPipe(channel.pipe)
            self.channel = None


def connect(name, timeout):
    """Open this account's pipe. Nothing is sent before the server is proved to run as this account."""
    check_name(name)
    sid = process_identity(KERNEL.GetCurrentProcessId()).sid
    deadline = time.monotonic() + timeout
    pipe = None
    try:
        while True:
            pipe = KERNEL.CreateFileW(name, GENERIC_READ | GENERIC_WRITE, 0, None, OPEN_EXISTING,
                                      FILE_FLAG_OVERLAPPED | SECURITY_SQOS_PRESENT_ANONYMOUS, None)
            try:
                check_handle(pipe)
                break
            except OSError as exc:
                if exc.winerror != ERROR_PIPE_BUSY:
                    raise
            left = int((deadline - time.monotonic()) * 1000)
            if left <= 0:
                raise TimeoutError("The pipe is busy")
            KERNEL.WaitNamedPipeW(name, min(left, WAIT_STEP_MS))
        peer = prove_peer(pipe, KERNEL.GetNamedPipeServerProcessId, sid)
        return Channel(pipe, peer, lambda channel: channel.pipe.close())
    except BaseException:
        # One scope from the opening to the hand-over: the pipe has one instance, and a lost handle would block it.
        if pipe is not None:
            pipe.close()
        raise
