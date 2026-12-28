"""The reply policy: the preset, the active window, the reply caps, the handoff number, the values and the pause
of one member, and the policy revision.

The rules are those of the room design, section 7, with the interface of its section 4.7. Every function runs in
the open transaction of its caller. The helpers are methods, because every function of a room module is part of
its interface.

**What a check does when it cannot read its state.** It says no: a gate refuses with `503 policy_unavailable`,
`allows_wake` and `reply_allowed` deny with that word, and `allows_handoff` is 0. A stored value that is outside
its limits counts as unreadable, so a row that was changed by hand cannot lift a ceiling.

**The table.** `room_policy(member_id, key, value)` holds one row for each value that differs from its default.
The room's own rows have the member ID `""`; the values of one member have its ID, and the member's own value
wins over the room's, inside the same ceiling. The row `revision` of the room counts the applied changes. The
rows whose key starts with `last_reply:` are not settings: each holds the time of a member's newest reply of one
kind, or of the newest message that the room took from one outside member (the kind `inbound`), which a gap is
measured from.

**The two kinds of reply.** A reply to a trigger that an operator message opened (`mention`) is a reply to
the operator. Every other reply is a handoff reply, also when its trigger cannot be read, which is the
stricter reading; so a reply to an `external` trigger, which an outside message opened (design, section 3.8),
is a handoff reply. The gap and the two hourly numbers count handoff replies. A reply to the operator is limited
only when the site sets a gap or a number for it.

**The outside member.** A message that the partner sends arrives under the member ID `out.<crossing ID>`
(design, section 3.9). `inbound_allowed` answers what the room allows for one of them: the pause and the window,
the member's own row read first as everywhere here, and the member's own `inbound_gap`. The two numbers of one
outside member are `inbound_per_hour` and `inbound_gap` under its member ID; the reply controls show none of
them, and `None` takes the border's number for the first and no gap for the second. Nothing there is charged:
`border` charges the hourly number with `rate.charge` when it stores the message, and `mark_inbound` records the
time that the gap of the next message is measured from, which section 3.9 counts in the time it was sent.

**The settings**, as `SECTION` takes them. `SECTION.describe(tx)`, `SECTION.preview(tx, change)` and
`SECTION.apply(tx, change, revision)` are the settings interface of the architecture, section 4.2. A change is
`{"room": {key: value}, "members": {member_id: {key: value}}}`; `None` takes a value back to its default, and for
a member to the room's value. A wrong key or value is `422 invalid_setting`, a revision that is not the current
one is `409 stale_revision`.

| Key | For the room | For one member |
|---|---|---|
| `preset` | `mentions` (default), `scheduled`, `paused` | |
| `paused` | | `true` pauses this member |
| `window` | `null`, or `{"days": [0 to 6, Monday is 0], "start": "HH:MM", "end": "HH:MM", "zone": IANA name}` | the same form; the member is active only where both windows are open |
| `handoff_gap` | 10 to 3,600 seconds, default 60 | the same limits |
| `handoff_replies_per_hour` | 1 to 60 for each member, default 6 | the same limits |
| `room_handoff_replies_per_hour` | 1 to 120, default 20 | |
| `operator_gap` | `null` (default), or 1 to 3,600 seconds | the same |
| `operator_replies_per_hour` | `null` (default), or 1 to 3,600 | the same |
| `handoffs` | 0 (default) to 5 for each operator message | |
| `reply_wait` | 60 to 900 seconds, default 180 | |
| `working_life` | 3,600 to 43,200 seconds, default 14,400 | |
| `in_order` | `true` asks the members of one message one after another; default `false` | |
| `order` | `null` (the order of the room), or a list of member IDs for `@everyone` | |
| `without_name` | `wait` (default), or `wake_everybody`: a message of a person that names nobody asks every member | |
| `auto_wakes_per_hour` | | `null`, or 1 to 336 |
| `inbound_per_hour`, `inbound_gap` | | the two numbers of an outside member (section 3.9): `null`, or 1 to 60 messages in an hour, and `null`, or a gap of 1 second to a day; the design gives the gap no ceiling of its own |

An `end` that is not later than its `start` is on the next day, so `00:00` to `00:00` is the whole day.

What this module reads and calls outside its own table:

- `triggers.cancel`, when a change pauses the room (`{"all": True}`, reason `paused`) or one member
  (`{"member": id}`, reason `member_paused`). The end of a pause calls nothing, so it releases nothing.
- `rate.charge` and `rate.retry_after`, for the hourly numbers. A charge is part of the post's transaction, so a
  refused reply costs nothing.
- `members.roster`, for the members that a change may name and for the kind of a member.
- `exchange.records`, for the two names of the numbers of one outside member. It holds names and numbers only
  and loads nothing else, so a site with local rooms only reads no module of that family that is not built.
- `reply_triggers` (the source and the opening time of a trigger; a table that does not exist yet counts as
  empty) and the file of `wake_ledger` (the automatic wakes of one member in the last hour). Section 4.7 has no
  call for either.
"""

