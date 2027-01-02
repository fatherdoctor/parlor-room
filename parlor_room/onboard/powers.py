"""The stored answer of the tap: which agent the person at the page allowed, and with which powers (design
first-install.md, sections 4 and 4.3).

`agents.sqlite` in the folder `room_data` has one row for each agent that got an answer. Only this file opens it, with
the file rules of the catalog of the rooms: a folder and a file of the server's account that no other account can
reach, and never a link. An agent with a link that asks and no row has the state `asks`; no row says so.

A row belongs to the agent with its ID, the hash of its token and the account of its owner. A link with the same ID
and another hash or another account is another agent: when it asks, the row goes and it asks anew. When it does not ask,
the row stays, so the ID stays under the tap, and the answer in it does not count for this link.

Nothing here says yes by an error. While the file cannot be read or written, no agent that asks is allowed, the
routes answer `503 agents_off`, and the agents whose links never asked go on as before. A site with no such link
makes no file.

Every reader takes one `Look`: the sessions and the links of one read of the registrations, with the state of each
agent under the tap in that same read.
"""

import hmac
import os
import stat
import threading
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

from ..audit import audit
from ..room import store
from ..room.pipeline import Refusal
from ..site_config import TOKEN_SHA256, session_id


AGENTS_NAME = "agents.sqlite"
VERSION = 1

# The clocks of this file. Tests replace them.
CLOCK = time.time
MONOTONIC = time.monotonic

# The states of a row. `asks` is the state of an agent without one.
STATES = ("not_now", "allowed", "taken_back")
ANSWERS = ("asks", *STATES)
# A "Not now" or a "Take back" is forgotten when the link was away for so long.
AWAY_SECONDS = 30 * 24 * 3600
# How often a row notes that its link is there.
SEEN_SECONDS = 3600
# How often the file is looked at: another account must not get into it while the server runs.
CHECK_SECONDS = 1

SCHEMA = """CREATE TABLE IF NOT EXISTS agents (
    agent_id TEXT PRIMARY KEY,
    token_sha256 TEXT NOT NULL,
    owner_uid INTEGER NOT NULL,
    state TEXT NOT NULL,
    handle TEXT,
    write_on INTEGER NOT NULL,
    wake_on INTEGER NOT NULL,
    since REAL NOT NULL,
    last_seen REAL NOT NULL)"""
PUT = ("INSERT OR REPLACE INTO agents (agent_id, token_sha256, owner_uid, state, handle, write_on, wake_on, since,"
       " last_seen) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)")


def own_account():
    """The account of the server."""
    return os.geteuid()


class No(Refusal):
    """A refusal that tells the page more than its word."""

    def __init__(self, code, error, **more):
        super().__init__(code, error)
        self.more = more


@dataclass(frozen=True)
class Row:
    """One answer as it is stored."""

    agent_id: str
    token_sha256: str
    owner_uid: int
    state: str
    handle: str | None
    write: bool
    wake: bool
    since: float
    last_seen: float

    def __post_init__(self):
        session_id(self.agent_id)
        times = (self.since, self.last_seen)
        if (not isinstance(self.token_sha256, str) or not TOKEN_SHA256.fullmatch(self.token_sha256)
                or type(self.owner_uid) is not int or self.owner_uid <= 0 or self.state not in STATES
                or any(type(value) not in (int, float) for value in times)
                or not (self.handle is None or isinstance(self.handle, str))
                # Who is or was on the page has a name there.
                or (self.handle is None and self.state != "not_now")):
            raise ValueError("The stored answers hold a row of another form")


@dataclass(frozen=True)
class Tap:
    """One agent under the tap, as it is now."""

    agent_id: str
    state: str  # one of ANSWERS
    asks: dict | None  # the field of its link; None when the link of an agent with a row does not ask any more
    token_sha256: str | None  # None when the link of an agent with a row has no hash any more
    owner_uid: int
    handle: str | None  # the one that the person gave it
    suggested: str | None  # the one that its link suggests
    can_write: bool  # what its owner and its terminal give
    can_wake: bool
    why: str | None  # why one of the two is false
    write: bool  # what counts now: true only for `allowed`
    wake: bool
    since: float


@dataclass(frozen=True)
class Look:
    """One read of the registrations with the state of each agent under the tap."""

    taps: dict  # agent ID -> Tap
    sessions: dict
    links: dict
    taken: dict
    trouble: str | None  # the line for the page while the answers cannot be used

    def shows(self, agent_id):
        """Whether the agent is on the page: one that never asked, or one that is allowed."""
        tap = self.taps.get(agent_id)
        return tap is None or tap.state == "allowed"


