"""The room roster, member profiles, handles, and removals."""

from dataclasses import replace

from .. import terminal_owner
from ..exchange import records as exchange
from ..site_config import Profile, RoomMember, chat_name_key, chosen_handle, numbered_handle
from . import in_order, pipeline, triggers
from .pipeline import PostContext, Principal, Refusal


# The time limit of one runner call, by the default of the runner's file. The room cannot read that file, so a
# runner whose owner set a longer limit reads as free after this time.
RUNNER_CALL_SECONDS = 600


class Site:
    """Where the sessions of the running server are found.

    `settings` is the `Settings` of the server, or any object whose `sessions` maps a session ID to a session with
    `owner()`. It is set once at the start, by the code that calls `serve`. The design gives this module no call
    for it, and a room module has no top-level function beside its interface, so it is an attribute.
    """

    settings = None

    @classmethod
    def session(cls, session_id, every=False):
        """The session with this ID as it is listed now, or None. With `every` also one that waits for the person at the
        page: it is in no list, and only the question for its own answer (`powers`) finds it."""
        if cls.settings is None or not isinstance(session_id, str):
            return None
        try:
            listed = getattr(cls.settings, "all_sessions", None) if every else None
            return (cls.settings.sessions if listed is None else listed).get(session_id)
        except Exception:
            # A list that cannot be read lists nobody.
            return None


