"""The member socket, the identity of a caller and the verb table (room design, sections 4.2 and 4.3).

Each room has one Unix stream socket. One request is one JSON line and one answer is one JSON line; the connection
then closes. Who the caller is comes from the socket and never from the request: the kernel names the account and
the process (`SO_PEERCRED`), the token narrows the account to one member, and the walk up the process tree narrows
it to the member's own session. A caller that fails any of the three gets `403 member_auth_refused` and one audit
record, and nothing else: no word about the request, no transaction, no charge.

The one answer with more than its line is that of `image`: the bytes of the image follow it. They are sent by a
transfer worker and not by the connection's own thread, so a slow reader never keeps another member from `read`.

The configuration (`tx.room.members`) says who can be in the room, and the table `room_removed` who was taken out.
The roster is the first without the second. The socket still knows a removed member, and answers its verbs with
`403 member_not_active`. `set_in_room` takes a member out and brings it back; `removed` lists who is out. Both are
methods of `Removal` with a module name beside them, as `mutes.set_muted` is. A member that comes back starts at the
newest message, so `Removal` writes its rows in `deliveries` and `delivery_marks`, the tables of `fanout.py`.

How a member is shown (its chat name, color and face) comes from the configuration, and the table `room_profile` lies
over it. `set_profile` writes that table. It never touches the handle, so mentions and old messages stay right.

The owner of a live member is the owner of its session, so the code that starts the server sets `Site.settings` to
its `Settings` before it calls `serve`. Until then no live member has an owner, and every caller of one is refused.

To say whether a runner has a call open, `summary` reads `wake_state` and `reply_triggers`, the tables of `wake.py`
and `triggers.py`. While one of them does not exist, no call is open.

The helpers are methods, because every function of a room module is part of its interface.
"""

import hashlib
import hmac
import json
import os
import re
import secrets
import socket
import socketserver
import stat
import threading
import time
from pathlib import Path

from .. import terminal_owner
from ..audit import audit
from ..local_socket import peer_identity, unix_server
from ..messages import MAX_JSON, MAX_MESSAGE
from ..site_config import chat_name_key
from . import cli, pipeline, triggers
from .pipeline import Decision, PostContext, Principal, Refusal


BUILT = True
SECTION = None

# The clock of the waits of this file. Tests replace it.
MONOTONIC = time.monotonic

# One request: the whole line within this time, and the answer written within that one.
READ_SECONDS = 0.5
WRITE_SECONDS = 5
# Connections that one room serves at once. One more is closed at once.
CONNECTIONS = 4
# Image transfers that one room runs at once, beside those connections, and one at a time for each member. One more
# is refused. A transfer ends after this time in all, so a reader that takes a byte now and then holds nothing.
TRANSFERS = 2
TRANSFER_SECONDS = 10
TRANSFER_PIECE = 64 * 1024
# Requests of one member, counted before the verb runs.
REQUEST_LIMIT, REQUEST_WINDOW = 30, 60
# The first answers of declines that this socket keeps, so that a repeat changes nothing.
DECLINES_KEPT = 512
# How often `serve` looks whether it was told to stop.
POLL_SECONDS = 0.5
# The time limit of one runner call, by the default of the runner's file. The room cannot read that file, so a
# runner whose owner set a longer limit reads as free after this time.
RUNNER_CALL_SECONDS = 600

