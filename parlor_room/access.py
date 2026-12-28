"""One-use invitations, passkeys and revocable devices for individual accounts (version 3 of the access file)."""

import copy
import fcntl
import hashlib
import hmac
import json
import os
import re
import secrets
import stat
import tempfile
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path

from . import access_history
from .access_history import ROLES, _identifier, _label, _number, _touch
from .challenges import CHALLENGE_SECONDS, LINK_PURPOSES, LINK_TRIES, TERMINAL, link_ended, new_link, pending_ended


COOKIE = "parlor_room_operator"
SESSION_SECONDS = 30 * 24 * 60 * 60
MAX_DEVICES = 4
MAX_ACCOUNTS = 16
MAX_PASSKEYS = 8
MODES = ("link", "passkey")
RECORD_FIELDS = {"schema", "sign_in", "accounts", "invitations", "devices", "passkeys", "acts", "reports"}
LINK_FIELDS = {"account", "revision", "digest", "expires", "purpose", "by", "failed"}
DEVICE_FIELDS = {"account", "revision", "digest", "expires", "id", "issued", "last_used_day", "passkey"}
V2_FIELDS = {"invitations": LINK_FIELDS - {"purpose", "by", "failed"},
             "devices": DEVICE_FIELDS - {"passkey"}}
V03_FIELDS = {"sessions", "enroll", "expires"}  # The file of 0.3: the sessions, and with or without the open link.
PASSKEY_FIELDS = {"id", "account", "revision", "label", "algorithm", "key", "count", "backup_eligible", "backed_up",
                  "made", "last_used_day", "by"}
KEY_FIELDS = {-7: {"x", "y"}, -257: {"n", "e"}}  # ES256 and RS256, as `passkey.registration` gives them.
# The devices that a passkey or a sign-in can be named after: the readable name and the kind. A row of a passkey or of
# a device may hold `seen`, one key of this table, and nothing else of what a browser said. A row without it, as every
# row of 0.4.0 and of the first beta of 0.5, has no name. A new session can also record that the device is unknown.
SEEN = {"windows": ("Windows PC", "computer"), "mac": ("Mac", "computer"), "linux": ("Linux computer", "computer"),
        "android-phone": ("Android phone", "phone"), "android-tablet": ("Android tablet", "tablet"),
        "iphone": ("iPhone", "phone"), "ipad": ("iPad", "tablet")}
UNKNOWN_DEVICE = "unknown"
MAX_BROWSER_TEXT = 512
_PLATFORM = re.compile(r"Mozilla/5\.0 \(([A-Za-z0-9 ._;:/,+-]{1,200})\)")
_PRODUCTS = re.compile(r"(?: (?:[A-Za-z][A-Za-z0-9_-]*/[A-Za-z0-9.]+|Mobile|\([A-Za-z0-9 .,;_-]+\)))+")
_BROWSER = re.compile(
    r" (?:Chrome|CriOS|Firefox|FxiOS|Safari|Edg|EdgA|EdgiOS|OPR|SamsungBrowser)/[0-9]+(?:\.[0-9]+)*(?= |$)"
)
_MOBILE = re.compile(r" Mobile(?:/[A-Za-z0-9.]+)?(?= |$)")
# A site that was opened from the home screen of an iPhone or iPad names no browser: this is all that follows the
# brackets. It counts for these two only.
_HOME_SCREEN = re.compile(r" AppleWebKit/[0-9]+(?:\.[0-9]+)* \(KHTML, like Gecko\) Mobile/[A-Za-z0-9]+")
HOME_SCREEN_DEVICES = ("iphone", "ipad")
MAX_MADE = 64  # The browser words that wait for the proof of a new passkey, at most.
PRIVATE_ERROR = "The access folder must belong to this account and not be writable by others"
RECOVERY = "Run parlor-room key to replace the old or damaged access file"


def _unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate field")
    return result


def seen_from(text):
    """The key of `SEEN` for the User-Agent text of a browser, or None. Only whole words of the platform part count,
    the first brackets after `Mozilla/5.0`. A known browser product must follow; only an iPhone or iPad may also end
    as a site from its home screen does, with no browser product. A text that is no
    text, too long, not printable ASCII, of no known platform or of two of them gives None. The answer is a word of
    this file, never a part of the text. It is a label for a list and decides nothing."""
    if (not isinstance(text, str) or len(text) > MAX_BROWSER_TEXT or not text.isascii() or not text.isprintable()):
        return None
    found = _PLATFORM.match(text)
    if not found:
        return None
    products = text[found.end():]
    if not _PRODUCTS.fullmatch(products):
        return None
    browser = bool(_BROWSER.search(products))
    if not browser and not _HOME_SCREEN.fullmatch(products):
        return None
    words = [word.strip() for word in found[1].split(";")]
    mobile = "Mobile" in words or bool(_MOBILE.search(products))
    android = any(word == "Android" or word.startswith("Android ") for word in words)
    hits = {
        "windows": any(word.startswith("Windows NT ") for word in words),
        "mac": "Macintosh" in words,
        "iphone": "iPhone" in words,
        "ipad": "iPad" in words,
        # A phone says `Mobile`, in the brackets or after them; a tablet does not.
        "android-phone": android and mobile,
        "android-tablet": android and not mobile,
        # Android names Linux too, without X11. Other systems behind X11 have no name.
        "linux": "X11" in words and any(word == "Linux" or word.startswith("Linux ") for word in words),
    }
    named = [key for key, hit in hits.items() if hit]
    if len(named) != 1 or not browser and named[0] not in HOME_SCREEN_DEVICES:
        return None
    return named[0]


