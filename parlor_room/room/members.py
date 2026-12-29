"""The member socket, the identity of a caller and the verb table (room design, sections 4.2 and 4.3).

Each room has one Unix stream socket. One request is one JSON line and one answer is one JSON line; the connection
then closes. Who the caller is comes from the socket and never from the request: the kernel names the account and
the process (`SO_PEERCRED`), the token narrows the account to one member, and the walk up the process tree narrows
it to the member's own session. A caller that fails any of the three gets `403 member_auth_refused` and one audit
record, and nothing else: no word about the request, no transaction, no charge.

The one answer with more than its line is that of `image`: the bytes of the image follow it. They are sent by a
transfer worker and not by the connection's own thread, so a slow reader never keeps another member from `read`.

A direct room has a socket of its own (`Listener`). All other rooms share the one of the site (`SiteListener`): it finds the
agent first and its room then, and `read` without a room gives the room that waits longest.

The configuration (`tx.room.members`) says who can be in the room, and the table `room_removed` who was taken out.
The roster also includes the confirmed outside agents of an exchange room. The socket still knows a removed member,
and answers its verbs with `403 member_not_active`. `set_in_room` takes a member out and brings it back; `removed` lists who is out. Both are
methods of `Removal` with a module name beside them, as `mutes.set_muted` is. A member that comes back starts at the
newest message, so `Removal` writes its rows in `deliveries` and `delivery_marks`, the tables of `fanout.py`.

How a member is shown (its chat name, color and face) comes from the configuration, and the table `room_profile` lies
over it. `set_profile` writes that table, and it never touches the handle.

The handle of a member is the one of its configuration or its link, until the owner chooses another one for this room:
the table `room_handles`. `Handles` is the one place that says who has which handle now and whom an old one names; every
reader takes it from there. Messages, triggers and wakes hold the ID of a member, so a new handle moves none of them.

The owner of a live member is the owner of its session, so the code that starts the server sets `Site.settings` to
its `Settings` before it calls `serve`. Until then no live member has an owner, and every caller of one is refused.

To say whether a runner has a call open, `summary` reads `wake_state` and `reply_triggers`, the tables of `wake.py`
and `triggers.py`. While one of them does not exist, no call is open.

The helpers are methods, because every function of a room module is part of its interface.
"""

import copy
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import socket
import socketserver
import stat
import threading
import time
from itertools import islice
from pathlib import Path

from .. import terminal_owner
from ..audit import audit
from ..local_socket import peer_identity, unix_server
from ..messages import MAX_JSON, MAX_MESSAGE
from . import cli, pipeline
from .pipeline import Decision, PostContext, Principal, Refusal
from .roster import RUNNER_CALL_SECONDS, Handles, Profiles, Removal, Roster, Site


SECTION = None

# The clock of the waits of this file. Tests replace it.
MONOTONIC = time.monotonic

# One request: the whole line within this time, and the answer written within that one.
READ_SECONDS = 0.5
WRITE_SECONDS = 5
# Connections that one room serves at once. One more is closed at once.
CONNECTIONS = 4
# The same for the socket of the site, which serves the agents of every room.
SITE_CONNECTIONS = 8
# Image transfers that one room runs at once, beside those connections, and one at a time for each member. One more
# is refused. A transfer ends after this time in all, so a reader that takes a byte now and then holds nothing.
TRANSFERS = 2
TRANSFER_SECONDS = 10
TRANSFER_PIECE = 64 * 1024
# Requests of one member, counted before the verb runs. On the socket of the site, those that no room counted have the
# same limit in memory.
REQUEST_LIMIT, REQUEST_WINDOW = 30, 60
# The first answers of declines that this socket keeps, so that a repeat changes nothing.
DECLINES_KEPT = 512
# How often `serve` looks whether it was told to stop.
POLL_SECONDS = 0.5

WORKING_BODY = "On it."
MAX_WORKING = 200
MAX_TOKEN = 512
FEED_KEYS = ("acked_through", "unread", "items", "triggers", "more", "notes")
MAX_NOTE = 400
# The numbers in `person_new` of one answer.
MAX_PERSON_NEW = 20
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
    # One row for each handle that a member has or had here. A member without a row that is current has its default. A
    # NULL in `reserved_until` is an old handle that the owner freed. Each write makes a new row, so the row numbers say
    # who had a handle last, whatever the clock did.
    """CREATE TABLE IF NOT EXISTS room_handles (
        handle TEXT NOT NULL,
        member_id TEXT NOT NULL,
        since REAL NOT NULL,
        "current" INTEGER NOT NULL,
        reserved_until REAL,
        automatic INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (handle, member_id))""",
    'CREATE UNIQUE INDEX IF NOT EXISTS room_handles_of_one ON room_handles (handle) WHERE "current" = 1',
    'CREATE UNIQUE INDEX IF NOT EXISTS room_handles_one_each ON room_handles (member_id) WHERE "current" = 1',
    "INSERT OR IGNORE INTO schema_versions (module, version) VALUES ('members', 1)",
)


