"""Remote snapshots from enrolled hosts."""

from importlib import import_module


MODULES = ("protocol", "interfaces", "config", "hosts", "pins", "hub", "listener", "adapter",
           "connector_file", "private_files", "local_chats", "connector", "cli", "connector_cli", "api")


class NotBuilt(Exception):
    """An approved module of the family whose file is not there yet."""


def module(name):
    """The module of one approved name. A name outside `MODULES` is a ValueError; an approved name whose file is
    missing raises `NotBuilt`. Any other import error means the module is broken, and a broken module is never
    hidden, so it travels on."""
    if not isinstance(name, str) or name not in MODULES:
        raise ValueError("An approved remote module is one of: " + ", ".join(MODULES))
    full = f"{__name__}.{name}"
    try:
        return import_module(full)
    except ModuleNotFoundError as error:
        if error.name == full:
            raise NotBuilt(name) from None
        raise
