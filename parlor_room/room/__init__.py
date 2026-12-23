"""The shared room (docs/architecture.md, section 4).

Every module file of section 4.1 exists from the first step, with its real signatures. Until its own step merges,
a module is a stub: it refuses or does nothing, and it never allows an automatic action (section 4.4). A module
says it is finished by setting `BUILT = True` in its own file. `start_check` refuses a configured room while any
module is still a stub, so no half-built room runs on a real host.
"""

import os
from importlib import import_module


# The module files, in the order of the design, section 4.7. `store.py` calls `ensure_schema` and the pruning
# hooks in this order.
MODULES = ("pipeline", "store", "image_check", "images", "rate", "members", "api", "api_images", "fanout",
           "triggers", "in_order", "wake_owner", "wake_stamp", "wake_watch", "wake_paste", "wake_first", "cli", "runner",
           "runner_proc", "runner_cli", "mentions", "endpoint", "wake", "wake_ledger", "policy", "settings_api", "mutes",
           "service", "agents", "catalog", "rooms_api")

# For tests only: run a half-built room over the fakes of tests/room_fakes.py. Nothing in the configuration, the
# environment or the command line sets it.
ALLOW_STUBS = False

WINDOWS = os.name == "nt"


def built():
    """The finished modules, in the order of MODULES."""
    return tuple(name for name in MODULES
                 if getattr(import_module(f"{__name__}.{name}"), "BUILT", False) is True)


def stubs():
    """The modules that are still stubs."""
    finished = built()
    return tuple(name for name in MODULES if name not in finished)


def __getattr__(name):
    # `room.BUILT` lists the finished modules; it is read from the module files each time, so it cannot go stale.
    if name == "BUILT":
        return built()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def configure(rooms, wake_ledger_path):
    """Give the configured rooms to the store and the path of the wake ledger to the ledger. `sessions.py` calls
    this once, after `start_check()`."""
    import_module(f"{__name__}.store").configure(rooms)
    import_module(f"{__name__}.wake_ledger").configure(wake_ledger_path)


def start_check():
    """Refuse a configuration that names a room on a host, or in a build, that cannot run one safely."""
    if WINDOWS:
        # Not lifted by ALLOW_STUBS: on Windows the pipe proves the account, not the program that posts.
        raise ValueError("The room does not run on a Windows host: a pipe proves the account, not the program "
                         "that posts. Remove the room block")
    unfinished = stubs()
    if unfinished and not ALLOW_STUBS:
        raise ValueError("The room is not built yet in this version (unfinished: " + ", ".join(unfinished)
                         + "). Remove the room block")