import json
import math
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from importlib import import_module
from zoneinfo import ZoneInfo

from ..exchange import records
from ..site_config import MAX_SESSION_ID, valid_time_zone
from .pipeline import Decision, Refusal


HOUR = 3600

# The member ID of the room's own rows. No member has an empty ID.
ROOM = ""
# The key prefix of the rows that hold the time of a member's newest reply of one kind.
LAST_REPLY = "last_reply:"

PRESETS = ("mentions", "scheduled", "paused")

# Each setting: its form, its limits and its default (design, section 7). The server holds the ceilings: no gap
# between handoff replies shorter than 10 seconds, 60 handoff replies of one member and 120 of the room in an
# hour. A limit for replies to the operator has no ceiling to stay under: it is off by default, and any number
# makes the room stricter. The upper ends that are not ceilings of the design (3,600) are the longest window
# that `rate.py` keeps a charge for.
ROOM_KEYS = {
    "preset": ("word", PRESETS, "mentions"),
    "window": ("window", None, None),
    "handoff_gap": ("whole", (10, HOUR), 60),
    "handoff_replies_per_hour": ("whole", (1, 60), 6),
    "room_handoff_replies_per_hour": ("whole", (1, 120), 20),
    "operator_gap": ("whole", (1, HOUR), None),
    "operator_replies_per_hour": ("whole", (1, HOUR), None),
    "handoffs": ("whole", (0, 5), 0),
    "reply_wait": ("whole", (60, 900), 180),
    "working_life": ("whole", (1 * HOUR, 12 * HOUR), 4 * HOUR),
    "in_order": ("flag", None, False),
    # An ID that is not in the room is skipped, so a member can leave and come back without a change here.
    "order": ("members", 64, None),
    # What a message of a person that names nobody does (`fanout.Audience`).
    "without_name": ("word", ("wait", "wake_everybody"), "wait"),
}
MEMBER_KEYS = {
    "paused": ("flag", None, False),
    "window": ROOM_KEYS["window"],
    "handoff_gap": ROOM_KEYS["handoff_gap"][:2] + (None,),
    "handoff_replies_per_hour": ROOM_KEYS["handoff_replies_per_hour"][:2] + (None,),
    "operator_gap": ROOM_KEYS["operator_gap"],
    "operator_replies_per_hour": ROOM_KEYS["operator_replies_per_hour"],
    # The same limits as a number of the owner's stamp file (`wake_stamp.Limits`).
    "auto_wakes_per_hour": ("whole", (1, 336), None),
}

# The two numbers of one outside member (design, section 3.9), under its member ID like the values above: its
# own messages in an hour, then the time between two of them. `None` takes the border's number for the first
# (the default of `records.BORDER["member_per_hour"]`, which `border` charges with) and no gap for the second,
# and the reply controls show neither of them: `Settings.shown` names the keys of `MEMBER_KEYS` alone.
INBOUND_PER_HOUR, INBOUND_GAP = records.INBOUND_POLICY
# The number in an hour is held under the border's ceiling. The design gives the gap no ceiling of its own
# ("any"), and nothing here is charged, so no window of `rate.py` bounds it: a day is the bound this module
# holds, so that one row never holds a member for longer, and the floor is one second, because `None` is the
# word for no gap.
INBOUND_KEYS = {INBOUND_PER_HOUR: ("whole", (1, records.BORDER["member_per_hour"].ceiling), None),
                INBOUND_GAP: ("whole", (1, 24 * HOUR), None)}
