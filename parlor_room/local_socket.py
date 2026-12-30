"""Helpers for local Unix domain sockets and peer UID verification."""

import os
import socket
import socketserver
import stat
import struct
import threading
from pathlib import Path


def peer_uid(channel):
    credentials = struct.Struct("3i")
    _, uid, _ = credentials.unpack(channel.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, credentials.size))
    return uid


def peer_identity(channel):
    """The process and the account of the caller, as the kernel names them: `(pid, uid)`, from one `SO_PEERCRED`
    call. The PID is the one of the process that connected; it says nothing after that process ends."""
    credentials = struct.Struct("3i")
    pid, uid, _ = credentials.unpack(channel.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, credentials.size))
    return pid, uid


def clear_socket(path):
    """Remove a socket that a program left behind when it was killed. A socket that answers stays, and so does
    anything that is no socket of this account: the bind then says that the path is in use."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return
    if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.geteuid():
        return
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
        probe.settimeout(1)
        try:
            probe.connect(str(path))
        except ConnectionRefusedError:
            Path(path).unlink(missing_ok=True)
        except OSError:
            pass


_UMASK = threading.Lock()


# Python on Windows has no Unix server class, and the Windows bridge imports this module for its other helpers.
if hasattr(socketserver, "UnixStreamServer"):
    class ConcurrentUnixServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
        pass


def unix_server(path, handler):
    """Bind a Unix stream server socket with mode 0o660 and no wider-mode window.

    The umask belongs to the whole process, and the server binds one socket for each room. The lock keeps two binds
    apart: else the second one could keep the first one's narrow umask as the old one, for good.
    """
    # Restrict the umask before bind so the socket is never created with a
    # wider mode between bind and chmod.
    with _UMASK:
        old_umask = os.umask(0o117)
        try:
            server_type = ConcurrentUnixServer if getattr(handler, "concurrent", False) else socketserver.UnixStreamServer
            server = server_type(str(path), handler)
        finally:
            os.umask(old_umask)
    try:
        os.chmod(path, 0o660)
    except BaseException:
        server.server_close()
        raise
    return server
