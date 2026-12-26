"""The group rooms of the site, in the server's own data (design rooms-from-the-page.md, sections 4, 8, 9 and 10).

`catalog.sqlite` in the folder `room_data` says which rooms there are and who was ever added to each. Only this file
opens it. Who is out of a room now stays in `room_removed` of the database of that room. The catalog opens when `serve`
starts (`service.running`); the command `notes` only reads it (`Catalog.listed`). Without a catalog the rooms are those of the configuration.

A room made on the page has the ID `r-` and 8 hex digits and the database `room_data/<id>.sqlite`. A group room of the
configuration enters at the first start that finds it, with its ID, its label and the path of its database, which stays
where it is. From then on the page owns it, and its block gives only the rows of its agents.

**The order of the steps.** The catalog and the database of a room are two files, so no transaction holds both. A stop
between any two steps leaves the old state, or one that the next start finishes:

- *Make:* the row is written, the database is made, the row is committed. A stop before the commit leaves a file that
  no room has. Its name is not used again, and nothing deletes it.
- *Add an agent that was never here:* (1) the database of the room notes it as out, (2) the catalog gets its row, (3) one
  transaction of the room lets it in, moves it to the newest message and writes the notice. Until (3) it is not in the
  room, and the same call again finishes. A post beside it sees the state before or after (3). When its handle is not free
  in the room, (1) also notes the one with a number that it gets there.
- *A new default handle:* (1) each room of the agent notes its old one, (2) the catalog gets the new one. After a stop
  between them the old one still counts, and the next look does both again.
- *Delete:* (1) the row becomes `deleted`, with the word whether the messages go too, (2) the room closes: a new
  transaction is `410 room_deleted`, and the open ones end, (3) its asks are cancelled, (4) the images move, then the
  database, (5) they are erased when that was asked, (6) the row says that the files are gone. After (1) the room is
  deleted whatever happens, and the next start does the rest. The database moves last: while it lies in its old
  place, and says that it belongs to this room, there is something to move.

No path of the catalog is followed blindly. A room of the page has no path in its row. The path of a configured room is
moved only when the file itself names this room. A folder below `deleted` has a name that is made here from the ID.
"""

import errno
import filecmp
import hashlib
import os
import re
import secrets
import shutil
import stat
import sys
import threading
import time
import unicodedata
from contextlib import closing, contextmanager, nullcontext, suppress
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import SimpleNamespace

from ..audit import audit
from ..site_config import (CATALOG_NAME, DELETED_NAME, MAX_NAME, MAX_ROOM_MEMBERS, RoomConfig, RoomMember,
                           plain_path, room_path, room_text, session_id)
from . import store
from .pipeline import Refusal


CLOCK = time.time

