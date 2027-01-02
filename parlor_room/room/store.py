"""The room's database files, the transaction, messages, duplicate posts, pages and pruning.

Each room has one SQLite file (design, section 3.3). Every read and write of every room module runs in
`transaction(room_id)`, which gives `tx` with `tx.room` (the record of that room), `tx.now` (the clock, read once
when the transaction opened) and `tx.execute(sql, params=())`, whose rows can be read by index and by column name.
Only this file imports `sqlite3`.

A database that cannot be used safely refuses with `503 policy_unavailable`; the `__cause__` of the refusal says
why. The helpers are methods, because every function of a room module is part of its interface.
"""

import json
import os
import re
import secrets
import sqlite3
import stat
import threading
import time
from contextlib import closing, contextmanager
from dataclasses import replace
from importlib import import_module
from pathlib import Path
from urllib.parse import quote

from ..messages import MAX_MESSAGE
from ..site_config import OPERATOR_ID
from . import MODULES
from .pipeline import Refusal, Stored, outside_id


# The clock of this file. Tests replace it.
CLOCK = time.time

# How long a transaction waits for the one before it.
BUSY_SECONDS = 5

# Pruning keeps the newest messages and every message of the last days, whichever is more.
KEEP_MESSAGES, KEEP_SECONDS = 2_000, 30 * 24 * 3600
PRUNED_MODULES = ("images", "fanout", "triggers", "wake")

# The number of messages in one stream snapshot.
SNAPSHOT_MESSAGES = 80

# A note is a line of an agent that asks nobody (design notes-between-members.md). It takes no place of a message: a
# page holds its number of messages and all the notes between them. The oldest notes over the limit go. A page takes as
# many notes as the room keeps: the next page starts below its oldest line, so a note that is left out is on no page.
KEEP_NOTES = 200
PAGE_NOTES = KEEP_NOTES
# How long the hourly numbers of `Notes.count` stay.
COUNT_HOURS = 24
# They wait in memory for the next note, or for so many seconds, so that a read writes nothing for them.
COUNT_SECONDS = 60

DATABASE_ERRORS = (OSError, ValueError, sqlite3.Error)

SCHEMA = (
    "CREATE TABLE IF NOT EXISTS schema_versions (module TEXT PRIMARY KEY, version INTEGER NOT NULL)",
    "CREATE TABLE IF NOT EXISTS room_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    # AUTOINCREMENT: a number is not used again after its message is pruned.
    """CREATE TABLE IF NOT EXISTS messages (
        seq INTEGER PRIMARY KEY AUTOINCREMENT,
        msg_id TEXT NOT NULL UNIQUE,
        sender_id TEXT NOT NULL,
        sender_role TEXT NOT NULL,
        client_msg_id TEXT NOT NULL,
        kind TEXT NOT NULL,
        body TEXT NOT NULL,
        mentions TEXT NOT NULL,
        trigger_id TEXT,
        created_at INTEGER NOT NULL,
        standing TEXT,
        outcome TEXT,
        outcome_key TEXT,
        for_seq INTEGER,
        ref_kind TEXT,
        ref_id TEXT,
        UNIQUE (sender_id, client_msg_id))""",
)

# The columns of `messages` that need no value in the rows already stored, each with the declaration that gives one to
# an older table. A room file of an older release keeps its own `messages` table, and `CREATE TABLE IF NOT EXISTS`
# does not change it, so `ensure_schema` gives it what it does not hold, as each module does for its own table.
MESSAGES_ADDED = (
    ("trigger_id", "TEXT"),
    ("standing", "TEXT"),
    ("outcome", "TEXT"),
    ("outcome_key", "TEXT"),
    ("for_seq", "INTEGER"),
    ("ref_kind", "TEXT"),
    ("ref_id", "TEXT"),
)

# The columns of `messages` that every row must hold. A file without one cannot be changed in place: the room refuses
# with `503 policy_unavailable`, and the cause of that refusal names the column, as the top of this file says, instead
# of a query that fails.
MESSAGES_REQUIRED = ("seq", "msg_id", "sender_id", "sender_role", "client_msg_id", "kind", "body", "mentions",
                     "created_at")