# Names for the operator's routes and the snapshot.
set_handle = Handles.set
free_handle = Handles.free
set_in_room = Removal.set
removed = Removal.describe
set_profile = Profiles.set
has_name = Profiles.has_name
set_icon = Profiles.set_icon
icons = Profiles.icons


class Connection:
    """One accepted connection: what the kernel says of the caller, and the two fields of its request that the
    identity needs. `token` and `verb` stay None until the request line was read."""

    def __init__(self, channel, room, known=None, asking=(), taken=(), waiting=()):
        self.channel = channel
        self.room = room  # None on the socket of the site
        # Who can call here: the members of the room, or on the socket of the site every linked agent.
        self.known = Roster.of(room) if known is None else tuple(known)
        # The IDs of the known agents whose link asks to join. Each can ask for its own answer, also before it is allowed.
        self.asking = frozenset(asking)
        # The IDs of the known agents that get no further on the socket of the site: the handle belongs to another agent,
        # or the link asks and is not allowed.
        self.taken, self.waiting = frozenset(taken), frozenset(waiting)
        self.token = None
        self.verb = None
        self.member = None  # the field `member` of an `idle` note, and of no other request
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
            audit("member_auth", "peer_refused", **({} if self.room is None else {"room_id": self.room.id}))
        return Refusal(403, "member_auth_refused")


