"""What runs a room in the server: its member socket and its wakes, from the start of `serve` to its end.

`server.py` enters `running(settings)` before it answers the first request. A room that cannot be opened then stops
the start, with a reason: a page that shows a room which no agent can reach would look healthy and be dead.
"""

import os
import socket
import stat
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from ..audit import audit
from . import members, wake

BUILT = True

START_SECONDS = 10
AGAIN_SECONDS = 5  # the wait before a member socket that ended by an error is opened again


def clear_socket(path):
    """Remove a member socket that a server left behind when it was killed. A socket that answers stays, and so does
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


class Door:
    """The thread that serves the member socket of one room."""

    def __init__(self, room):
        self.room = room
        self.stopping = threading.Event()
        self.error = None
        self.thread = threading.Thread(target=self.run, name=f"parlor-room-members-{room.id}", daemon=True)

    def listener(self):
        return members.Listener.serving.get(self.room.id)

    def run(self):
        while not self.stopping.is_set():
            try:
                members.serve(self.room.id)
            except Exception as error:
                self.error = error
                audit("room_socket", "failed")
            self.stopping.wait(AGAIN_SECONDS)

    def open(self):
        """Start the thread; return when the socket listens. A socket that does not open is a ValueError."""
        members.Listener.check_folder(Path(self.room.member_socket).parent)
        clear_socket(self.room.member_socket)
        self.thread.start()
        deadline = time.monotonic() + START_SECONDS
        while self.listener() is None:
            if self.error is not None or time.monotonic() > deadline:
                raise ValueError(f"The member socket of the room {self.room.id} does not open: "
                                 f"{self.error or 'no answer'}")
            time.sleep(0.01)

    def close(self):
        self.stopping.set()
        listener = self.listener()
        if listener is not None:
            listener.stop()
        if self.thread.is_alive():
            self.thread.join(timeout=START_SECONDS)


@contextmanager
def running(settings):
    """Serve every configured room while the block runs. With no room this does nothing."""
    if not settings.rooms:
        yield
        return
    members.Site.settings = settings
    doors = []
    try:
        for room in settings.rooms:
            door = Door(room)
            doors.append(door)
            door.open()
        # After every socket: the first pass of a room can wake a member, and that member reads at once.
        # A room whose agents are woken from outside gets the thread too: it records what it hands over.
        for room in settings.rooms:
            wake.Controller.start(room.id)
        yield
    finally:
        wake.Controller.stop()
        for door in doors:
            door.close()
        members.Site.settings = None
