"""The default places of this account, for the commands that get no path. Nothing is created here."""

import os
import shlex
import stat
from pathlib import Path

from ..site_config import ROOM_DATA_NAME


NAME = "parlor-room"


def base_folder(variable):
    """The folder that the variable names. A relative one does not count, as the XDG rules say."""
    value = os.environ.get(variable, "")
    return Path(value) if os.path.isabs(value) else None


def own_folder():
    """The folder that PARLOR_ROOM_HOME gives to a second copy, or None. It then holds all that this copy keeps for the
    account (docs/two-copies.md), so nothing of the everyday copy is read or written by a default.

    Links and ".." are followed first. A path that leads to the everyday folder is no second copy and gives None. A folder
    that another account owns or may write is a ValueError: that account could put its own token and sockets there."""
    value = os.environ.get("PARLOR_ROOM_HOME")
    if not value:
        return None
    folder = Path(value).expanduser()
    if not folder.is_absolute():
        raise ValueError(f"PARLOR_ROOM_HOME must be a whole path, and not {value}")
    folder = Path(os.path.realpath(folder))
    usual = [Path.home() / ".config" / NAME, (base_folder("XDG_CONFIG_HOME") or Path.home() / ".config") / NAME]
    if str(folder) in map(os.path.realpath, usual):
        return None
    try:
        info = folder.stat()
    except FileNotFoundError:
        return folder  # The first command that writes makes it, for this account only.
    except OSError as error:
        raise ValueError(f"PARLOR_ROOM_HOME: {folder} cannot be used: {error.strerror}") from None
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError(f"PARLOR_ROOM_HOME: {folder} is not a folder")
    if os.name == "posix":
        if info.st_uid != os.geteuid():
            raise ValueError(f"PARLOR_ROOM_HOME: {folder} belongs to another account. Choose a folder of your own")
        if info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            raise ValueError(f"PARLOR_ROOM_HOME: other accounts may write to {folder}. If it is yours alone, run: "
                             f"chmod go-w {shlex.quote(str(folder))}")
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
