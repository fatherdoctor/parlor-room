"""Limits on history scans, account streams and sign-in attempts."""

import math
import select
import socket
import ssl
import threading
import time
from collections import deque
from types import SimpleNamespace
from weakref import WeakKeyDictionary

from .enroll_limit import Limit


# The scans of earlier messages one session allows in a window, for all devices together.
HISTORY_SCANS = 4
HISTORY_WINDOW_SECONDS = 2
# The streams of one account, out of the eight of the site, for all its devices and all listeners together.
STREAMS_PER_ACCOUNT = 3
# How long a stream of an account that is at its limit waits for a closing one to give its place back.
STREAM_WAIT_SECONDS = 0.25


class HistoryLimits:
    """Limit the history scans of each session: one scan reads up to 1 MiB under the lock its stream and sends need."""

    def __init__(self):
        # Not session.lock: a refusal must not wait for the scan that filled the window.
        self.lock = threading.Lock()
        self.scans = {}

    def charge(self, session_id):
        """Count one scan and return 0, or return the whole seconds to wait when the window is full."""
        with self.lock:
            now = time.monotonic()
            scans = self.scans.setdefault(session_id, deque())
            while scans and now - scans[0] >= HISTORY_WINDOW_SECONDS:
                scans.popleft()
            if len(scans) >= HISTORY_SCANS:
                return max(1, math.ceil(HISTORY_WINDOW_SECONDS - (now - scans[0])))
            scans.append(now)
            return 0


class AccountStreams:
    """Count the open streams of each account, so that one person cannot hold every stream of the site. The count
    waits on a condition and not on a plain lock: a stream that is closing gives its place back in a moment, and the
    next one of the account waits for that instead of taking a refusal for a fact."""

    def __init__(self):
        # Not a plain lock: `acquire` waits on it for a closing stream to give its place back.
        self.lock = threading.Condition()
        self.counts = {}

    def acquire(self, account_id, timeout=STREAM_WAIT_SECONDS):
        """Count one stream; False when the account has all of its own open and none of them frees within `timeout`
        seconds."""
        with self.lock:
            last = time.monotonic() + timeout
            while (count := self.counts.get(account_id, 0)) >= STREAMS_PER_ACCOUNT:
                left = last - time.monotonic()
                if left <= 0:
                    return False
                self.lock.wait(left)
            self.counts[account_id] = count + 1
            return True

    def release(self, account_id):
        with self.lock:
            self.counts[account_id] -= 1
            if not self.counts[account_id]:
                del self.counts[account_id]
            # Every one that waits for a place of this account looks again at once.
            self.lock.notify_all()


class StreamLimitResponse:
    def wants_event_stream(self):
        """Whether the request asked for an event stream, as browser EventSource does."""
        accepted = ",".join(self.headers.get_all("Accept", [])).split(",")
        return any(part.split(";", 1)[0].strip().lower() == "text/event-stream" for part in accepted)

    def stream_limit(self):
        """Tell a browser EventSource that no stream slot is free, without holding one; other clients keep 503."""
        if not self.wants_event_stream():
            self.json_response(503, {"error": "Too many streams"})
            return
        self.headers_for(200, "text/event-stream; charset=utf-8")
        self.end_headers()
        try:
            self.wfile.write(b"retry: 2000\n\nevent: too_many_streams\ndata: {}\n\n")
            self.wfile.flush()
        except OSError:
            pass


def stream_closed(connection, timeout):
    """Wait up to `timeout` seconds on `connection` and say whether the client at the other end has gone: a browser
    that drops an old EventSource then gives the place of its stream back at once, and not at the next heartbeat.
    True: gone. A socket with no file number, such as the stand-in of a test, has nothing to look at: the wait is a
    plain sleep and the answer is False."""
    fileno = getattr(connection, "fileno", None)
    if not callable(fileno):
        time.sleep(timeout)
        return False
    try:
        fd = fileno()
    except (AttributeError, OSError, ValueError):
        time.sleep(timeout)
        return False
    if not isinstance(fd, int) or isinstance(fd, bool):
        time.sleep(timeout)
        return False
    if fd < 0:
        return True
    last = time.monotonic() + timeout
    try:
        if not select.select([connection], [], [], timeout)[0]:
            return False
        if isinstance(connection, ssl.SSLSocket):
            # SSLSocket.recv rejects MSG_PEEK; use a zero timeout with recv(1) and restore the prior timeout.
            waiting = connection.gettimeout()
            try:
                connection.settimeout(0)
                gone = connection.recv(1) == b""
            finally:
                try:
                    connection.settimeout(waiting)
                except OSError:
                    pass
        else:
            gone = connection.recv(1, socket.MSG_PEEK | socket.MSG_DONTWAIT) == b""
        if not gone:
            # A byte that nobody reads keeps the socket readable: without this sleep the caller's loop would spin.
            time.sleep(max(0, last - time.monotonic()))
        return gone
    except (TimeoutError, BlockingIOError, ssl.SSLWantReadError):
        # Nothing came within the look: the client is still there.
        return False
    except OSError:
        # A reset, a socket that is gone and a TLS session that ended all read as a client that left.
        return True


_limits, _limits_guard = WeakKeyDictionary(), threading.Lock()


def limits_of(access):
    """The stream counts of the accounts and the counter of failed sign-ins of this access file. All listeners of a
    site share them, as they share the list of `pictures.of`: a second address is no second set of tries."""
    with _limits_guard:
        if access not in _limits:
            _limits[access] = SimpleNamespace(account_streams=AccountStreams(), enroll_limit=Limit())
        return _limits[access]