# Every key that a member may hold: the reply controls, and the two numbers of an outside member.
MEMBER_ANY = {**MEMBER_KEYS, **INBOUND_KEYS}
# The kind of the `last_reply:` row that holds the time of the newest message that this room took from one
# outside member: the gap above is measured from it.
INBOUND_REPLY = "inbound"

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS room_policy (
        member_id TEXT NOT NULL,
        key TEXT NOT NULL,
        value TEXT NOT NULL,
        PRIMARY KEY (member_id, key))""",
    "INSERT OR IGNORE INTO schema_versions (module, version) VALUES ('policy', 1)",
)


@dataclass(frozen=True)
class Applied:
    """What `SECTION.apply` did. `cancelled` holds the `(trigger_id, member_id)` pairs of the triggers that a pause
    in this change cancelled, and `runners` the IDs of the runner members among them: after the commit the
    settings route sends one `stop` to each (design, section 6.3)."""

    revision: int
    runners: tuple = ()
    cancelled: tuple = ()


class Room:
    """What the other modules say. Each is asked through its own call and looked up when it is needed, so no
    module has to load before this one."""

    # A handoff trigger that an operator mention joined is the operator's ask, as in `triggers.pending`.
    SOURCE = "CASE WHEN source = 'handoff' AND asked_seq IS NOT NULL THEN 'mention' ELSE source END AS source"

    @staticmethod
    def module(name):
        return import_module(f"{__package__}.{name}")

    @classmethod
    def roster(cls, tx):
        """Member ID -> its record."""
        return {member.member_id: member for member in cls.module("members").roster(tx)}

    @staticmethod
    def rows(tx, table, sql, params=()):
        """The rows of a query that needs `table`; none while the owner of the table is a stub."""
        known = tx.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)).fetchone()
        return tx.execute(sql, params).fetchall() if known else []

    @classmethod
    def trigger(cls, tx, trigger_id, member_id):
        """The source and the opening time of a trigger of this member, or None."""
        if not isinstance(trigger_id, str):
            return None
        found = cls.rows(tx, "reply_triggers", f"SELECT {cls.SOURCE}, opened_at FROM reply_triggers"
                         " WHERE trigger_id = ? AND member_id = ?", (trigger_id, member_id))
        return found[0] if found else None

    @classmethod
    def open_triggers(cls, tx, member_id):
        return cls.rows(tx, "reply_triggers", f"SELECT {cls.SOURCE}, opened_at FROM reply_triggers"
                        " WHERE member_id = ? AND state = 'open'", (member_id,))

    @classmethod
    def auto_wakes(cls, tx, member_id):
        """The times of the member's automatic wakes of the last hour, oldest first. They come from the ledger:
        `wake_state` holds only the newest attempt of a trigger, and none after a "no"."""
        ledger = cls.module("wake_ledger").LEDGER
        with ledger.locked():
            lines, late = ledger.current(tx.now)
            if late:
                ledger.write(lines)
        return sorted(line["at"] for line in lines if line["member"] == member_id
                      and line.get("cause") != "operator" and line["at"] > tx.now - HOUR)


class Check:
    """One value of a setting: its checked form, or `ValueError`. The same check runs for a change and for a
    stored row."""

    CLOCK = re.compile(r"([01][0-9]|2[0-3]):[0-5][0-9]")
    WINDOW_KEYS = {"days", "start", "end", "zone"}

    @classmethod
    def window(cls, value):
        if not isinstance(value, dict) or set(value) != cls.WINDOW_KEYS:
            raise ValueError("A window holds days, start, end and zone")
        days = value["days"]
        if (not isinstance(days, list) or not days or len(set(map(repr, days))) != len(days)
                or any(type(day) is not int or not 0 <= day <= 6 for day in days)):
            raise ValueError("The days of a window are numbers from 0 (Monday) to 6, each once")
        for key in ("start", "end"):
            if not isinstance(value[key], str) or not cls.CLOCK.fullmatch(value[key]):
                raise ValueError(f"The {key} of a window is a time such as 09:00")
        if not valid_time_zone(value["zone"]):
            raise ValueError("The zone of a window is an IANA name such as America/Chicago")
        return {"days": sorted(days), "start": value["start"], "end": value["end"], "zone": value["zone"]}

    @classmethod
    def value(cls, spec, value):
        form, limits, _ = spec
        if form == "window":
            return cls.window(value)
        if form == "word" and isinstance(value, str) and value in limits:
            return value
        if form == "flag" and type(value) is bool:
            return value
        if (form == "members" and isinstance(value, list) and len(value) <= limits
                and all(isinstance(member_id, str) and 0 < len(member_id) <= MAX_SESSION_ID for member_id in value)
                and len(set(value)) == len(value)):
            return value
        # Not `isinstance`: True is not a number of seconds.
        if form == "whole" and type(value) is int and limits[0] <= value <= limits[1]:
            return value
        raise ValueError(f"{value!r} is outside the limits of the setting")

    @staticmethod
    def time(value):
        # The comparison is false for NaN.
        if type(value) in (int, float) and 0 <= value < float("inf"):
            return float(value)
        raise ValueError(f"{value!r} is not a time")


class Window:
    """The active days and hours, in the zone that the window names.

    A window is a list of spans, one for each of its days: from the first instant at which the clock of the zone
    reads `start` on that date to the first instant at which it reads `end`. So on the night the clocks go back
    an hour that the clock shows twice is in the window once, and on the night they go forward a time that the
    clock never shows stands for the instant of the change. Idea only, no code taken: OpenClaw,
    `form-schedule.ts` (planned windows): use the room's zone and test both daylight-saving changes.
    """

    @staticmethod
    def zone(name):
        # UTC needs no time zone data (`site_config.valid_time_zone`).
        return timezone.utc if name == "UTC" else ZoneInfo(name)

    @staticmethod
    def minutes(text):
        return int(text[:2]) * 60 + int(text[3:])

    @staticmethod
    def instant(zone, day, minutes):
        """The first instant at which the clock of the zone reads this many minutes after midnight of `day`."""
        wall = datetime(day.year, day.month, day.day) + timedelta(minutes=minutes)
        # `fold` 0 is the first of two instants with the same reading.
        first = int(wall.replace(tzinfo=zone).timestamp())
        if datetime.fromtimestamp(first, zone).replace(tzinfo=None) == wall:
            return first
        # The clock never reads this time: it jumped over it. The two readings of the date lie on the two sides
        # of the change, so the instant of the change is found between them.
        low, high = sorted((first, int(wall.replace(tzinfo=zone, fold=1).timestamp())))
        after = datetime.fromtimestamp(high, zone).utcoffset()
        while high - low > 1:
            middle = (low + high) // 2
            if datetime.fromtimestamp(middle, zone).utcoffset() == after:
                high = middle
            else:
                low = middle
        return high

    @classmethod
    def spans(cls, window, now):
        """The spans of the window from the day before `now` to eight days after it, as `(start, end)`."""
        zone = cls.zone(window["zone"])
        today = datetime.fromtimestamp(now, zone).date()
        start, end = cls.minutes(window["start"]), cls.minutes(window["end"])
        if end <= start:
            end += 24 * 60
        found = []
        for offset in range(-1, 9):
            day = today + timedelta(days=offset)
            if day.weekday() in window["days"]:
                found.append((cls.instant(zone, day, start), cls.instant(zone, day, end)))
        return found

    @classmethod
    def open(cls, window, now):
        return any(start <= now < end for start, end in cls.spans(window, now))

    @classmethod
    def opens(cls, window, now):
        """The next instant after `now` at which the window opens, or None."""
        return min((start for start, end in cls.spans(window, now) if start > now and end > start), default=None)

    @classmethod
    def wait(cls, windows, now):
        """Seconds until every one of these windows is open: 0 when they are open now, None when no such time is
        found in the days ahead."""
        moment = now
        for _ in range(64):
            closed = [window for window in windows if not cls.open(window, moment)]
            if not closed:
                return moment - now
            moment = cls.opens(closed[0], moment)
            if moment is None:
                return None
        return None


class Rules:
    """The stored values of one room, read once for one call."""

    def __init__(self, tx):
        self.tx, self.now = tx, tx.now
        self.revision = 0
        self.room = {key: spec[2] for key, spec in ROOM_KEYS.items()}
        self.members = {}  # member ID -> its own values
        self.inbound = {}  # member ID -> its own numbers as an outside member
        self.replied = {}  # (member ID, kind of reply) -> the time of the newest one
        for row in tx.execute("SELECT member_id, key, value FROM room_policy").fetchall():
            member_id, key, value = row["member_id"], row["key"], json.loads(row["value"])
            if key.startswith(LAST_REPLY):
                self.replied[(member_id, key.removeprefix(LAST_REPLY))] = Check.time(value)
            elif member_id != ROOM:
                spec = MEMBER_KEYS.get(key) or INBOUND_KEYS.get(key)
                if spec is None:
                    raise KeyError(key)
                held = self.inbound if key in INBOUND_KEYS else self.members
                held.setdefault(member_id, {})[key] = Check.value(spec, value)
            elif key == "revision":
                if type(value) is not int or value < 0:
                    raise ValueError("The revision is not a count")
                self.revision = value
            else:
                self.room[key] = Check.value(ROOM_KEYS[key], value)

    @classmethod
    def read(cls, tx):
        """The rules, or `503 policy_unavailable` when the table or one of its values cannot be used."""
        try:
            return cls(tx)
        except Refusal:
            raise
        except Exception as error:
            raise Refusal(503, "policy_unavailable") from error

    def own(self, member_id, key):
        return self.members.get(member_id, {}).get(key)

    def own_inbound(self, member_id):
        """The member's own numbers as an outside member, empty while none is stored."""
        return self.inbound.get(member_id, {})

    def value(self, member_id, key):
        """The member's own value first, the room's second."""
        own = self.own(member_id, key)
        return self.room[key] if own is None else own

    def paused(self, member_id):
        """The word of the pause that holds for this member, or None. The member's own pause is read first."""
        if self.own(member_id, "paused") is True:
            return "member_paused"
        return "room_paused" if self.room["preset"] == "paused" else None

    def window_wait(self, member_id):
        """Seconds until the member is inside the room's window and its own: 0 inside both, None when no time
        is found."""
        windows = [window for window in (self.room["window"], self.own(member_id, "window")) if window]
        return Window.wait(windows, self.now) if windows else 0

    def last_reply(self, member_id, kind):
        """The time of the member's newest reply of this kind, or None. A time that is later than the clock is
        written back as the clock's time in this read, and ages from there."""
        last = self.replied.get((member_id, kind))
        if last is not None and last > self.now:
            last = self.replied[(member_id, kind)] = self.now
            # `keep` where the transaction has it: the correction then holds when a refused post rolls back.
            getattr(self.tx, "keep", self.tx.execute)(
                "UPDATE room_policy SET value = ? WHERE member_id = ? AND key = ? AND CAST(value AS REAL) > ?",
                (json.dumps(float(self.now)), member_id, LAST_REPLY + kind, self.now))
        return last

    def mark_reply(self, member_id, kind, at=None):
        """The time of the newest reply of this kind, or of the newest message of an outside member. `at` is the
        time it happened, which section 3.9 counts a backlog in; the room's clock is the time when the caller
        gives none."""
        self.tx.execute("INSERT OR REPLACE INTO room_policy (member_id, key, value) VALUES (?, ?, ?)",
                        (member_id, LAST_REPLY + kind,
                         json.dumps(Check.time(self.now if at is None else at))))

    def describe(self):
        """The key `policy` of the stream snapshot (design, section 4.7, the fixture). The operator's own post
        passes no gate of this module, so `may_send` is true in every preset: a paused room stores the message
        and asks nobody. `active` is the room's own window at this read, as `gate_window` reads it."""
        room = self.room
        try:
            active = room["window"] is None or Window.open(room["window"], self.now)
        except Exception as error:
            # A window the clock cannot read counts as unreadable, as in `gate_window`.
            raise Refusal(503, "policy_unavailable") from error
        return {"revision": self.revision, "preset": room["preset"], "paused": room["preset"] == "paused",
                "active": active, "window": room["window"], "handoffs": room["handoffs"],
                "reply_wait": room["reply_wait"], "working_life": room["working_life"], "in_order": room["in_order"],
                "order": room["order"], "without_name": room["without_name"], "may_send": True, "send_reason": None}


