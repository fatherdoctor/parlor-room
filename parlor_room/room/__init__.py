"""The shared room (docs/architecture.md, section 4).
"""

import os
from importlib import import_module


# The module files, in the order of the design, section 4.7. `store.py` calls `ensure_schema` and the pruning
# hooks in this order.
MODULES = ("pipeline", "store", "image_check", "images", "rate", "members", "roster", "api", "api_images", "fanout",
           "triggers", "in_order", "wake_owner", "wake_stamp", "wake_watch", "wake_paste", "wake_paste_parts",
           "wake_first", "cli", "runner", "runner_parts", "runner_more", "runner_proc", "runner_cli", "mentions",
           "endpoint", "wake", "wake_parts", "wake_more", "wake_ledger", "policy", "policy_parts", "settings_api",
           "mutes", "service", "agents", "catalog", "catalog_parts", "rooms_api", "cli_parts", "cli_more", "members_parts")

WINDOWS = os.name == "nt"


def configure(rooms, wake_ledger_path):
    """Give the configured rooms to the store and the path of the wake ledger to the ledger. `sessions.py` calls
    this once, after `start_check()`."""
    import_module(f"{__name__}.store").configure(rooms)
    import_module(f"{__name__}.wake_ledger").configure(wake_ledger_path)


def start_check():
    """Refuse a configuration that names a room on a host that cannot run one safely."""
    if WINDOWS:
        raise ValueError("The room does not run on a Windows host: a pipe proves the account, not the program "
                         "that posts. Remove the room block")