class Transaction:
    """The open transaction of one room, which every room call takes as `tx`."""

    def __init__(self, room, connection, now):
        self.room = room
        self.now = now
        self.connection = connection
        self.kept = []

    def execute(self, sql, params=()):
        return self.connection.execute(sql, params)

    def keep(self, sql, params=()):
        """Run a correction that must hold even when this transaction rolls back; it then runs again by itself.

        For `rate` only: a refused post rolls back, and without this the corrected time of a charge would go with
        it at every try. The statement must be safe to repeat.
        """
        cursor = self.execute(sql, params)
        if cursor.rowcount > 0:
            self.kept.append((sql, params))
        return cursor

    def rollback(self):
        self.connection.rollback()
        if not self.kept:
            return
        try:
            self.execute("BEGIN IMMEDIATE")
            for sql, params in self.kept:
                self.execute(sql, params)
            self.connection.commit()
        except sqlite3.Error:
            # The next read finds the same rows and corrects them again.
            self.connection.rollback()

    def commit(self):
        try:
            # SQLite ends a transaction by itself after some errors, for example on a full disk.
            if not self.connection.in_transaction:
                raise ValueError("The transaction ended before its commit")
            self.connection.commit()
        except DATABASE_ERRORS as error:
            self.connection.rollback()
            raise Refusal(503, "policy_unavailable") from error