def _named(row):
    """The readable name and the kind of the device that a row was made on, or two times None."""
    return SEEN.get(row.get("seen"), (None, None))


def _fields(row, fields):
    """Check the row fields and allow the unknown marker only on a session."""
    return (isinstance(row, dict) and set(row) - {"seen"} == fields
            and ("seen" not in row or isinstance(row["seen"], str)
                 and (row["seen"] in SEEN or fields == DEVICE_FIELDS and row["seen"] == UNKNOWN_DEVICE)))


def _is_day(value):
    return isinstance(value, str) and date.fromisoformat(value).isoformat() == value


def _maker(by):
    """Who made a link, a passkey or the mode: the terminal, or the account, session and passkey of a touch."""
    return by == TERMINAL or _touch(by)


def _of_account(row, accounts):
    """Whether the row names a known account and a revision that this account has had."""
    who = row["account"]
    return (isinstance(who, str) and who in accounts and type(row["revision"]) is int
            and 1 <= row["revision"] <= accounts[who]["revision"])


def _session_of_03(row):
    """One session of the file of 0.3: the digest of its cookie and the time the sign-in ends, and nothing else."""
    return (isinstance(row, dict) and set(row) == {"session", "expires"}
            and isinstance(row["session"], str) and re.fullmatch("[0-9a-f]{64}", row["session"])
            and _number(row["expires"]))


def _from_03(record):
    """The access file of 0.3 in the form of version 3, or it unchanged when it is no such file: no field of it names
    a version. The sessions are the browsers that are signed in; each one that has not expired becomes one device of
    the one owner that `parlor-room key` makes for a file without accounts: its digest stays, so the cookie of that
    browser goes on working, and its id comes from the digest, so it is the same at each read. `issued` is the old
    `expires` less 30 days, and `expires` is that plus `SESSION_SECONDS`, which `_valid` compares exactly. A row that
    is wrong or expired is left out; of more than four, the four that end last stay. The open link, `enroll` with its
    `expires`, is dropped: it lived ten minutes. A file with no session left stays as it is: the page asks for a
    link."""
    if not isinstance(record, dict) or "sessions" not in record or not isinstance(record["sessions"], list):
        return record
    if set(record) - V03_FIELDS:
        return record  # Any other field: the file is no record of 0.3.
    if set(record) != {"sessions"}:
        # The open link: its digest and its time. A half of it is no such file.
        if (set(record) != V03_FIELDS or not isinstance(record["enroll"], str)
                or not re.fullmatch("[0-9a-f]{64}", record["enroll"]) or not _number(record["expires"])):
            return record
    now = time.time()
    live = sorted((row for row in record["sessions"] if _session_of_03(row) and row["expires"] > now),
                  key=lambda row: row["expires"], reverse=True)[:MAX_DEVICES]
    if not live:
        return record
    # Reading writes nothing, so the id must be the same at each read: a request compares two looks at its cookie. It
    # comes from all the rows, not from the live ones, so it also stays when one of them expires.
    owner = {"id": digest(json.dumps(record["sessions"]))[:12], "label": "Owner", "role": "owner",
             "enabled": True, "revision": 1, "mail": []}
    devices = []
    for row in live:
        issued = row["expires"] - SESSION_SECONDS
        devices.append({"id": digest(row["session"])[:12], "account": owner["id"], "revision": 1,
                        "digest": row["session"], "issued": issued, "expires": issued + SESSION_SECONDS,
                        "last_used_day": _day(now), "passkey": None})
    return {"schema": 3, "sign_in": {"mode": "link", "changed": now, "by": TERMINAL}, "accounts": [owner],
            "invitations": [], "devices": devices, "passkeys": [], "acts": [], "reports": []}


def _upgraded(record):
    """An old record in the form of version 3: the mode `link`, no passkey, and each link a `session` link of the
    terminal. A version-2 record gains these; a file of 0.3 goes to `_from_03`, which keeps each browser signed in.
    So the update changes no sign-in, and the first write stores version 3. Any other record stays as it is."""
    # The history and the reports came to version 3 before its release (0.4), so the number stays: a record without
    # one of them has none.
    if (isinstance(record, dict) and RECORD_FIELDS - {"acts", "reports"} <= set(record) < RECORD_FIELDS
            and record["schema"] == 3):
        return {"acts": [], "reports": [], **record}
    if (not isinstance(record, dict) or set(record) != {"schema", "accounts", "invitations", "devices"}
            or type(record["schema"]) is not int or record["schema"] != 2
            or not all(isinstance(record[kind], list)
                       and all(isinstance(row, dict) and set(row) == fields for row in record[kind])
                       for kind, fields in V2_FIELDS.items())):
        return _from_03(record)
    return {**record, "schema": 3, "sign_in": {"mode": "link", "changed": time.time(), "by": TERMINAL}, "passkeys": [],
            "acts": [], "reports": [],
            "invitations": [{**row, "purpose": "session", "by": TERMINAL, "failed": 0} for row in record["invitations"]],
            "devices": [{**row, "passkey": None} for row in record["devices"]]}


