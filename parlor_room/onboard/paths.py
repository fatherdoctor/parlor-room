"""The default places of this account, for the commands that get no path. Nothing is created here."""

import os
from pathlib import Path

from ..site_config import ROOM_DATA_NAME


NAME = "parlor-room"


def base_folder(variable):
    """The folder that the variable names. A relative one does not count, as the XDG rules say."""
    value = os.environ.get(variable, "")
    return Path(value) if os.path.isabs(value) else None


def config_folder():
    return (base_folder("XDG_CONFIG_HOME") or Path.home() / ".config") / NAME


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
    runtime = base_folder("XDG_RUNTIME_DIR")
    return runtime / NAME if runtime else config_folder() / "run"