class Database:
    """The file of one room."""

    # room ID -> Database. Other threads read it while a room comes, so a change puts a new dict here. A deleted room
    # stays in it as closed.
    configured = {}
    guard = threading.Lock()
    files = threading.Lock()

    def __init__(self, room):
        self.room = room
        self.ready = False  # the tables were checked since the start of the server
        self.closed = False
        self.users = 0  # the transactions that are open
        self.idle = threading.Condition()
        self.counts = {}  # the numbers of `Notes.count` that wait
        self.counted_at = None  # when they were written last

    @classmethod
    def enter(cls, room, closed=False):
        """Let the store open the database of one more room. A file that an open room has already is a ValueError."""
        database = cls(room)
        database.closed = closed
        with cls.guard:
            path = os.path.realpath(room.database)
            if not closed and any(os.path.realpath(other.room.database) == path
                                  for other in cls.configured.values() if not other.closed):
                raise ValueError(f"The room {room.id} has the database file of another room")
            cls.configured = {**cls.configured, room.id: database}

    @contextmanager
    def used(self):
        """Hold the room open for one transaction. A closed room is `410 room_deleted`."""
        with self.idle:
            if self.closed:
                raise Refusal(410, "room_deleted")
            self.users += 1
        try:
            yield
        finally:
            with self.idle:
                self.users -= 1
                self.idle.notify_all()

    def close(self):
        """Let no new transaction in."""
        with self.idle:
            self.closed = True

    def wait(self, seconds):
        """Wait until the open transactions ended; False when one is still open after this time."""
        with self.idle:
            return self.idle.wait_for(lambda: self.users == 0, seconds)

    @staticmethod
    def check_private(info, name):
        if info.st_uid != os.geteuid():
            raise ValueError(f"The {name} belongs to another account")
        if stat.S_IMODE(info.st_mode) & 0o077:
            raise ValueError(f"The {name} is open to a group or other accounts")

    def check_files(self):
        """Create the folder and the file when they are not there; refuse either one when it is not private."""
        path = Path(self.room.database)
        # An existing file is never opened here: closing any descriptor of a database drops the locks that SQLite
        # holds on it for the whole process. The lock keeps another thread away until a new file is closed.
        with self.files:
            path.parent.mkdir(mode=0o700, exist_ok=True)
            self.check_private(os.stat(path.parent), "database folder")
            try:
                os.close(os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600))
            except FileExistsError:
                pass
            info = os.lstat(path)
            if not stat.S_ISREG(info.st_mode):
                raise ValueError("The database is a link or not a regular file")
            self.check_private(info, "database file")

    def connect(self):
        self.check_files()
        connection = sqlite3.connect(f"file:{quote(str(self.room.database))}?mode=rw", uri=True,
                                     timeout=BUSY_SECONDS, isolation_level=None)
        connection.row_factory = sqlite3.Row
        return connection

    @contextmanager
    def look(self):
        """Read the file from another process while the server has it open: nothing is made, changed or tidied. A file that
        is not there is a FileNotFoundError."""
        info = os.lstat(self.room.database)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("The database is a link or not a regular file")
        self.check_private(info, "database file")
        with closing(sqlite3.connect(f"file:{quote(str(self.room.database))}?mode=ro", uri=True, timeout=BUSY_SECONDS,
                                     isolation_level=None)) as connection:
            connection.row_factory = sqlite3.Row
            yield Transaction(self.room, connection, CLOCK())

    @contextmanager
    def transaction(self):
        """The one open transaction of this file. `store.transaction` is the way in for every room call; the catalog uses
        this one for a room that is not open yet, or not any more."""
        try:
            connection = self.connect()
        except DATABASE_ERRORS as error:
            raise Refusal(503, "policy_unavailable") from error
        with closing(connection):
            try:
                connection.execute("BEGIN IMMEDIATE")
                # The clock is read after the wait for the writer before, so the times follow the order of `seq`. So is the
                # record of the room: it can change while this waits.
                tx = Transaction(self.room, connection, CLOCK())
                known = self.holds_room(tx)
            except DATABASE_ERRORS as error:
                raise Refusal(503, "policy_unavailable") from error
            try:
                if not (known and self.ready):
                    ensure_schema(tx)
                yield tx
            except BaseException:
                tx.rollback()
                raise
            tx.commit()
            self.ready = True

    def holds_room(self, tx):
        """The file already holds this room; False for a new file. The file of another room is refused."""
        tables = {row["name"] for row in tx.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if not tables:
            return False
        row = None
        if "room_meta" in tables:
            row = tx.execute("SELECT value FROM room_meta WHERE key = 'room_id'").fetchone()
        if row is None or row["value"] != self.room.id:
            raise ValueError("The database file belongs to another room")
        return True


class Check:
    """What `append` accepts (design, section 3.1)."""

    ID = re.compile(r"[0-9a-f]{32}")
    ACTION_KEY = re.compile(r"k-[0-9a-f]{32}")
    REF_KIND = re.compile(r"[a-z]{2,16}")
    REF_ID = re.compile(r"(?!\.+\Z)[A-Za-z0-9._-]{1,128}")

    @staticmethod
    def matches(pattern, value):
        return isinstance(value, str) and pattern.fullmatch(value) is not None

    @staticmethod
    def body(body):
        # The limits of messages.validate_message without its command prefixes: a room message is never pasted
        # into a terminal, and a mention starts with "@".
        return (isinstance(body, str) and body.strip() != "" and len(body) <= MAX_MESSAGE
                and all(char.isprintable() or char in "\n\t" for char in body))

    @classmethod
    def reference(cls, kind, identifier):
        # Whether the room has a link of this kind is the check of the member socket.
        if kind is None and identifier is None:
            return True
        return cls.matches(cls.REF_KIND, kind) and cls.matches(cls.REF_ID, identifier)

    @classmethod
    def message(cls, message):
        return (cls.body(message.body)
                and cls.matches(cls.ID, message.client_msg_id)
                and message.kind in ("message", "working", "notice", "note")
                and (message.to is None or message.kind == "note")
                and message.standing in (None, "local", "shared")
                and message.outcome in (None, "uncertain")
                and (message.outcome_key is None or cls.matches(cls.ACTION_KEY, message.outcome_key))
                and cls.reference(message.ref_kind, message.ref_id))


class Row:
    """The two forms of a stored message."""

    # Every column of a message, and for a final message the ID of the ask that it answers.
    SELECT = ("SELECT *, (SELECT asked.msg_id FROM messages AS asked WHERE messages.kind = 'message'"
              " AND asked.seq = messages.for_seq) AS in_reply_to FROM messages")

    @staticmethod
    def columns(row):
        """A dict of the columns of section 3.1, with `mentions` as a list. `in_reply_to` is there only when the message
        answers an ask that is still stored."""
        columns = {**dict(row), "mentions": json.loads(row["mentions"])}
        if columns.get("in_reply_to") is None:
            columns.pop("in_reply_to", None)
        return columns

    @staticmethod
    def event(columns):
        """The form that the page receives (design, section 3.2), from the dict of the columns."""
        operator = columns["kind"] != "notice" and columns["sender_role"] == "operator"
        role = "system" if columns["kind"] == "notice" else "user" if operator else "assistant"
        event = {"id": columns["msg_id"], "seq": columns["seq"], "kind": columns["kind"], "role": role,
                 "text": columns["body"], "timestamp": columns["created_at"], "sender_id": columns["sender_id"],
                 "mentions": columns["mentions"]}
        if operator:
            event.update(client_msg_id=columns["client_msg_id"], standing=columns["standing"])
        if "in_reply_to" in columns:
            event["in_reply_to"] = columns["in_reply_to"]
        if columns["kind"] != "message" and columns["for_seq"] is not None:
            event["for_seq"] = columns["for_seq"]
        if columns["ref_kind"] is not None:
            event["ref"] = {"kind": columns["ref_kind"], "id": columns["ref_id"]}
        if columns["outcome"] is not None:
            event["outcome"] = {"state": columns["outcome"], "key": columns["outcome_key"]}
        return event

    @staticmethod
    def to_person(tx, rows):
        """The `seq` of each row that is a line of an agent and goes to the person: a reply to an ask of the person, and
        a note to `operator`. A row is a dict of at least seq, kind, sender_role, mentions (a list) and trigger_id.
        It is for the person to see, and nothing that asks or wakes reads it."""
        used = [row["trigger_id"] for row in rows if row["trigger_id"] is not None]
        others = import_module(f"{__package__}.triggers").Rows.asked_by_agents(tx, used) if used else frozenset()
        return {row["seq"] for row in rows if row["sender_role"] == "agent" and (
            row["mentions"] == [OPERATOR_ID] if row["kind"] == "note" else
            row["kind"] == "message" and row["trigger_id"] is not None and row["trigger_id"] not in others)}

    @classmethod
    def events(cls, tx, rows):
        """`event` of each row, with `to_person` on the lines that `to_person` names, for the page to draw."""
        marked = cls.to_person(tx, rows)
        return [{**cls.event(row), "to_person": True} if row["seq"] in marked else cls.event(row) for row in rows]

    @staticmethod
    def before(tx, seq, limit):
        """The newest `limit` rows below `seq` (None: all of them) that are a message or a note, newest first, as
        sqlite rows with the columns seq, msg_id, sender_id, sender_role, kind, body and created_at. Notes are left
        out while `Notes.on(tx)` is false; the kinds `working` and `notice` are never here."""
        return tx.execute(
            "SELECT seq, msg_id, sender_id, sender_role, kind, body, created_at FROM messages"
            " WHERE (:seq IS NULL OR seq < :seq) AND kind IN ('message', 'note')"
            " AND (:notes OR kind <> 'note') ORDER BY seq DESC LIMIT :limit",
            {"seq": seq, "limit": limit, "notes": Notes.on(tx)}).fetchall()


class Notes:
    """The notes among the messages. A class, because every function of this file is part of its interface."""

    @staticmethod
    def on(tx):
        return getattr(tx.room, "notes", True) is True

    @staticmethod
    def repeat(tx, sender_id, to, body, window_s):
        """The `Stored` of a note with the same words from the same member to the same one in this time, or None."""
        row = tx.execute("SELECT seq, msg_id FROM messages WHERE kind = 'note' AND sender_id = ? AND mentions = ?"
                         " AND body = ? AND created_at > ? ORDER BY seq DESC LIMIT 1",
                         (sender_id, json.dumps([] if to is None else [to]), body, tx.now - window_s)).fetchone()
        return None if row is None else Stored(row["seq"], row["msg_id"])

    @classmethod
    def after(cls, tx, seq, limit, below=None, but=None):
        """The newest `limit` notes after `seq`, oldest first, in the form of `get`; none while notes are off. `below`
        is the first `seq` that is too new, and `but` a sender whose notes stay out."""
        if not cls.on(tx):
            return []
        rows = tx.execute("SELECT * FROM messages WHERE kind = 'note' AND seq > :seq AND (:below IS NULL OR seq < :below)"
                          " AND (:but IS NULL OR sender_id <> :but) ORDER BY seq DESC LIMIT :limit",
                          {"seq": seq, "below": below, "but": but, "limit": limit}).fetchall()
        return [Row.columns(row) for row in reversed(rows)]

    @staticmethod
    def older(tx, seq):
        """Whether a line lies before `seq` that "Earlier messages" can still bring. A note counts while notes are on."""
        return tx.execute("SELECT 1 FROM messages WHERE seq < :seq AND (:notes OR kind <> 'note') LIMIT 1",
                          {"seq": seq, "notes": Notes.on(tx)}).fetchone() is not None

    @staticmethod
    def page(tx, before_seq, limit):
        """The newest `limit` messages below `before_seq` (None: of all) with the notes between them, oldest first."""
        rows = tx.execute(Row.SELECT + " WHERE kind <> 'note' AND (:before IS NULL OR seq < :before)"
                          " ORDER BY seq DESC LIMIT :limit", {"before": before_seq, "limit": max(0, limit)}).fetchall()
        # A page that is not full reaches the start of the room, so the notes before its oldest message belong to it.
        start = rows[-1]["seq"] if rows and len(rows) == limit else 0
        notes = Notes.after(tx, start, PAGE_NOTES, below=before_seq) if limit > 0 else []
        return sorted([Row.columns(row) for row in rows] + notes, key=lambda message: message["seq"])

    @staticmethod
    def trim(tx):
        tx.execute("DELETE FROM messages WHERE kind = 'note' AND seq NOT IN"
                   " (SELECT seq FROM messages WHERE kind = 'note' ORDER BY seq DESC LIMIT ?)", (KEEP_NOTES,))

    @staticmethod
    def news(tx, after_seq):
        """What the row of the room in the chat list shows: the newest line that is no note, the newest note, the
        time of the newest line of the kind `message` (None without one), and with `after_seq` the number of messages
        after it (`new`) and of the lines after it that go to the person (`new_to_person`, as `Row.to_person` says;
        notes only while notes are on)."""
        last = {kind: tx.execute(f"SELECT COALESCE(MAX(seq), 0) FROM messages WHERE kind {rule} 'note'").fetchone()[0]
                for kind, rule in (("last_seq", "<>"), ("last_note", "="))}
        if not Notes.on(tx):
            last["last_note"] = 0
        last["last_at"] = tx.execute("SELECT (SELECT created_at FROM messages WHERE kind = 'message'"
                                     " ORDER BY seq DESC LIMIT 1)").fetchone()[0]
        if after_seq is not None:
            last["new"] = tx.execute("SELECT COUNT(*) FROM messages WHERE kind = 'message' AND seq > ?",
                                     (after_seq,)).fetchone()[0]
            # No bodies: the rule needs none, and the list asks for this again and again.
            rows = tx.execute("SELECT seq, kind, sender_role, mentions, trigger_id FROM messages WHERE seq > :after"
                              " AND sender_role = 'agent' AND (:notes OR kind <> 'note')",
                              {"after": after_seq, "notes": Notes.on(tx)}).fetchall()
            last["new_to_person"] = len(Row.to_person(tx, [Row.columns(row) for row in rows]))
        return last

    # What the notes cost, for `parlor-room notes`: numbers by the hour, no text and no name.

    @staticmethod
    def count(tx, **amounts):
        """Add to the numbers of this hour. They stand in `room_meta`, so no table is new. The one open transaction of
        the room keeps two callers apart."""
        database = Database.configured[tx.room.id]
        for name, amount in amounts.items():
            database.counts[name] = database.counts.get(name, 0) + amount
        due = database.counted_at is None or not 0 <= tx.now - database.counted_at < COUNT_SECONDS
        if not due and "notes" not in amounts:
            return
        amounts, database.counts, database.counted_at = database.counts, {}, tx.now
        hour = int(tx.now // 3600)
        key = f"notes_hour:{hour:010d}"
        row = tx.execute("SELECT value FROM room_meta WHERE key = ?", (key,)).fetchone()
        numbers = json.loads(row["value"]) if row else {}
        for name, amount in amounts.items():
            numbers[name] = numbers.get(name, 0) + amount
        tx.execute("INSERT OR REPLACE INTO room_meta (key, value) VALUES (?, ?)", (key, json.dumps(numbers)))
        tx.execute("INSERT OR IGNORE INTO room_meta (key, value) VALUES ('notes_since', ?)", (str(int(tx.now)),))
        tx.execute("DELETE FROM room_meta WHERE key LIKE 'notes_hour:%' AND key <= ?",
                   (f"notes_hour:{hour - COUNT_HOURS:010d}",))

    @staticmethod
    def report(tx):
        """The numbers of the last day as one line."""
        since = tx.execute("SELECT value FROM room_meta WHERE key = 'notes_since'").fetchone()
        if since is None:
            return "nothing is counted yet"
        total = dict.fromkeys(("notes", "reads", "characters", "of_notes"), 0)
        oldest = f"notes_hour:{int(tx.now // 3600) - COUNT_HOURS:010d}"
        for row in tx.execute("SELECT value FROM room_meta WHERE key LIKE 'notes_hour:%' AND key > ?", (oldest,)):
            for name, amount in json.loads(row["value"]).items():
                total[name] += amount
        hours = min(COUNT_HOURS, max(1, (tx.now - int(since["value"])) / 3600))
        reads = max(1, total["reads"])
        return (f"{total['notes']} notes in {hours:.1f} hours, {total['notes'] / hours:.1f} an hour; "
                f"{total['reads']} reads of {total['characters'] / reads:,.0f} characters each, "
                f"{(total['characters'] - total['of_notes']) / reads:,.0f} without the notes")


class Exchange:
    """The seam to the exchange family for a room that has an `exchange` block (exchange design, section 3.4). A
    local room never comes past `on`, so a site without such a room loads no module of the family."""

    UNAVAILABLE = "exchange_unavailable"

    @staticmethod
    def on(room):
        return getattr(room, "exchange", None) is not None

    @classmethod
    def ensure_schema(cls, tx):
        """Run the `ensure_schema` of every module of the family that owns a table, in the order of the family.
        A module that is not built, or that cannot create its tables, refuses the transaction: a room with an
        exchange never runs on half of its tables."""
        if not cls.on(tx.room):
            return
        from .. import exchange
        from ..exchange import records
        owners = {table.owner for table in records.TABLES.values()}
        for name in exchange.MODULES:
            if name not in owners:
                continue
            try:
                ensure = getattr(exchange.module(name), "ensure_schema", None)
            except exchange.NotBuilt as error:
                raise Refusal(records.ERRORS[cls.UNAVAILABLE], cls.UNAVAILABLE) from error
            if not callable(ensure):
                raise Refusal(records.ERRORS[cls.UNAVAILABLE], cls.UNAVAILABLE)
            ensure(tx)


def configure(rooms):
    """Keep the records of the configured rooms by their `id`. No file is opened yet."""
    Database.configured = {room.id: Database(room) for room in rooms}


def ensure_schema(tx):
    """Create this module's tables, give the `messages` table of an older file the columns that it does not hold yet,
    and name the room in a new file; then run the `ensure_schema` of every other module in the order of
    `room.MODULES`. For a room with an `exchange` block, and for no other, the modules of the exchange family follow."""
    for statement in SCHEMA:
        tx.execute(statement)
    columns = {row["name"] for row in tx.execute("PRAGMA table_info(messages)")}
    for name in MESSAGES_REQUIRED:
        if name not in columns:
            raise Refusal(503, "policy_unavailable") from ValueError(
                f"The messages table of this room has no {name}, which every row must hold")
    for name, declaration in MESSAGES_ADDED:
        if name not in columns:
            tx.execute(f"ALTER TABLE messages ADD COLUMN {name} {declaration}")
    tx.execute("INSERT OR IGNORE INTO schema_versions (module, version) VALUES ('store', 1)")
    for key, value in (("room_id", tx.room.id), ("room_generation", secrets.token_hex(16))):
        tx.execute("INSERT OR IGNORE INTO room_meta (key, value) VALUES (?, ?)", (key, value))
    for name in MODULES:
        ensure = getattr(import_module(f"{__package__}.{name}"), "ensure_schema", None)
        if name != "store" and ensure is not None:
            ensure(tx)
    Exchange.ensure_schema(tx)


@contextmanager
def transaction(room_id):
    """The one open transaction of a room, which every room call takes as `tx` (`BEGIN IMMEDIATE`). It commits at
    the end of the block and rolls back when the block raises. A deleted room is `410 room_deleted`."""
    database = Database.configured.get(room_id) if isinstance(room_id, str) else None
    if database is None:
        raise Refusal(404, "unknown_room")
    with database.used(), database.transaction() as tx:
        yield tx


def find_duplicate(tx, sender_id, client_msg_id, body):
    """The `Stored` of the earlier copy of a repeated post, or None. The same ID with another body is refused."""
    row = tx.execute("SELECT seq, msg_id, body FROM messages WHERE sender_id = ? AND client_msg_id = ?",
                     (sender_id, client_msg_id)).fetchone()
    if row is None:
        return None
    if row["body"] != body:
        raise Refusal(409, "trigger_consumed")
    return Stored(row["seq"], row["msg_id"])


def append(tx, message):
    """Write one message; return `Stored(seq, msg_id)`. The members it names are resolved here, once.

    `standing` is only what the message holds: the pipeline sets it from the room, and nothing here reads it from
    a text or a request.
    """
    if not Check.message(message):
        raise Refusal(422, "invalid_message")
    # A note names the one member that it is for. An acknowledgement and a notice name nobody. A name in the text of any
    # of them is text.
    named = [] if message.to is None else [message.to]
    if message.kind == "message":
        roster = import_module(f"{__package__}.members").roster(tx)
        if getattr(getattr(tx, "room", None), "exchange", None) is not None:
            from .roster import ExchangeRoster

            if ExchangeRoster.pairing(tx.room)[0] == ExchangeRoster.PAIRED:
                if outside_id(tx.room, message.sender_id):
                    # The other site knows only the present names. An old one still names our agent for our own people.
                    roster = tuple(replace(member, former=()) for member in roster)
                roster = tuple(roster) + ExchangeRoster.people(tx)
        others = [member for member in roster
                  if (getattr(member, "member_id", None) or member.session) != message.sender_id]
        named = import_module(f"{__package__}.mentions").parse(message.body, others)
    msg_id = secrets.token_hex(16)
    cursor = tx.execute(
        "INSERT INTO messages (msg_id, sender_id, sender_role, client_msg_id, kind, body, mentions, trigger_id,"
        " created_at, standing, outcome, outcome_key, for_seq, ref_kind, ref_id)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (msg_id, message.sender_id, message.sender_role, message.client_msg_id, message.kind, message.body,
         json.dumps(named), message.trigger_id, int(tx.now), message.standing, message.outcome,
         message.outcome_key, message.for_seq, message.ref_kind, message.ref_id))
    return Stored(cursor.lastrowid, msg_id)


def get(tx, seq):
    """The row of one message as a dict of its columns, with `mentions` as a list of member IDs, or None. A final
    message also has `in_reply_to`, the `msg_id` of the ask that it answers, while that ask is stored."""
    row = tx.execute(Row.SELECT + " WHERE seq = ?", (seq,)).fetchone()
    return None if row is None else Row.columns(row)


def page(tx, before_seq, limit):
    """The newest `limit` messages below `before_seq` and the notes between them, oldest first, each in the form of
    `get`."""
    return Notes.page(tx, before_seq, limit)


def latest(tx, limit):
    """The newest `limit` messages and the notes between them, oldest first, each in the form of `get`."""
    return Notes.page(tx, None, limit)


def prune(tx):
    """Delete the oldest messages over the limit, after the `prune(tx, below_seq)` of `images`, `fanout`,
    `triggers` and `wake`, in the order of `room.MODULES`. `below_seq` is the lowest `seq` that stays."""
    # A message from a clock that ran ahead would never grow old.
    tx.execute("UPDATE messages SET created_at = ? WHERE created_at > ?", (int(tx.now), int(tx.now)))
    # The lowest of the newest KEEP_MESSAGES, and the lowest of the last KEEP_SECONDS.
    newest = tx.execute("SELECT MIN(seq) FROM (SELECT seq FROM messages ORDER BY seq DESC LIMIT ?)",
                        (KEEP_MESSAGES,)).fetchone()[0]
    if newest is None:
        return
    recent = tx.execute("SELECT MIN(seq) FROM messages WHERE created_at >= ?",
                        (tx.now - KEEP_SECONDS,)).fetchone()[0]
    below_seq = newest if recent is None else min(newest, recent)
    for name in MODULES:
        if name in PRUNED_MODULES:
            import_module(f"{__package__}.{name}").prune(tx, below_seq)
    tx.execute("DELETE FROM messages WHERE seq < ?", (below_seq,))


def summary(tx):
    """The store's keys of the stream snapshot. `earlier` is the `before` of the page of older messages, or None
    when the snapshot holds the oldest one."""
    generation = tx.execute("SELECT value FROM room_meta WHERE key = 'room_generation'").fetchone()["value"]
    messages = latest(tx, SNAPSHOT_MESSAGES)
    older = messages and Notes.older(tx, messages[0]["seq"])
    return {"room_generation": generation, "messages": Row.events(tx, messages),
            "earlier": messages[0]["seq"] if older else None}