def _valid(record):
    """Check every row before trusting even one digest. An unknown mode or purpose refuses the whole file."""
    if (not isinstance(record, dict) or set(record) != RECORD_FIELDS
            or type(record["schema"]) is not int or record["schema"] != 3):
        return False
    sign_in = record["sign_in"]
    if (not isinstance(sign_in, dict) or set(sign_in) != {"mode", "changed", "by"}
            or sign_in["mode"] not in MODES or not _number(sign_in["changed"]) or not _maker(sign_in["by"])):
        return False
    accounts = {}
    rows = record["accounts"]
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_ACCOUNTS:
        return False
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"id", "label", "role", "enabled", "revision", "mail"}:
            return False
        mail = row["mail"]
        if (not _identifier(row["id"]) or row["id"] in accounts or not _label(row["label"])
                or row["role"] not in ROLES or type(row["enabled"]) is not bool
                or type(row["revision"]) is not int or row["revision"] < 1
                or not isinstance(mail, list) or not all(map(_identifier, mail)) or len(set(mail)) != len(mail)):
            return False
        accounts[row["id"]] = row
    if not any(row["enabled"] and row["role"] == "owner" for row in rows):
        return False

    passkeys, held = set(), {}
    if not isinstance(record["passkeys"], list):
        return False
    for row in record["passkeys"]:
        if not _fields(row, PASSKEY_FIELDS):
            return False
        key, algorithm = row["key"], row["algorithm"]
        if (not _identifier(row["id"]) or len(row["id"]) > 1364 or row["id"] in passkeys
                or not _of_account(row, accounts) or not _label(row["label"])
                or type(algorithm) is not int or not isinstance(key, dict) or set(key) != KEY_FIELDS.get(algorithm)
                or not all(map(_identifier, key.values()))
                or type(row["count"]) is not int or not 0 <= row["count"] < 2 ** 32
                or type(row["backup_eligible"]) is not bool or type(row["backed_up"]) is not bool
                or row["backed_up"] and not row["backup_eligible"]
                or not _number(row["made"]) or not _is_day(row["last_used_day"]) or not _maker(row["by"])):
            return False
        passkeys.add(row["id"])
        held[row["account"]] = held.get(row["account"], 0) + 1
        if held[row["account"]] > MAX_PASSKEYS:
            return False

    if (not access_history.valid(record["acts"], accounts)
            or not access_history.valid_reports(record["reports"], accounts)):
        return False

    digests = set()
    device_ids = set()
    for kind, limit, fields in (("invitations", 1, LINK_FIELDS), ("devices", MAX_DEVICES, DEVICE_FIELDS)):
        counts = {}
        if not isinstance(record[kind], list):
            return False
        for row in record[kind]:
            # Only a device says where it was seen: a link is of no browser.
            if not isinstance(row, dict) or (set(row) != fields if kind == "invitations" else not _fields(row, fields)):
                return False
            who, value = row["account"], row["digest"]
            if (not _of_account(row, accounts)
                    or not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value)
                    or value in digests or not _number(row["expires"])):
                return False
            digests.add(value)
            counts[who] = counts.get(who, 0) + 1
            if counts[who] > limit:
                return False
            if kind == "invitations":
                if (row["purpose"] not in LINK_PURPOSES or not _maker(row["by"])
                        or type(row["failed"]) is not int or not 0 <= row["failed"] <= LINK_TRIES):
                    return False
            else:
                # A device may name a passkey that is gone: such a device has ended, as `_active` says.
                if (not _identifier(row["id"]) or row["id"] in device_ids
                        or not _number(row["issued"])
                        or row["expires"] != row["issued"] + SESSION_SECONDS
                        or not _is_day(row["last_used_day"])
                        or row["passkey"] is not None and not _identifier(row["passkey"])):
                    return False
                device_ids.add(row["id"])
    return True


def _day(now):
    return datetime.fromtimestamp(now, timezone.utc).date().isoformat()


def _active(record, kind, now):
    """The rows that still count. A link lives by the rules of `challenges.link_ended`; a device also ends with the
    passkey that made it."""
    if kind == "invitations":
        return [row for row in record[kind] if link_ended(row, record, now) is None]
    accounts = {row["id"]: row for row in record["accounts"] if row["enabled"]}
    passkeys = {row["id"]: row["account"] for row in record["passkeys"]}
    return [row for row in record[kind]
            if row["account"] in accounts and row["revision"] == accounts[row["account"]]["revision"]
            and row["issued"] <= now < row["expires"]
            and (row["passkey"] is None or passkeys.get(row["passkey"]) == row["account"])]


def _held(record, ident):
    """The stored passkey with this credential ID and its account, in passkey mode and while the account is enabled.
    Else two times None."""
    row = next((row for row in record["passkeys"] if row["id"] == ident), None)
    person = row and next(person for person in record["accounts"] if person["id"] == row["account"])
    if not row or not person["enabled"] or record["sign_in"]["mode"] != "passkey":
        return None, None
    return row, person