class Identity:
    """The three steps of the design, section 4.3."""

    WALK_STEPS = 32

    @staticmethod
    def candidates(connection):
        """Step 1: the known members that the caller's account owns, each with its owner process. It needs nothing of the
        request, so it runs before a byte is read."""
        if any(type(value) is not int or value <= 0 for value in (connection.pid, connection.uid)):
            return []
        found = []
        for member in connection.known:
            uid, process = Roster.owner(member, member.member_id in connection.asking)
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
        if isinstance(connection.verb, str) and connection.verb == "powers":
            # The helper of the agent asks, and it is no child of the session. So the token alone names the agent, among
            # those of the caller's account whose link asks. A link that never asked has no answer: its caller is nobody.
            matches = [pair for pair in matches if pair[0].member_id in connection.asking]
        elif isinstance(connection.verb, str) and connection.verb == "idle":
            # The note comes from the owner's wake endpoint, which is no child of the session. So it can name its agent, one
            # of this account and token, and it can do no more than ask for a look.
            if connection.member is not None:
                matches = [pair for pair in matches if pair[0].member_id == connection.member]
        else:
            # Step 3 for every match: agents of one account share one token, and only the walk tells them apart. One with no
            # pinned process has nothing to walk to, so it counts only when the token names nobody else.
            alone = len(matches) == 1
            matches = [(member, process) for member, process in matches
                       if (alone if process is None else cls.descends(connection.pid, connection.uid, process))]
        if len(matches) != 1:
            raise connection.refuse()
        member = matches[0][0]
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
        "idle": ((), ("member",)),
    }
    # The verbs that find their room among several, on the socket of the site only. Every other one needs its name then.
    ROOMLESS = ("read", "idle")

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
        if room is None:
            # The links are those of the room, which is not known yet. `SiteListener.for_room` asks again.
            return cls.matches(cls.REF_ID, ref["id"])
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
        return "member" not in fields or isinstance(fields["member"], str)

    @classmethod
    def names_room(cls, fields, room):
        """The request is for this room. With `room` None, on the socket of the site: it names a room or none, and
        `SiteListener.for_room` finds the one that is meant."""
        if room is not None:
            return isinstance(fields.get("room"), str) and fields["room"] == room.id
        return "room" not in fields or isinstance(fields["room"], str)

    @classmethod
    def check(cls, fields, room):
        """The verb of a well-formed request for this room; `room` None is the socket of the site."""
        verb = fields.get("verb")
        well_formed = (cls.identifier(fields) is not None and isinstance(verb, str) and verb in cls.FIELDS
                       and cls.names_room(fields, room))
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
        connection = listener.connection(self.request)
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

    serving = {}  # room ID -> Listener, while `serve` runs; the socket of the site has the key SITE
    SITE = None
    guard = threading.Lock()

    def __init__(self, room):
        self.room = room
        self.key = room.id
        self.path = room.member_socket
        self.server = None
        self.slots = threading.BoundedSemaphore(CONNECTIONS)
        self.lock = threading.Lock()
        self.declined = {}  # (room ID, member ID, trigger ID) -> the first answer of its decline
        self.transfers = set()  # the members that an image is on its way to

    # The socket.

    @staticmethod
    def check_folder(folder):
        info = os.stat(folder)
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH)):
            raise ValueError("The member socket needs a folder of this account that no other account can write")

    def connection(self, channel):
        return Connection(channel, self.room)

    def run(self):
        path = Path(self.path)
        self.check_folder(path.parent)
        # A path that is in use is an error of the bind, before anything here could remove another socket.
        with unix_server(path, Handler) as server:
            try:
                with self.guard:
                    if self.key in self.serving:
                        raise RuntimeError("This member socket is served already")
                    server.listener = self
                    # Each connection gets a thread of its own, inside the limit.
                    server.process_request = self.process
                    self.server = server
                    self.serving[self.key] = self
                try:
                    server.serve_forever(poll_interval=POLL_SECONDS)
                finally:
                    with self.guard:
                        self.serving.pop(self.key, None)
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
        fields = {} if self.room is None else {"room_id": self.room.id}
        if member_id is not None:
            fields["member_id"] = member_id
        if correlation_id is not None:
            fields["correlation_id"] = correlation_id
        audit(action, result, **fields)

    def answer(self, connection):
        """The answer of one connection, as an object. Every audit record is written before it is returned."""
        request_id, member_id, action = None, None, "member_request"
        room = self  # the listener for the one room of this request
        try:
            # Step 1 of the identity, before a byte of the request is read.
            if not Identity.candidates(connection):
                raise connection.refuse()
            fields = self.read_line(connection.channel)
            if fields is not None:
                connection.token, connection.verb = fields.get("token"), fields.get("verb")
                connection.member = fields.get("member")
            caller = principal(connection)
            member_id = caller.member_id
            # Only now is the request read for what it asks.
            request_id = Request.identifier(fields)
            if isinstance(connection.verb, str) and connection.verb == "powers":
                # It opens no room and holds up no post. It changes nothing and has no place in `Request.FIELDS`.
                action = "member_powers"
                return {"id": request_id, "ok": True, **self.powers(caller, fields, request_id)}
            verb = Request.check(fields, self.room)
            action = f"member_{verb}"
            gates = pipeline.real_gates()
            room = self.for_room(gates, connection, caller, verb, fields)
            room.charge(gates, member_id, verb)
            result, correlation_id = getattr(room, verb)(gates, caller, fields)
            # The transfer of an image is for the handler and no field of the answer.
            connection.transfer = result.pop("transfer", None)
        except Refusal as refusal:
            if not connection.refused:
                room.record(action, refusal.error, member_id, request_id)
            return refusal_answer(request_id, refusal)
        except Exception:
            # A verb that cannot run says no. Nothing of the failure goes to the caller.
            room.record(action, "error", member_id, request_id)
            return refusal_answer(request_id, Refusal(503, "policy_unavailable"))
        if verb in WRITES:
            room.record(action, "accepted", member_id, correlation_id)
        return {"id": request_id, "ok": True, **result}

    @staticmethod
    def powers(caller, fields, request_id):
        """What the person at the page answered to the agent that asks (design first-install.md, section 4): the state and
        the two powers, which are true only for `allowed`. Nothing else is in it: no handle, no name and no other agent.
        It reads, and never changes a state. While the answers cannot be read it is a refusal, which means no."""
        from . import agents
        if request_id is None or set(fields) - Request.BASE or not isinstance(fields.get("room", ""), str):
            raise Refusal(422, "invalid_message")
        seen = agents.look()
        tap = None if seen is None else seen.taps.get(caller.member_id)
        if tap is None or tap.asks is None:
            # Its link went away or changed between the two looks.
            raise Refusal(403, "member_not_active")
        if seen.trouble is not None:
            raise Refusal(503, "agents_off")
        return {"answer": tap.state, "write": tap.write, "wake": tap.wake}

    def for_room(self, gates, connection, caller, verb, fields):
        """The listener that does the work of one request: this one, which has one room."""
        return self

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
            # The budget answers the ask that was made. Of the asks the feed makes, the operator's is "mention" and
            # an agent's are "handoff" and "external": the handoff budget answers when every ask is an agent's or
            # when there is no ask at all, and the mention budget when the list holds the operator's. The post
            # counts the same two kinds (`policy.Budget.kind` reads the trigger's source, `None` for no trigger).
            asks = {item.get("ask") for item in feed["triggers"] if isinstance(item, dict)}
            decision = gates.policy.reply_allowed(
                tx, caller.member_id, "handoff" if asks <= {"handoff", "external"} else "mention")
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
                      "you": {"id": member.member_id, "handle": Handles(tx).present[member.member_id]},
                      "acked_through": feed["acked_through"], "unread": feed["unread"],
                      "policy": {"preset": preset, "may_reply": allowed, "reason": reason, "earliest": earliest},
                      "items": feed["items"], "triggers": feed["triggers"], "more": feed["more"],
                      "notes": feed["notes"], **self.person_new(tx, member.member_id)}
            self.count_read(gates, tx, answer)
            return answer, None

    @staticmethod
    def person_new(tx, member_id):
        """The field `person_new` of an answer: the numbers of the person's messages that this member has not acknowledged
        and that opened no ask for it, the oldest first. Without such a message there is no field, as from an older room.

        A message that joined an open ask (the preset "Scheduled") is part of that ask: it lies between the message that
        opened the ask and `asked_seq`, the last one that joined. A message of a turn (`in_order.py`) is not new to a member
        that it asks later: the line of this field would tell it to begin before its turn."""
        rows = tx.execute(
            "SELECT m.seq, m.sender_id FROM deliveries AS d JOIN messages AS m ON m.seq = d.seq"
            " WHERE d.member_id = :member AND d.state IN ('staged', 'fetched') AND m.sender_role = 'operator'"
            " AND NOT (d.mentioned = 1 AND EXISTS (SELECT 1 FROM reply_triggers AS t WHERE (t.member_id = :member"
            " AND m.seq BETWEEN t.trigger_seq AND COALESCE(t.asked_seq, t.trigger_seq))"
            " OR (t.root_seq = m.seq AND t.source = 'mention' AND t.\"round\" > 0)))"
            " ORDER BY m.seq", {"member": member_id})
        # This list can name messages beyond the current page. Only this site's operator can appear in it.
        local = (row["seq"] for row in rows if not pipeline.outside_id(tx.room, row["sender_id"]))
        found = list(islice(local, MAX_PERSON_NEW))
        return {"person_new": found} if found else {}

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
        try:
            with gates.store.transaction(self.room.id) as tx:
                new = self.person_new(tx, caller.member_id)
        except Exception:
            # The note is stored, so the answer is a yes. Only the hint is missing.
            new = {}
        return {"seq": stored.seq, "msg_id": stored.msg_id, **new}, stored.msg_id

    def decline(self, gates, caller, fields):
        trigger = fields["trigger"]
        key = (self.room.id, caller.member_id, trigger)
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


