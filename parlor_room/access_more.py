"""The parts of `access` that need no file: the name of a browser's device, the rows that count, and the principal."""

import hmac
import re
from dataclasses import dataclass

from .access_parts import SEEN, digest
from .challenges import link_ended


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
