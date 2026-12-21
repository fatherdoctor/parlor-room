"""The watch of the owner's side that sends the `idle` note when a session has become idle.

A stub until step R2: it looks at nothing, starts no thread and signals nothing.
"""

import time


BUILT = False


class Watch:
    """`is_idle() -> bool` and `signal()` are the caller's; `clock` is the monotonic clock."""

    def __init__(self, transcript_fd, is_idle, signal, clock=time.monotonic):
        self.transcript_fd = transcript_fd
        self.is_idle = is_idle
        self.signal = signal
        self.clock = clock

    def step(self):
        """Make one look; False when the watch has ended. The stub looks at nothing."""
        raise RuntimeError("not built")

    def start(self):
        """Run `step` every 2 seconds in one daemon thread. The stub starts none."""
        raise RuntimeError("not built")

    def stop(self):
        raise RuntimeError("not built")
