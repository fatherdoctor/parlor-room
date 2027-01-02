"""The look of the page's server at the helpers of the linked sessions (design relink-after-a-restart.md, sections 6
and 7).

`look` asks one helper socket one question and returns a word. A gate gets `status`, a wake endpoint gets `status` too,
and a bridge gets `health`. **A look never types:** these are the only requests of this file (`question`), and a test
holds that list.

`Health` keeps the word of each linked session. One thread asks each helper socket of each session, one at a time,
with or without an open page, and it never gives up. From the first failed look the row says "Reconnecting…";
`LOST_SECONDS` later it says that the session did not come back, with one sentence for the word. A row that was away at
the last look and is not away now keeps its word and refuses sends until the next round of the thread, which looks at
it at once and not at its `due` time. The server changes nothing but the row: it cannot start a process of another
account.
"""

import json
import os
import secrets
import socket
import threading
import time
from dataclasses import dataclass

from .audit import audit
from .codex_read_bridge import HEALTH_REQUEST
from .local_socket import peer_uid
from .room import endpoint


RECONNECTING = "Reconnecting…"
# The words of a failed look that no helper says itself.
NO_HELPER = "no_helper"  # nothing of the owner listens at the path
NONE = "none"  # no session fits, or Codex itself is gone
# A gate that cannot read its screen. It is no failed look, and `look` hands it on as it is.
UNKNOWN = "unknown"
# The result of the audit record when a session came back.
BACK = "back"
# The programs whose link Settings can repair. A Codex registration names no thread, so nothing proves its conversation.
REPAIRED = ("claude", "agy")
# Each word of a failed look and the one sentence of the row for it. The words of a gate and a wake endpoint are those
# of `terminal_owner.SEARCH_WORDS`, written again here because that file needs Linux.
SENTENCES = {
    NONE: "Its session does not run.",
    "no_name": "Its session does not run.",
    "two": "Two sessions have its name.",
    "other_conversation": "Another conversation runs under its name.",
    "tmux_restarted": "tmux was started again.",
    "no_receipt": "A message was typed, and its conversation did not show it.",
    NO_HELPER: "Its helper does not run.",
    "not_open": "Codex runs, and this conversation is not open in it.",
    "old_server": "Codex did not end. Its old app-server still runs.",
}
# The longest wait for one helper, the connection included.
LIMITS = {"gate": 0.7, "wake": 4.0, "bridge": 4.0}
MAX_ANSWER = 4096
# So long after the first failed look of a session, its looks come each `SLOW_LOOK_SECONDS`.
SLOW_AFTER_SECONDS = 600
SLOW_LOOK_SECONDS = 60
# How often the thread looks at the sessions that are due, and at the ones that came back. Each time of a look is read
# from the clock.
POLL_SECONDS = 1


def question(kind, request_id):
    """The one line that a look sends to a helper of this kind. It holds no text, and no helper types for it."""
    if kind == "bridge":
        return HEALTH_REQUEST
    return json.dumps({"type": "status", "id": request_id}).encode() + b"\n"


def answer_of(line):
    """The object of one whole answer line, or None."""
    if not line.endswith(b"\n"):
        return None
    try:
        answer = json.loads(line)
    except (ValueError, RecursionError):
        return None
    return answer if isinstance(answer, dict) else None


def gate_word(line, request_id):
    answer = answer_of(line)
    if answer is None or answer.get("id") != request_id:
        return None
    away = answer.get("away")
    if isinstance(away, str) and away in SENTENCES:
        return away
    return UNKNOWN if answer.get("reason") == UNKNOWN else None


def wake_word(line, request_id):
    # `off`, `unavailable` and an endpoint from before the question say nothing about the session.
    reason = getattr(endpoint._read_status(line, request_id), "reason", None)
    return reason if reason in SENTENCES else None


def bridge_word(line, request_id):
    answer = answer_of(line)
    if answer is None:
        return None
    reason = answer.get("reason")
    if isinstance(reason, str) and reason in SENTENCES:
        return reason
    # A bridge with no reason of its own that cannot reach Codex: Codex itself is gone.
    return NONE if answer.get("codex_available") is False else None


WORDS = {"gate": gate_word, "wake": wake_word, "bridge": bridge_word}


def look(kind, path, uid):
    """Ask the helper socket at `path` once: a word of `SENTENCES`, `UNKNOWN` of a gate, or None.

    None is no failed look: the helper answers and names nothing that is wrong, or something took the connection and
    gave no answer in time. `NO_HELPER` says that nothing of the account `uid` listens at the path.
    """
    request_id = secrets.token_hex(16)
    deadline = time.monotonic() + LIMITS[kind]
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
        channel.settimeout(LIMITS[kind])
        try:
            channel.connect(path)
            if peer_uid(channel) != uid:
                return NO_HELPER
        except (TimeoutError, BlockingIOError):
            # Something listens at the path and does not take the connection now. Linux says so at once, with
            # EAGAIN, when the queue of the socket is full.
            return None
        except OSError:
            return NO_HELPER
        line = b""
        try:
            channel.sendall(question(kind, request_id))
            while not line.endswith(b"\n") and len(line) < MAX_ANSWER:
                left = deadline - time.monotonic()
                if left <= 0:
                    return None
                channel.settimeout(left)
                chunk = channel.recv(MAX_ANSWER - len(line))
                if not chunk:
                    break
                line += chunk
        except OSError:
            return None
    return WORDS[kind](line, request_id)


