"""Sign-in challenges in memory, and the rules of a one-use link. Each has one purpose.

A challenge lives in this process only. The terminal is another process and cannot reach it, so nothing here is
enough alone: each commit reads the access file anew and asks `link_ended`, or `pending_ended` for a proof, again
(design, section 7).
"""

import secrets
import threading
import time
from copy import deepcopy
from dataclasses import dataclass

from .enroll_limit import _one_form


CHALLENGE_BYTES = 32
CHALLENGE_SECONDS = 2 * 60
# Each limit holds once for the `sign-in` challenges and once for all others together.
PEER_LIMIT = 4
SITE_LIMIT = 64
CHALLENGE_PURPOSES = ("register", "prove", "sign-in", "authorize")

LINK_SECONDS = 10 * 60
LINK_TRIES = 5
LINK_PURPOSES = ("session", "passkey", "mode-change")
TERMINAL = "terminal"


class Full(Exception):
    """Too many challenges with an owner wait for this address or for the site. The route answers 429."""


@dataclass(frozen=True)
class Pending:
    """A passkey that is checked and not yet proved. Nothing of it is written."""

    credential: str
    key: object  # the algorithm and the public numbers, as the ceremony judged them
    link: str  # the link's digest
    account: str
    revision: int
    purpose: str  # the purpose of the link, never of the challenge
    link_row: dict


@dataclass(frozen=True)
class Challenge:
    value: bytes
    purpose: str
    ends: float
    peer: str
    # The owner. Of a link: its digest, account and revision, and the session and passkey of its `by` (None for the
    # terminal). Of an act: the session with its passkey, the account, the revision and the act. A sign-in has none.
    link: str = None
    account: str = None
    revision: int = None
    session: str = None
    passkey: str = None
    act: object = None
    pending: Pending = None


class Challenges:
    """The waiting challenges of the site. Request threads share it. The clock is the caller's."""

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._waiting = {}

    def for_link(self, peer, link):
        """A `register` challenge for this row of a link."""
        return self._add("register", peer, **_owner(link))

    def for_proof(self, peer, link, credential, key):
        """A `prove` challenge that carries the pending registration: both end together, by time or by `end`."""
        owner = _owner(link)
        pending = Pending(credential=credential, key=key, link=owner["link"], account=owner["account"],
                          revision=owner["revision"], purpose=link["purpose"], link_row=deepcopy(link))
        return self._add("prove", peer, pending=pending, **owner)

    def for_sign_in(self, peer):
        """A `sign-in` challenge. It is never refused: at a limit the oldest `sign-in` challenge gives way."""
        return self._add("sign-in", peer)

    def for_act(self, peer, *, session, passkey, account, revision, act):
        """An `authorize` challenge for one act of one session. `act` is the caller's: the route and the body's hash."""
        if None in (session, passkey, account, revision, act):
            raise ValueError("an act needs its whole owner")
        return self._add("authorize", peer, session=session, passkey=passkey, account=account, revision=revision,
                         act=act)

    def _add(self, purpose, peer, **owner):
        peer = _one_form(peer)
        value = secrets.token_bytes(CHALLENGE_BYTES)
        with self._lock:
            now = self._clock()
            self._waiting = {key: item for key, item in self._waiting.items() if item.ends > now}
            # A sign-in has no owner. It is counted apart, so that signed-out pages take no place of a link or an act.
            look = purpose == "sign-in"
            site = [item for item in self._waiting.values() if (item.purpose == "sign-in") == look]
            own = [item for item in site if item.peer == peer]
            full = own if len(own) >= PEER_LIMIT else site if len(site) >= SITE_LIMIT else None
            if full:
                if not look:
                    raise Full()
                del self._waiting[full[0].value]  # They stand in the order they were made: the first is the oldest.
            challenge = Challenge(value=value, purpose=purpose, ends=now + CHALLENGE_SECONDS, peer=peer, **owner)
            self._waiting[value] = challenge
            return challenge

    def take(self, value, purpose):
        """Take the challenge out, then judge it: a second answer finds nothing, and an answer for another purpose
        gets nothing and spends it."""
        with self._lock:
            now = self._clock()
            challenge = self._waiting.pop(value, None) if isinstance(value, bytes) else None
        if challenge is None or challenge.purpose != purpose or now >= challenge.ends:
            return None
        return challenge

    def end(self, *, session=None, passkey=None, account=None, link=None):
        """End each challenge, with its pending registration, that one of these made. Returns how many."""
        named = {"session": session, "passkey": passkey, "account": account, "link": link}
        named = {name: value for name, value in named.items() if value is not None}
        with self._lock:
            gone = [key for key, item in self._waiting.items()
                    if any(getattr(item, name) == value for name, value in named.items())]
            for key in gone:
                del self._waiting[key]
        return len(gone)


