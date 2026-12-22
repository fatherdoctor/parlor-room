"""Mutes: one switch for one agent, on or off.

A muted member gets no message, no trigger and no wake, and it cannot post. The switch has no end time, no planned
break, no scope and no count, and no mute holds for the whole room (owner, 12-21: the scopes, times and counts of
the room design do not hold any more). What a member missed while it was muted stays hidden after the mute ends:
its delivery rows of that time are `suppressed` for good, so nothing is asked again.

The table `mutes` has one row for each muted member: `member_id` and `since`, the time the mute was set.

A table that cannot be read is never read as "nobody is muted". `healthy` is then false, so the pipeline refuses
every post; `hides` gives None, which the fanout and the wake gates read as "hide"; `blocks_post` blocks.

What this module uses of other modules: `members.roster`, to know the members of the room, and `triggers.cancel`,
to end the open triggers of a member that is muted. Both are looked up when they are needed, so no module has to
load before this one.

The pipeline calls `healthy`, `hides` and `blocks_post`. The switch itself is `set_muted(tx, member_id, muted)`.
It is a method of `Switch` with a module name beside it, because the table of the design, section 4.7, gives this
module no such call and the helpers of a room module are methods.
"""

from importlib import import_module

from .pipeline import Refusal


BUILT = True
SECTION = None

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS mutes (
        member_id TEXT PRIMARY KEY,
        since REAL NOT NULL)""",
    "INSERT OR IGNORE INTO schema_versions (module, version) VALUES ('mutes', 1)",
)


class Rows:
    """The rows of `mutes`."""

    @staticmethod
    def muted(tx, member_id):
        """True or False for this member; None when the table cannot say."""
        try:
            found = tx.execute("SELECT 1 FROM mutes WHERE member_id = ?", (member_id,)).fetchone()
        except Exception:
            return None
        return found is not None

    @staticmethod
    def members(tx):
        """The muted members, the one that was muted first at the top."""
        return [row["member_id"] for row in tx.execute("SELECT member_id FROM mutes ORDER BY since, rowid")]


class Switch:
    """The one way a mute starts and ends."""

    @staticmethod
    def module(name):
        return import_module(f"{__package__}.{name}")

    @classmethod
    def in_room(cls, tx, member_id):
        if not isinstance(member_id, str):
            return False
        return any(member.member_id == member_id for member in cls.module("members").roster(tx))

    @classmethod
    def set(cls, tx, member_id, muted):
        """Mute or unmute one member of the room; return True when the call changed the switch.

        The same call twice changes nothing: the first `since` stays. Muting cancels the open triggers of the
        member with the reason `muted`, and with them the wake work for them, in the caller's transaction. A
        member that is not in the room is refused with `404 unknown_member`, and a table that cannot be read with
        `503 policy_unavailable`. Any `muted` but True or False raises `ValueError`.
        """
        if type(muted) is not bool:
            raise ValueError(f"mutes.set_muted takes True or False, not {muted!r}")
        if healthy(tx) is not True:
            raise Refusal(503, "policy_unavailable")
        if not cls.in_room(tx, member_id):
            raise Refusal(404, "unknown_member")
        if not muted:
            return tx.execute("DELETE FROM mutes WHERE member_id = ?", (member_id,)).rowcount == 1
        changed = tx.execute("INSERT OR IGNORE INTO mutes (member_id, since) VALUES (?, ?)",
                             (member_id, tx.now)).rowcount == 1
        # Also on a repeat: it finds nothing then, and no open trigger of a muted member is ever left.
        cls.module("triggers").cancel(tx, {"member": member_id}, "muted")
        return changed


# `set_muted(tx, member_id, muted)`, for the code that offers the switch to the operator.
set_muted = Switch.set


def ensure_schema(tx):
    """Create this module's table."""
    for statement in SCHEMA:
        tx.execute(statement)


def healthy(tx):
    """The module can read its table."""
    try:
        tx.execute("SELECT member_id, since FROM mutes LIMIT 1").fetchone()
    except Exception:
        return False
    return True


def hides(tx, member_id, message):
    """The member does not get this message: True for a muted member, whatever the message, and False for any
    other. None when the table cannot be read; every caller reads that as "hide" and wakes nobody."""
    return Rows.muted(tx, member_id)


def blocks_post(tx, ctx):
    """A muted member cannot post: True, and the pipeline then refuses with `403 muted`. An answer that the table
    cannot give blocks too."""
    return Rows.muted(tx, ctx.sender.member_id) is not False


def summary(tx):
    """The key `mute` of the stream snapshot: `{"members": [member IDs]}`. None when the table cannot be read."""
    if healthy(tx) is not True:
        return None
    return {"members": Rows.members(tx)}
