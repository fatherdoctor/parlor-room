"""The default places of this account, for the commands that get no path. Nothing is created here."""

import os
from pathlib import Path

from ..site_config import ROOM_DATA_NAME


NAME = "parlor-room"


def base_folder(variable):
    """The folder that the variable names. A relative one does not count, as the XDG rules say."""
    value = os.environ.get(variable, "")
    return Path(value) if os.path.isabs(value) else None


def own_folder():
    """The folder that PARLOR_ROOM_HOME gives to a second copy, or None. It then holds all that this copy keeps for the
    account (docs/two-copies.md), so nothing of the everyday copy is read or written by a default."""
    value = os.environ.get("PARLOR_ROOM_HOME")
    if not value:
        return None
    folder = Path(value).expanduser()
    if not folder.is_absolute():
        raise ValueError(f"PARLOR_ROOM_HOME must be a whole path, and not {value}")
    return folder


def owner_folder():
    """Where the owner of an agent has the member file, the token and the switches."""
    return own_folder() or Path.home() / ".config" / NAME


def image_folder():
    own = own_folder()
    return own / "images" if own else Path.home() / ".cache" / NAME / "images"


def config_folder():
    return own_folder() or (base_folder("XDG_CONFIG_HOME") or Path.home() / ".config") / NAME


def site_file():
    return config_folder() / "site.json"


def access_folder():
    return config_folder() / "access"


def room_data():
    """Beside the access file, where a site without the key `room_data` has its rooms already."""
    return access_folder() / ROOM_DATA_NAME


def link_folder():
    return config_folder() / "links"


def socket_folder():
    runtime = None if own_folder() else base_folder("XDG_RUNTIME_DIR")
    return runtime / NAME if runtime else config_folder() / "run"
