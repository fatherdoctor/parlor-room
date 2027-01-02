"""The pictures of the one-to-one chats (docs/designs/images-in-a-chat.md, sections 3 to 6): the server's list.

- `Pictures` is the server's list: `pictures.sqlite` beside the access file, with the files below `images/`. It also
  keeps the submissions, so that one press on Send stays one send, also after a restart.
- The folder of the account that runs an agent, the delivery of a send, and the checks and the limits that both places
  share are in `pictures_more.py`.

The check of the bytes and the writing of a file are those of the room (`room/images.py`). Every file of the list is
opened one way only, `Place.read`. No function takes a path or a file name from a caller: an ID is 32 hex digits, and
the name is made here. A no is a `Refusal`, as in the room.

The names of `pictures_more.py` still import from here, and so do the names this file no longer uses itself.
"""

# Some names below serve only `pictures_more.py`; they stay so that every name of this module still imports from it.
import hashlib
import json  # noqa: F401
import os
import re  # noqa: F401
import secrets
import threading
import time
from contextlib import closing, contextmanager, suppress
from pathlib import Path
from types import SimpleNamespace
from typing import NamedTuple
from weakref import WeakKeyDictionary

from .onboard.paths import NAME, own_folder  # noqa: F401

# Every name of `pictures_more.py` stands here too, so that a caller of this module may still take one from it.
from .pictures_more import (  # noqa: F401
    FOLDER_VARIABLE, HEX_ID, KEEP_SECONDS, MAX_CAPTION, MAX_PICTURES, MAX_RECORD, MAX_WAITING, MIB, MOVES, OWNER_FULL, PAGE_BYTES,
    ROOM_SECONDS, SHOW_BYTES, SWEEP_SECONDS, TEMPORARY_NAME, WAITING_SECONDS, Attempt, Owner, OwnPlace, attempt,
    checked_paths, cleaned, digest, issue, is_id, is_name, journal, names, no_picture, one_line, owner_pictures,
    owner_sweeps, packet, read_reply, receive, redeem, validate_headers,
)
from .pictures_parts import FILE_NAME, SCHEMA, ListDatabase, Place, Submission, Work, add_strip_hash  # noqa: F401
from .room import image_check, images, store  # noqa: F401
from .room.cli import clean_body  # noqa: F401
from .room.pipeline import Refusal


DATABASE_NAME = "pictures.sqlite"
UPLOAD_LIMIT, UPLOAD_WINDOW = 20, 600
TOTAL_BYTES = 1024 * MIB
SAME_FILE_SECONDS = 600  # between a submission and its entry, when only the file and the step are equal
# The life of a picture of the page that no submission took, measured from the moment of its upload. An hour is the
# window of the count in `check_limits`; this is how long the picture itself stays.
WAITING_LIFE = 25 * 3600


