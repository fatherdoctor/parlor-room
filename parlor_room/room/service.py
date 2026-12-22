"""What runs a room in the server: its member socket and its wakes, from the start of `serve` to its end.

`server.py` enters `running(settings)` before it answers the first request. A room that cannot be opened then stops
the start, with a reason: a page that shows a room which no agent can reach would look healthy and be dead.
"""

import threading
import time
from contextlib import contextmanager
from pathlib import Path

from ..audit import audit
from ..local_socket import clear_socket
from ..site_config import WAKE_LEDGER_NAME
from . import catalog, members, wake, wake_ledger

BUILT = True

START_SECONDS = 10
AGAIN_SECONDS = 5  # the wait before a member socket that ended by an error is opened again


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


def end_wakes(room_id):
    """End the wake thread of one room for good. `wake.Controller.stop` ends those of all rooms.

    The controller stays in the table, stopped and with a thread: a post that was stored just before the end can still
    signal it, and `signal` starts a thread only for a controller that has none.
    """
    controller = wake.Controller.of(room_id)
    controller.stopping = True
    with wake.Controller.guard:
        if controller.thread is None:
            controller.thread = threading.Thread(target=controller.loop, name=f"parlor-room-wake-{room_id}", daemon=True)
            controller.thread.start()
    controller.signalled.set()
    if controller.thread is not threading.current_thread():
        controller.thread.join(timeout=START_SECONDS)


def opened(room_id):
    """A room was made while the server runs: start its wakes. The member socket of the site is not this room's work."""
    wake.Controller.start(room_id)


def closed(room_id):
    """A room was deleted: its transactions are refused already. End its wakes, then put its files away. Return the line of
    `Catalog.finish`."""
    end_wakes(room_id)
    return catalog.Catalog.current.finish(room_id)


@contextmanager
def running(settings):
    """Serve every room while the block runs: those of the configuration and those of the catalog. A site with no room
    runs too, so that the page can make the first one."""
    members.Site.settings = settings
    if settings.wake_ledger is None and settings.site.room_data is not None:
        # No configured room says where the ledger is. Without one nobody would be woken.
        wake_ledger.configure(str(Path(settings.site.room_data) / WAKE_LEDGER_NAME))
    doors = []
    try:
        catalog.open_catalog(settings)
        rooms = catalog.open_rooms(settings)
        # A room of the page has no member socket of its own.
        for room in (room for room in rooms if room.member_socket):
            door = Door(room)
            doors.append(door)
            door.open()
        # After every socket: the first pass of a room can wake a member, and that member reads at once.
        # A room whose agents are woken from outside gets the thread too: it records what it hands over.
        for room in rooms:
            wake.Controller.start(room.id)
        yield
    finally:
        wake.Controller.stop()
        for door in doors:
            door.close()
        catalog.close_catalog()
        members.Site.settings = None