def _chosen(record, account, owners):
    """The one enabled account that the terminal means: that of `account`, else the only one; an owner where `owners`."""
    choices = [row for row in record["accounts"] if row["enabled"]
               and (not owners or row["role"] == "owner") and (account is None or account == row["id"])]
    if len(choices) != 1:
        raise ValueError("Choose an enabled account with --account ID (an owner for key)")
    return choices[0]


def public_id(ident):
    """The short public ID of a passkey. The whole credential ID stays in the access file."""
    return digest(ident)[:12]


def _find(rows, value):
    return next((row for row in rows if hmac.compare_digest(row["digest"], value)), None)


def digest(token):
    return hashlib.sha256(token.encode("ascii")).hexdigest()


@dataclass(frozen=True)
class Principal:
    """The person behind a valid cookie, as the access file has it at this moment."""

    device_id: str
    account_id: str
    role: str  # "owner", "operator" or "viewer"
    revision: int
    mail: tuple  # the IDs of the granted mailbox pairs
    mode: str  # how the site signs in now: "link" or "passkey"


def _principal(record, device):
    """The person of this live device row, from the same record."""
    person = next(row for row in record["accounts"] if row["id"] == device["account"])
    return Principal(device["id"], person["id"], person["role"], person["revision"], tuple(person["mail"]),
                     record["sign_in"]["mode"])


