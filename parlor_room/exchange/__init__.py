"""The exchange room between two sites (docs/designs/v05-exchange-room.md, section 3.14).

A module file is made by the task that fills it. Until then it is missing, and a configuration with an
`exchange` block refuses to start: no half-built exchange runs. A site with local rooms only never reads
this family and starts as before.
"""

from collections.abc import Mapping
from contextlib import nullcontext
from importlib import import_module


# The module files of the design, section 3.14, in its order.
MODULES = ("records", "envelope", "keys", "outbox", "inbox", "border", "roster", "receipts", "retention",
           "carrier_socket", "carrier", "carrier_journal", "carrier_chunks", "carrier_git", "api",
           "api_members", "api_settings", "cli")


class NotBuilt(Exception):
    """An approved module of the family whose file is not there yet, or says that it is not filled yet."""


def module(name):
    """The module of one approved name. A name outside `MODULES` is a ValueError. An approved name whose file
    is missing raises `NotBuilt`, and so does a file that says `BUILT = False` (a placeholder that only
    refuses). Any other import error means the module is broken, and a broken module is never hidden, so it
    travels on."""
    if not isinstance(name, str) or name not in MODULES:
        raise ValueError("An approved exchange module is one of: " + ", ".join(MODULES))
    full = f"{__name__}.{name}"
    try:
        found = import_module(full)
    except ModuleNotFoundError as error:
        if error.name == full:
            raise NotBuilt(name) from None
        raise
    if getattr(found, "BUILT", True) is False:
        raise NotBuilt(name)
    return found


def has_exchange(room):
    """True for a room block, or a room record, that has an `exchange` block."""
    block = room.get("exchange") if isinstance(room, Mapping) else getattr(room, "exchange", None)
    return block is not None


def start_check(rooms):
    """Refuse the rooms of a configuration when one has an `exchange` block and any module of the family is
    not built. Without such a block nothing of the family is imported and nothing is refused."""
    if not any(has_exchange(room) for room in rooms or ()):
        return
    missing = []
    for name in MODULES:
        try:
            module(name)
        except NotBuilt:
            missing.append(name)
    if missing:
        raise ValueError("The exchange room is not built in this version (not built: " + ", ".join(missing)
                         + "). Remove the `exchange` block of the room")


def start(settings):
    """The context manager of the running exchange of a site: the start steps and the server side of the
    carrier socket. The room service enters it after the rooms are open, and before the wakes and the page. It
    refuses as `start_check` does. For a site without an exchange room it is a manager that does nothing."""
    rooms = tuple(getattr(settings, "rooms", None) or ())
    start_check(rooms)
    if not any(has_exchange(room) for room in rooms):
        return nullcontext()
    return module("carrier_socket").running(settings)