class Store:
    """The answers of one site. The rows are kept in memory: only this server writes the file."""

    def __init__(self, folder, registry):
        self.registry = registry
        self.folder = None if folder is None else Path(folder)
        self.path = None if folder is None else self.folder / AGENTS_NAME
        self.database = None if folder is None else store.Database(SimpleNamespace(id="", database=str(self.path)))
        # Held for each look and each change. Inside it only the lock of the registrations is taken.
        self.lock = threading.RLock()
        self.rows = None  # agent ID -> Row; None until the first look
        self.seen = None  # what stood at the path when the rows were read
        self.checked = None
        self.trouble = None  # why the file cannot be read
        self.broken = None  # why the last write failed
        self.reported = False
        self.first = {}  # agent ID -> ((hash, account), when the server first saw this link ask)
        self.looked = None  # the checked rows of the registrations of the last look
        self.taps = {}

    # The file.

    def identity(self):
        """What stands at the path: None for nothing, a word for what cannot be the store, else the file as this server
        wrote it last. Anything else at the path, also other bytes in the same file, is read anew and checked."""
        if self.path is None:
            return None
        try:
            info = os.lstat(self.path)
        except FileNotFoundError:
            return None
        except OSError:
            return "unreadable"
        try:
            folder = os.stat(self.folder)
        except OSError:
            return "unreadable"
        if not stat.S_ISREG(info.st_mode):
            return "no file"
        if any(what.st_uid != os.geteuid() or stat.S_IMODE(what.st_mode) & 0o077 for what in (info, folder)):
            return "open"
        return info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size

    @staticmethod
    def read(connection):
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        if version not in (0, VERSION):
            raise ValueError("The stored answers are from another version of Parlor Room")
        if connection.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'agents'").fetchone() is None:
            return {}
        return {row["agent_id"]: Row(row["agent_id"], row["token_sha256"], row["owner_uid"], row["state"], row["handle"],
                                     row["write_on"] == 1, row["wake_on"] == 1, row["since"], row["last_seen"])
                for row in connection.execute("SELECT * FROM agents")}

    def load(self, seen):
        rows, trouble = {}, None
        if seen is not None:
            try:
                if isinstance(seen, str):
                    raise ValueError("The stored answers are not a private file of this account")
                with closing(self.database.connect()) as connection:
                    rows = self.read(connection)
            except store.DATABASE_ERRORS as error:
                rows, trouble = {}, error
        self.rows, self.seen, self.trouble, self.looked = rows, seen, trouble, None
        self.report()
        if trouble is None:
            # Else the registrations keep the IDs of the last good read: an agent that had an answer stays under the tap,
            # and is not allowed, also when its link does not ask any more.
            self.publish()

    def fresh(self):
        """Read the file at the first look, and again when another file stands in its place or it could not be read."""
        with self.lock:
            now = MONOTONIC()
            if self.rows is not None and self.checked is not None and 0 <= now - self.checked < CHECK_SECONDS:
                return
            self.checked = now
            seen = self.identity()
            if self.rows is None or self.trouble is not None or seen != self.seen:
                self.load(seen)

    def write(self, statements):
        """One transaction. The rows are read again before its commit, and count after it."""
        if self.database is None:
            raise ValueError("The site has no folder for the stored answers")
        with closing(self.database.connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                version = connection.execute("PRAGMA user_version").fetchone()[0]
                if version not in (0, VERSION):
                    raise ValueError("The stored answers are from another version of Parlor Room")
                connection.execute(SCHEMA)
                connection.execute(f"PRAGMA user_version = {VERSION}")
                for sql, values in statements:
                    connection.execute(sql, values)
                rows = self.read(connection)
                connection.commit()
            except BaseException:
                connection.rollback()
                raise
        self.rows, self.seen, self.looked = rows, self.identity(), None
        self.publish()

    def report(self):
        """One audit record when the store stops to work, and none for each further try."""
        error = self.trouble or self.broken
        if error is not None and not self.reported:
            audit("agent_store", "failed", code=type(error).__name__)
        self.reported = error is not None

    def publish(self):
        """Tell the registrations which agents have an answer, and which handle each got: no link takes one of them."""
        tapped = {agent_id: row.handle for agent_id, row in self.rows.items()}
        if self.registry.tapped != tapped:
            # The registrations are read again with these.
            self.registry.tapped, self.registry.scanned = tapped, None

    def sentence(self):
        return (f"The answers for the agents cannot be used now: {self.folder} must be a folder of the server's account "
                f"with mode 0700, and its {AGENTS_NAME} a file of mode 0600. Repair it. Until then no agent that asks is "
                "allowed.")

    def line(self):
        """The sentence for the page while the answers cannot be used, or None."""
        return None if self.trouble is None and self.broken is None else self.sentence()

    # The states.

    @staticmethod
    def same(row, link):
        """Whether the row can stay. A link with no hash names no other agent, so it takes no answer away; `states` lets it
        use none either."""
        digest = link.get("token_sha256")
        return row.owner_uid == link["owner_uid"] and (digest is None or hmac.compare_digest(row.token_sha256, digest))

    def settle(self, links, now):
        """What a look has to write: the row of an ID that another agent asks for goes, a row whose link is there notes
        it now and then, and a "Not now" or "Take back" whose link was away too long is forgotten."""
        statements = []
        for agent_id, row in self.rows.items():
            link = links.get(agent_id)
            if link is None:
                if row.state != "allowed" and now - row.last_seen > AWAY_SECONDS:
                    statements.append(("DELETE FROM agents WHERE agent_id = ?", (agent_id,)))
            elif link.get("asks") is not None and not self.same(row, link):
                # Without `asks` the row stays: with no row the ID would leave the tap.
                statements.append(("DELETE FROM agents WHERE agent_id = ?", (agent_id,)))
            elif not 0 <= now - row.last_seen < SEEN_SECONDS:
                statements.append(("UPDATE agents SET last_seen = ? WHERE agent_id = ?", (now, agent_id)))
        try:
            # With nothing to write the rows in memory are right, also after a write that failed before.
            if statements:
                self.write(statements)
        except store.DATABASE_ERRORS as error:
            # The rows in memory can hold the answer of an agent that is gone, so none of them counts.
            self.broken = error
        else:
            self.broken = None
        self.report()

    def states(self, links):
        """The `Tap` of each agent under the tap: one whose link asks, and one with a row."""
        now = CLOCK()
        self.settle(links, now)
        off, mine, taps = self.line() is not None, own_account(), {}
        for agent_id, link in links.items():
            asks, digest = link.get("asks"), link.get("token_sha256")
            if asks is None and agent_id not in self.registry.tapped:
                continue
            # No answer counts while the store is off, and none for a link that does not say which agent it is.
            row = None if off or digest is None else self.rows.get(agent_id)
            if row is not None and not self.same(row, link):
                row = None  # The answer of another agent, kept by `settle`.
            if row is None:
                mark = (digest, link["owner_uid"])
                if self.first.get(agent_id, (None,))[0] != mark:
                    self.first[agent_id] = (mark, now)
            can_write = link.get("send") is True
            can_wake = True if asks is None else asks["wake"] is True
            why = None if can_write and can_wake else "no_terminal" if link["owner_uid"] == mine else "owner_says_no"
            allowed = row is not None and row.state == "allowed"
            taps[agent_id] = Tap(agent_id, "asks" if row is None else row.state, asks, digest,
                                 link["owner_uid"], None if row is None else row.handle, link.get("handle"),
                                 can_write, can_wake, why, allowed and row.write and can_write,
                                 allowed and row.wake and can_wake, self.first[agent_id][1] if row is None else row.since)
        for agent_id in [agent_id for agent_id in self.first if agent_id not in taps or taps[agent_id].state != "asks"]:
            del self.first[agent_id]
        return taps

    def look(self):
        """The sessions, the links and the taps of one read. It changes no answer: it only forgets what section 4.3
        says is forgotten."""
        self.fresh()
        sessions, links, taken, checked = self.registry.snapshot()
        with self.lock:
            if self.rows is None:
                self.fresh()
            if checked is not self.looked:
                self.taps = self.states(checked)
                # A write in `states` asks for a new look; the taps of this one are those after it.
                self.looked = checked
            return Look(self.taps, sessions, links, taken, self.line())

    # The changes of the page. The caller holds `lock` from its look to the end of its change.

    def put(self, *rows):
        """Store these answers in one transaction. `503 agents_off` when nothing was stored: every answer is then as it
        was before."""
        try:
            self.write([(PUT, (row.agent_id, row.token_sha256, row.owner_uid, row.state, row.handle, int(row.write),
                               int(row.wake), row.since, row.last_seen)) for row in rows])
        except store.DATABASE_ERRORS as error:
            raise No(503, "agents_off", line=self.sentence()) from error


def under_tap(settings, agent_id):
    """The `Tap` of an agent of this site, or None for one that never asked. With `trouble` set nobody is allowed."""
    held = getattr(settings, "powers", None)
    return None if held is None else held.look().taps.get(agent_id)