WORKING_BODY = "On it."
MAX_WORKING = 200
MAX_TOKEN = 512
FEED_KEYS = ("acked_through", "unread", "items", "triggers", "more", "notes")
MAX_NOTE = 400
# The verbs that change the room: each success is one audit record.
WRITES = ("post", "working", "decline", "note")

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS room_removed (
        member_id TEXT PRIMARY KEY,
        since REAL NOT NULL)""",
    # A NULL is the value of the configuration.
    """CREATE TABLE IF NOT EXISTS room_profile (
        member_id TEXT PRIMARY KEY,
        name TEXT,
        look TEXT,
        face TEXT)""",
    "INSERT OR IGNORE INTO schema_versions (module, version) VALUES ('members', 1)",
)


class Site:
    """Where the sessions of the running server are found.

    `settings` is the `Settings` of the server, or any object whose `sessions` maps a session ID to a session with
    `owner()`. It is set once at the start, by the code that calls `serve`. The design gives this module no call
    for it, and a room module has no top-level function beside its interface, so it is an attribute.
    """

    settings = None

    @classmethod
    def session(cls, session_id):
        """The session with this ID as it is listed now, or None."""
        if cls.settings is None or not isinstance(session_id, str):
            return None
        try:
            return cls.settings.sessions.get(session_id)
        except Exception:
            # A list that cannot be read lists nobody.
            return None


class Removal:
    """Who was taken out of the room, in the table `room_removed`."""

    @staticmethod
    def ids(tx):
        """The IDs of the removed members. A table that cannot be read is never read as "nobody was removed"."""
        try:
            return {row["member_id"] for row in tx.execute("SELECT member_id FROM room_removed").fetchall()}
        except Exception as error:
            raise Refusal(503, "policy_unavailable") from error

    @classmethod
    def set(cls, tx, member_id, in_room):
        """Take a member out of the room, or bring it back; return True when the call changed something.

        The same call twice changes nothing. A removal cancels the open triggers of the member, and with them the
        wake work for them, in the caller's transaction. A member that the configuration does not hold is refused
        with `404 unknown_member`.
        """
        if Roster.find(tx.room, member_id) is None:
            raise Refusal(404, "unknown_member")
        if not in_room:
            changed = tx.execute("INSERT OR IGNORE INTO room_removed (member_id, since) VALUES (?, ?)",
                                 (member_id, tx.now)).rowcount == 1
            # Also on a repeat: it finds nothing then, and no open trigger of a removed member is ever left.
            triggers.cancel(tx, {"member": member_id}, "removed")
            return changed
        if tx.execute("DELETE FROM room_removed WHERE member_id = ?", (member_id,)).rowcount != 1:
            return False
        cls.start_at_newest(tx, member_id)
        return True

    @staticmethod
    def start_at_newest(tx, member_id):
        """Nothing up to the newest message is unread any more. What the member never saw stays hidden, as after a
        mute, and what it fetched counts as acknowledged."""
        newest = tx.execute("SELECT MAX(seq) FROM messages").fetchone()[0]
        if newest is None:
            return
        tx.execute("UPDATE deliveries SET state = CASE state WHEN 'staged' THEN 'suppressed' ELSE 'acked' END"
                   " WHERE member_id = ? AND state IN ('staged', 'fetched')", (member_id,))
        tx.execute("INSERT OR REPLACE INTO delivery_marks (member_id, acked_through) VALUES (?, ?)",
                   (member_id, newest))

    @classmethod
    def describe(cls, tx):
        """The key `removed` of the stream snapshot, in the order of the configuration."""
        listed = Roster.of(getattr(tx, "room", None))
        out = cls.ids(tx) if listed else ()
        return [{"id": member.member_id, "handle": member.handle, **Roster.names(member)}
                for member in listed if member.member_id in out]


# `set_in_room(tx, member_id, in_room)` and `removed(tx)`, for the operator's routes and the snapshot.
set_in_room = Removal.set
removed = Removal.describe


class Profiles:
    """How each member is shown: the table `room_profile` over the configuration."""

    KEYS = ("name", "look", "face")

    @classmethod
    def stored(cls, tx):
        """The rows of the table by member ID."""
        try:
            return {row["member_id"]: {key: row[key] for key in cls.KEYS}
                    for row in tx.execute("SELECT member_id, name, look, face FROM room_profile").fetchall()}
        except Exception as error:
            raise Refusal(503, "policy_unavailable") from error

    @classmethod
    def configured(cls, member):
        """The values of the configuration, which has no face."""
        return {key: getattr(member.profile, key, None) for key in cls.KEYS}

    @classmethod
    def shown(cls, member, stored):
        row = stored.get(member.member_id, {})
        return {key: value if row.get(key) is None else row[key] for key, value in cls.configured(member).items()}

    @classmethod
    def names(cls, member, stored):
        """Every name that a reader can take for this member, now or after a null gave its configured name back."""
        names = (member.handle, Roster.names(member)["label"], cls.configured(member)["name"],
                 stored.get(member.member_id, {}).get("name"))
        return {chat_name_key(name) for name in names if name is not None}

    @classmethod
    def has_name(cls, tx, name):
        """Whether a reader can take this name for a member of the room, also for a removed one."""
        stored = cls.stored(tx)
        return any(chat_name_key(name) in cls.names(member, stored) for member in Roster.of(tx.room))

    @classmethod
    def set(cls, tx, member_id, name, look, face):
        """Keep the three values, each checked by the caller, and return the profile as it is shown now. None gives
        the value of the configuration back. A name that a reader can take for another member, also for a removed
        one, is refused with `409 name_taken`."""
        member = Roster.find(tx.room, member_id)
        if member is None:
            raise Refusal(404, "unknown_member")
        stored = cls.stored(tx)
        if name is not None and any(chat_name_key(name) in cls.names(other, stored)
                                    for other in Roster.of(tx.room) if other is not member):
            raise Refusal(409, "name_taken")
        # A value equal to the configured one is not kept, so a later change of the configuration still shows.
        configured = cls.configured(member)
        row = {key: None if value == configured[key] else value
               for key, value in zip(cls.KEYS, (name, look, face), strict=True)}
        if any(value is not None for value in row.values()):
            tx.execute("INSERT OR REPLACE INTO room_profile (member_id, name, look, face) VALUES (?, ?, ?, ?)",
                       (member_id, *row.values()))
        else:
            tx.execute("DELETE FROM room_profile WHERE member_id = ?", (member_id,))
        return cls.shown(member, {member_id: row})

    @classmethod
    def set_icon(cls, tx, member_id, look, face):
        """The color and the face alone, as the chat list changes them: the name in the room stays."""
        return cls.set(tx, member_id, cls.stored(tx).get(member_id, {}).get("name"), look, face)

    @classmethod
    def icons(cls, tx):
        """The members of the room with what the chat list needs to draw the same face as the room."""
        stored = cls.stored(tx)
        return [{"id": member.member_id, "session": member.session,
                 **{key: value for key, value in cls.shown(member, stored).items() if key != "name"}}
                for member in roster(tx)]


# `set_profile(tx, member_id, name, look, face)` and `has_name(tx, name)`, for the operator's routes.
set_profile = Profiles.set
has_name = Profiles.has_name
# `set_icon(tx, member_id, look, face)` and `icons(tx)`, for the chat list.
set_icon = Profiles.set_icon
icons = Profiles.icons


class Roster:
    """The members of a room, from its configuration, and the owner of each as it is known now."""

    @staticmethod
    def of(room):
        """Every configured member, a removed one too."""
        return tuple(getattr(room, "members", None) or ())

    @staticmethod
    def listed_session(member):
        """The session of a live member of this site as it is listed now, or None. A member of another site has no
        session here, also when a session of this site has the same ID."""
        return Site.session(member.session) if member.kind != "runner" and member.site == "local" else None

    @classmethod
    def names(cls, member):
        session = cls.listed_session(member)
        return {"label": member.label or getattr(session, "label", None) or member.member_id,
                "provider": member.provider or getattr(session, "provider", None)}

    @classmethod
    def find(cls, room, member_id):
        for member in cls.of(room):
            if member.member_id == member_id:
                return member
        return None

    @staticmethod
    def owner(member):
        """`(uid, owner_process or None)` of a member; `(None, None)` when it has no owner that can be relied on.

        A runner member is named by the `uid` of its row and has no owner process. A live member has the owner of
        its session, and none while that session is not listed.
        """
        if member.kind == "runner":
            uid, process = member.uid, None
        else:
            session = Site.session(member.session)
            if session is None or getattr(session, "room_member_allowed", False) is not True:
                return None, None
            try:
                uid, process = session.owner()
            except Exception:
                return None, None
        if type(uid) is not int or uid <= 0:
            return None, None
        return uid, process

    @classmethod
    def is_active(cls, room, member_id):
        member = cls.find(room, member_id)
        if member is None:
            return False
        uid, process = cls.owner(member)
        if uid is None:
            return False
        if process is None:
            return True
        # The pinned owner process still runs: the same PID with the same start.
        identity = terminal_owner.process_identity(process["pid"], uid)
        return identity is not None and identity[1] == process["start_ticks"]

    @staticmethod
    def works(session):
        """The session works now, as the server read it last. This asks no provider and waits for none."""
        try:
            return session is not None and session.working_now() is True
        except Exception:
            # A state that cannot be read is not busy.
            return False

    @staticmethod
    def calls(tx):
        """The IDs of the members with an accepted wake that is not answered and inside the time of one call.

        A row of `wake_state` stays `sent` after the reply, so the trigger must still be open. A row with
        `borrowed` made no request: the call it waits for has a row of its own.
        """
        tables = tx.execute("SELECT name FROM sqlite_master WHERE type = 'table'"
                            " AND name IN ('wake_state', 'reply_triggers')").fetchall()
        if len(tables) != 2:
            return set()
        return {row["member_id"] for row in tx.execute(
            "SELECT t.member_id FROM wake_state AS w JOIN reply_triggers AS t ON t.trigger_id = w.trigger_id"
            " WHERE w.state = 'sent' AND w.borrowed = 0 AND t.state = 'open' AND w.at > ?",
            (tx.now - RUNNER_CALL_SECONDS,)).fetchall()}

    @staticmethod
    def paused(tx, member_id):
        """The policy holds a pause of this one member. `gate_pause` is asked as for a post of it, as `triggers.py`
        does, and charges nothing. A pause of the whole room is in the key `policy`."""
        try:
            pipeline.real_gates().policy.gate_pause(
                tx, PostContext(tx.room.id, Principal(member_id, "agent"), "", ""))
        except Refusal as refusal:
            return refusal.error == "member_paused"
        return False

    @classmethod
    def describe(cls, tx):
        """The key `members` of the stream snapshot. `muted` is always false here: the page reads the
        mutes from the key `mute`. `profile` always has
        its three keys, and the page offers Rename for a member whose `profile` has the key `face`."""
        room = getattr(tx, "room", None)
        listed = roster(tx)
        owners = {member.member_id: cls.owner(member)[0] for member in listed}
        calls = cls.calls(tx) if any(member.kind == "runner" for member in listed) else set()
        profiles = Profiles.stored(tx) if listed else {}
        described = []
        for member in listed:
            session = cls.listed_session(member)
            names = cls.names(member)
            uid = owners[member.member_id]
            described.append({
                "id": member.member_id, "handle": member.handle, "label": names["label"],
                "kind": member.kind, "site": member.site, "provider": names["provider"], "model": None,
                "profile": Profiles.shown(member, profiles),
                "state": "active" if cls.is_active(room, member.member_id) else "offline",
                "paused": cls.paused(tx, member.member_id), "muted": False,
                # A live Codex member is woken through its session's own read socket.
                "wake": member.wake_socket is not None or getattr(session, "provider", None) == "codex",
                "shared_account": uid is not None and sum(other == uid for other in owners.values()) > 1,
                "running": member.member_id in calls if member.kind == "runner" else cls.works(session),
                # The ID of its own chat in the chat list.
                "session": None if session is None else member.session})
        return described


class Connection:
    """One accepted connection: what the kernel says of the caller, and the two fields of its request that the
    identity needs. `token` and `verb` stay None until the request line was read."""

    def __init__(self, channel, room):
        self.channel = channel
        self.room = room
        self.token = None
        self.verb = None
        self.transfer = None  # the `Transfer` that follows the answer line of `image`
        self.refused = False
        try:
            self.pid, self.uid = peer_identity(channel)
        except Exception:
            # No answer of the kernel is no caller.
            self.pid, self.uid = None, None

    def refuse(self):
        """The refusal of this caller. The audit record is written once, however often this is asked."""
        if not self.refused:
            self.refused = True
            audit("member_auth", "peer_refused", room_id=self.room.id)
        return Refusal(403, "member_auth_refused")


class Identity:
    """The three steps of the design, section 4.3."""

    WALK_STEPS = 32

    @staticmethod
    def candidates(connection):
        """Step 1: the members of the room that the caller's account owns, each with its owner process. It needs
        nothing of the request, so it runs before a byte is read."""
        if any(type(value) is not int or value <= 0 for value in (connection.pid, connection.uid)):
            return []
        found = []
        for member in Roster.of(connection.room):
            uid, process = Roster.owner(member)
            if uid is not None and uid == connection.uid:
                found.append((member, process))
        return found

    @staticmethod
    def holds(member, digest):
        stored = member.token_sha256
        return isinstance(stored, str) and stored.isascii() and hmac.compare_digest(digest, stored)

    @classmethod
    def descends(cls, pid, uid, process):
        """Step 3: `pid` is the owner process or one of its descendants, and every process on the way belongs to
        `uid`. A lookup with no answer refuses: a process that ended, or a host that hides the process table."""
        look = terminal_owner.process_identity
        owner_pid, owner_ticks = process["pid"], process["start_ticks"]
        owner, caller = look(owner_pid, uid), look(pid, uid)
        if owner is None or owner[1] != owner_ticks or caller is None:
            return False
        at, identity = pid, caller
        for _ in range(cls.WALK_STEPS):
            if at == owner_pid:
                # Both ends once more: neither the caller nor the owner process ended, and gave its PID to
                # another process, while the walk ran.
                return identity[1] == owner_ticks and look(pid, uid) == caller and look(owner_pid, uid) == owner
            parent = identity[0]
            if parent <= 1 or parent == at:
                return False
            above = look(parent, uid)
            # A parent starts before its child. A later start is a PID that was given out again.
            if above is None or above[1] > identity[1]:
                return False
            at, identity = parent, above
        return False

    @classmethod
    def of(cls, connection):
        candidates = cls.candidates(connection)
        token = connection.token
        if not candidates or not isinstance(token, str) or not 0 < len(token) <= MAX_TOKEN or not token.isascii():
            raise connection.refuse()
        # Step 2. Every candidate is compared, so the time says nothing about which one matched.
        digest = hashlib.sha256(token.encode("ascii")).hexdigest()
        matches = [pair for pair in candidates if cls.holds(pair[0], digest)]
        if len(matches) != 1:
            raise connection.refuse()
        member, process = matches[0]
        # The `idle` note comes from the owner's wake endpoint, which is no child of the session.
        walks = process is not None and not (isinstance(connection.verb, str) and connection.verb == "idle")
        if walks and not cls.descends(connection.pid, connection.uid, process):
            raise connection.refuse()
        return Principal(member.member_id, "agent", member.site, member.kind)


class Request:
    """What a request must hold. Any other shape is `422 invalid_message`, before a gate runs."""

    HEX = re.compile(r"[0-9a-f]{32}")
    ACTION_KEY = re.compile(r"k-[0-9a-f]{32}")
    REF_ID = re.compile(r"(?!\.+\Z)[A-Za-z0-9._-]{1,128}")
    HANDLE = re.compile(r"[a-z0-9-]{2,24}")
    REASONS = ("declined", "failed", "timeout", "stopped")
    MAX_SEQ = 10 ** 18
    BASE = frozenset({"id", "verb", "room", "token"})
    # verb -> the fields it needs and the fields it may hold, beside those of BASE.
    FIELDS = {
        "read": ((), ("after", "limit")),
        "ack": (("through",), ()),
        "image": (("seq",), ()),
        "post": (("trigger", "client_msg_id", "body"), ("outcome", "outcome_key", "ref")),
        "working": (("trigger",), ("client_msg_id", "body", "ref")),
        "decline": (("trigger", "reason"), ("outcome", "outcome_key")),
        "note": (("client_msg_id", "body"), ("to",)),
        "idle": ((), ()),
    }

    @staticmethod
    def matches(pattern, value):
        return isinstance(value, str) and pattern.fullmatch(value) is not None

    @staticmethod
    def whole(value, low, high):
        return type(value) is int and low <= value <= high

    @staticmethod
    def derived(trigger, part):
        """The one `client_msg_id` of a part of a trigger, as `cli.reply_id` makes it."""
        return hashlib.sha256(f"{trigger}\n{part}".encode()).hexdigest()[:32]

    @classmethod
    def identifier(cls, fields):
        """The request ID for the answer, or None when the request has no well-formed one."""
        value = fields.get("id")
        return value if cls.matches(cls.HEX, value) else None

    @classmethod
    def outcome(cls, fields):
        if "outcome" not in fields and "outcome_key" not in fields:
            return True
        outcome = fields.get("outcome")
        return (isinstance(outcome, str) and outcome == "uncertain"
                and cls.matches(cls.ACTION_KEY, fields.get("outcome_key")))

    @classmethod
    def reference(cls, fields, room):
        if "ref" not in fields:
            return True
        ref = fields["ref"]
        if not isinstance(ref, dict) or set(ref) != {"kind", "id"} or not isinstance(ref["kind"], str):
            return False
        kinds = {link.kind for link in getattr(room, "links", None) or ()}
        return ref["kind"] in kinds and cls.matches(cls.REF_ID, ref["id"])

    @classmethod
    def read(cls, fields, room):
        return (fields.get("after") is None or cls.whole(fields["after"], 0, cls.MAX_SEQ)) and (
            "limit" not in fields or cls.whole(fields["limit"], 1, 50))

    @classmethod
    def ack(cls, fields, room):
        return cls.whole(fields["through"], 0, cls.MAX_SEQ)

    @classmethod
    def image(cls, fields, room):
        return cls.whole(fields["seq"], 1, cls.MAX_SEQ)

    @classmethod
    def post(cls, fields, room):
        body = fields["body"]
        # The other limits of a body are those of `store.append`, with the same answer.
        return (cls.matches(cls.HEX, fields["trigger"]) and cls.matches(cls.HEX, fields["client_msg_id"])
                and isinstance(body, str) and len(body) <= MAX_MESSAGE
                and cls.outcome(fields) and cls.reference(fields, room))

    @classmethod
    def working(cls, fields, room):
        if not cls.matches(cls.HEX, fields["trigger"]):
            return False
        # One acknowledgement for each trigger: its ID is made from the trigger here, and a request may only
        # repeat that ID.
        if "client_msg_id" in fields and fields["client_msg_id"] != cls.derived(fields["trigger"], "working"):
            return False
        if "body" in fields:
            body = fields["body"]
            if (not isinstance(body, str) or not 0 < len(body) <= MAX_WORKING or not body.strip()
                    or "\n" in body):
                return False
        return cls.reference(fields, room)

    @classmethod
    def decline(cls, fields, room):
        reason = fields["reason"]
        return (cls.matches(cls.HEX, fields["trigger"]) and isinstance(reason, str) and reason in cls.REASONS
                and cls.outcome(fields))

    @classmethod
    def note(cls, fields, room):
        body = fields["body"]
        return (cls.matches(cls.HEX, fields["client_msg_id"]) and isinstance(body, str) and 0 < len(body) <= MAX_NOTE
                and body == body.strip() and "\n" not in body and ("to" not in fields or cls.matches(cls.HANDLE, fields["to"])))

    @classmethod
    def idle(cls, fields, room):
        return True

    @classmethod
    def check(cls, fields, room):
        """The verb of a well-formed request for this room."""
        verb = fields.get("verb")
        well_formed = (cls.identifier(fields) is not None and isinstance(verb, str) and verb in cls.FIELDS
                       and isinstance(fields.get("room"), str) and fields["room"] == room.id)
        if well_formed:
            needed, optional = cls.FIELDS[verb]
            given = set(fields) - cls.BASE
            well_formed = (set(needed) <= given and not given - set(needed) - set(optional)
                           and getattr(cls, verb)(fields, room) is True)
        if not well_formed:
            raise Refusal(422, "invalid_message")
        return verb


class Transfer:
    """The bytes of one image on their way to one member. It exists only while it holds its member's place in
    `Listener.transfers`, and `close` gives that place back. `close` runs once."""

    def __init__(self, listener, member_id, source, size):
        self.listener = listener
        self.member_id = member_id
        self.source = source
        self.size = size
        self.channel = None

    @staticmethod
    def open(path, size):
        """The stored file, when it is a regular file of the size that its record states."""
        source = os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb")
        try:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size != size:
                raise ValueError("The stored image is not the one of its record")
        except BaseException:
            source.close()
            raise
        return source

    def start(self, request):
        """Take the socket away from its connection, which is then free for another caller, and send behind it."""
        # After `detach` the end of the connection closes nothing: this object is the only owner of the socket.
        self.channel = socket.socket(fileno=request.detach())
        try:
            threading.Thread(target=self.run, daemon=True).start()
        except BaseException:
            self.close()
            raise

    def run(self):
        deadline = MONOTONIC() + TRANSFER_SECONDS
        left = self.size
        try:
            while left:
                piece = self.source.read(min(left, TRANSFER_PIECE))
                wait = deadline - MONOTONIC()
                if not piece or wait <= 0:
                    break
                self.channel.settimeout(wait)
                self.channel.sendall(piece)
                left -= len(piece)
        except (OSError, ValueError):
            # The caller is gone or reads too slowly. It sees a short stream and keeps nothing of it.
            pass
        finally:
            self.close()

    def close(self):
        self.source.close()
        # Before the socket closes: a caller that saw the end of one image may ask for the next at once.
        self.listener.release(self.member_id)
        if self.channel is not None:
            self.channel.close()


class Handler(socketserver.BaseRequestHandler):
    """One request, one answer."""

    def handle(self):
        listener = self.server.listener
        connection = Connection(self.request, listener.room)
        answer = listener.answer(connection)
        transfer = connection.transfer
        try:
            self.request.settimeout(WRITE_SECONDS)
            self.request.sendall(json.dumps(answer, separators=(",", ":")).encode("ascii") + b"\n")
            if transfer is not None:
                transfer.start(self.request)
        except (OSError, TypeError, ValueError):
            # The caller is gone or reads too slowly. Every verb is safe to repeat.
            pass
        finally:
            # A transfer that got the socket closes itself.
            if transfer is not None and transfer.channel is None:
                transfer.close()


class Listener:
    """The member socket of one room and what it keeps between two requests. Nothing of it outlasts a restart."""

    serving = {}  # room ID -> Listener, while `serve` runs
    guard = threading.Lock()

    def __init__(self, room):
        self.room = room
        self.server = None
        self.slots = threading.BoundedSemaphore(CONNECTIONS)
        self.lock = threading.Lock()
        self.declined = {}  # (member ID, trigger ID) -> the first answer of its decline
        self.transfers = set()  # the members that an image is on its way to

    # The socket.

    @staticmethod
    def check_folder(folder):
        info = os.stat(folder)
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH)):
            raise ValueError("The member socket needs a folder of this account that no other account can write")

    def run(self):
        path = Path(self.room.member_socket)
        self.check_folder(path.parent)
        # A path that is in use is an error of the bind, before anything here could remove another socket.
        with unix_server(path, Handler) as server:
            try:
                with self.guard:
                    if self.room.id in self.serving:
                        raise RuntimeError("The member socket of this room is served already")
                    server.listener = self
                    # Each connection gets a thread of its own, inside the limit.
                    server.process_request = self.process
                    self.server = server
                    self.serving[self.room.id] = self
                try:
                    server.serve_forever(poll_interval=POLL_SECONDS)
                finally:
                    with self.guard:
                        self.serving.pop(self.room.id, None)
            finally:
                path.unlink(missing_ok=True)

    def stop(self):
        """End `serve` for this room. It returns when the loop has ended."""
        self.server.shutdown()

    def process(self, request, address):
        if not self.slots.acquire(blocking=False):
            self.server.shutdown_request(request)
            return
        try:
            threading.Thread(target=self.work, args=(request, address), daemon=True).start()
        except BaseException:
            self.slots.release()
            self.server.shutdown_request(request)
            raise

    def work(self, request, address):
        try:
            self.server.finish_request(request, address)
        except Exception:
            # One connection that fails ends alone.
            pass
        finally:
            self.server.shutdown_request(request)
            self.slots.release()

    @staticmethod
    def read_line(channel):
        """The one request line as an object, or None: too long, too slow, more than one line, or no JSON object."""
        deadline = MONOTONIC() + READ_SECONDS
        received = bytearray()
        while b"\n" not in received:
            left = deadline - MONOTONIC()
            if len(received) > MAX_JSON or left <= 0:
                return None
            try:
                channel.settimeout(left)
                chunk = channel.recv(65536)
            except (OSError, ValueError):
                return None
            if not chunk:
                return None
            received += chunk
        line, _, rest = bytes(received).partition(b"\n")
        if rest or len(line) >= MAX_JSON:
            return None
        try:
            fields = json.loads(line)
        except (ValueError, RecursionError):
            return None
        return fields if isinstance(fields, dict) else None

    # One request.

    def record(self, action, result, member_id=None, correlation_id=None):
        fields = {"room_id": self.room.id}
        if member_id is not None:
            fields["member_id"] = member_id
        if correlation_id is not None:
            fields["correlation_id"] = correlation_id
        audit(action, result, **fields)

    def answer(self, connection):
        """The answer of one connection, as an object. Every audit record is written before it is returned."""
        request_id, member_id, action = None, None, "member_request"
        try:
            # Step 1 of the identity, before a byte of the request is read.
            if not Identity.candidates(connection):
                raise connection.refuse()
            fields = self.read_line(connection.channel)
            if fields is not None:
                connection.token, connection.verb = fields.get("token"), fields.get("verb")
            caller = principal(connection)
            member_id = caller.member_id
            # Only now is the request read for what it asks.
            request_id = Request.identifier(fields)
            verb = Request.check(fields, self.room)
            action = f"member_{verb}"
            gates = pipeline.real_gates()
            self.charge(gates, member_id, verb)
            result, correlation_id = getattr(self, verb)(gates, caller, fields)
            # The transfer of an image is for the handler and no field of the answer.
            connection.transfer = result.pop("transfer", None)
        except Refusal as refusal:
            if not connection.refused:
                self.record(action, refusal.error, member_id, request_id)
            return refusal_answer(request_id, refusal)
        except Exception:
            # A verb that cannot run says no. Nothing of the failure goes to the caller.
            self.record(action, "error", member_id, request_id)
            return refusal_answer(request_id, Refusal(503, "policy_unavailable"))
        if verb in WRITES:
            self.record(action, "accepted", member_id, correlation_id)
        return {"id": request_id, "ok": True, **result}

    def charge(self, gates, member_id, verb):
        """Count one request of this member, in a transaction of its own: a verb that is refused later is still
        counted. The ID of the charge is made here, so a caller cannot make two requests count as one."""
        # The notes have a count of their own: a hook that writes them in a loop must not take the member's reply.
        bucket = f"member_{'note_' if verb == 'note' else ''}req:{member_id}"
        with gates.store.transaction(self.room.id) as tx:
            if gates.rate.charge(tx, bucket, secrets.token_hex(16), REQUEST_LIMIT, REQUEST_WINDOW) is not True:
                raise Refusal(429, "rate_limited",
                              gates.rate.retry_after(tx, bucket, REQUEST_LIMIT, REQUEST_WINDOW))

    @staticmethod
    def need_active(gates, tx, member_id):
        if gates.members.active(tx, member_id) is not True:
            raise Refusal(403, "member_not_active")

    def reserve(self, member_id):
        """Take the place of one image transfer, or refuse."""
        with self.lock:
            if member_id in self.transfers or len(self.transfers) >= TRANSFERS:
                raise Refusal(429, "rate_limited", 1)
            self.transfers.add(member_id)

    def release(self, member_id):
        with self.lock:
            self.transfers.discard(member_id)

    # The verbs. Each gets the gates, the caller and the checked fields, and gives the fields of its answer and
    # the ID for its audit record.

    def read(self, gates, caller, fields):
        with gates.store.transaction(self.room.id) as tx:
            self.need_active(gates, tx, caller.member_id)
            member = Roster.find(tx.room, caller.member_id)
            feed = gates.fanout.feed(tx, caller.member_id, fields.get("after"), fields.get("limit", 20))
            if member is None or not isinstance(feed, dict) or any(key not in feed for key in FEED_KEYS):
                raise Refusal(503, "policy_unavailable")
            # A member whose open triggers are all handoffs is asked by an agent; any other ask is the operator's.
            asks = {item.get("ask") for item in feed["triggers"] if isinstance(item, dict)}
            decision = gates.policy.reply_allowed(tx, caller.member_id,
                                                  "handoff" if asks == {"handoff"} else "mention")
            allowed = isinstance(decision, Decision) and decision.allowed is True
            reason, earliest = None, None
            if not allowed:
                reason = getattr(decision, "reason", None) or "policy_unavailable"
                wait = getattr(decision, "earliest", None)
                if type(wait) in (int, float) and 0 <= wait < float("inf"):
                    # The feed holds a time; a decision holds a delay.
                    earliest = tx.now + wait
            described = gates.policy.summary(tx)
            preset = described.get("preset") if isinstance(described, dict) else None
            # The meta row of the store (design, section 4.7), in the same transaction as the feed.
            generation = tx.execute("SELECT value FROM room_meta WHERE key = 'room_generation'").fetchone()
            room = tx.room
            answer = {"room": {"id": room.id, "label": room.label, "kind": room.kind, "form": room.form},
                      "room_generation": generation[0],
                      "you": {"id": member.member_id, "handle": member.handle},
                      "acked_through": feed["acked_through"], "unread": feed["unread"],
                      "policy": {"preset": preset, "may_reply": allowed, "reason": reason, "earliest": earliest},
                      "items": feed["items"], "triggers": feed["triggers"], "more": feed["more"],
                      "notes": feed["notes"]}
            self.count_read(gates, tx, answer)
            return answer, None

    @staticmethod
    def count_read(gates, tx, answer):
        """Add the size of this answer, as the member command prints it, to the numbers of `parlor-room notes`."""
        try:
            whole = len(cli.render(answer))
            without = len(cli.render({**answer, "notes": []}))
        except Exception:
            # Only a number is missing then. The member still gets its answer.
            return
        gates.store.Notes.count(tx, reads=1, characters=whole, of_notes=whole - without)

    def ack(self, gates, caller, fields):
        with gates.store.transaction(self.room.id) as tx:
            self.need_active(gates, tx, caller.member_id)
            state = gates.fanout.ack(tx, caller.member_id, fields["through"])
            if not isinstance(state, dict) or any(key not in state for key in ("acked_through", "unread")):
                raise Refusal(503, "policy_unavailable")
            return {"acked_through": state["acked_through"], "unread": state["unread"]}, None

    def image(self, gates, caller, fields):
        """The record of the image of one message, and the transfer that sends its bytes after the answer line."""
        member_id, seq = caller.member_id, fields["seq"]
        # Before the transaction: a transfer that is refused leaves no note that the member took the image.
        self.reserve(member_id)
        source = None
        try:
            with gates.store.transaction(self.room.id) as tx:
                self.need_active(gates, tx, member_id)
                record, path = gates.images.open_for_member(tx, member_id, seq)
                # Opened inside the transaction, so no pruning takes the file away first. A file that cannot be
                # opened rolls the note back.
                source = Transfer.open(path, record["bytes"])
            result = {"seq": seq, **{key: record[key] for key in ("image_id", "type", "bytes", "sha256")}}
            return {**result, "transfer": Transfer(self, member_id, source, record["bytes"])}, None
        except BaseException:
            if source is not None:
                source.close()
            self.release(member_id)
            raise

    def post(self, gates, caller, fields):
        ref = fields.get("ref") or {}
        stored = pipeline.member_post(gates, PostContext(
            self.room.id, caller, fields["client_msg_id"], fields["body"], trigger_id=fields["trigger"],
            outcome=fields.get("outcome"), outcome_key=fields.get("outcome_key"),
            ref_kind=ref.get("kind"), ref_id=ref.get("id")))
        return {"seq": stored.seq, "msg_id": stored.msg_id}, stored.msg_id

    def working(self, gates, caller, fields):
        ref = fields.get("ref") or {}
        stored = pipeline.member_working(gates, PostContext(
            self.room.id, caller, Request.derived(fields["trigger"], "working"), fields.get("body", WORKING_BODY),
            trigger_id=fields["trigger"], ref_kind=ref.get("kind"), ref_id=ref.get("id")))
        return {"seq": stored.seq, "msg_id": stored.msg_id}, stored.msg_id

    def note(self, gates, caller, fields):
        stored = pipeline.member_note(gates, PostContext(
            self.room.id, caller, fields["client_msg_id"], fields["body"], to=fields.get("to")))
        return {"seq": stored.seq, "msg_id": stored.msg_id}, stored.msg_id

    def decline(self, gates, caller, fields):
        trigger = fields["trigger"]
        key = (caller.member_id, trigger)
        with self.lock:
            first = self.declined.get(key)
        if first is None:
            state = pipeline.member_decline(gates, PostContext(
                self.room.id, caller, Request.derived(trigger, "decline"), "", trigger_id=trigger,
                reason=fields["reason"], outcome=fields.get("outcome"), outcome_key=fields.get("outcome_key")))
            with self.lock:
                # A declined trigger is final, so its first answer stays true.
                first = self.declined.setdefault(key, {"trigger": trigger, "state": state})
                while len(self.declined) > DECLINES_KEPT:
                    del self.declined[next(iter(self.declined))]
        return dict(first), trigger

    def idle(self, gates, caller, fields):
        with gates.store.transaction(self.room.id) as tx:
            self.need_active(gates, tx, caller.member_id)
        # Outside the transaction: the controller opens its own.
        gates.wake.nudge(self.room.id, caller.member_id)
        return {}, None


def principal(connection):
    """Who the caller is, from the socket and never from the payload: the `Principal` of the one member that the
    caller's account, its token and its place in the process tree name. Anything else is refused with
    `403 member_auth_refused` and one `member_auth` audit record."""
    if not isinstance(connection, Connection):
        raise Refusal(403, "member_auth_refused")
    try:
        return Identity.of(connection)
    except Refusal:
        raise
    except Exception:
        # A lookup that fails is a caller that nobody can name.
        raise connection.refuse() from None


def ensure_schema(tx):
    """Create this module's table."""
    for statement in SCHEMA:
        tx.execute(statement)