class Budget:
    """The gap and the hourly numbers of one member's replies of one kind."""

    OPERATOR_SOURCE = "mention"

    @classmethod
    def kind(cls, source):
        """`operator` for a trigger that an operator message opened. Everything else, an unknown source and
        `external` (design, section 3.8) included, is `handoff`, which is the kind that the limits count."""
        return "operator" if source == cls.OPERATOR_SOURCE else "handoff"

    @staticmethod
    def buckets(rules, member_id, kind):
        """The hourly counters that a reply of this kind is charged to, as `(bucket, limit)`."""
        found = []
        per_hour = rules.value(member_id, f"{kind}_replies_per_hour")
        if per_hour is not None:
            found.append((f"reply_{kind}:{member_id}", per_hour))
        if kind == "handoff":
            found.append(("room_reply_handoff", rules.room["room_handoff_replies_per_hour"]))
        return found

    @staticmethod
    def gap_wait(rules, member_id, kind, opened):
        """Seconds until the gap since the member's newest reply of this kind is over. `opened` holds the opening
        times of the triggers that the reply may answer: the gap does not hold for a trigger that was already
        open when that newest reply was stored, because one wake covered both."""
        gap, last = rules.value(member_id, f"{kind}_gap"), rules.last_reply(member_id, kind)
        if gap is None or last is None:
            return 0
        if any(type(at) in (int, float) and at < last for at in opened):
            return 0
        return max(0, last + gap - rules.now)

    @staticmethod
    def inbound_wait(rules, member_id):
        """Seconds until the gap since the newest message that this room took from one outside member is over,
        and 0 while the member has no gap of its own or no message was stored."""
        gap, last = rules.own_inbound(member_id).get(INBOUND_GAP), rules.last_reply(member_id, INBOUND_REPLY)
        if gap is None or last is None:
            return 0
        return max(0, last + gap - rules.now)

    @classmethod
    def charge(cls, tx, rules, ctx):
        """Count the reply of `ctx`, whose trigger is already used; `429 reply_rate_limited` with the wait when a
        limit is full. The refusal rolls the post back, and its charges and the use of the trigger with it."""
        member_id = ctx.sender.member_id
        trigger = Room.trigger(tx, ctx.trigger_id, member_id)
        kind = cls.kind(None if trigger is None else trigger["source"])
        wait = cls.gap_wait(rules, member_id, kind, [] if trigger is None else [trigger["opened_at"]])
        rate = Room.module("rate")
        for bucket, limit in cls.buckets(rules, member_id, kind):
            if rate.charge(tx, bucket, ctx.client_msg_id, limit, HOUR) is not True:
                wait = max(wait, 1, rate.retry_after(tx, bucket, limit, HOUR))
        if wait > 0:
            raise Refusal(429, "reply_rate_limited", max(1, math.ceil(wait)))
        rules.mark_reply(member_id, kind)

    @classmethod
    def wait(cls, tx, rules, member_id, kind):
        """Seconds until a reply of this kind would pass `charge`; 0 when it would pass now. Nothing is charged."""
        opened = [row["opened_at"] for row in Room.open_triggers(tx, member_id)
                  if cls.kind(row["source"]) == kind]
        wait = cls.gap_wait(rules, member_id, kind, opened)
        rate = Room.module("rate")
        for bucket, limit in cls.buckets(rules, member_id, kind):
            wait = max(wait, rate.retry_after(tx, bucket, limit, HOUR))
        return wait


