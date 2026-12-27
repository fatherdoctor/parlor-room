"""Fakes of the access file with accounts and of the mail reader, for tests that are written before the real ones
(design card-172.md, sections 4.2, 7.3 and 11.1). All people, devices and mail are invented.

    access = FakeAccess([{"id": "kite", "label": "Kite", "role": "owner", "enabled": True, "mail": [], "revision": 1}])
    value = access.sign_in("kite")          # the cookie value of a new device
    access.principal(value)                 # Principal(device_id, "kite", "owner", 1, (), "link")
    access.accounts()                       # {"accounts": [...], "devices": [...], "passkeys": []}, no digest in it
    access.change(edit)                     # edit(record) on a copy; ValueError when no enabled owner is left

    reader = FakeReader({"box-1": [{"id": "m1", "title": "...", "body": "...", "time": 1, "status": "new"}]})
    reader.counts("box-1")                  # {"new", "completed", "refreshed", "incomplete"}
    reader.page("box-1", "all", "", None)   # {"items": [{"id", "title", "time", "status"}], "cursor", "incomplete"}
    reader.item("box-1", "m1")              # {"title", "body", "time", "status"}
    reader.trouble["box-1"] = "incomplete"  # or "failed"
"""

import copy
import secrets
import threading
from contextlib import contextmanager

from parlor_room.access import Principal, digest


ISSUED = 1_789_990_000
DEVICE_SECONDS = 30 * 24 * 60 * 60
PAGE_ROWS = 50
REFRESHED = 1_790_000_000


class FakeAccess:
    """The access file of section 4.2 in memory. `record` is the whole file, with the digests."""

    def __init__(self, accounts):
        self.record = {"schema": 3, "sign_in": {"mode": "link", "changed": ISSUED, "by": "terminal"},
                       "accounts": copy.deepcopy(list(accounts)), "invitations": [], "devices": [], "passkeys": []}
        self._lock = threading.RLock()

    def sign_in(self, account_id):
        """A new device of the account. The cookie value is made here and returned once."""
        account = self._account(account_id)
        value = secrets.token_urlsafe(32)
        self.record["devices"].append({
            "id": secrets.token_hex(6), "account": account_id, "revision": account["revision"],
            "digest": digest(value), "issued": ISSUED, "expires": ISSUED + DEVICE_SECONDS,
            "last_used_day": "2026-12-20", "passkey": None})
        return value

    def _account(self, account_id):
        return next(account for account in self.record["accounts"] if account["id"] == account_id)

    def principal(self, token):
        """As `Access.principal`: None for a cookie that names no device, a disabled account or an old revision."""
        if not isinstance(token, str) or not token.isascii():
            return None
        for device in self.record["devices"]:
            if device["digest"] != digest(token):
                continue
            account = next((row for row in self.record["accounts"] if row["id"] == device["account"]), None)
            if account is None or account["enabled"] is not True or account["revision"] != device["revision"]:
                return None
            return Principal(device["id"], account["id"], account["role"], account["revision"],
                             tuple(account["mail"]), self.record["sign_in"]["mode"])
        return None

    def allows(self, token):
        return self.principal(token) is not None

    def stamp(self):
        return repr(self.record)

    @contextmanager
    def locked(self):
        with self._lock:
            yield

    def accounts(self):
        """The accounts and the devices, as copies and without any digest. The fake holds no passkey."""
        return {"accounts": copy.deepcopy(self.record["accounts"]),
                "devices": [{key: value for key, value in device.items() if key != "digest"}
                            for device in self.record["devices"]],
                "passkeys": []}

    def change(self, edit):
        """Run `edit(record)` on a copy and keep the copy. With no enabled owner left nothing is kept."""
        with self.locked():
            changed = copy.deepcopy(self.record)
            edit(changed)
            if not any(account["role"] == "owner" and account["enabled"] is True for account in changed["accounts"]):
                raise ValueError("The last enabled owner stays")
            self.record = changed


class FakeReader:
    """The three reads of section 7.3 over `{pair_id: [item, ...]}`. An item has `id`, `title`, `body`, `time` and
    `status` ("new" or "completed"). An unknown pair is a KeyError and an unknown item a LookupError.

    `trouble[pair_id]` is "incomplete" for a scan that stopped at a limit, or "failed" for a folder that cannot be
    read: every read of that pair then raises OSError."""

    def __init__(self, pairs):
        self.pairs = copy.deepcopy(dict(pairs))
        self.trouble = {}
        self.refreshed = REFRESHED

    def _items(self, pair_id):
        items = self.pairs[pair_id]
        if self.trouble.get(pair_id) == "failed":
            raise OSError("The folder cannot be read")
        # Newest first, and the ID decides between two of one time.
        return sorted(items, key=lambda item: (-item["time"], item["id"]))

    def _incomplete(self, pair_id):
        return self.trouble.get(pair_id) == "incomplete"

    def counts(self, pair_id):
        """The number in each folder and the time of the last good refresh. An incomplete scan withholds the numbers."""
        items = self._items(pair_id)
        incomplete = self._incomplete(pair_id)
        new, completed = (None if incomplete else sum(item["status"] == status for item in items)
                          for status in ("new", "completed"))
        return {"new": new, "completed": completed, "refreshed": self.refreshed, "incomplete": incomplete}

    def page(self, pair_id, status, text, cursor):
        """Up to 50 rows without their bodies, and the cursor of the older ones or None."""
        if status not in ("all", "new", "completed"):
            raise ValueError("The status is all, new or completed")
        if cursor is not None and not (isinstance(cursor, str) and cursor.isdecimal()):
            raise ValueError("The cursor is not of this list")
        word = (text or "").casefold()
        rows = [item for item in self._items(pair_id)
                if status in ("all", item["status"])
                and (word in item["title"].casefold() or word in item["body"].casefold())]
        start = int(cursor or 0)
        end = start + PAGE_ROWS
        return {"items": [{key: item[key] for key in ("id", "title", "time", "status")} for item in rows[start:end]],
                "cursor": str(end) if end < len(rows) else None,
                "incomplete": self._incomplete(pair_id)}

    def item(self, pair_id, item_id):
        for item in self._items(pair_id):
            if item["id"] == item_id:
                return {key: item[key] for key in ("title", "body", "time", "status")}
        raise LookupError("No such item: refresh the list")
