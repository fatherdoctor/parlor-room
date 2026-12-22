"""The watch of the owner's side that sends the `idle` note when a session has become idle.

The wake endpoint makes one after an answer of `busy` (design, section 4.4). It looks at the size and the change
time of the transcript, reads no text of it and types nothing. When it ends without a signal, the room's own looks
are the fallback.
"""

import os
import threading
import time


BUILT = True

LOOK_SECONDS = 2
CHECK_SECONDS = 10
LIFE_SECONDS = 60 * 60


class Watch:
    """`is_idle() -> bool` and `signal()` are the caller's; `clock` is the monotonic clock.

    The 60 minutes run from the moment the watch is made, so the caller makes a new one for a later `busy`. The
    descriptor stays the caller's: the watch never closes it, and the caller closes it only after the watch ended.
    """

    def __init__(self, transcript_fd, is_idle, signal, clock=time.monotonic):
        self.transcript_fd = transcript_fd
        self.is_idle = is_idle
        self.signal = signal
        self.clock = clock
        self._ends_at = clock() + LIFE_SECONDS
        self._seen = None
        self._checked_at = None
        self._thread = None
        self._ended = threading.Event()
        self._lock = threading.Lock()

    def step(self):
        """Make one look; False when the watch has ended."""
        if self._ended.is_set():
            return False
        now = self.clock()
        if now >= self._ends_at:
            return self._end()
        try:
            status = os.fstat(self.transcript_fd)
        except OSError:
            return self._end()
        seen = (status.st_size, status.st_mtime_ns)
        quiet = seen == self._seen
        self._seen = seen
        if not quiet or (self._checked_at is not None and now - self._checked_at < CHECK_SECONDS):
            return True
        self._checked_at = now
        try:
            idle = self.is_idle()
        except BlockingIOError:
            idle = False  # another process holds `input_lock`: busy, as in the wake contract
        except Exception:
            return self._end()
        # Only True counts: a reason word such as "busy" must not pass as idle.
        if idle is not True:
            return not self._ended.is_set()
        with self._lock:
            # A stop during the check wins. The watch ends before the signal, so a failed one is never repeated.
            if self._ended.is_set():
                return False
            self._ended.set()
        try:
            self.signal()
        except Exception:
            pass  # one try only; the room's own looks are the fallback
        return False

    def start(self):
        """Run `step` every 2 seconds in one daemon thread. A second start is an error."""
        with self._lock:
            if self._thread is not None:
                raise RuntimeError("already started")
            self._thread = threading.Thread(target=self._run, name="wake-watch", daemon=True)
            self._thread.start()

    def stop(self):
        """End the watch. It does not wait for a look or a signal that is already on its way."""
        self._end()

    def _run(self):
        while self.step() and not self._ended.wait(LOOK_SECONDS):
            pass

    def _end(self):
        with self._lock:
            self._ended.set()
        return False