def active(tx, member_id):
    """The member is on the roster now and not offline. A live member is offline while its session is not listed
    or its pinned owner process has ended; a runner member is active while it is on the roster."""
    return (any(member.member_id == member_id for member in roster(tx))
            and Roster.is_active(tx.room, member_id))


def roster(tx):
    """The `RoomMember` records of the room of `tx` without the removed members, as a tuple."""
    listed = Roster.of(getattr(tx, "room", None))
    out = Removal.ids(tx) if listed else ()
    return tuple(member for member in listed if member.member_id not in out)


def owner_uid(tx, member_id):
    """The UID of the member's owner, or None: no such member, or a session that is not listed now."""
    member = Roster.find(getattr(tx, "room", None), member_id)
    return None if member is None else Roster.owner(member)[0]


def serve(room_id):
    """Listen on the room's member socket until `Listener.serving[room_id].stop()`. An unknown room is refused, and
    so is a database that cannot be opened: the room is read through its first transaction."""
    with pipeline.real_gates().store.transaction(room_id) as tx:
        room = tx.room
    Listener(room).run()


def summary(tx):
    """The key `members` of the stream snapshot: the roster with what the configuration and the sessions say."""
    return Roster.describe(tx)


def refusal_answer(request_id, refusal):
    """The socket answer of a refusal: one shape for every verb."""
    return {"id": request_id, "ok": False, "code": refusal.code, "error": refusal.error,
            "retry_after": refusal.retry_after}
