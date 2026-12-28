"""The identity of a caller and the verb table, moved out of `members.py` as they stand (room design, sections 4.2
and 4.3). `members.py` re-exports every name of this file, so every caller still imports them from there.

The rule of the security model ("Room members") holds here as it holds in `members.py`: who the caller is comes from
the socket and never from the request: the kernel names the account and the process (`SO_PEERCRED`), the token
narrows the account to one member, and the walk up the process tree narrows it to the member's own session. A caller
that fails any of the three gets `403 member_auth_refused` and one audit record, and nothing else.
"""

import hashlib
import hmac
import re

from .. import terminal_owner
from ..messages import MAX_MESSAGE
from .pipeline import Principal, Refusal
from .roster import Roster


MAX_WORKING = 200
MAX_TOKEN = 512
MAX_NOTE = 400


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