class RoomNeeded(Refusal):
    """The agent is in several rooms and named none. The answer holds its own rooms and says nothing of any other."""

    def __init__(self, rooms):
        super().__init__(409, "room_needed")
        self.rooms = [{"id": room.id, "label": room.label} for room in rooms]


class Waiting:
    """What waits for one agent in one room, read in one transaction."""

    def __init__(self, tx, member_id):
        ask = tx.execute("SELECT COUNT(*), MIN(opened_at) FROM reply_triggers WHERE member_id = ? AND state = 'open'",
                         (member_id,)).fetchone()
        self.asks, self.asked_at = ask[0], ask[1]
        self.unread_at = tx.execute(
            "SELECT MIN(m.created_at) FROM deliveries AS d JOIN messages AS m ON m.seq = d.seq"
            " WHERE d.member_id = ? AND d.state IN ('staged', 'fetched')", (member_id,)).fetchone()[0]


class SiteListener(Listener):
    """The one member socket of the site, for every room but the direct ones.

    The caller is found first, among all linked agents, and then its room. A room that is unknown, deleted or without this
    agent gives one and the same refusal: the rooms of the agent are read for each request, whatever it names, so neither
    the answer, nor the audit record, nor the work tells that another room exists.
    """

    def __init__(self, path):
        self.room = None
        self.key = self.SITE
        self.path = path
        self.server = None
        self.slots = threading.BoundedSemaphore(SITE_CONNECTIONS)
        self.lock = threading.Lock()
        self.declined = {}
        self.transfers = set()
        self.others = ()
        self.uncounted = {}  # (member ID, is it a note) -> the times of its requests that no room has counted
        self.held = None  # on the listener of one request: its time in `uncounted`

    def connection(self, channel):
        from . import agents
        linked = agents.linked()
        # An agent whose handle is taken is known, so that it can be told. It gets no further.
        taken = {member_id: member for member_id, member in agents.taken().items() if member_id not in linked}
        # An agent that asks to join is known too, whatever the answer is: it can ask for that answer. Until it is
        # allowed it is in no room, and every other verb says so.
        asking = agents.asking()
        waiting = [member_id for member_id in asking if member_id not in linked]
        known = {**asking, **taken, **linked}
        return Connection(channel, None, known.values(), asking, taken, waiting)

    @staticmethod
    def rooms_of(gates, member_id):
        """The open rooms that the agent is in now, as `(room, Waiting)`. One that cannot be read is not among them."""
        from . import catalog
        found = []
        for room in catalog.open_rooms(Site.settings):
            if room.form == "direct" or all(member.member_id != member_id for member in room.members):
                continue
            try:
                with gates.store.transaction(room.id) as tx:
                    gates.triggers.expire(tx)
                    if any(member.member_id == member_id for member in gates.members.roster(tx)):
                        found.append((tx.room, Waiting(tx, member_id)))
            except Refusal:
                continue
        return found

    @staticmethod
    def longest(rooms):
        """The room of the oldest open ask, else the one of the oldest unread message, else the first one."""
        for time_of in (lambda waiting: waiting.asked_at, lambda waiting: waiting.unread_at):
            known = [(time_of(waiting), place) for place, (_, waiting) in enumerate(rooms) if time_of(waiting) is not None]
            if known:
                return rooms[min(known)[1]][0]
        return rooms[0][0]

    def bound(self, room, others=()):
        """This listener for one request in one room. The limits of connections and transfers, the kept declines
        and the count in memory stay the shared ones."""
        listener = copy.copy(self)
        listener.room, listener.others = room, others
        return listener

    def hold(self, member_id, verb):
        """Count one request in memory before room selection, and return its time.
        `charge` removes the entry once the room has counted the request."""
        key = (member_id, verb == "note")
        with self.lock:
            now = MONOTONIC()
            times = self.uncounted[key] = [at for at in self.uncounted.get(key, ()) if at > now - REQUEST_WINDOW]
            if len(times) >= REQUEST_LIMIT:
                raise Refusal(429, "rate_limited", max(1, math.ceil(times[0] + REQUEST_WINDOW - now)))
            times.append(now)
        return now

    def charge(self, gates, member_id, verb):
        super().charge(gates, member_id, verb)
        with self.lock:
            times = self.uncounted[member_id, verb == "note"]
            # A request that took longer than the window is out already.
            if self.held in times:
                times.remove(self.held)

    def for_room(self, gates, connection, caller, verb, fields):
        held = self.hold(caller.member_id, verb)
        if caller.member_id in connection.taken:
            raise Refusal(409, "handle_taken")
        rooms = self.rooms_of(gates, caller.member_id)
        if caller.member_id in connection.waiting:
            # Not allowed, or not any more: as an agent in no room, also where it still has its place. Its rooms were
            # read all the same, so the work says nothing either.
            raise Refusal(403, "member_not_active")
        if "room" in fields:
            chosen = next((room for room, _ in rooms if room.id == fields["room"]), None)
        elif len(rooms) > 1 and verb not in Request.ROOMLESS:
            raise RoomNeeded([room for room, _ in rooms])
        else:
            chosen = self.longest(rooms) if rooms else None
        if chosen is None:
            raise Refusal(403, "member_not_active")
        if getattr(Request, verb)(fields, chosen) is not True:
            # What a field may hold can depend on the room: the kinds of its references.
            raise Refusal(422, "invalid_message")
        # An `idle` note that names no room goes to all of them.
        others = [(room, waiting) for room, waiting in rooms if room.id != chosen.id]
        listener = self.bound(chosen, others)
        listener.held = held
        return listener

    def read(self, gates, caller, fields):
        answer, correlation_id = super().read(gates, caller, fields)
        waiting = [{"id": room.id, "label": room.label, "count": waiting.asks} for room, waiting in self.others if waiting.asks]
        return {**answer, "waiting": waiting}, correlation_id

    def idle(self, gates, caller, fields):
        answer = super().idle(gates, caller, fields)
        if "room" not in fields:
            for room, _ in self.others:
                gates.wake.nudge(room.id, caller.member_id)
        return answer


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
    or its pinned owner process has ended. In a room with an exchange the partner must also have confirmed the member at
    its current revision; after a cut that no longer counts. An outside member is never active here."""
    return Roster.local_active(tx, member_id)


def roster(tx):
    """The local records still in the room and the confirmed outside agents, as a tuple."""
    return Roster.records(tx)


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
            "retry_after": refusal.retry_after, **({"rooms": refusal.rooms} if isinstance(refusal, RoomNeeded) else {})}