def _owner(link):
    if link.get("purpose") not in ("passkey", "mode-change"):
        raise ValueError("enrollment needs a passkey or mode-change link")
    by = link["by"] if isinstance(link["by"], dict) else {}
    return {"link": link["digest"], "account": link["account"], "revision": link["revision"],
            "session": by.get("session"), "passkey": by.get("passkey")}


def new_link(digest, account, revision, purpose, by, now):
    """The row of a new link. `by` is TERMINAL, or the account, session and passkey of the touch."""
    if purpose not in LINK_PURPOSES:
        raise ValueError("unknown purpose of a link")
    if by != TERMINAL and (not isinstance(by, dict) or set(by) != {"account", "session", "passkey"}):
        raise ValueError("a link is made by the terminal or by a touch")
    return {"digest": digest, "account": account, "revision": revision, "expires": now + LINK_SECONDS,
            "purpose": purpose, "by": by, "failed": 0}


def link_failed(link):
    """The row after a try that failed. A cancelled try is not counted, and neither uses the link up."""
    return {**link, "failed": _whole(link.get("failed", 0), LINK_TRIES) + 1}


def link_ended(link, record, now):
    """Why this link is dead in this record of the access file, or None while it lives. Every doubt is an end.

    `link` is the row as the caller saw it. The record must still hold the same row in `invitations`: a link that was
    used, removed or changed since then is dead. Only the count of tries may differ, and the record's count holds."""
    stored = _row(record, "invitations", link.get("digest"), "digest") if isinstance(link, dict) else None
    if stored is None or {**stored, "failed": 0} != {**link, "failed": 0}:
        return "gone"
    link = stored
    if link.get("purpose") not in LINK_PURPOSES:
        return "purpose"
    expires = link.get("expires")
    if isinstance(expires, bool) or not isinstance(expires, (int, float)) or now >= expires:
        return "time"
    if _whole(link.get("failed", 0), LINK_TRIES) >= LINK_TRIES:
        return "tries"
    account = _row(record, "accounts", link.get("account"))
    if account is None or account.get("enabled") is not True:
        return "account"
    if not _current(link, account):
        return "revision"
    by = link.get("by")
    if by != TERMINAL and _touch_gone(by, record, now):
        return "by"
    # A `session` link is of link mode and a `passkey` link of passkey mode. Only the terminal makes a `session` or
    # a `mode-change` link, and the mode changes once.
    sign_in = record.get("sign_in", {"mode": "link"})
    mode = sign_in.get("mode") if isinstance(sign_in, dict) else None
    if link["purpose"] == "passkey":
        return None if mode == "passkey" else "purpose"
    if link["purpose"] == "mode-change" and account.get("role") != "owner":
        return "account"
    return None if mode == "link" and by == TERMINAL else "purpose"


def link_serves(link, record, now, purpose):
    """True when the link lives and was made for exactly this work. No purpose does the work of another."""
    return link_ended(link, record, now) is None and link["purpose"] == purpose


def pending_ended(pending, record, now):
    """The second look of a proof: why the link of this pending registration is dead, or None while it lives with the
    account, the revision and the purpose that the registration named."""
    if pending.purpose not in ("passkey", "mode-change"):
        return "purpose"
    return link_ended(pending.link_row, record, now)


def _touch_gone(by, record, now):
    if not isinstance(by, dict) or set(by) != {"account", "session", "passkey"}:
        return True
    maker = _row(record, "accounts", by["account"])
    session = _row(record, "devices", by["session"])
    passkey = _row(record, "passkeys", by["passkey"])
    if maker is None or maker.get("enabled") is not True or session is None or passkey is None:
        return True
    # The passkey of the session can be another one than the one that touched. A session ends with its own passkey.
    own = _row(record, "passkeys", session.get("passkey"))
    if session.get("account") != by["account"] or own is None or own.get("account") != by["account"]:
        return True
    if not _current(session, maker):
        return True  # A session from before a change of its account is no session.
    expires = session.get("expires")
    if isinstance(expires, bool) or not isinstance(expires, (int, float)) or now >= expires:
        return True
    return passkey.get("account") != by["account"]


def _current(row, account):
    """Whether this row of a link or a session has the revision that its account has now."""
    revision = row.get("revision")
    return isinstance(revision, int) and not isinstance(revision, bool) and account.get("revision") == revision


def _row(record, name, identity, field="id"):
    """The one row with this ID. No row, two rows or a damaged list: None."""
    rows = record.get(name) if isinstance(record, dict) else None
    if not isinstance(identity, str) or not isinstance(rows, list):
        return None
    found = [row for row in rows if isinstance(row, dict) and row.get(field) == identity]
    return found[0] if len(found) == 1 else None


def _whole(value, doubt):
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else doubt