class Settings:
    """The reply controls and the values of one member, as the settings route reads and writes them."""

    @staticmethod
    def invalid(error=None):
        refusal = Refusal(422, "invalid_setting")
        refusal.__cause__ = error
        return refusal

    @staticmethod
    def one(keys, key, value):
        """One value of a change. The key is looked up first, so `None` takes back a setting and nothing else:
        not the revision, and not the time of a reply."""
        spec = keys[key]
        return None if value is None else Check.value(spec, value)

    @classmethod
    def checked(cls, tx, change):
        """The change with every value in its checked form: `(room, members)`. Anything that is not a known key
        with a value inside its limits, for the room or for a member of the roster, is `422 invalid_setting`."""
        if not isinstance(change, dict) or set(change) - {"room", "members"}:
            raise cls.invalid()
        room, members = change.get("room", {}), change.get("members", {})
        if not isinstance(room, dict) or not isinstance(members, dict) or not (room or members):
            raise cls.invalid()
        roster = Room.roster(tx)
        try:
            checked = {key: cls.one(ROOM_KEYS, key, value) for key, value in room.items()}
            own = {}
            for member_id, values in members.items():
                if member_id not in roster or not isinstance(values, dict) or not values:
                    raise ValueError(f"{member_id!r} is no member of the room, or its change is empty")
                own[member_id] = {key: cls.one(MEMBER_ANY, key, value) for key, value in values.items()}
        except (KeyError, TypeError, ValueError) as error:
            raise cls.invalid(error) from error
        return checked, own

    @staticmethod
    def merged(rules, room, members):
        """The values as they are after this change: `(room, members)`."""
        after = {key: ROOM_KEYS[key][2] if room.get(key) is None and key in room else room.get(key, value)
                 for key, value in rules.room.items()}
        own = {member_id: dict(values) for member_id, values in rules.members.items()}
        for member_id, values in members.items():
            mine = own.setdefault(member_id, {})
            for key, value in values.items():
                if value is None or value is False:
                    mine.pop(key, None)
                else:
                    mine[key] = value
        return after, own

    @staticmethod
    def shown(tx, revision, room, members):
        """The form of `describe`: every key of the room, and every key of every member of the roster, where
        `None` says that the room's value holds."""
        return {"revision": revision, "room": dict(room),
                "members": {member_id: {key: members.get(member_id, {}).get(key, spec[2])
                                        for key, spec in MEMBER_KEYS.items()} for member_id in Room.roster(tx)},
                "limits": {key: list(spec[1]) for key, spec in {**MEMBER_KEYS, **ROOM_KEYS}.items()
                           if spec[0] == "whole"}}

    @staticmethod
    def notes(rules, room, members):
        """What the change does, in the words of the page."""
        notes = []
        if room.get("preset") == "paused" and rules.room["preset"] != "paused":
            notes.append("Room paused: nobody is asked. Every open ask is cancelled, and the end of the pause"
                         " releases nothing.")
        rounds = room.get("handoffs")
        if rounds and rounds != rules.room["handoffs"]:
            notes.append(f"Agents may ask each other, at most {rounds} time{'' if rounds == 1 else 's'} for each"
                         " of your messages.")
        for member_id, values in members.items():
            if values.get("paused") is True and rules.own(member_id, "paused") is not True:
                notes.append(f"{member_id} is paused: its open asks are cancelled, and the end of its pause"
                             " releases nothing. The others go on.")
        return notes

    @classmethod
    def describe(cls, tx):
        rules = Rules.read(tx)
        return cls.shown(tx, rules.revision, rules.room, rules.members)

    @classmethod
    def preview(cls, tx, change):
        """The values as `apply` would leave them, with what the change does. Nothing is written and nothing is
        cancelled."""
        rules = Rules.read(tx)
        room, members = cls.checked(tx, change)
        shown = cls.shown(tx, rules.revision, *cls.merged(rules, room, members))
        return {**shown, "notes": cls.notes(rules, room, members)}

    @classmethod
    def apply(cls, tx, change, revision):
        """Write the change that was previewed on `revision`; return an `Applied`.

        A change that pauses the room cancels every open trigger, and one that pauses a member cancels that
        member's, in this transaction. The end of a pause cancels nothing and opens nothing.
        """
        rules = Rules.read(tx)
        # Not `==` alone: True is not the revision 1.
        if type(revision) is not int or revision != rules.revision:
            raise Refusal(409, "stale_revision")
        room, members = cls.checked(tx, change)
        for member_id, values in ((ROOM, room), *members.items()):
            for key, value in values.items():
                if value is None or value is False:
                    tx.execute("DELETE FROM room_policy WHERE member_id = ? AND key = ?", (member_id, key))
                else:
                    tx.execute("INSERT OR REPLACE INTO room_policy (member_id, key, value) VALUES (?, ?, ?)",
                               (member_id, key, json.dumps(value)))
        tx.execute("INSERT OR REPLACE INTO room_policy (member_id, key, value) VALUES (?, 'revision', ?)",
                   (ROOM, json.dumps(rules.revision + 1)))
        triggers = Room.module("triggers")
        cancelled = []
        if room.get("preset") == "paused":
            cancelled.extend(triggers.cancel(tx, {"all": True}, "paused"))
        for member_id, values in members.items():
            if values.get("paused") is True:
                cancelled.extend(triggers.cancel(tx, {"member": member_id}, "member_paused"))
        cancelled = tuple((trigger_id, member_id) for trigger_id, member_id in cancelled)
        roster = Room.roster(tx)
        runners = []
        for _, member_id in cancelled:
            member = roster.get(member_id)
            if member is not None and member.kind == "runner" and member_id not in runners:
                runners.append(member_id)
        return Applied(rules.revision + 1, tuple(runners), cancelled)


