"""Stateless helpers and size constants for the private host store."""

REMOVAL_ROOM = 1024  # keep space for revocations when adding or updating records
CODE_BYTES = 32  # an enrollment code is 32 random bytes, shown as 64 lower-case hex digits
NEW_CHAT_ID = 16  # a generated chat ID is 16 lower-case hex digits


def _bury(record, kind, ids):
    """Remember removed IDs, the newest last."""
    new = sorted(ids)
    record["tombstones"][kind] = [item for item in record["tombstones"][kind] if item not in new] + new


def _grant_snapshot(grant):
    return {"label": grant.label, "providers": list(grant.providers), "max_chats": grant.max_chats}


def _grant_arguments(snapshot):
    return {**snapshot, "providers": tuple(snapshot["providers"])}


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
