"""What runs a room in the server: its member socket, its exchange and its wakes, from the start of `serve` to its end.

`main.py` enters `running(settings)` before it answers the first request. A room that cannot be opened then stops
the start, with a reason: a page that shows a room which no agent can reach would look healthy and be dead.
"""

import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from .. import exchange
from ..audit import audit
from ..local_socket import clear_socket
from ..site_config import SOCKET_NAME, WAKE_LEDGER_NAME
from . import catalog, members, store, wake, wake_ledger

START_SECONDS = 10
NO_SOCKET = "Rooms cannot be made yet: set agent_socket in the configuration once, and restart the server."
AGAIN_SECONDS = 5  # the wait before a member socket that ended by an error is opened again


class Door:
    """The thread that serves one member socket: the one of a direct room, or with `room` None the one of the site."""

    def __init__(self, path, room=None):
        self.path = path
        self.room = room
        self.name = "site" if room is None else f"room {room.id}"
        self.stopping = threading.Event()
        self.error = None
        self.thread = threading.Thread(target=self.run, name=f"parlor-room-members-{self.name}", daemon=True)

    def listener(self):
        return members.Listener.serving.get(members.Listener.SITE if self.room is None else self.room.id)

    def serve(self):
        if self.room is None:
            members.SiteListener(self.path).run()
        else:
            members.serve(self.room.id)

    def run(self):
        while not self.stopping.is_set():
            try:
                self.serve()
            except Exception as error:
                self.error = error
                audit("room_socket", "failed")
            self.stopping.wait(AGAIN_SECONDS)

    def open(self):
        """Start the thread; return when the socket listens. A socket that does not open is a ValueError."""
        members.Listener.check_folder(Path(self.path).parent)
        clear_socket(self.path)
        self.thread.start()
        deadline = time.monotonic() + START_SECONDS
        while self.listener() is None:
            if self.error is not None or time.monotonic() > deadline:
                raise ValueError(f"The member socket of the {self.name} does not open: "
                                 f"{self.error or 'no answer'}")
            time.sleep(0.01)

    def close(self):
        self.stopping.set()
        listener = self.listener()
        if listener is not None:
            listener.stop()
        if self.thread.is_alive():
            self.thread.join(timeout=START_SECONDS)


def has_default_socket(settings):
    """Nobody chose the path of the member socket: it lies in `room_data`."""
    folder = settings.site.room_data
    return folder is not None and settings.site.agent_socket == str(Path(folder) / SOCKET_NAME)


def default_socket(settings):
    """The path of the default socket when it can be opened, else None: a path that nobody chose stops no start. The folder
    is made for a site that has agents. One without any makes no file."""
    path = Path(settings.site.agent_socket)
    if not path.parent.exists() and not (settings.registry.grants or settings.static_sessions):
        return None
    try:
        path.parent.mkdir(mode=0o700, exist_ok=True)
        members.Listener.check_folder(path.parent)
    except (OSError, ValueError):
        return None
    # The longest path that a Unix socket takes.
    return None if len(os.fsencode(path)) > 107 else str(path)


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
    # The handles that no registration may take.
    settings.registry.handles = {member.handle: member.member_id for room in settings.rooms for member in room.members}
    doors = []
    try:
        catalog.open_catalog(settings)
        rooms = catalog.open_rooms(settings)
        # A room that cannot be opened stops the start. One of the page only answers that it cannot be read.
        for room in (room for room in rooms if room.member_socket and room.form != "direct"):
            with store.transaction(room.id):
                pass
        path = default_socket(settings) if has_default_socket(settings) else settings.site.agent_socket
        if path is None and (settings.registry.grants or settings.static_sessions):
            catalog.Catalog.current.closed = NO_SOCKET
        # The socket of the site opens also while there is no room: the page can make the first one at any time.
        for door in [*([] if path is None else [Door(path)]),
                     *(Door(room.member_socket, room) for room in rooms if room.form == "direct")]:
            doors.append(door)
            door.open()
        with exchange.start(settings):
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