# The module's part of the room settings (architecture, section 4.2).
SECTION = Settings


def ensure_schema(tx):
    """Create this module's table."""
    for statement in SCHEMA:
        tx.execute(statement)


def healthy(tx):
    """The module can read its table, and every stored value is inside its limits."""
    try:
        Rules(tx)
    except Exception:
        return False
    return True


def gate_pause(tx, ctx):
    """Refuse the post of a paused member with `409 member_paused`, and any member post in a paused room with
    `409 room_paused`. The member's own row is read first."""
    paused = Rules.read(tx).paused(ctx.sender.member_id)
    if paused is not None:
        raise Refusal(409, paused)


def gate_window(tx, ctx):
    """Refuse a member post outside the room's window, or outside the member's own, with
    `409 outside_active_window`. `retry_after` holds the seconds until the window opens, when that is known."""
    rules = Rules.read(tx)
    try:
        wait = rules.window_wait(ctx.sender.member_id)
    except Exception as error:
        raise Refusal(503, "policy_unavailable") from error
    if wait != 0:
        raise Refusal(409, "outside_active_window", None if wait is None else max(1, math.ceil(wait)))


def gate_budget(tx, ctx):
    """Count the reply of `ctx` against the gap and the hourly numbers of its kind; refuse with
    `429 reply_rate_limited` and `retry_after` when one is full. The pipeline has used the trigger already, and
    the refusal rolls that use back, so the trigger stays open."""
    rules = Rules.read(tx)
    try:
        Budget.charge(tx, rules, ctx)
    except Refusal:
        raise
    except Exception as error:
        raise Refusal(503, "policy_unavailable") from error