MAX_ROOMS, MAX_AGENTS, MAX_ROOMS_OF_AGENT = 8, MAX_ROOM_MEMBERS, 8
VERSION = 1
PAGE_ID = re.compile(r"r-[0-9a-f]{8}")
FOLDER_NAME = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._-]{0,63}")
# How long a deletion waits for the transactions that are open.
CLOSE_SECONDS = 15

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS rooms (
        id TEXT PRIMARY KEY,
        label TEXT NOT NULL,
        state TEXT NOT NULL,
        database TEXT,
        revision INTEGER NOT NULL,
        created_at REAL NOT NULL,
        deleted_at REAL,
        erase INTEGER NOT NULL DEFAULT 0,
        files TEXT NOT NULL DEFAULT 'here')""",
    # The handle is the default of the agent in this room, the last one that is known: an agent that is not linked any more
    # keeps its place and its name. `room_handles` of the room says what the owner chose instead.
    """CREATE TABLE IF NOT EXISTS room_agents (
        room_id TEXT NOT NULL,
        agent_id TEXT NOT NULL,
        handle TEXT NOT NULL,
        added_at REAL NOT NULL,
        PRIMARY KEY (room_id, agent_id))""",
    # The handle that was accepted for each agent that linked itself. It stays when the registration goes.
    """CREATE TABLE IF NOT EXISTS agent_handles (
        agent_id TEXT PRIMARY KEY,
        handle TEXT NOT NULL)""",
    # The one chat name, look and face of each agent over all rooms. Every open room holds its own copy in
    # `room_profile`, and `unify_profiles` keeps the two in one at each start.
    """CREATE TABLE IF NOT EXISTS agent_profiles (
        agent_id TEXT PRIMARY KEY,
        name TEXT,
        look TEXT,
        face TEXT)""",
)
# The agents that nobody is asked a chat name for any more: one that ever had a name, one with Skip, and each one that was
# on the page before this table was. It is not in SCHEMA, because the first one that makes it must know those agents.
NAME_ANSWERS = "CREATE TABLE name_answers (agent_id TEXT PRIMARY KEY)"
HAS_NAME_ANSWERS = "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'name_answers'"


class No(Refusal):
    """A refusal that tells the page more than its word."""

    def __init__(self, code, error, **more):
        super().__init__(code, error)
        self.more = more


@dataclass(frozen=True)
class Row:
    """One room of the catalog."""

    id: str
    label: str
    state: str  # "open" or "deleted"
    database: str | None
    revision: int
    erase: bool
    files: str  # "here", or "gone" when a deletion is finished
    agents: tuple = field(default=())  # (agent ID, handle) of everybody who was ever added, in that order

    def __post_init__(self):
        session_id(self.id)
        room_text(self.label, "The room label", MAX_NAME)
        if self.state not in ("open", "deleted") or self.files not in ("here", "gone") or type(self.revision) is not int:
            raise ValueError("The catalog holds a row of another form")
        if self.database is None:
            if not PAGE_ID.fullmatch(self.id):
                raise ValueError("The catalog holds a room without a database")
        elif plain_path(room_path(self.database, "The room database")) != self.database:
            raise ValueError("The catalog holds a path of another form")


def label_key(label):
    """Two labels with one key read as one name."""
    return unicodedata.normalize("NFKC", label).casefold()


class Files:
    """Moving the files of a deleted room. Each step can be done again after a stop."""

    @staticmethod
    def sync(folder):
        descriptor = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

    @staticmethod
    def private_folder(path):
        """Make a folder of this account with mode 0700; refuse a link and one that is open to others."""
        path.mkdir(mode=0o700, exist_ok=True)
        info = os.lstat(path)
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError(f"{path} is a link or not a folder")
        store.Database.check_private(info, "folder of the deleted rooms")

    @classmethod
    def move(cls, source, target):
        """Move one regular file. On another disk the copy has its name only when it is whole. A target that is there stays
        as it is: only when it holds the same bytes, the copy of a move that a stop cut off, the source goes."""
        if not stat.S_ISREG(os.lstat(source).st_mode):
            raise ValueError(f"{source} is a link or not a regular file")
        if os.path.lexists(target):
            if not stat.S_ISREG(os.lstat(target).st_mode) or not filecmp.cmp(source, target, shallow=False):
                raise ValueError(f"{target} is there already, and it is another file")
            os.unlink(source)
            cls.sync(source.parent)
            return
        try:
            os.rename(source, target)
        except OSError as error:
            if error.errno != errno.EXDEV:
                raise
            partial = target.with_name(f"{target.name}.part")
            with open(source, "rb") as old, open(os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600),
                                                 "wb") as new:
                shutil.copyfileobj(old, new)
                new.flush()
                os.fsync(new.fileno())
            os.replace(partial, target)
            cls.sync(target.parent)
            os.unlink(source)
        cls.sync(target.parent)
        cls.sync(source.parent)

    @classmethod
    def aside(cls, database, folder):
        """Move the images of a room and then its database into its folder below `deleted`; return how many entries of the
        image folder stay. The room writes only regular files there. Anything else is not its own: it stays where it is,
        and it does not keep the deletion from its end."""
        images, strange = database.parent / "images" / database.name, 0
        if os.path.lexists(images):
            if stat.S_ISDIR(os.lstat(images).st_mode):
                for path in (folder / "images", folder / "images" / database.name):
                    cls.private_folder(path)
                for name in sorted(os.listdir(images)):
                    if stat.S_ISREG(os.lstat(images / name).st_mode):
                        cls.move(images / name, folder / "images" / database.name / name)
                    else:
                        strange += 1
                if not strange:
                    os.rmdir(images)
            else:
                strange = 1
        # A journal that a stop left behind belongs to the database, so it goes first.
        for end in ("-journal", "-wal", "-shm", ""):
            source = database.with_name(database.name + end)
            if os.path.lexists(source):
                cls.move(source, folder / source.name)
        return strange


class Catalog:
    """The open catalog of the running server."""

    current = None

    def __init__(self, settings):
        self.settings = settings
        self.folder = Path(settings.site.room_data)
        # One change at a time: a limit is counted over several rooms.
        self.lock = threading.RLock()
        # One deletion puts its files away at a time. That can take long, so nothing else waits for this lock.
        self.finishing = threading.Lock()
        self.rows = {}  # room ID -> Row. A change puts a new dict here, so a reader needs no lock
        self.profiles = {}  # agent ID -> {"name", "look", "face"}: the one chat name and icon of each agent
        self.before = None  # the agents on the page at this start, or None while they are not known (`open_catalog`)
        self.answered = None  # the IDs of `name_answers`, or None while the file has no such table
        self.following = False  # `follow` runs, and asks for the linked agents itself
        self.unkept = False  # the last `follow` could not write the catalog
        self.trouble = None  # the line for the page while the catalog cannot be used
        self.closed = None  # the line for the page while no agent could reach a room: the site has no member socket
        self.database = store.Database(SimpleNamespace(id="", database=str(self.folder / CATALOG_NAME)))

    # The file.

    @contextmanager
    def change(self):
        """One transaction of the catalog. The rows are read again before its commit, and count after it."""
        with self.lock, closing(self.database.connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                version = connection.execute("PRAGMA user_version").fetchone()[0]
                if version not in (0, VERSION):
                    raise ValueError("The catalog is from another version of Parlor Room")
                for statement in SCHEMA:
                    connection.execute(statement)
                connection.execute(f"PRAGMA user_version = {VERSION}")
                asks = connection.execute(HAS_NAME_ANSWERS).fetchone() is not None
                if not asks and self.before is not None:
                    connection.execute(NAME_ANSWERS)
                    connection.executemany("INSERT INTO name_answers (agent_id) VALUES (?)",
                                           [(agent_id,) for agent_id in self.before])
                    asks = True
                yield connection
                answered = None
                if asks:
                    # A name is an answer, and it stays one when the name goes again.
                    connection.execute("INSERT OR IGNORE INTO name_answers (agent_id)"
                                       " SELECT agent_id FROM agent_profiles WHERE name IS NOT NULL")
                    answered = {row["agent_id"] for row in connection.execute("SELECT agent_id FROM name_answers")}
                rows = self.read(connection)
                kept = {row["agent_id"]: row["handle"] for row in connection.execute("SELECT agent_id, handle FROM agent_handles")}
                profiles = {row["agent_id"]: {key: row[key] for key in ("name", "look", "face")}
                            for row in connection.execute("SELECT agent_id, name, look, face FROM agent_profiles")}
                connection.commit()
            except BaseException:
                connection.rollback()
                raise
            self.rows = rows
            self.profiles = profiles
            self.answered = answered
            registry = self.settings.registry
            if registry.kept != kept:
                # The registrations are read again with these: one without a handle gets the one that it had.
                registry.kept, registry.scanned = kept, None

    @staticmethod
    def read(connection):
        agents = {}
        for row in connection.execute("SELECT room_id, agent_id, handle FROM room_agents ORDER BY added_at, rowid"):
            agents.setdefault(row["room_id"], []).append((session_id(row["agent_id"]), str(row["handle"])))
        return {row["id"]: Row(row["id"], row["label"], row["state"], row["database"], row["revision"], row["erase"] == 1,
                               row["files"], tuple(agents.get(row["id"], ())))
                for row in connection.execute("SELECT * FROM rooms ORDER BY created_at, rowid")}

    @staticmethod
    def insert(connection, room_id, label, database, agents):
        now = CLOCK()
        connection.execute("INSERT INTO rooms (id, label, state, database, revision, created_at) VALUES (?, ?, 'open', ?, 1, ?)",
                           (room_id, label, database, now))
        connection.executemany("INSERT INTO room_agents (room_id, agent_id, handle, added_at) VALUES (?, ?, ?, ?)",
                               [(room_id, member.member_id, member.handle, now) for member in agents])

    # The rooms as the other modules know them.

    def path(self, row):
        return Path(row.database or self.folder / f"{row.id}.sqlite")

    def block(self, row):
        """The group room of the configuration with the ID of this row, or None."""
        return next((room for room in self.settings.rooms if room.id == row.id and room.form == "group"), None)

    @staticmethod
    def record(agent_id, block, linked):
        """What the configuration or the link says of an agent in this room now, or None. A runner is only in its block."""
        own = next((member for member in block.members if member.member_id == agent_id), None) if block else None
        member = own or linked.get(agent_id)
        return member if member is None or member is own or member.kind == "live" else None

    def config(self, row):
        """The `RoomConfig` of a row. An agent that is not linked now keeps its place, with a token that nobody has and no
        wake socket. The handle of each is that of the row: a new default counts when `follow` has noted the old one."""
        from . import agents
        block, linked = self.block(row), agents.linked()
        # That call can bring a new default, so the handles are those of the row after it.
        row = self.rows.get(row.id, row)
        members = []
        for agent_id, handle in row.agents:
            member = self.record(agent_id, block, linked) or RoomMember(agent_id, handle, "")
            members.append(member if member.handle == handle else replace(member, handle=handle))
        kept = {"waker": block.waker, "links": block.links, "notes": block.notes} if block else {}
        return RoomConfig(row.id, row.label, str(self.path(row)), block.member_socket if block else "", tuple(members), **kept)

    # The handles that the links and the configuration bring.

    def news(self, linked):
        """What `follow` has to write: the accepted handles by agent ID, and `(room ID, agent ID, handle)` for each new
        default."""
        registry = self.settings.registry
        holders = {handle: agent_id for agent_id, handle in registry.kept.items()}
        # A registration that was read before the kept handles were known can still have one of another agent.
        wrong = {agent_id for agent_id, member in registry.links.items() if holders.get(member.handle, agent_id) != agent_id}
        accepted = {agent_id: member.handle for agent_id, member in registry.links.items()
                    if agent_id not in wrong and member.handle not in (None, registry.kept.get(agent_id))}
        defaults = []
        for row in self.rows.values():
            block = self.block(row)
            for agent_id, handle in row.agents if row.state == "open" else ():
                member = self.record(agent_id, block, linked)
                if (member is not None and member.handle not in (None, handle)
                        and not (agent_id in wrong and member is registry.links.get(agent_id))):
                    defaults.append((row.id, agent_id, member.handle))
        return accepted, defaults

    def follow(self, linked):
        """Keep the handle of each agent that linked itself, and bring a new default into its rooms. `agents.linked` calls
        this each time, so it opens no file while nothing is new. What fails now is done at a later call. No caller has a
        transaction open."""
        # Without a wait: the change that holds the lock can itself wait for what this thread holds.
        if self.trouble is not None or not any(self.news(linked)) or not self.lock.acquire(blocking=False):
            return
        try:
            if self.following:
                return
            self.following = True
            try:
                self.bring(*self.news(linked))
            except (*store.DATABASE_ERRORS, Refusal):
                # Each look at the agents tries again, so only the first failure is a record.
                if not self.unkept:
                    audit("agent_handles", "failed")
                self.unkept = True
            else:
                self.unkept = False
            finally:
                self.following = False
        finally:
            self.lock.release()

    def bring(self, accepted, defaults):
        from . import members
        done = []
        for room_id, agent_id, handle in defaults:
            try:
                with store.transaction(room_id) as tx:
                    members.Handles.new_default(tx, agent_id, handle)
            except Refusal:
                # A room that cannot be read keeps nobody from the handle in another one.
                continue
            done.append((handle, room_id, agent_id))
        if not accepted and not done:
            return
        with self.change() as connection:
            connection.executemany("INSERT OR REPLACE INTO agent_handles (agent_id, handle) VALUES (?, ?)", accepted.items())
            connection.executemany("UPDATE room_agents SET handle = ? WHERE room_id = ? AND agent_id = ?", done)
        for room_id in {room_id for _, room_id, _ in done}:
            self.renew(room_id)

    def direct(self):
        return tuple(room for room in self.settings.rooms if room.form == "direct")

    def open_rooms(self):
        return (*self.direct(), *(self.config(row) for row in self.rows.values() if row.state == "open"))

    @classmethod
    def listed(cls, settings):
        """The open rooms for a command beside the running server: `(label, database, notes)` of each. It only reads."""
        blocks = {room.id: room for room in settings.rooms}
        rows = {}
        if settings.site.room_data is not None:
            catalog = cls(settings)
            with suppress(FileNotFoundError), catalog.database.look() as tx:
                if tx.execute("PRAGMA user_version").fetchone()[0] != VERSION:
                    raise ValueError("The catalog is from another version of Parlor Room")
                rows = cls.read(tx)
        # A block that no server took in yet stands as it is.
        rooms = [(room.label, room.database, room.notes) for room in settings.rooms if room.form == "direct" or room.id not in rows]
        return [*rooms, *((row.label, str(catalog.path(row)), row.id not in blocks or blocks[row.id].notes)
                          for row in rows.values() if row.state == "open")]

    # The one chat name, look and face of each agent over all rooms.

    def profile_of(self, agent_id):
        """The one profile of an agent as the catalog keeps it, or None."""
        return self.profiles.get(agent_id)

    def set_profile(self, agent_id, name, look, face):
        """Keep the one profile of an agent; a cleared row stays with three nulls so the next start clears a room that
        missed the write."""
        with self.change() as connection:
            connection.execute("INSERT OR REPLACE INTO agent_profiles (agent_id, name, look, face) VALUES (?, ?, ?, ?)",
                               (agent_id, name, look, face))

    # The question for a chat name: once for each agent that is new on the page.

    def unasked(self, agent_ids):
        """Those of these allowed agents whose question for a chat name is still open. The first one makes the table: else
        the next start would take it for an agent from before the update."""
        known = self.before if self.answered is None else self.answered
        if known is None:
            return set()
        waiting = {agent_id for agent_id in agent_ids if agent_id not in known}
        if waiting and self.answered is None:
            try:
                with self.change():
                    pass
            except store.DATABASE_ERRORS:
                # An answer could not be kept either, so nobody is asked. The next look tries again.
                return set()
            waiting -= self.answered
        return waiting

    def skip_name(self, agent_id):
        """Close the question for good without a name. A ValueError when the catalog cannot keep the answer now."""
        with self.change() as connection:
            if connection.execute(HAS_NAME_ANSWERS).fetchone() is None:
                raise ValueError("The agents from before the update are not known")
            connection.execute("INSERT OR IGNORE INTO name_answers (agent_id) VALUES (?)", (agent_id,))

    def apply_profile(self, room_id, agent_id):
        """Write the one profile of an agent into one room, or clear what the room stored when there is none. A name
        that another member of the room takes is dropped, so a new room or an add never fails on it; the look and the
        face still apply."""
        from . import members
        profile = self.profiles.get(agent_id)
        if profile is None:
            with suppress(Refusal), store.transaction(room_id) as tx:
                members.set_profile(tx, agent_id, None, None, None)
            return
        try:
            with store.transaction(room_id) as tx:
                members.set_profile(tx, agent_id, profile["name"], profile["look"], profile["face"])
        except Refusal as refusal:
            if refusal.error != "name_taken":
                # Any other refusal leaves the room as it is; the next start tries again.
                return
            try:
                with store.transaction(room_id) as tx:
                    members.set_profile(tx, agent_id, None, profile["look"], profile["face"])
            except Refusal:
                pass

    def free_name(self, agent_id, rooms, names):
        """The first name that no other member of the agent's rooms can take, or None when every one clashes
        somewhere or there is no name."""
        from . import members
        for name in names:
            clash = False
            for room in rooms:
                try:
                    with store.transaction(room.id) as tx:
                        clash = members.Profiles.clash(tx, agent_id, name)
                except Refusal:
                    # A room that cannot be read clashes with nobody.
                    continue
                if clash:
                    break
            if not clash:
                return name
        return None

    def unify_profiles(self):
        """One chat name, look and face per agent over the open rooms: the oldest room that stores a profile for the
        agent gives it to all of them. A stop between two rooms leaves the old profiles, and the next start does it
        again. Only `room_profile` and the catalog change; the messages and `room_handles` never move."""
        from . import members
        rooms = []
        for room in self.open_rooms():
            try:
                with store.transaction(room.id) as tx:
                    rooms.append((room, members.Profiles.stored(tx)))
            except Refusal:
                # A room that cannot be read unifies nothing.
                continue
        needed = {member.member_id for room, stored in rooms for member in room.members
                  if member.member_id in self.profiles or stored.get(member.member_id)}
        where = {}  # agent ID -> every readable open room it is in, oldest first
        for room, _ in rooms:
            for member in room.members:
                if member.member_id in needed:
                    where.setdefault(member.member_id, []).append(room)
        rows_of = {room.id: stored for room, stored in rooms}  # the stored room_profile rows by room ID
        for agent_id, places in where.items():
            try:
                canonical = self.profiles.get(agent_id)
                if canonical is not None:
                    for room in places:
                        stored = rows_of[room.id]
                        member = members.Roster.find(room, agent_id)
                        shown = members.Profiles.shown(member, stored) if member is not None else {}
                        # A room already shows the one profile when every given value is what it shows now and no
                        # cleared value is still stored over the configuration.
                        if any((shown.get(key) != canonical[key]) if canonical[key] is not None
                               else (stored.get(agent_id, {}).get(key) is not None)
                               for key in members.Profiles.KEYS):
                            self.apply_profile(room.id, agent_id)
                    continue
                names = [stored.get(agent_id, {}).get("name") for _, stored in rooms]
                look = next((stored.get(agent_id, {}).get("look") for _, stored in rooms
                             if stored.get(agent_id, {}).get("look") is not None), None)
                face = next((stored.get(agent_id, {}).get("face") for _, stored in rooms
                             if stored.get(agent_id, {}).get("face") is not None), None)
                name = (self.free_name(agent_id, places, [value for value in names if value is not None])
                        or next((value for value in names if value is not None), None))
                self.set_profile(agent_id, name, look, face)
                for room in places:
                    self.apply_profile(room.id, agent_id)
            except (*store.DATABASE_ERRORS, Refusal):
                # A profile that cannot be written now stays as it is: the rooms are open either way, the next
                # start does it again, and one agent failing does not stop the others.
                continue

    # The start.

    def start(self):
        """Read the catalog, take in the configured group rooms that it does not know, and finish the deletions. With
        nothing to read and nothing to take in, no file is made."""
        blocks = [room for room in self.settings.rooms if room.form == "group"]
        new = set()
        if blocks or os.path.lexists(self.folder / CATALOG_NAME):
            with self.change() as connection:
                known = {row["id"] for row in connection.execute("SELECT id FROM rooms")}
                for room in blocks:
                    if room.id not in known:
                        new.add(room.id)
                        self.insert(connection, room.id, room.label, plain_path(room.database), room.members)

        for room in blocks:
            if room.id not in new:
                self.tell_ignored(room, self.rows[room.id])

    @staticmethod
    def tell_ignored(block, row):
        """Say in the log what a block of the configuration does not do any more. The line holds no name."""
        known = {agent_id for agent_id, _ in row.agents}
        other = [what for what, differs in (
            ("label", block.label != row.label),
            ("members", any(member.member_id not in known for member in block.members))) if differs]
        if row.state == "open" and other:
            print(f"parlor-room: The page keeps the room {row.id}. The {' and the '.join(other)} of its block in the "
                  "configuration are not used: change the room on the page.", file=sys.stderr, flush=True)

    def enter(self):
        """Give the rooms to the store. A deleted one stays there as closed. Two rooms with one file are a ValueError."""
        store.configure(())
        for room in self.open_rooms():
            store.Database.enter(room)
        for row in self.rows.values():
            if row.state == "deleted":
                store.Database.enter(self.config(row), closed=True)
                # What cannot be done now stays for the next start. The room is closed either way.
                self.finish(row.id)
        # One chat name and one face per agent over the open rooms, from the oldest room that stores them.
        self.unify_profiles()

    # The changes. Each one is made with the lock, and a refusal changes nothing.

    def need(self):
        line = self.trouble or self.closed
        if line is not None:
            raise No(503, "rooms_off", line=line)

    def open_row(self, room_id, revision=None):
        row = self.rows.get(room_id) if isinstance(room_id, str) else None
        if row is None or row.state != "open":
            raise Refusal(404, "unknown_room")
        if revision is not None and (type(revision) is not int or revision != row.revision):
            raise Refusal(409, "stale")
        return row

    def free_label(self, label, room_id=None):
        try:
            room_text(label, "The room label", MAX_NAME)
        except ValueError:
            raise Refusal(422, "invalid_label") from None
        if any(row.state == "open" and row.id != room_id and label_key(row.label) == label_key(label)
               for row in self.rows.values()):
            raise Refusal(409, "label_taken")

    def agent(self, agent_id):
        """The record of a linked agent that can come into one more room."""
        from . import agents
        member = agents.linked().get(agent_id)
        # A runner stays in the room of its block. An agent without a handle cannot be named in a room.
        if member is None or member.kind != "live" or member.handle is None:
            raise No(409, "not_linked", agent=agent_id)
        return member

    def may_join(self, agent_id):
        if len(self.rooms_of(agent_id)) >= MAX_ROOMS_OF_AGENT:
            raise No(409, "limit", limit="rooms_of_agent", most=MAX_ROOMS_OF_AGENT, agent=agent_id)

    @staticmethod
    def free_handle(member, others):
        if any(other.handle == member.handle for other in others):
            raise No(409, "handle_taken", agent=member.member_id)

    def present(self, row):
        """The IDs of the agents that are in the room now. A room that cannot be read counts with everybody."""
        from . import members
        try:
            with store.transaction(row.id) as tx:
                return [member.member_id for member in members.roster(tx)]
        except Refusal:
            return [agent_id for agent_id, _ in row.agents]

    def rooms_of(self, agent_id):
        return [row.id for row in self.rows.values() if row.state == "open"
                and any(agent_id == other for other, _ in row.agents) and agent_id in self.present(row)]

    def create(self, label, agent_ids):
        with self.lock:
            self.need()
            self.free_label(label)
            if (not isinstance(agent_ids, list) or not agent_ids or any(not isinstance(item, str) for item in agent_ids)
                    or len(set(agent_ids)) != len(agent_ids)):
                raise Refusal(422, "invalid_agents")
            if len(agent_ids) > MAX_AGENTS:
                raise No(409, "limit", limit="agents", most=MAX_AGENTS)
            if sum(row.state == "open" for row in self.rows.values()) >= MAX_ROOMS:
                raise No(409, "limit", limit="rooms", most=MAX_ROOMS)
            chosen = []
            for agent_id in agent_ids:
                member = self.agent(agent_id)
                self.may_join(agent_id)
                self.free_handle(member, chosen)
                chosen.append(member)
            with self.change() as connection:
                room_id = self.new_id()
                self.insert(connection, room_id, label, None, chosen)
                room = RoomConfig(room_id, label, str(self.folder / f"{room_id}.sqlite"), "", tuple(chosen))
                # The database is there, with its tables, before the room is.
                database = store.Database(room)
                with database.transaction():
                    pass
            store.Database.enter(room)
            # Each agent brings its one chat name and face into the new room.
            for member in chosen:
                self.apply_profile(room_id, member.member_id)
            return self.rows[room_id]

    def new_id(self):
        used = {plain_path(room.database) for room in self.settings.rooms}
        while True:
            room_id = f"r-{secrets.token_hex(4)}"
            path = self.folder / f"{room_id}.sqlite"
            if room_id not in self.rows and str(path) not in used and not os.path.lexists(path) \
                    and all(room.id != room_id for room in self.settings.rooms):
                return room_id

    def renew(self, room_id):
        """The next transaction of the room sees its row as it is now."""
        room = self.config(self.rows[room_id])
        store.Database.configured[room_id].room = room
        return room

    def rename(self, room_id, revision, label):
        with self.lock:
            self.need()
            row = self.open_row(room_id, revision)
            self.free_label(label, room_id)
            if label != row.label:
                with self.change() as connection:
                    connection.execute("UPDATE rooms SET label = ?, revision = revision + 1 WHERE id = ?", (label, room_id))
                self.renew(room_id)
            return self.rows[room_id]

    def let_in(self, room_id, agent_id):
        """Steps (1) and (2) of an add. Afterwards the agent is known to the room and out of it, or in it as before. The
        caller holds `changing()` from before this call until step (3) is done, because the limits are counted here."""
        from . import members
        row = self.open_row(room_id)
        room = store.Database.configured[room_id].room
        if agent_id in self.present(row):
            return
        if len(self.present(row)) >= MAX_AGENTS:
            raise No(409, "limit", limit="agents", most=MAX_AGENTS)
        self.may_join(agent_id)
        if any(member.member_id == agent_id for member in room.members):
            self.apply_profile(room_id, agent_id)
            return
        member = self.agent(agent_id)
        with store.transaction(room_id) as tx:
            tx.execute("INSERT OR IGNORE INTO room_removed (member_id, since) VALUES (?, ?)", (agent_id, tx.now))
            members.Handles.admit(tx, member)
        with self.change() as connection:
            connection.execute("INSERT INTO room_agents (room_id, agent_id, handle, added_at) VALUES (?, ?, ?, ?)",
                               (room_id, agent_id, member.handle, CLOCK()))
        room = self.renew(room_id)
        # The agent keeps its one chat name and face from the other rooms.
        self.apply_profile(room_id, agent_id)
        listener = members.Listener.serving.get(room_id)
        if listener is not None:
            listener.room = room

    def changed(self, room_id):
        """An agent came or went: the page that has the old revision asks again."""
        with self.change() as connection:
            connection.execute("UPDATE rooms SET revision = revision + 1 WHERE id = ?", (room_id,))

    def delete(self, room_id, revision, erase):
        """Step (1) and the first half of (2). `finish` does the rest."""
        with self.lock:
            self.need()
            self.open_row(room_id, revision)
            with self.change() as connection:
                connection.execute("UPDATE rooms SET state = 'deleted', deleted_at = ?, erase = ?, revision = revision + 1"
                                   " WHERE id = ?", (CLOCK(), int(erase is True), room_id))
            store.Database.configured[room_id].close()

    def finish(self, room_id):
        """The other steps of a deletion. Return None, or a line for the page when the files could not be put away now: the
        room is deleted all the same, and the next start tries again. No other change waits for this."""
        with self.finishing:
            row, database = self.rows[room_id], store.Database.configured[room_id]
            if row.state != "deleted" or row.files == "gone":
                return None
            try:
                if not database.wait(CLOSE_SECONDS):
                    raise ValueError("The room is still in use")
                self.put_away(row, database)
                with self.change() as connection:
                    connection.execute("UPDATE rooms SET files = 'gone' WHERE id = ?", (room_id,))
            except (*store.DATABASE_ERRORS, Refusal):
                audit("room_files", "failed", room_id=room_id)
                return (f"The room is deleted, but its files could not be {'erased' if row.erase else 'moved'} yet. "
                        "The next start of the server tries again.")
            return None

    def put_away(self, row, database):
        path = self.path(row)
        folder = self.deleted_folder(row.id)
        if os.path.lexists(folder / path.name) and os.path.lexists(path):
            # A stop on the way to another disk: the copy is whole. A write into the source would make the two differ.
            Files.move(path, folder / path.name)
        elif os.path.lexists(path):
            # No check of the tables first: it would write off the images that moved before a stop.
            database.ready = True
            # This refuses the file of another room, and a file that does not say whose it is stays where it is.
            with database.transaction() as tx:
                from . import triggers
                triggers.cancel(tx, {"all": True}, "removed")
            for step in (folder.parent, folder):
                Files.private_folder(step)
            strange = Files.aside(path, folder)
            if strange:
                audit("room_files", "kept", room_id=row.id, count=strange)
        if row.erase and os.path.lexists(folder):
            Files.private_folder(folder.parent)
            if not stat.S_ISDIR(os.lstat(folder).st_mode):
                raise ValueError(f"{folder} is a link or not a folder")
            shutil.rmtree(folder)
            Files.sync(folder.parent)

    def deleted_folder(self, room_id):
        """`deleted/<id>`. The ID of a configured room can hold any character; one that is no plain name gets a hash."""
        name = room_id if FOLDER_NAME.fullmatch(room_id) else f"room-{hashlib.sha256(room_id.encode()).hexdigest()[:32]}"
        return self.folder / DELETED_NAME / name


# What the start and the end of `serve` call.


def agents_before(settings):
    """The IDs of the agents that the person let on the page before this start, or None while the answers cannot be read.
    One with "Not now" was never there, so it is new when it comes."""
    powers = getattr(settings, "powers", None)
    if powers is None:
        return set()
    with powers.lock:
        powers.fresh()
        if powers.trouble is not None:
            return None
        return {agent_id for agent_id, row in powers.rows.items() if row.state in ("allowed", "taken_back")}


def open_catalog(settings):
    """Open the catalog of the server. When it cannot be used, the rooms of the configuration open as they stand, and
    the page gets a line that says why. Two rooms with one database file are a ValueError and stop the start."""
    from . import agents
    catalog = Catalog(settings)
    catalog.before = agents_before(settings)
    try:
        catalog.start()
    except (*store.DATABASE_ERRORS, Refusal) as error:
        catalog.rows = {}
        catalog.trouble = (f"Rooms cannot be made now: {catalog.folder} must be a folder of the server's account with mode "
                           f"0700, and its {CATALOG_NAME} readable. Repair it and restart the server.")
        audit("room_catalog", "failed", code=type(error).__name__)
    else:
        catalog.enter()
    Catalog.current = catalog
    # A handle can have changed in the configuration or in a registration while the server was away.
    catalog.follow(agents.linked())


def close_catalog():
    Catalog.current = None


# What the other modules ask.


def of(settings):
    """The catalog of this server, or None: no `serve` runs, or the host has no rooms."""
    current = Catalog.current
    return current if current is not None and current.settings is settings else None


def usable(settings):
    """The same, or None while the catalog cannot be used."""
    catalog = of(settings)
    return catalog if catalog is not None and catalog.trouble is None else None


def open_rooms(settings):
    """The direct rooms of the configuration and the rooms of the catalog; `settings.rooms` without a catalog."""
    catalog = usable(settings)
    return settings.rooms if catalog is None else catalog.open_rooms()


def is_deleted(settings, room_id):
    catalog = usable(settings)
    row = catalog.rows.get(room_id) if catalog is not None and isinstance(room_id, str) else None
    return row is not None and row.state == "deleted"


def changing(settings):
    """Hold this around a change of who is in a room."""
    catalog = usable(settings)
    return nullcontext() if catalog is None else catalog.lock