def helpers(row):
    """The helper sockets of a checked registration as `(kind, path, counts)`. `counts` says whether a word of this
    socket is a word of the row.

    A wake socket counts only when the link asks with `wake` true: `join` also names one for an agent that is only
    read, where nothing listens, and that one is not asked. The word of a link without `asks` goes to the line in the
    room alone. The bridge of a Codex session answers the wake on its read socket, which is asked once.
    """
    found = []
    wake, asks = row.get("wake_socket"), row.get("asks")
    if row.get("input_socket"):
        found.append(("gate", row["input_socket"], asks is not None))
    if row.get("read_socket"):
        found.append(("bridge", row["read_socket"], asks is not None))
    if wake and wake != row.get("read_socket") and (asks is None or asks.get("wake") is True):
        found.append(("wake", wake, asks is not None))
    return found


@dataclass(frozen=True)
class Seen:
    """What the last look at one session found."""

    word: str | None  # the word of the row, or None while nothing is wrong
    line: str | None  # the word for the line in a room
    since: float | None  # the time of the first failed look
    due: float  # the time of the next look
    away: bool = False  # the row was away at that look


class Health:
    """The words of the linked sessions of one site. `settings` gives the sessions of the page and the checked rows of
    the registrations; `clock` and `ask` are replaced by tests."""

    def __init__(self, settings, clock=time.monotonic, ask=look):
        self.settings = settings
        self.clock = clock
        self.ask = ask
        # The start of the page: a session that was away before has its first failed look here at the earliest.
        self.started = clock()
        # The constants of `terminal_owner`, which `start` reads. Without them no look runs.
        self.look_seconds = None
        self.lost_seconds = None
        self.seen = {}  # session ID -> Seen; only the thread of the looks writes it
        self.guard = threading.Lock()
        self.ended = None  # the event that ends the thread of the looks

    def repairs(self, session_id):
        """Whether Settings can offer a repair for this session at all: it is a link of the account of the page, of a
        program that `onboard/repair.py` repairs, on a site that signs in with passkeys."""
        row = self.settings.registry.rows.get(session_id, {})
        return (row.get("owner_uid") == os.geteuid() and (row.get("asks") or {}).get("program") in REPAIRED
                and self.settings.access.mode() == "passkey")

    def sentence(self, session_id, word):
        if word != "old_server" and self.repairs(session_id):
            return SENTENCES[word] + " Connect it again in Settings."
        return SENTENCES[word]

    def status(self, session_id, name, away=False):
        """The status of the row while a look failed, or None. An away row has a failed look from the start of the
        page on, also before the thread looked at it."""
        seen = self.seen.get(session_id)
        word, since = (None, None) if seen is None else (seen.word, seen.since)
        if away:
            word, since = word or NONE, self.started
        elif word is None:
            return None
        if self.lost_seconds is None or self.clock() - since < self.lost_seconds:
            return RECONNECTING
        return f"{name} did not come back. {self.sentence(session_id, word)}"

    def line(self, session_id):
        """The sentence for the line of the member in a room, or None when the look has none."""
        seen = self.seen.get(session_id)
        return None if seen is None or seen.line is None else self.sentence(session_id, seen.line)

    def round(self):
        """Look at each linked session of the page whose time has come, one helper socket at a time. A row that was
        away at the last look and is not away now is looked at in this round, and not at its `due` time: it keeps its
        failed word and refuses sends until that look."""
        sessions, rows = self.settings.sessions, self.settings.registry.rows
        for session_id in [key for key in self.seen if key not in sessions or key not in rows]:
            del self.seen[session_id]
        for session_id in sessions:
            row, seen = rows.get(session_id), self.seen.get(session_id)
            if row is None:
                continue
            came_back = seen is not None and seen.away and not row.get("away")
            if seen is None or came_back or self.clock() >= seen.due:
                self.see(session_id, row, seen)

    def see(self, session_id, row, before):
        word = line = None
        for kind, path, counts in helpers(row):
            found = self.ask(kind, path, row["owner_uid"])
            if found in SENTENCES:
                line = line or found
                if counts:
                    word = word or found
        away = bool(row.get("away"))
        if away:
            # Its process ended or a socket is gone, also when every helper that answers names nothing.
            word = word or NONE
        now = self.clock()
        since = None
        if word is not None:
            since = now if before is None or before.since is None else before.since
        slow = since is not None and now - since >= SLOW_AFTER_SECONDS
        wait = SLOW_LOOK_SECONDS if slow else self.look_seconds
        self.seen[session_id] = Seen(word, word or line, since, now + wait, away)
        if (word or line) != (None if before is None else before.line):
            audit("link_health", word or line or BACK, member_id=session_id)

    def run(self, ended):
        while not ended.wait(POLL_SECONDS):
            try:
                self.round()
            except Exception:  # A folder or a file that cannot be read now: the next round looks again.
                continue


def start(settings):
    """Start the one thread of the looks of this site, when none runs. The constants are read here: they stand in
    `terminal_owner`, and the gates need Linux."""
    health = getattr(settings, "health", None)
    if not isinstance(health, Health):
        return
    try:
        from .terminal_owner import LOOK_SECONDS, LOST_SECONDS
    except ImportError:
        # A host without `fcntl`: no gate runs there, so there is no helper to look at.
        return
    with health.guard:
        health.look_seconds, health.lost_seconds = LOOK_SECONDS, LOST_SECONDS
        if health.ended is None or health.ended.is_set():
            health.ended = threading.Event()
            threading.Thread(target=health.run, args=(health.ended,), daemon=True).start()


def stop(settings):
    """End the thread of the looks: the server closes."""
    health = getattr(settings, "health", None)
    if isinstance(health, Health):
        with health.guard:
            if health.ended is not None:
                health.ended.set()
