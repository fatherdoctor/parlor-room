from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from ..exchange import records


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