def allows_wake(tx, ctx):
    """Pause, window and schedule for a wake; a `Decision`. `earliest` is the delay in seconds until the window
    opens, or until the member's own number of automatic wakes in an hour has room again."""
    try:
        rules = Rules(tx)
        paused = rules.paused(ctx.member_id)
        if paused is not None:
            return Decision(False, paused)
        wait = rules.window_wait(ctx.member_id)
        if wait != 0:
            return Decision(False, "window", None if wait is None else float(max(1, math.ceil(wait))))
        # Any cause but "operator" is automatic, which is the stricter reading (as in `pipeline.wake_decision`).
        per_hour = rules.own(ctx.member_id, "auto_wakes_per_hour")
        if ctx.cause != "operator" and per_hour is not None:
            wakes = Room.auto_wakes(tx, ctx.member_id)
            if len(wakes) >= per_hour:
                # There is room when this wake leaves the hour.
                leaves = min(wakes[len(wakes) - per_hour], tx.now)
                return Decision(False, "floor", float(max(1, math.ceil(leaves + HOUR - tx.now))))
    except Exception:
        return Decision(False, "policy_unavailable")
    return Decision(True)


def allows_handoff(tx, ctx):
    """The number of handoffs allowed for each operator message in this room: 0 to 5. It is 0 by default, in a
    paused room, for a paused sender, and when the rules cannot be read."""
    try:
        rules = Rules(tx)
        if rules.paused(ctx.sender.member_id) is not None:
            return 0
        return rules.room["handoffs"]
    except Exception:
        return 0


