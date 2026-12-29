"""Small helpers of the registration module, split out so that each file stays under 600 working lines."""

import hashlib
import os
import stat
from pathlib import Path

from .site_config import MAX_NAME, RESERVED_HANDLES, ROOM_HANDLE, chosen_handle, default_handle


MAX_FILE = 16 * 1024


def absolute(value, what):
    if not isinstance(value, str) or not value.startswith("/") or "\x00" in value or len(value) > 4096:
        raise ValueError(f"{what} must be an absolute path")
    return value


def owned_by(path, uid, kind, *, follow_symlinks=True):
    """The path's target is of the given kind and belongs to the grant's owner."""
    try:
        info = os.stat(path) if follow_symlinks else os.lstat(path)
    except OSError:
        return False
    return info.st_uid == uid and kind(info.st_mode)


def check_handle(handle):
    if not isinstance(handle, str) or not ROOM_HANDLE.fullmatch(handle) or handle in RESERVED_HANDLES:
        raise ValueError("A handle is 2 to 24 characters of a-z, 0-9 and -, and not a reserved word")


def unique_label(wanted, used):
    """The wanted label, numbered from 2 when another row already shows it ("Claude", "Claude 2")."""
    label, number = wanted, 1
    while label.casefold() in used:
        number += 1
        suffix = f" {number}"
        label = wanted[:MAX_NAME - len(suffix)].rstrip() + suffix
    used.add(label.casefold())
    return label


def family_name(provider):
    return provider.capitalize()


def safe_folder(grant):
    """The folder is a real directory that only its owner or root can change."""
    try:
        info = os.lstat(grant.dir)
    except OSError:
        return False
    return (stat.S_ISDIR(info.st_mode) and info.st_uid in (0, grant.uid)
            and not info.st_mode & (stat.S_IWGRP | stat.S_IWOTH))


def read_file(grant, path):
    """Read one registration without following a link; return its bytes, or None when it is not a file of the owner or
    cannot be read. The descriptor is closed on every way out."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            # Checked before `fdopen`, which raises for a folder and then leaves the descriptor open.
            info = os.fstat(descriptor)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != grant.uid
                    or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH) or info.st_size > MAX_FILE):
                return None
            with os.fdopen(descriptor, "rb", closefd=False) as source:
                return source.read(MAX_FILE + 1)
        finally:
            os.close(descriptor)
    except OSError:
        return None


def folder_tag(folder):
    """A short stable tag of the grant folder. Each grant has its own folder, so the tag keeps default IDs of
    different grants apart; the owner command can see only its own folder, never the others or the configuration."""
    return hashlib.sha256(os.path.realpath(folder).encode()).hexdigest()[:8]


def default_id(folder, provider):
    """The next free `<provider>-<folder tag>-<n>` in this folder."""
    stem = f"{provider}-{folder_tag(folder)}"
    number = 1
    while (Path(folder) / f"{stem}-{number}.json").exists():
        number += 1
    return f"{stem}-{number}"


def suggestion(*names):
    """The @ name of the first of these names that gives one, or None. Each name folds as `default_handle` does, so the
    screen name of an agent stands before its ID. What a person types is no name here: `check_handle` takes it as it is."""
    for name in names:
        try:
            return chosen_handle(default_handle(name or ""))
        except ValueError:
            continue
    return None
