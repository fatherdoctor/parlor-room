"""The shape of the private host store: the bounds and field names of its record, and every check of one.

This is the part of `hosts.py` that only looks at values: it opens no file, takes no lock and writes nothing.
`hosts.py` imports every name here, so each one is still a name of that module. The rule of the store holds
here too: a code or a key is only ever seen as a SHA-256 digest, no error or return value carries one, and
nothing here ever looks at a peer address.
"""

from ..registry import LINK_ID, PROVIDERS
from ..site_config import MAX_NAME
from . import interfaces, protocol


SCHEMA = 1
MAX_CODES = 64  # the bounded number of issued, not yet expired, enrollment codes
MIN_REVISION = 1
HOST_FIELDS = {"revision", "grant", "key", "key_made", "pending", "chats"}
GRANT_FIELDS = {"label", "providers", "max_chats"}
CHAT_FIELDS = {"provider", "label", "enrolled"}
CODE_FIELDS = {"digest", "host", "chat", "provider", "label", "issued", "expires", "used"}
TOMB_FIELDS = {"hosts", "chats"}


def _valid_grant(snapshot):
    return (isinstance(snapshot, dict) and set(snapshot) == GRANT_FIELDS
            and _label(snapshot["label"]) and type(snapshot["max_chats"]) is int
            and 1 <= snapshot["max_chats"] <= protocol.MAX_CHATS_PER_GRANT
            and isinstance(snapshot["providers"], list) and bool(snapshot["providers"])
            and all(isinstance(item, str) and item in PROVIDERS for item in snapshot["providers"])
            and len(set(snapshot["providers"])) == len(snapshot["providers"]))


def _host_id(value):
    return isinstance(value, str) and protocol.HOST_ID.fullmatch(value) is not None


def _label(value):
    return (isinstance(value, str) and 0 < len(value) <= MAX_NAME and value == value.strip()
            and value.isprintable())


def _grants(grants):
    if not isinstance(grants, (tuple, list)) or len(grants) > protocol.MAX_GRANTS:
        raise ValueError("The remote family holds at most eight grants")
    seen = set()
    for grant in grants:
        if (not isinstance(grant, interfaces.Grant) or not _host_id(grant.id) or grant.id in seen
                or not _label(grant.label) or not grant.providers
                or any(item not in PROVIDERS for item in grant.providers)
                or type(grant.max_chats) is not int or not 1 <= grant.max_chats <= protocol.MAX_CHATS_PER_GRANT):
            raise ValueError("A remote grant is a family ID, a label, providers of the family and a chat count")
        seen.add(grant.id)
    return tuple(grants)


def _hex64(value):
    return isinstance(value, str) and protocol.KEY64.fullmatch(value) is not None


def _valid(record):
    """Every check of the record before any part of it is trusted. An unknown schema, a duplicate ID, a bad
    field type or a dangling reference refuses the whole record."""
    if not isinstance(record, dict) or set(record) != {"schema", "hosts", "codes", "tombstones"}:
        return False
    if type(record["schema"]) is not int or record["schema"] != SCHEMA:
        return False
    hosts = record["hosts"]
    if not isinstance(hosts, dict) or len(hosts) > protocol.MAX_GRANTS:
        return False
    chats_seen = set()
    for host, row in hosts.items():
        if not _host_id(host) or not isinstance(row, dict) or set(row) - {"base_grant"} != HOST_FIELDS:
            return False
        if type(row["revision"]) is not int or not MIN_REVISION <= row["revision"] <= protocol.MAX_N:
            return False
        snapshot = row["grant"]
        anchor = row.get("base_grant")
        if not _valid_grant(snapshot) or (anchor is not None and not _valid_grant(anchor)):
            return False
        if row["key"] is not None and not _hex64(row["key"]):
            return False
        if (row["key"] is None) != (row["key_made"] is None):
            return False
        if row["key_made"] is not None and (type(row["key_made"]) is not int or row["key_made"] < 0):
            return False
        if row["pending"] is not None and not _hex64(row["pending"]):
            return False
        chats = row["chats"]
        if not isinstance(chats, dict) or len(chats) > snapshot["max_chats"] or (chats and row["key"] is None):
            return False
        for chat, chat_row in chats.items():
            if (not isinstance(chat, str) or not LINK_ID.fullmatch(chat) or chat in chats_seen
                    or not isinstance(chat_row, dict) or set(chat_row) != CHAT_FIELDS
                    or chat_row["provider"] not in snapshot["providers"] or not _label(chat_row["label"])
                    or type(chat_row["enrolled"]) is not int or chat_row["enrolled"] < 0):
                return False
            chats_seen.add(chat)
    if len(chats_seen) > protocol.MAX_SITE_CHATS:
        return False
    codes = record["codes"]
    if not isinstance(codes, list) or len(codes) > MAX_CODES:
        return False
    digests = set()
    tombstones = record["tombstones"]
    if not isinstance(tombstones, dict) or set(tombstones) != TOMB_FIELDS:
        return False
    for kind in TOMB_FIELDS:
        listed = tombstones[kind]
        if not isinstance(listed, list):
            return False
        shape = _host_id if kind == "hosts" else (lambda item: isinstance(item, str) and LINK_ID.fullmatch(item))
        if not all(shape(item) for item in listed):
            return False  # shape first: a dict or list item is unhashable, and the duplicate check needs hashes
        if len(set(listed)) != len(listed):
            return False
    for code in codes:
        if (not isinstance(code, dict) or set(code) != CODE_FIELDS
                or not _hex64(code["digest"]) or code["digest"] in digests
                or not _host_id(code["host"]) or not isinstance(code["chat"], str)
                or not LINK_ID.fullmatch(code["chat"]) or code["provider"] not in PROVIDERS
                or not _label(code["label"]) or type(code["issued"]) is not int or type(code["expires"]) is not int
                or code["expires"] <= code["issued"]
                or (code["used"] is not None and not _hex64(code["used"]))):
            return False
        digests.add(code["digest"])
        # A dangling code refuses the record: its host must hold a record, and its chat must not be removed.
        row = hosts.get(code["host"])
        if row is None or code["chat"] in tombstones["chats"]:
            return False
    if set(tombstones["chats"]) & chats_seen:
        return False
    if set(tombstones["hosts"]) & set(hosts):
        return False
    return True