class Access:
    def __init__(self, path):
        self.path = Path(path)
        self._local = threading.local()
        self._cache_lock = threading.Lock()
        self._cache = None
        self._made_lock = threading.Lock()
        self._made = {}  # (link digest, credential ID): the word of the browser that made it, and when to forget it.

    @contextmanager
    def browser(self, text):
        """While the request of this thread signs in: the passkey and the session that it makes are named after the
        device that the User-Agent reports. Keep only the fixed device classification. An unknown browser has no
        device name, but its session still records that it was made by this version."""
        self._local.seen = seen_from(text) or UNKNOWN_DEVICE
        try:
            yield
        finally:
            self._local.seen = None

    def _seen(self):
        """For a new session. An unknown browser is marked, which tells the session from one of an older version."""
        key = getattr(self._local, "seen", None)
        return {"seen": key} if key else {}

    def registered(self, link, ident):
        """Within `browser()`: this browser made the passkey `ident` with the link of this key. The proof is another
        request, whose browser can say something else, so the word waits here, in memory only. The pending
        registration was made before this call and lives as long, so it never outlives its word. At most `MAX_MADE`
        words wait: the oldest go first, and a passkey whose word is gone is named after the browser of its proof."""
        now = time.monotonic()
        key = digest(link), ident
        with self._made_lock:
            self._made = {name: item for name, item in self._made.items() if item[1] > now and name != key}
            self._made[key] = getattr(self._local, "seen", None), now + CHALLENGE_SECONDS  # The newest is the last.
            for name in list(self._made)[:-MAX_MADE]:
                del self._made[name]

    def _made_on(self, link, ident):
        """For a new passkey: the browser that `registered` it, else the one of this request. An unknown one is not
        marked."""
        with self._made_lock:
            made = self._made.get((link, ident))
        key = made[0] if made else getattr(self._local, "seen", None)
        return {"seen": key} if key in SEEN else {}

    @staticmethod
    def _own(info, is_kind):
        """The right kind of entry, of this account, that no other account can write."""
        return is_kind(info.st_mode) and info.st_uid == os.geteuid() and not info.st_mode & 0o022

    def _folder_private(self):
        try:
            return self._own(os.lstat(self.path.parent), stat.S_ISDIR)
        except OSError:
            return False

    def private(self):
        """Whether only this account can change the record. Others may read the folder: that admits nobody."""
        if not self._folder_private():
            return False
        try:
            return self._own(os.lstat(self.path), stat.S_ISREG)
        except FileNotFoundError:
            return True
        except OSError:
            return False

    def _refused(self):
        """Not private. In a private folder, a link at the record's path stays the OSError that read() raises."""
        if self.private():
            return False
        if self._folder_private() and self.path.is_symlink():
            self.read()
        return True

    @contextmanager
    def locked(self):
        # A request can recheck a cookie under this lock at the first use of a new day.
        if getattr(self._local, "locked", False):
            yield
            return
        flags = os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW
        with os.fdopen(os.open(self.path.with_suffix(".lock"), flags, 0o600), "r+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self._local.locked = True
            try:
                yield
            finally:
                self._local.locked = False

    def read(self):
        """Return {} for a missing file and None for any untrusted format."""
        try:
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            source = os.fdopen(os.open(self.path, flags), encoding="utf-8")
        except FileNotFoundError:
            return {}
        with source:
            # Check the opened file too, since another process can replace the path after the initial check.
            if not self._own(os.fstat(source.fileno()), stat.S_ISREG):
                raise PermissionError(PRIVATE_ERROR)
            try:
                record = _upgraded(json.load(source, object_pairs_hook=_unique_fields))
                return record if _valid(record) else None
            except (ValueError, RecursionError):  # Not UTF-8, not JSON, or nested too deeply.
                return None

    def read_locked(self):
        """The whole record, read from the file under the lock and never from the cache. None for a file that is
        missing, damaged, not private or not readable: a caller that asks for more than reading refuses on all of them."""
        try:
            if not self.private():
                return None
            with self.locked():
                return self.read() or None
        except OSError:
            return None

    def write(self, record):
        if not _valid(record):
            raise ValueError("Invalid access file or no enabled owner")
        self._replace(json.dumps(record).encode("utf-8"))

    def _replace(self, data):
        with self._prepared(data) as put:
            put()

    @contextmanager
    def _prepared(self, data):
        """Write `data` beside the record and give the function that puts it in the record's place."""
        descriptor, path = tempfile.mkstemp(prefix="access-", dir=self.path.parent)
        try:
            with os.fdopen(descriptor, "wb") as target:
                target.write(data)
                target.flush()
                os.fsync(target.fileno())
            yield lambda: os.replace(path, self.path)
        finally:
            Path(path).unlink(missing_ok=True)

    def needs_recovery(self):
        return self.private() and self.read() is None

    def mode(self):
        """How the site signs in, as the file has it now: "link" for a missing file too, None for an untrusted one."""
        record = self.read()
        return None if record is None else record["sign_in"]["mode"] if record else "link"

    def can_write(self):
        """Whether a write of the record can work now: the folder is private and takes a new file."""
        try:
            if self._refused():
                return False
            descriptor, path = tempfile.mkstemp(prefix="access-", dir=self.path.parent)
        except OSError:
            return False
        os.close(descriptor)
        Path(path).unlink(missing_ok=True)
        return True

    def try_way_back(self, account=None):
        """Two proofs of `parlor-room passkeys on`, in link mode: an enabled owner exists (that of `account` where
        there are more), and the terminal's way back works in this file. A `session` link of the terminal for the
        owner is written, read anew as a living link, and ended: the file is then as it was, byte for byte.
        Returns the owner's ID; a ValueError says what failed."""
        if self._refused():
            raise ValueError(PRIVATE_ERROR)
        with self.locked():
            record = self.read()
            if not record:
                raise ValueError(RECOVERY if record is None else "This site has no owner yet: run parlor-room key first")
            person = _chosen(record, account, True)
            now = time.time()
            link = new_link(digest(secrets.token_urlsafe(32)), person["id"], person["revision"], "session", TERMINAL, now)
            others = [row for row in record["invitations"] if row["account"] != person["id"]]
            # The copy that goes back is on the disk first: a disk that is full by then cannot keep the old file away.
            with self._prepared(self.path.read_bytes()) as put_back:
                try:
                    self.write({**record, "invitations": [*others, link]})
                    ended = link_ended(link, self.read() or {}, now)
                finally:
                    put_back()
            if ended:
                raise ValueError("A link of the terminal does not live in the access file: run parlor-room key")
            return person["id"]

    def set_link_mode(self):
        """`parlor-room passkeys off`: the mode `link` again, by the terminal. False when it was `link` already.
        The passkeys and the sessions stay; a `passkey` link ends, since its purpose needs the other mode."""
        if self._refused():
            raise ValueError(PRIVATE_ERROR)
        with self.locked():
            record = self.read()
            if not record:
                raise ValueError(RECOVERY)
            if record["sign_in"]["mode"] == "link":
                return False
            now = time.time()
            record["sign_in"] = {"mode": "link", "changed": now, "by": TERMINAL}
            record["invitations"] = _active(record, "invitations", now)
            self.write(record)
            return True

    def owner_passkeys(self, account=None):
        """Whom `parlor-room key` means in passkey mode: the ID and the label of the one enabled owner (that of
        `account` where there are more), and how many passkeys that owner has. It changes nothing."""
        record = None if self._refused() else self.read()
        if not record:
            raise ValueError(RECOVERY)
        person = _chosen(record, account, True)
        return person["id"], person["label"], sum(row["account"] == person["id"] for row in record["passkeys"])

    def reset_passkeys(self, account):
        """`parlor-room key` in passkey mode: one write removes this owner's passkeys, sessions and links, with every
        link that a touch of this owner made, and makes one `passkey` link of the terminal. Returns its value."""
        if self._refused():
            raise ValueError(PRIVATE_ERROR)
        with self.locked():
            record = self.read()
            if not record or record["sign_in"]["mode"] != "passkey":
                raise ValueError(RECOVERY)
            person = _chosen(record, account, True)
            now = time.time()
            for kind in ("passkeys", "devices", "invitations"):
                record[kind] = [row for row in record[kind] if row["account"] != person["id"]]
            value = secrets.token_urlsafe(32)
            record["invitations"].append(new_link(digest(value), person["id"], person["revision"], "passkey", TERMINAL, now))
            # A link ends with the session of its `by`, and a session with its passkey.
            for kind in ("devices", "invitations"):
                record[kind] = _active(record, kind, now)
            self.write(record)
            return value

    def issue(self, *, reset=False, account=None, purpose=None, by=TERMINAL):
        """Make a link: of purpose `session` in link mode and `passkey` in passkey mode, by the terminal or by the
        account, session and passkey of a touch. A `mode-change` link comes from `mode_change_link` alone."""
        if purpose == "mode-change":
            raise ValueError("Only passkeys on, at the terminal, makes a link that changes the mode")
        return self._issue(reset, account, purpose, by)

    def mode_change_link(self, account=None):
        """The link of `parlor-room passkeys on`, for an enabled owner in link mode: the owner's first passkey that
        is proved with it changes the mode. The caller has proved before that passkeys can work on this site."""
        return self._issue(False, account, "mode-change", TERMINAL)

    def _issue(self, reset, account, purpose, by):
        if self._refused():
            raise ValueError(PRIVATE_ERROR)
        with self.locked():
            record = self.read()
            if record is None and not reset:
                raise ValueError(RECOVERY)
            now = time.time()
            if not record:
                owner = {"id": secrets.token_hex(6), "label": "Owner", "role": "owner",
                         "enabled": True, "revision": 1, "mail": []}
                record = {"schema": 3, "sign_in": {"mode": "link", "changed": now, "by": TERMINAL},
                          "accounts": [owner], "invitations": [], "devices": [], "passkeys": [], "acts": [], "reports": []}
            person = _chosen(record, account, reset or purpose == "mode-change")
            record["devices"] = [] if reset else _active(record, "devices", now)
            record["invitations"] = [] if reset else [
                row for row in _active(record, "invitations", now) if row["account"] != person["id"]]
            value = secrets.token_urlsafe(32)
            if purpose is None:
                purpose = {"link": "session", "passkey": "passkey"}[record["sign_in"]["mode"]]
            link = new_link(digest(value), person["id"], person["revision"], purpose, by, now)
            record["invitations"].append(link)
            # The rules of a link decide: the purpose fits the mode, and the session and passkey of a touch live.
            if link_ended(link, record, now):
                raise ValueError("This link cannot be made: its purpose needs the other mode, or its maker is gone")
            self.write(record)
            return value

    def rotate(self):
        """Keep the reset entry point used by the standalone test servers."""
        return self.issue(reset=True)

    def redeem(self, key, previous=None):
        """Consume one `session` invitation, in link mode, replacing the presented live device."""
        if self._refused() or not self.well_formed(key):
            return None
        with self.locked():
            record = self.read()
            if not record:
                return None
            now = time.time()
            links = _active(record, "invitations", now)
            link = _find(links, digest(key))
            if not link or link["purpose"] != "session":  # A live `session` link is of link mode.
                return None
            devices = _active(record, "devices", now)
            who = link["account"]
            if self.well_formed(previous):
                old = _find(devices, digest(previous))
                if old:
                    devices.remove(old)
            if sum(row["account"] == who for row in devices) >= MAX_DEVICES:
                return None
            links.remove(link)
            value = secrets.token_urlsafe(32)
            devices.append({"id": secrets.token_hex(6), "account": who, "revision": link["revision"],
                            "digest": digest(value), "issued": now, "expires": now + SESSION_SECONDS,
                            "last_used_day": _day(now), "passkey": None, **self._seen()})
            self.write({**record, "devices": devices, "invitations": links})
            return value

    def passkey(self, ident):
        """The stored passkey for the judge of a sign-in, as a copy with `account_revision`, the revision that its
        account has now. None for an unknown passkey, a disabled account and a site in link mode."""
        record = self._read_cached() if self._folder_private() else None
        row, person = _held(record, ident) if record else (None, None)
        return {**copy.deepcopy(row), "account_revision": person["revision"]} if row else None

    def store_passkey(self, pending, passkey, label=None, previous=None):
        """Store a proved registration and return the cookie of its new session, or None when the second look refuses.

        Without a `label` the passkey is called after the device that made it, "Passkey" for an unknown one. That is
        its first label only: a rename replaces it, and the kind of the device stays. The session is named after the
        browser of this request.

        `pending` is the `challenges.Pending` of the proof and `passkey` the judged record of that credential, with
        the counter and the backup state of the proof. One write stores the passkey with the link's `by`, uses the
        link up and makes the device, and adds the act to the history when a touch made the link. A `mode-change` link
        sets the mode `passkey` in that same write, and ends every sign-in that has no passkey."""
        if self._refused():
            return None
        with self.locked():
            record = self.read()
            now = time.time()
            if not record or pending_ended(pending, record, now) or pending.credential != passkey["id"]:
                return None
            link = pending.link_row
            who, purpose = link["account"], link["purpose"]
            held = sum(row["account"] == who for row in record["passkeys"])
            if ((pending.account, pending.revision, pending.purpose) != (who, link["revision"], purpose)
                    or held >= MAX_PASSKEYS or any(row["id"] == passkey["id"] for row in record["passkeys"])):
                return None
            # Read before the sessions can go: the look at the link above saw that it stands.
            asked = next((row["passkey"] for row in record["devices"]
                          if link["by"] != TERMINAL and row["id"] == link["by"]["session"]), None)
            if purpose == "mode-change":
                record["sign_in"] = {"mode": "passkey", "changed": now, "by": link["by"]}
                # The mode ends every sign-in that has no passkey, of every account. A session that a passkey made is
                # its own, and it stays.
                record["devices"] = [row for row in record["devices"] if row["passkey"] is not None]
            if not held:
                # The first passkey of an account ends every sign-in that account had.
                record["devices"] = [row for row in record["devices"] if row["account"] != who]
            # An account has one link at most: this uses it up.
            record["invitations"] = [row for row in record["invitations"] if row["account"] != who]
            seen = self._made_on(pending.link, passkey["id"])
            record["passkeys"].append({
                "id": passkey["id"], "account": who, "revision": link["revision"],
                "label": label or _named(seen)[0] or "Passkey",
                **{name: passkey[name] for name in ("algorithm", "key", "count", "backup_eligible", "backed_up")},
                "made": now, "last_used_day": _day(now), "by": link["by"], **seen})
            if link["by"] != TERMINAL:
                act = access_history.link_act(link["by"], who, passkey["id"], now, asked)
                try:
                    record["acts"] = access_history.added(record, act, now)
                except access_history.Full:  # The last guard: nothing of this link is written.
                    return None
            return self._admit(record, who, passkey["id"], previous, now)

    def store_sign_in(self, seen, result, previous=None):
        """Store a judged sign-in, in passkey mode only, and return the cookie of its new session, or None.

        `seen` is what `passkey()` gave the judge and `result` what `passkey.assertion` returned. The passkey must
        still be as the judge read it, with the same counter, and its account enabled at the same revision."""
        if self._refused():
            return None
        with self.locked():
            record = self.read()
            row, person = _held(record, seen["id"]) if record else (None, None)
            if (not row or person["revision"] != seen["account_revision"] or any(
                    row[name] != seen[name] for name in ("account", "algorithm", "key", "count", "backup_eligible"))):
                return None
            now = time.time()
            row.update(count=result["count"], backed_up=result["backed_up"], last_used_day=_day(now))
            return self._admit(record, person["id"], row["id"], previous, now)

    def store_touch(self, token, seen, result):
        """Commit an `authorize` touch in passkey mode: update the passkey's counter and backup state, rotate the
        session's cookie digest while keeping its device row, public ID and original expiry, and return
        `(new_token, remaining_seconds)` or None."""
        if self._refused() or not self.well_formed(token):
            return None
        with self.locked():
            record = self.read()
            row, person = _held(record, seen["id"]) if record else (None, None)
            if (not row or person["revision"] != seen["account_revision"] or any(
                    row[name] != seen[name] for name in ("account", "algorithm", "key", "count", "backup_eligible"))):
                return None
            now = time.time()
            devices = _active(record, "devices", now)
            device = _find(devices, digest(token))
            if (not device or device["account"] != person["id"]
                    or device["revision"] != person["revision"] or device["passkey"] is None):
                return None
            row.update(count=result["count"], backed_up=result["backed_up"], last_used_day=_day(now))
            new_token = secrets.token_urlsafe(32)
            device["digest"] = digest(new_token)
            device["last_used_day"] = _day(now)
            record["devices"] = devices
            record["invitations"] = _active(record, "invitations", now)
            self.write(record)
            return new_token, max(1, int(device["expires"] - now))

    def session_passkey(self, token):
        """The credential ID of the passkey that made the session of `token`, or None."""
        if not self._folder_private() or not self.well_formed(token):
            return None
        record = self.read() if getattr(self._local, "locked", False) else self._read_cached()
        device = _find(self.valid_sessions(record), digest(token))
        return device["passkey"] if device else None

    def account_passkeys(self, account_id):
        """The credential IDs of the passkeys of `account_id`, in passkey mode while enabled."""
        if not self._folder_private() or not isinstance(account_id, str):
            return ()
        record = self.read() if getattr(self._local, "locked", False) else self._read_cached()
        if not record or record["sign_in"]["mode"] != "passkey":
            return ()
        person = next((row for row in record["accounts"] if row["id"] == account_id and row["enabled"]), None)
        if not person:
            return ()
        return tuple(row["id"] for row in record["passkeys"] if row["account"] == account_id)

    def _admit(self, record, who, passkey, previous, now):
        """Write the record with a new session of this passkey, 30 days from now, and return its cookie. A live
        session of this account that the request presents ends in the same write. If the account is still at the
        device limit, end its session with the oldest last-used day, breaking ties by earliest issue time."""
        devices = _active(record, "devices", now)
        old = _find(devices, digest(previous)) if self.well_formed(previous) else None
        if old and old["account"] == who:
            devices.remove(old)
        account_devices = [row for row in devices if row["account"] == who]
        if len(account_devices) >= MAX_DEVICES:
            devices.remove(min(account_devices, key=lambda row: (row["last_used_day"], row["issued"])))
        person = next(row for row in record["accounts"] if row["id"] == who)
        value = secrets.token_urlsafe(32)
        devices.append({"id": secrets.token_hex(6), "account": who, "revision": person["revision"],
                        "digest": digest(value), "issued": now, "expires": now + SESSION_SECONDS,
                        "last_used_day": _day(now), "passkey": passkey, **self._seen()})
        record["devices"] = devices
        record["invitations"] = _active(record, "invitations", now)  # A link ends with the session of its `by`.
        self.write(record)
        return value

    def sign_out(self, session):
        if self._refused():
            raise PermissionError(PRIVATE_ERROR)
        # An absent cookie need not wait for a writer.
        if not isinstance(session, str) or not session.isascii():
            return
        record = self._read_cached()
        if not record or not _find(record["devices"], session):
            return
        with self.locked():
            record = self.read()
            device = _find(record["devices"], session) if record else None
            if device:
                record["devices"].remove(device)
                self.write(record)

    @staticmethod
    def well_formed(token):
        return isinstance(token, str) and len(token) == 43 and token.isascii()

    @staticmethod
    def valid_sessions(record):
        return _active(record, "devices", time.time()) if record else []

    def accounts(self):
        """The accounts, the live devices, the passkeys and the living reports of lost ones, for a page: no digest, no
        key, no whole credential ID. A device has the `name` and the `kind` of where it signed in, and a passkey the
        `kind` of where it was made. An unknown device has neither a name nor a kind. The name of a passkey is its label."""
        record = self._read_cached() if self._folder_private() else None
        return {"accounts": copy.deepcopy(record["accounts"]) if record else [],
                "devices": [{**{k: v for k, v in row.items() if k not in ("digest", "seen")},
                             "passkey": row["passkey"] and public_id(row["passkey"]),
                             "has_browser_metadata": "seen" in row,
                             "name": _named(row)[0], "kind": _named(row)[1]}
                            for row in self.valid_sessions(record)],
                "passkeys": [{"id": public_id(row["id"]), "label": row["label"], "account": row["account"],
                              "made": _day(row["made"]), "last_used_day": row["last_used_day"],
                              "backup_eligible": row["backup_eligible"], "backed_up": row["backed_up"],
                              "kind": _named(row)[1]}
                             for row in (record["passkeys"] if record else [])],
                "reports": [{"passkey": public_id(row["passkey"]), "label": row["label"], "account": row["account"],
                             "at": row["at"]}
                            for row in access_history.living(record["reports"] if record else [], time.time())]}

    def change(self, edit):
        """Apply an account edit or revocation and invalidate affected credentials before publishing."""
        if self._refused():
            raise ValueError(PRIVATE_ERROR)
        with self.locked():
            record = self.read()
            if not record:
                raise ValueError(RECOVERY)
            now = time.time()
            for kind in ("devices", "invitations"):
                record[kind] = _active(record, kind, now)
            before = {row["id"]: copy.deepcopy(row) for row in record["accounts"]}
            edit(record)
            for row in record["accounts"]:
                if "id" not in row:
                    row["id"] = secrets.token_hex(6)
                old = before.get(row["id"])
                if old is None:
                    row.setdefault("role", "viewer")
                    row.setdefault("mail", [])
                    row.setdefault("enabled", True)
                    row.setdefault("revision", 1)
                    continue
                changed = (row["role"] != old["role"] or row["enabled"] != old["enabled"]
                           or sorted(row["mail"]) != sorted(old["mail"]))
                # The API can already have incremented the revision in its answer.
                row["revision"] = old["revision"] + int(changed)
            for kind in ("devices", "invitations"):
                record[kind] = _active(record, kind, now)
            self.write(record)

    @staticmethod
    def _stamp_of(info):
        # Atomic replacement changes the inode even when the timestamp and size match.
        return info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns, info.st_size

    def stamp(self):
        """A cheap look at the record: it moves with each write, also one of another process. None without a file."""
        try:
            return self._stamp_of(os.stat(self.path, follow_symlinks=False))
        except OSError:
            return None

    def _read_cached(self):
        with self._cache_lock:
            try:
                info = os.stat(self.path, follow_symlinks=False)
            except FileNotFoundError:
                if self._cache is None or self._cache[0] is not None:
                    self._cache = (None, {})
                return self._cache[1]
            except OSError:
                self._cache = None
                return self.read()

            if stat.S_ISLNK(info.st_mode):
                self._cache = None
                return self.read()

            # Checked on every call: a change of mode or owner does not change the cache key below.
            if not self._own(info, stat.S_ISREG):
                self._cache = None
                return {}

            key = self._stamp_of(info)
            if self._cache is None or self._cache[0] != key:
                self._cache = (key, self.read())
            return self._cache[1]

    def principal(self, token):
        if not self._folder_private() or not self.well_formed(token):
            return None
        value = digest(token)
        record = self._read_cached()
        device = _find(self.valid_sessions(record), value)
        if not device:
            return None
        if device["last_used_day"] < _day(time.time()):
            try:
                with self.locked():
                    record = self.read()
                    device = _find(self.valid_sessions(record), value)
                    if not device:
                        return None
                    today = _day(time.time())
                    if device["last_used_day"] < today:
                        device["last_used_day"] = today
                        self.write(record)
            except OSError:
                # A metadata update can wait. Check the cookie against what is on disk now.
                record = self._read_cached()
                device = _find(self.valid_sessions(record), value)
                if not device:
                    return None
        return _principal(record, device)

    def allows(self, token):
        return self.principal(token) is not None