class Pictures:
    """The list of one server. `of` gives the one object that all requests share.

    `files.Files` is this list for other files: what differs there is in the attributes and small methods below."""

    database_name = DATABASE_NAME
    schema = SCHEMA
    place_class = Place
    most = MAX_PICTURES  # of one submission
    noun = "picture"  # in the words of a refusal
    repeatable = ("unsure",)  # the states of a submission that a person may send once more
    # The policy of this store, which `files.Files` does not share: it inherits both `expire` and `make_room` and
    # sets its own. `waiting_seconds` is the life of a picture that no submission took, and `keep_waiting` says that
    # `make_room` keeps such a picture until `expire` takes it, also past the first day.
    waiting_seconds = WAITING_LIFE
    keep_waiting = True

    def __init__(self, folder, clock=time.time):
        self.database = ListDatabase(SimpleNamespace(id="", database=str(Path(folder) / self.database_name)))
        self.place = self.place_class(self.database)
        self.clock = clock
        # One transaction at a time in this process, so that `ready` and the database agree.
        self.lock = threading.RLock()
        self.ready = False

    def total(self):
        """The limit of all files of the list together, in bytes."""
        return TOTAL_BYTES

    def missing(self):
        """The one answer for what is not there, is not the caller's, or has a file that cannot be trusted."""
        return Refusal(404, f"no_{self.noun}")

    def unavailable(self):
        return Refusal(503, f"{self.noun}s_unavailable")

    def exists(self):
        """Whether there ever was a picture. Until then no call makes a file."""
        return os.path.lexists(self.database.room.database)

    @contextmanager
    def transaction(self):
        with self.lock:
            if not self.ready:
                with self.step() as work:
                    self.recover(work)
                self.ready = True
            with self.step() as work:
                yield work

    @contextmanager
    def step(self):
        try:
            connection = self.database.connect()
        except store.DATABASE_ERRORS as error:
            raise self.unavailable() from error
        with closing(connection):
            work = Work(connection.execute, 0)
            try:
                connection.execute("BEGIN IMMEDIATE")
                work.now = self.clock()
                if not self.ready:
                    for statement in self.schema:
                        connection.execute(statement)
                    add_strip_hash(connection)
                self.expire(work)
                yield work
                connection.commit()
            except BaseException as error:
                connection.rollback()
                for name in work.written:
                    self.place.delete(name)
                if isinstance(error, store.DATABASE_ERRORS):
                    raise self.unavailable() from error
                raise
        for name in work.gone:
            self.place.delete(name)

    # What goes.

    def recover(self, work):
        """The first transaction of a process. Whoever asked before it is gone, so nobody knows how those sends ended."""
        work.execute("UPDATE submissions SET state = 'unsure' WHERE state = 'asked'")
        self.tidy(work)

    def tidy(self, work):
        """Delete the files that no row has."""
        rows = work.execute("SELECT id, type FROM pictures WHERE removed_at IS NULL")
        known = {self.file_name(row) for row in rows} | set(work.gone)
        # A folder that cannot be trusted says nothing, and nothing in it is touched.
        with suppress(OSError, ValueError):
            for name in self.place.names() - known:
                self.place.delete(name)

    def expire(self, work):
        """The pictures that waited too long go whole; of one that is 30 days old the row stays."""
        for row in work.execute("SELECT id, type FROM pictures WHERE origin = 'person' AND submission IS NULL"
                                " AND message_id IS NULL AND removed_at IS NULL AND created_at <= ?",
                                (work.now - self.waiting_seconds,)).fetchall():
            work.execute("DELETE FROM pictures WHERE id = ?", (row["id"],))
            work.gone.append(self.file_name(row))
        self.remove(work, work.execute("SELECT id, type FROM pictures WHERE removed_at IS NULL AND created_at <= ?",
                                       (work.now - KEEP_SECONDS,)).fetchall())

    def remove(self, work, rows):
        for row in rows:
            work.execute("UPDATE pictures SET removed_at = ? WHERE id = ?", (work.now, row["id"]))
            work.gone.append(self.file_name(row))

    def make_room(self, work, size):
        """Remove the oldest pictures of messages until `size` more bytes fit. One of the last day stays, and so does
        a picture that no submission took, until `expire` takes it. When the protected ones fill the place, the
        refusal stays."""
        used = work.execute("SELECT COALESCE(SUM(size), 0) FROM pictures WHERE removed_at IS NULL").fetchone()[0]
        over, going = used + size - self.total(), []
        for row in work.execute("SELECT id, type, size, submission, message_id FROM pictures WHERE removed_at IS NULL"
                                " AND created_at < ? ORDER BY created_at, rowid",
                                (work.now - ROOM_SECONDS,)).fetchall():
            if over <= 0:
                break
            if self.keep_waiting and row["submission"] is None and row["message_id"] is None:
                continue
            going.append(row)
            over -= row["size"]
        if over > 0:
            raise Refusal(507, f"{self.noun}s_full")
        self.remove(work, going)

    # Rows.

    @staticmethod
    def file_name(row):
        return f"{row['id']}.{images.EXTENSIONS[row['type']]}"

    @staticmethod
    def record(row):
        """What a caller gets of a row: nothing of the device or of the submission."""
        return {**{key: row[key] for key in ("id", "origin", "type", "size", "width", "height", "sha256", "caption")},
                "removed": row["removed_at"] is not None}

    def add(self, work, data, media_type, width, height, **fields):
        """Write one new file and its row."""
        row = {"id": secrets.token_hex(16), "type": media_type, "size": len(data), "width": width, "height": height,
               "sha256": hashlib.sha256(data).hexdigest(), "caption": "", "created_at": work.now, **fields}
        name = self.file_name(row)
        work.written.append(name)
        self.place.write(name, data)
        work.execute(f"INSERT INTO pictures ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", tuple(row.values()))
        return work.execute("SELECT * FROM pictures WHERE id = ?", (row["id"],)).fetchone()

    def repeated(self, row, **expected):
        """The record of an upload that is here already; other bytes or another owner under its ID are refused."""
        if any(row[key] != value for key, value in expected.items()):
            raise Refusal(409, f"{self.noun}_conflict")
        if row["removed_at"] is not None:
            raise Refusal(410, f"{self.noun}_gone")
        return self.record(row)

    # The calls.

    def check_limits(self, work, device):
        """Refuse a device that has too many uploads that wait, or has made too many in a short time."""
        for limit, seconds, which in (
                (MAX_WAITING, WAITING_SECONDS, "submission IS NULL AND message_id IS NULL AND removed_at IS NULL"),
                # The copies of a second send have no `client_id`: they are no uploads.
                (UPLOAD_LIMIT, UPLOAD_WINDOW, "client_id IS NOT NULL")):
            count, oldest = work.execute(
                f"SELECT COUNT(*), MIN(created_at) FROM pictures WHERE origin = 'person' AND device = ? AND {which}"
                " AND created_at > ?", (device, work.now - seconds)).fetchone()
            if count >= limit:
                raise Refusal(429, "rate_limited", max(1, int(oldest + seconds - work.now) + 1))

    def upload(self, row, now):
        """The record of an upload, with the seconds that it has left of its life: the clock of this store, and the
        original creation. A repeat reports the time left on the original row, and grants no renewal."""
        return {**self.record(row), "expires_in": max(0, int(row["created_at"] + self.waiting_seconds - now))}

    def save(self, session, device, client_id, data, declared):
        """Keep one upload of a page; it waits until a submission takes it. A repeat gets the first record again, with
        the time that is left of it."""
        if not is_name(session) or not is_name(device) or not is_id(client_id):
            raise Refusal(422, "invalid_message")
        image, clean = cleaned(data, PAGE_BYTES, declared)
        with self.transaction() as work:
            row = work.execute("SELECT * FROM pictures WHERE session = ? AND device = ? AND client_id = ?",
                               (session, device, client_id)).fetchone()
            if row is not None:
                self.repeated(row, sha256=hashlib.sha256(clean).hexdigest())
                return self.upload(row, work.now)
            self.check_limits(work, device)
            self.make_room(work, len(clean))
            return self.upload(self.add(work, clean, image.type, image.width, image.height, session=session,
                                        origin="person", device=device, client_id=client_id), work.now)

    def save_shown(self, session, call, receipt, data, caption):
        """Keep a picture that an agent showed, with what `redeem` gave for this session, this call and this receipt. A
        receipt belongs to one of each for good. A repeat gets the first record again."""
        if not is_name(session) or not is_name(call) or not is_id(receipt):
            raise Refusal(422, "invalid_message")
        image, clean = cleaned(data, SHOW_BYTES)
        with self.transaction() as work:
            # Without the session: the receipt of another one is a conflict and no new picture.
            row = work.execute("SELECT * FROM pictures WHERE origin = 'agent' AND client_id = ?", (receipt,)).fetchone()
            if row is not None:
                return self.repeated(row, session=session, message_id=call, sha256=hashlib.sha256(clean).hexdigest())
            self.make_room(work, len(clean))
            place = work.execute("SELECT COUNT(*) FROM pictures WHERE origin = 'agent' AND session = ? AND message_id = ?",
                                 (session, call)).fetchone()[0]
            return self.record(self.add(work, clean, image.type, image.width, image.height, session=session,
                                        origin="agent", device="", client_id=receipt, message_id=call, place=place,
                                        caption=one_line(caption)))

    def replace_generated(self, session, call, receipt, data):
        """Keep the latest generated picture for a session and item, or clear it."""
        if not is_name(session) or not is_name(call) or not is_id(receipt):
            raise Refusal(422, "invalid_message")
        image, clean = cleaned(data, SHOW_BYTES) if data is not None else (None, None)
        with self.transaction() as work:
            conflict = work.execute("SELECT 1 FROM pictures WHERE origin = 'agent' AND client_id = ?"
                                    " AND (session != ? OR message_id != ?)", (receipt, session, call)).fetchone()
            if conflict:
                raise Refusal(409, "picture_conflict")
            rows = work.execute("SELECT * FROM pictures WHERE origin = 'agent' AND session = ? AND message_id = ?",
                                (session, call)).fetchall()
            if clean is not None and len(rows) == 1 and (
                    rows[0]["client_id"] == receipt and rows[0]["sha256"] == hashlib.sha256(clean).hexdigest()):
                # The same picture once more. One that was removed for its age stays away, as in `save_shown`.
                return self.repeated(rows[0])
            self.remove(work, [row for row in rows if row["removed_at"] is None])
            work.execute("DELETE FROM pictures WHERE origin = 'agent' AND session = ? AND message_id = ?",
                         (session, call))
            if clean is None:
                return None
            self.make_room(work, len(clean))
            return self.record(self.add(work, clean, image.type, image.width, image.height, session=session,
                                        origin="agent", device="", client_id=receipt, message_id=call, place=0))

    def open(self, session, picture_id, device):
        """The record and the bytes of one picture, for a page of this device that shows this session. A picture with a
        message is for every device; one without is only for the device that sent it."""
        if not is_id(picture_id) or not self.exists():
            raise no_picture()
        with self.transaction() as work:
            row = work.execute("SELECT * FROM pictures WHERE id = ? AND session = ?", (picture_id, session)).fetchone()
        if row is None or (row["message_id"] is None and row["device"] != device):
            raise no_picture()
        if row["removed_at"] is not None:
            raise Refusal(410, "picture_gone")
        return self.record(row), self.stored(row)

    def stored(self, row):
        """The bytes of a row, which must be those that were kept."""
        data = self.place.read(self.file_name(row), row["size"])
        if data is None or len(data) != row["size"] or hashlib.sha256(data).hexdigest() != row["sha256"]:
            raise self.missing()
        return data

    def describe(self, session, message_id):
        """The records of the pictures of one message or one tool call, in their order. A removed one is among them."""
        if not self.exists():
            return []
        with self.transaction() as work:
            return [self.record(row) for row in work.execute(
                "SELECT * FROM pictures WHERE session = ? AND message_id = ? ORDER BY origin, place", (session, message_id))]

    def reconcile(self, session, evidence):
        """Match a receipt by every bound name and by the text, as it was sent or without the ends around it, including
        copies made by an explicit second send. The evidence comes from a record that shows the pictures, and a record
        may name them in the text of its message instead of carrying them."""
        if not evidence or not self.exists():
            return
        with self.transaction() as work:
            pending = {}
            rows = work.execute("""SELECT p.*, s.created_at AS asked, s.text_hash, s.strip_hash FROM pictures p
                JOIN submissions s ON s.id = p.submission WHERE s.session = ? AND s.state = 'unsure'
                ORDER BY s.id, p.place""", (session,))
            for row in rows:
                pending.setdefault(row["submission"], []).append(row)
        if not pending:
            return
        for message, proof in evidence.items():
            if not is_name(message) or not isinstance(proof, dict):
                continue
            stamp = proof.get("time")
            if type(stamp) not in (int, float) or stamp > self.clock() + 2:
                continue
            given = proof.get("hash")
            for submission, group in pending.items():
                # Either hash confirms: a provider can keep the text without the space or the line end around it. A row
                # written before the column came has no second hash, and no text equals None.
                if (group[0]["asked"] - 2 <= stamp and isinstance(given, str)
                        and given in (group[0]["text_hash"], group[0]["strip_hash"])
                        and proof.get("names") == [self.file_name(row) for row in group]):
                    with suppress(Refusal):
                        self.end(submission, "delivered", message)
                    break

    def recorded(self, session, messages):
        """The recorded ID for each message of a Gemini session that is recorded, also under another path of its file.

        `messages` maps an ID to the time of its entry, or to None. Without the full ID, all behind the first colon
        (device, inode and step) must be equal. A later file can get the same inode, so that match also needs a
        submission within `SAME_FILE_SECONDS` of the entry; the nearest one counts."""
        found = {}
        if not messages or not self.exists():
            return found
        with self.transaction() as work:
            for message, stamp in messages.items():
                row = work.execute("SELECT message_id FROM submissions WHERE session = ? AND message_id = ?",
                                   (session, message)).fetchone()
                _, colon, tail = message.partition(":")
                if row is None and colon and stamp is not None:
                    row = work.execute(
                        "SELECT message_id FROM submissions WHERE session = ? AND instr(message_id, ':') > 0"
                        " AND substr(message_id, instr(message_id, ':') + 1) = ? AND ABS(created_at - ?) <= ?"
                        " ORDER BY ABS(created_at - ?) LIMIT 1",
                        (session, tail, stamp, SAME_FILE_SECONDS, stamp)).fetchone()
                if row is not None:
                    found[message] = row["message_id"]
        return found

    def use_recorded(self, session, events, users):
        """Put the recorded ID in the place of the one that this server made: the gate of Gemini can read the same
        transcript by another path, and the path is a part of the ID. `users` maps an event to its message."""
        found = self.recorded(session, {users[event["id"]]: event.get("timestamp")
                                        for event in events if event.get("id") in users})
        users.update({value: found.get(message, message) for value, message in users.items()})

    def take_late(self, adapter, recent, most):
        """Ask the gate of Gemini about at most `most` uncertain sends: only its account can compare the pictures. True
        for news."""
        unsure = [row["id"] for row in recent if row["state"] == "unsure"][:most]
        found = adapter.late_receipts(unsure) if unsure else {}
        for submission, message in found.items():
            with suppress(Refusal):
                self.end(submission, "delivered", message)
        return bool(found)

    def visible(self, session, messages):
        if not self.exists():
            return [], {}
        with self.transaction() as work:
            recent = [dict(row) for row in work.execute(
                "SELECT id, state, message_id, created_at FROM submissions"
                " WHERE session = ? ORDER BY rowid DESC LIMIT 256", (session,))]
            for row in recent:
                if row["state"] in self.repeatable:
                    row["picture_ids"] = self.bound(work, row["id"])
            attached = {}
            for message in messages:
                rows = work.execute("SELECT * FROM pictures WHERE session = ? AND message_id = ? ORDER BY place",
                                    (session, message))
                for row in rows:
                    visible = {**self.record(row), "client_id": row["client_id"]}
                    attached.setdefault((row["origin"], message), []).append(visible)
        return recent, attached

    def sweep(self):
        """Remove what is too old, and the files that no row has."""
        if self.exists():
            with self.transaction() as work:
                self.tidy(work)

    def start(self):
        """The start of the server: every `asked` of before becomes `unsure`."""
        if self.exists():
            with self.transaction():
                pass

    # The submissions.

    @staticmethod
    def receipt_text(text):
        return text.strip()

    def begin(self, submission_id, session, device, picture_ids, text, again=None):
        """Write one submission before a byte leaves, and bind its pictures. Only an answer with `started` may be sent:
        an ID that is known gives its state and starts nothing.

        `again` names the uncertain submission (`repeatable`) that the person sends a second time. `picture_ids` are then
        the pictures of that one; they stay with it, and the new submission gets copies."""
        if (not is_id(submission_id) or not is_name(session) or not is_name(device) or not isinstance(text, str)
                or not isinstance(picture_ids, (list, tuple)) or not all(map(is_id, picture_ids))
                or not (again is None or is_id(again))):
            raise Refusal(422, "invalid_message")
        if not 0 < len(picture_ids) <= self.most or len(set(picture_ids)) != len(picture_ids):
            raise Refusal(422, f"{self.noun}_count")
        if not self.exists():
            raise Refusal(409, f"{self.noun}_unavailable")
        request = {"session": session, "device": device, "pictures": " ".join(picture_ids), "again": again,
                   "text_hash": digest(text)}
        with self.transaction() as work:
            row = work.execute("SELECT * FROM submissions WHERE id = ?", (submission_id,)).fetchone()
            if row is not None:
                if any(row[key] != value for key, value in request.items()):
                    raise Refusal(409, "submission_conflict")
                return Submission(submission_id, row["state"], False, self.bound(work, submission_id))
            if again is None:
                self.bind(work, submission_id, session, device, picture_ids)
            else:
                self.copy(work, submission_id, session, device, picture_ids, again)
            # Both hashes go in: a provider can keep the text without the space or the line end around it. `request`
            # stays without the second one, so that a repeat of a row of an earlier file still compares.
            row = {"id": submission_id, "direction": "person", "state": "asked", "created_at": work.now,
                   "strip_hash": digest(self.receipt_text(text)), **request}
            work.execute(f"INSERT INTO submissions ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                         tuple(row.values()))
            return Submission(submission_id, "asked", True, self.bound(work, submission_id))

    @staticmethod
    def bound(work, submission_id):
        return tuple(row["id"] for row in work.execute("SELECT id FROM pictures WHERE submission = ? ORDER BY place",
                                                       (submission_id,)))

    def bind(self, work, submission_id, session, device, picture_ids):
        for place, picture_id in enumerate(picture_ids):
            changed = work.execute("UPDATE pictures SET submission = ?, place = ? WHERE id = ? AND session = ? AND device = ?"
                                   " AND origin = 'person' AND submission IS NULL AND message_id IS NULL"
                                   " AND removed_at IS NULL", (submission_id, place, picture_id, session, device))
            if changed.rowcount != 1:
                raise Refusal(409, f"{self.noun}_unavailable")

    def copied(self, row):
        """What a copy takes from its row, beside the bytes, the type and the sizes."""
        return {"caption": row["caption"]}

    def copy(self, work, submission_id, session, device, picture_ids, again):
        first = work.execute("SELECT state FROM submissions WHERE id = ? AND session = ? AND device = ?",
                             (again, session, device)).fetchone()
        if first is None or first["state"] not in self.repeatable or self.bound(work, again) != tuple(picture_ids):
            raise Refusal(409, "not_unsure")
        rows = work.execute("SELECT * FROM pictures WHERE submission = ? ORDER BY place", (again,)).fetchall()
        if any(row["removed_at"] is not None for row in rows):
            raise Refusal(410, f"{self.noun}_gone")
        # Read before room is made: that can remove the very pictures that are copied.
        copies = [(row, self.stored(row)) for row in rows]
        self.make_room(work, sum(len(data) for _, data in copies))
        for place, (row, data) in enumerate(copies):
            self.add(work, data, row["type"], row["width"], row["height"], session=session, origin="person",
                     device=device, submission=submission_id, place=place, **self.copied(row))

    def end(self, submission_id, state, message_id=None):
        """Write how a submission ended; return its state. `delivered` comes with the ID of the message, which the pictures
        then belong to. The same end twice is no error."""
        if state not in MOVES["asked"] or not (is_name(message_id) if state == "delivered" else message_id is None):
            raise Refusal(422, "invalid_state")
        if not is_id(submission_id) or not self.exists():
            raise Refusal(404, "unknown_submission")
        with self.transaction() as work:
            row = work.execute("SELECT * FROM submissions WHERE id = ?", (submission_id,)).fetchone()
            if row is None:
                raise Refusal(404, "unknown_submission")
            if (row["state"], row["message_id"]) == (state, message_id):
                return state
            if state not in MOVES.get(row["state"], ()):
                raise Refusal(409, "submission_ended")
            if state == "delivered":
                if work.execute("SELECT 1 FROM submissions WHERE session = ? AND message_id = ?",
                                (row["session"], message_id)).fetchone():
                    raise Refusal(409, "message_taken")
                work.execute("UPDATE pictures SET message_id = ? WHERE submission = ?", (message_id, submission_id))
            elif state == "unsent":
                work.execute("UPDATE pictures SET submission = NULL, place = NULL WHERE submission = ?", (submission_id,))
            work.execute("UPDATE submissions SET state = ?, message_id = ? WHERE id = ?", (state, message_id, submission_id))
            return state


# What a transcript of Claude Code says of the pictures of a message: the evidence that `Pictures.reconcile` reads.


class HiddenPaths(NamedTuple):
    prompt: str
    names: list


class PicturePrompt(NamedTuple):
    prompt: str | None
    names: list | None
    message: str
    hashed: str
    count: int
    recorded: float | None


def proofs(records):
    """The hidden path record can be on either side of its visible prompt."""
    hidden = {}
    for record in records:
        if isinstance(record, HiddenPaths):
            hidden.setdefault(record.prompt, []).extend(record.names)
    result = {}
    for record in records:
        if isinstance(record, PicturePrompt):
            paths = hidden.get(record.prompt, []) if record.names is None else record.names
            if paths and len(paths) == record.count and record.recorded is not None:
                result[record.message] = {"names": paths, "hash": record.hashed, "time": record.recorded}
    return result


def without_notices(events, users, prompts, attached):
    """The events without the line "Image not shown" of each message in `prompts` that has its pictures."""
    return [event for event in events
            if not (event.get("kind") == "notice" and (message := users.get(event.get("id"))) in prompts
                    and ("person", message) in attached)]


_lists, _lists_guard = WeakKeyDictionary(), threading.Lock()


def of(access):
    """The list beside this access file. All listeners and requests of a server share it."""
    with _lists_guard:
        if access not in _lists:
            _lists[access] = Pictures(access.path.parent)
        return _lists[access]