class Handles:
    """The handles of a room as one transaction sees them: the table `room_handles` over the defaults, which come from the
    configuration or the link. A member that was taken out keeps its handle, so it counts here like any other."""

    RESERVED_SECONDS = 30 * 24 * 3600
    # The old handles that a member keeps beside the reserved ones.
    KEPT = 8

    def __init__(self, tx):
        self.tx = tx
        self.members = Roster.of(getattr(tx, "room", None))
        self.load()

    def load(self):
        self.rows = self.stored() if self.members else []
        self.chosen = {row["member_id"]: row["handle"] for row in self.rows if row["current"]}
        # The members whose current handle is a number form that nobody chose. A new default replaces it.
        self.automatic = {row["member_id"] for row in self.rows if row["current"] and row["automatic"]}
        self.present = dict(self.chosen)  # member ID -> the handle that it has now
        used = set(self.present.values())
        for member in self.members:
            if member.member_id not in self.present:
                # `Catalog.follow` settles a default that is taken. Two members never answer to one handle before it either.
                handle = numbered_handle(member.handle, used.__contains__) if member.handle in used else member.handle
                used.add(handle)
                self.present[member.member_id] = handle
        self.used = used
        # Whom an old handle names: the member that had it last, and nobody while it is a present one.
        self.holders = {row["handle"]: row["member_id"] for row in self.rows
                        if not row["current"] and row["handle"] not in used}

    def stored(self):
        """The rows in the order in which they were written. A table that cannot be read is never read as an empty one."""
        try:
            return [dict(row) for row in self.tx.execute(
                'SELECT handle, member_id, "current", reserved_until, automatic FROM room_handles ORDER BY rowid').fetchall()]
        except Exception as error:
            raise Refusal(503, "policy_unavailable") from error

    # What the readers ask.

    def old(self, member_id):
        """Every old handle of a member that is kept, the last one first."""
        return [row["handle"] for row in reversed(self.rows)
                if row["member_id"] == member_id and not row["current"] and row["handle"] != self.present.get(member_id)]

    def record(self, member):
        """The record of a member with its present handle, and with the old ones that still name it."""
        handle = self.present[member.member_id]
        former = tuple(old for old in self.old(member.member_id) if self.holders.get(old) == member.member_id)
        return member if (member.handle, member.former) == (handle, former) else replace(member, handle=handle, former=former)

    def is_reserved(self, row):
        return not row["current"] and row["reserved_until"] is not None and row["reserved_until"] > self.tx.now

    def reserved(self, member_id):
        """The old handles that no other member can take now, each with the time when that ends."""
        return [{"handle": row["handle"], "until": int(row["reserved_until"])} for row in reversed(self.rows)
                if row["member_id"] == member_id and self.is_reserved(row) and row["handle"] not in self.used]

    def refusal(self, member_id, handle):
        """Why this member cannot have this handle now, as a `Refusal`, or None."""
        if any(other != member_id and used == handle for other, used in self.present.items()):
            return Refusal(409, "handle_taken")
        profiles = Profiles.stored(self.tx)
        others = {member.member_id: member for member in self.members if member.member_id != member_id}
        if any(handle in Profiles.names(other, profiles, self.present[other_id]) for other_id, other in others.items()):
            return Refusal(409, "handle_taken")
        for row in self.rows:
            if row["member_id"] != member_id and row["handle"] == handle and self.is_reserved(row):
                refusal, other = Refusal(409, "handle_reserved"), others.get(row["member_id"])
                refusal.more = {"agent": row["member_id"], "until": int(row["reserved_until"]),
                                "name": row["member_id"] if other is None else
                                Profiles.shown(other, profiles)["name"] or Roster.names(other)["label"]}
                return refusal
        return None

    # The changes. Each one is part of the caller's transaction.

    def write(self, member_id, handle, current, automatic=False):
        """One new row, the last one. A plain INSERT: a handle that another member has now is an error and no exchange."""
        self.tx.execute("DELETE FROM room_handles WHERE handle = ? AND member_id = ?", (handle, member_id))
        self.tx.execute('INSERT INTO room_handles (handle, member_id, since, "current", reserved_until, automatic)'
                        ' VALUES (?, ?, ?, ?, ?, ?)', (handle, member_id, self.tx.now, int(current),
                        None if current else self.tx.now + self.RESERVED_SECONDS, int(automatic)))

    def leave(self, member_id):
        """The present handle becomes an old one, and is reserved for its member from now on."""
        self.write(member_id, self.present[member_id], False)

    def prune(self, member_id):
        """Drop what is over the limit. The older rows of such a handle go too, or it would name a member from before."""
        old = self.tx.execute('SELECT rowid AS place, handle, "current", reserved_until FROM room_handles'
                              ' WHERE member_id = ? AND "current" = 0 ORDER BY rowid DESC', (member_id,)).fetchall()
        for row in old[self.KEPT:]:
            if not self.is_reserved(row):
                self.tx.execute('DELETE FROM room_handles WHERE handle = ? AND "current" = 0 AND rowid <= ?',
                                (row["handle"], row["place"]))

    @classmethod
    def set(cls, tx, member_id, handle):
        """Give a member another handle in this room; None gives its default back. Return the handle that it has now.

        A bad form is `422 invalid_handle`. The handle, the chat name or the label of another member, also of a removed
        one, is `409 handle_taken`. An old handle of another member is `409 handle_reserved` while it is reserved."""
        handles, member = cls(tx), Roster.find(tx.room, member_id)
        if member is None:
            raise Refusal(404, "unknown_member")
        present = handles.present[member_id]
        if handle is None:
            wanted = member.handle
        elif isinstance(handle, str) and handle.isascii() and handle.lower() == present:
            # One of a configuration can be longer than a chosen one. It stays valid.
            wanted = present
        else:
            try:
                wanted = chosen_handle(handle)
            except ValueError:
                raise Refusal(422, "invalid_handle") from None
        if wanted != present:
            refusal = handles.refusal(member_id, wanted)
            if refusal is not None:
                raise refusal
            handles.leave(member_id)
            # As for a chat name: one that is equal to the default is not kept, so a later default still shows.
            if wanted != member.handle:
                handles.write(member_id, wanted, True)
            handles.prune(member_id)
        elif wanted == member.handle:
            tx.execute('DELETE FROM room_handles WHERE member_id = ? AND "current" = 1', (member_id,))
        return wanted

    @classmethod
    def free(cls, tx, member_id, handle):
        """Let other members take an old handle of this one before its time. It still names this one until somebody does."""
        word = handle.lower() if isinstance(handle, str) and handle.isascii() else None
        if word not in cls(tx).old(member_id):
            raise Refusal(422, "invalid_handle")
        tx.execute("UPDATE room_handles SET reserved_until = NULL WHERE handle = ? AND member_id = ?", (word, member_id))

    @classmethod
    def admit(cls, tx, member):
        """An agent comes into the room for the first time. When its handle is not free here, it gets a number behind it.
        The record of the room does not hold the agent yet."""
        handles = cls(tx)
        if member.member_id not in handles.chosen and handles.refusal(member.member_id, member.handle) is not None:
            handles.write(member.member_id, numbered_handle(
                member.handle, lambda word: handles.refusal(member.member_id, word) is not None), True, automatic=True)

    @classmethod
    def new_default(cls, tx, member_id, handle):
        """The default of a member changes, and the record of the room still holds the one from before. A handle that was
        chosen here stays. Else the old one is reserved, as after a choice, and a new one that is not free here gets a number."""
        handles = cls(tx)
        chosen = member_id in handles.chosen and member_id not in handles.automatic
        if chosen or member_id not in handles.present or handles.present[member_id] == handle:
            return
        handles.leave(member_id)
        if handles.refusal(member_id, handle) is not None:
            handles.write(member_id, numbered_handle(handle, lambda word: handles.refusal(member_id, word) is not None),
                          True, automatic=True)
        handles.prune(member_id)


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
        wake work for them, and ends its steps that are still to come (`in_order.py`), in the caller's transaction. A
        member that the configuration does not hold is refused with `404 unknown_member`.
        """
        if Roster.find(tx.room, member_id) is None:
            raise Refusal(404, "unknown_member")
        if not in_room:
            changed = tx.execute("INSERT OR IGNORE INTO room_removed (member_id, since) VALUES (?, ?)",
                                 (member_id, tx.now)).rowcount == 1
            # Also on a repeat: it finds nothing then, and no open trigger of a removed member is ever left.
            triggers.cancel(tx, {"member": member_id}, "removed")
            in_order.Turn.leave(tx, member_id)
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
        present = Handles(tx).present if out else {}
        return [{"id": member.member_id, "handle": present[member.member_id], **Roster.names(member)}
                for member in listed if member.member_id in out]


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
    def names(cls, member, stored, handle):
        """Every name that a reader can take for this member with this present handle, now or after a null gave its
        configured name back."""
        names = (handle, Roster.names(member)["label"], cls.configured(member)["name"],
                 stored.get(member.member_id, {}).get("name"))
        return {chat_name_key(name) for name in names if name is not None}

    @classmethod
    def has_name(cls, tx, name):
        """Whether a reader can take this name for a member of the room, also for a removed one."""
        stored, present = cls.stored(tx), Handles(tx).present
        return any(chat_name_key(name) in cls.names(member, stored, present[member.member_id]) for member in Roster.of(tx.room))

    @classmethod
    def clash(cls, tx, member_id, name):
        """Whether a reader can take `name` for another member of this room, also for a removed one."""
        if name is None:
            return False
        stored, present = cls.stored(tx), Handles(tx).present
        key = chat_name_key(name)
        return any(key in cls.names(other, stored, present[other.member_id])
                   for other in Roster.of(tx.room) if other.member_id != member_id)

    @classmethod
    def set(cls, tx, member_id, name, look, face):
        """Keep the three values, each checked by the caller, and return the profile as it is shown now. None gives
        the value of the configuration back. A name that a reader can take for another member, also for a removed
        one, is refused with `409 name_taken`."""
        member = Roster.find(tx.room, member_id)
        if member is None:
            raise Refusal(404, "unknown_member")
        if cls.clash(tx, member_id, name):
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
        """The members of the room with their names, colors and faces, so the chat list draws the same face as the
        room does."""
        stored = cls.stored(tx)
        return [{"id": member.member_id, "session": member.session, **cls.shown(member, stored)}
                for member in Roster.records(tx)]


class ExchangeRoster:
    """The agents of a room with an exchange that are confirmed now (exchange design, section 3.7).

    A room without an `exchange` block loads no module of the exchange family here but `records`."""

    LOCAL, OUTSIDE = exchange.MEMBER_SITES
    PAIRED, CUT = exchange.PAIR_STATES[2:]

    @staticmethod
    def pairing(room):
        """The state and the pair ID in the key file of this room, or two times None when nobody can say.

        This takes no lock of the pairing: the inbox asks for the roster while it holds that lock. The file is always
        replaced whole, so a read never sees half of a change."""
        block = getattr(room, "exchange", None)
        if block is None:
            return None, None
        from ..exchange import keys
        try:
            row = keys.Keys._private_json(block.pair_file)
        except (OSError, ValueError):
            return None, None
        pair = None if row is None or row.get("room") != room.id else row.get("pair")
        if not isinstance(pair, str) or not exchange.PAIR_ID.fullmatch(pair):
            return None, None
        return row.get("state"), pair

    @classmethod
    def confirmed(cls, tx, site, *, role="agent"):
        """The rows for one role at one site that the other site confirmed at their current `rev`. The partner's word on
        our own agents is not in their rows: `members` of the exchange roster puts it there. Rows that cannot be read are
        never read as "nobody"."""
        state, pair = cls.pairing(tx.room)
        if state != cls.PAIRED:
            return ()
        from ..exchange import roster as partners
        try:
            rows = partners.Roster(tx, pair).members()
        except Exception as error:
            raise Refusal(503, "policy_unavailable") from error
        return tuple(sorted((row for row in rows if row["site"] == site and row["role"] == role
                             and row["state"] == partners.CONFIRMED and row["confirmed_rev"] == row["rev"]),
                            key=lambda row: row["crossing_id"]))

    @classmethod
    def admits(cls, tx, member_id):
        """Whether the exchange lets this local agent act. Without an exchange there is nobody to ask, and after a cut the
        local agents go on among themselves (section 3.11)."""
        if getattr(tx.room, "exchange", None) is None or cls.pairing(tx.room)[0] == cls.CUT:
            return True
        return any(row["member_id"] == member_id for row in cls.confirmed(tx, cls.LOCAL))

    @classmethod
    def outside(cls, tx):
        return tuple(RoomMember(None, row["handle"], None,
                                member_id=exchange.OUTSIDE_PREFIX + row["crossing_id"],
                                kind=row["kind"], site=cls.OUTSIDE, label=row["name"], provider=row["provider"],
                                profile=Profile(row["name"], row["look"]))
                     for row in cls.confirmed(tx, cls.OUTSIDE))


    @classmethod
    def people(cls, tx):
        """People with shared names for the page and the mention parser."""
        return tuple(RoomMember(None, row["handle"], None, member_id=row["member_id"], kind="person",
                                site=site, label=row["name"], profile=Profile(row["name"], row["look"]))
                     for site in (cls.LOCAL, cls.OUTSIDE)
                     for row in cls.confirmed(tx, site, role="operator") if row["handle"])

    @classmethod
    def persons(cls, tx):
        """The key `persons` of the snapshot of a shared room: the people of both sites, for the list after "@". They
        never stand in `members`, which the page and the wake controller read as the agents."""
        return [{"id": person.member_id, "handle": person.handle, "label": person.label, "site": person.site,
                 "kind": person.kind, "role": "operator", "state": "active", "profile": Profiles.configured(person)}
                for person in cls.people(tx)]


class Roster:
    """The members of a room, from its configuration, and the owner of each as it is known now."""

    @staticmethod
    def records(tx):
        """The current local roster with its handles, followed by confirmed outside agents."""
        listed = Roster.of(getattr(tx, "room", None))
        out = Removal.ids(tx) if listed else ()
        handles = Handles(tx)
        local = tuple(handles.record(member) for member in listed if member.member_id not in out)
        return local + ExchangeRoster.outside(tx) if getattr(tx, "room", None) is not None else local

    @staticmethod
    def of(room):
        """Every configured member, a removed one too."""
        return tuple(getattr(room, "members", None) or ())

    @staticmethod
    def listed_session(member):
        """The session of a live member of this site as it is listed now, or None. A member of another site has no
        session here, also when a session of this site has the same ID."""
        return Site.session(member.session) if member.kind != "runner" and member.site == ExchangeRoster.LOCAL else None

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
    def owner(member, every=False):
        """`(uid, owner_process or None)` of a member; `(None, None)` when it has no owner that can be relied on.

        A runner member is named by the `uid` of its row and has no owner process. A live member has the owner of
        its session, and none while that session is not listed. `every` is that of `Site.session`.
        """
        if member.site != ExchangeRoster.LOCAL:
            return None, None
        if member.kind == "runner":
            uid, process = member.uid, None
        else:
            session = Site.session(member.session, every)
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

    @classmethod
    def local_active(cls, tx, member_id):
        """Whether this member may act locally in this room."""
        return (cls.is_active(tx.room, member_id) and member_id not in Removal.ids(tx)
                and ExchangeRoster.admits(tx, member_id))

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
        """The key `members` of the stream snapshot: the agents, and no person. `muted` is always false here: the page reads the
        mutes from the key `mute`. `profile` always has
        its three keys, and the page offers Rename for a member whose `profile` has the key `face`. `handles` starts with
        the present one; the old ones after it mark old messages, also when another member has one of them now."""
        listed = cls.records(tx)
        owners = {member.member_id: cls.owner(member)[0] for member in listed}
        calls = cls.calls(tx) if any(member.kind == "runner" for member in listed) else set()
        profiles = Profiles.stored(tx) if listed else {}
        handles = Handles(tx)
        described = []
        for member in listed:
            session = cls.listed_session(member)
            names = cls.names(member)
            uid = owners[member.member_id]
            outside = member.site == ExchangeRoster.OUTSIDE
            described.append({
                "id": member.member_id, "handle": member.handle,
                "handles": [member.handle] if outside else [member.handle, *handles.old(member.member_id)],
                "reserved": [] if outside else handles.reserved(member.member_id), "label": names["label"],
                "kind": member.kind, "site": member.site, "provider": names["provider"], "model": None,
                "profile": Profiles.shown(member, profiles),
                "state": "active" if outside or cls.local_active(tx, member.member_id) else "offline",
                "paused": False if outside else cls.paused(tx, member.member_id), "muted": False,
                # A live Codex member is woken through its session's own read socket.
                "wake": member.wake_socket is not None or getattr(session, "provider", None) == "codex",
                "shared_account": uid is not None and sum(other == uid for other in owners.values()) > 1,
                "running": member.member_id in calls if member.kind == "runner" else cls.works(session),
                # The ID of its own chat in the chat list.
                "session": None if session is None else member.session})
        return described
