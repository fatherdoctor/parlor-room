"""The small helpers of the private host store: the rows it builds and the plain checks of a file and of JSON.

This is the part of `hosts.py` that holds no state: it opens no file, takes no lock and writes nothing.
`hosts.py` imports every name here, so each one is still a name of that module. The rule of the store holds
here too: a code or a key is only ever seen as a SHA-256 digest, no error or return value carries one, and
nothing here ever looks at a peer address.
"""

from .. import private
from . import interfaces
from .hosts_parts import MIN_REVISION, SCHEMA


def _bury(record, kind, ids):
    """Remember removed IDs, the newest last."""
    new = sorted(ids)
    record["tombstones"][kind] = [item for item in record["tombstones"][kind] if item not in new] + new


def _binding(host, row, chat, chat_row):
    return interfaces.Binding(chat, host, row["revision"], chat_row["provider"], chat_row["label"],
                              chat_row["enrolled"])


def _grant_snapshot(grant):
    return {"label": grant.label, "providers": list(grant.providers), "max_chats": grant.max_chats}


def _grant_arguments(snapshot):
    return {**snapshot, "providers": tuple(snapshot["providers"])}


def _new_host(grant):
    return {"revision": MIN_REVISION, "grant": _grant_snapshot(grant), "key": None,
            "key_made": None, "pending": None, "chats": {}}


def _empty():
    return {"schema": SCHEMA, "hosts": {}, "codes": [],
            "tombstones": {"hosts": [], "chats": []}}


def _own_file(info):
    """An exact 0600 regular file of this process with a single link: no symlink (the open refused it), no
    hard link, and no other reader or writer."""
    return private.file(info) and info.st_nlink == 1


def _absolute(value):
    if not isinstance(value, str) or not value.startswith("/") or "\x00" in value or len(value) > 4096:
        raise ValueError("The remote state file must be an absolute path")
    return value


def _unique(pairs):
    """One object of `json.loads`, refusing a repeated key at every depth."""
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("A repeated key")
    return result


def _not_a_number(name):
    """`json.loads` calls this for NaN and Infinity: the record holds only finite numbers."""
    raise ValueError("A number that is not finite")