def inbound_allowed(tx, member_id):
    """Would a `message` of this outside member pass the limits of this room now; a `Decision`, with `earliest`
    as the delay in seconds until it would pass. Nothing is charged.

    The pause and the window are the room's, and the member's own row is read first, as everywhere in this module.
    The gap is the member's own `inbound_gap` and none while it is `None`. The number of messages in an hour is
    not read here: `border` charges it with `rate.charge` when it stores the message (design, section 3.9).
    """
    try:
        rules = Rules(tx)
        paused = rules.paused(member_id)
        if paused is not None:
            return Decision(False, paused)
        wait = rules.window_wait(member_id)
        if wait != 0:
            return Decision(False, "window", None if wait is None else float(max(1, math.ceil(wait))))
        wait = Budget.inbound_wait(rules, member_id)
        if wait > 0:
            return Decision(False, "rate", float(max(1, math.ceil(wait))))
    except Exception:
        return Decision(False, "policy_unavailable")
    return Decision(True)


def mark_inbound(tx, member_id, at=None):
    """Record that this room took a message of this outside member, so the gap of its next message is measured
    from this time. `at` is the time the message was sent, and section 3.9 counts a backlog in that time, so the
    caller of `border` gives it and not the time of the arrival; the room's clock is the time when it gives
    none. The caller runs it in the transaction that stores the message, and nothing is charged."""
    Rules.read(tx).mark_reply(member_id, INBOUND_REPLY, at)


def reply_allowed(tx, member_id, source):
    """Would a reply of this member to a trigger of this source be stored now; a `Decision`, with no charge.

    The answer is that of `gate_budget`, with `earliest` as the delay in seconds until the reply would pass. A
    paused member or room and a closed window deny as well, because `gate_pause` and `gate_window` would refuse
    the same reply.
    """
    try:
        rules = Rules(tx)
        paused = rules.paused(member_id)
        if paused is not None:
            return Decision(False, paused)
        wait = rules.window_wait(member_id)
        if wait != 0:
            return Decision(False, "window", None if wait is None else float(max(1, math.ceil(wait))))
        wait = Budget.wait(tx, rules, member_id, Budget.kind(source))
        if wait > 0:
            return Decision(False, "reply_limit", float(max(1, math.ceil(wait))))
    except Exception:
        return Decision(False, "policy_unavailable")
    return Decision(True)


def summary(tx):
    """The key `policy` of the stream snapshot."""
    return Rules.read(tx).describe()
