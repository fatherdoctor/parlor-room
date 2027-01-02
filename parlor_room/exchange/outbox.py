"""The outbox: numbers what leaves this site, once, and keeps what looks like a secret here
(docs/designs/v05-exchange-room.md, sections 3.2 to 3.5, 3.10 and 5.1).

Each call takes the open transaction `tx` of `store.transaction(room_id)`, and most take `pairing`: the content of
the key file (`records.PAIR_FILE_FIELDS`) as the caller read it under the pairing lock. The three calls of the
carrier socket name the room instead: each opens its own transaction, reads the pairing of now from the key file of
the room under the lock that a change of the pairing takes, and raises `records.StalePair` for another pair, or for
a cut where the call says so.

    confirm(tx, pairing, through)       the first Confirm of a new pairing: the chat up to here never leaves
    start_epoch(tx, pairing, hello)     the Confirm of a key change: ends the old epoch, numbers the one `hello`
    export(tx, pairing, check)          numbers the waiting local messages; also the pass after a start
    number(tx, pairing, kind, fields)   numbers one envelope of a control type
    remove(tx, pairing, place)          puts `gone` in the place of an own message
    page(room, after, limit, pair=)     one bounded page of the numbered envelopes, for the carrier socket
    cursor(room, pair=)                 the four keys of `need`, for the carrier socket
    mark_published(room, through, rewrite, pair=)   what the remote accepted, for the carrier socket
    envelopes, need                     the stored envelopes and the four keys of `need`, as `tx` reads them
    outbound(tx, pair)                  the state of each own message, for the snapshot
    account_crossing_id(pairing, account_id)    the crossing ID of one account of this site (section 3.2)

Who sent a message crosses as a crossing ID only. An agent has the one of its roster row. A person has the keyed
one of the account, made here and never stored with the account: the account ID, its label and its role stay.
Who is confirmed is asked of `roster.Roster.members()`, because the partner's confirmation of this site's members
stands beside the table and not in it.

A writer waits while the partner has not confirmed its statement of now. Until the partner confirms the first member
of this site in a pairing, `export` stops before the first line of such a writer, and the lines keep their order.
From then on, also when no member is confirmed at its newest statement, such a line is passed over for good with the
reason `not_confirmed`, and the lines of the others go on. The roster keeps that moment. A member of this site that
is not on the stated list, for example because the list was refused, is such a writer too.

While the site of the room cannot read its access record, it says nothing of the accounts that may write here, and
an account of this site would look like a line of nobody. `export` then raises `CheckRefusal` before it numbers or
settles anything, as it does while the check cannot run, and the lines wait for the next pass.

The text of a `hello` and of a `roster` gets the same check as a message (`held`) before the line gets a number.

The bytes of an envelope and its check value are made once and stored. The number, the row and the moved cursor are
one transaction, so a stop at any point leaves all of them or none.

In `exchange_cursor` every value is a whole number but `oldest`, which is the JSON text of `{"epoch", "n"}`. The
lists `formats` and `features` of `exchange_partner` are read as JSON text.
"""

import base64
import hashlib
import hmac
import json
import os
import re
from contextlib import contextmanager

from ..masking import mask_text
from ..room import roster as room_roster, store
from ..room.pipeline import Refusal
from . import keys, receipts, records, roster


_AGENT, _OPERATOR = records.MEMBER_ROLES
account_crossing_id = roster.account_crossing_id

# Room ID -> the running exchange of the room (`running.registered`), from before its start to its end. It gives the
# access values for the check (`secret_check`) and the accounts that may write (`people`, or None while it cannot
# read the access record).
SITES = {}
# The control types with text that a person or a configuration wrote.
STAYS = records.UNSENT_REASONS[0]       # the `why` of a line that the check keeps here

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS exchange_outbox (
        pair TEXT NOT NULL,
        epoch INTEGER NOT NULL,
        n INTEGER NOT NULL,
        type TEXT NOT NULL,
        seq INTEGER,
        line BLOB NOT NULL,
        mac TEXT NOT NULL,
        state TEXT NOT NULL,
        why TEXT,
        made_at INTEGER NOT NULL,
        published_at INTEGER,
        gone_line BLOB,
        gone_mac TEXT,
        PRIMARY KEY (pair, epoch, n))""",
    # A message has one number in a pairing, whatever the code above it does.
    "CREATE UNIQUE INDEX IF NOT EXISTS exchange_outbox_once ON exchange_outbox (pair, seq) WHERE seq IS NOT NULL",
    """CREATE TABLE IF NOT EXISTS exchange_cursor (
        pair TEXT NOT NULL,
        key TEXT NOT NULL,
        value NOT NULL,
        PRIMARY KEY (pair, key))""",
    """CREATE TABLE IF NOT EXISTS exchange_unsent (
        pair TEXT NOT NULL,
        seq INTEGER NOT NULL,
        why TEXT NOT NULL,
        name TEXT,
        PRIMARY KEY (pair, seq))""",
    """CREATE TABLE IF NOT EXISTS exchange_local_removals (
        seq INTEGER PRIMARY KEY,
        why TEXT)""",
    "INSERT OR IGNORE INTO schema_versions (module, version) VALUES ('exchange_outbox', 1)",
)

# A message kind or an optional field of a message -> the word that the partner's `features` must hold for it.
# Everything of the first contract is read by every release, so nothing is listed yet.
FEATURES = {}

PRIVATE_BLOCK = re.compile(r"BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY")
# The lengths of the values that this program makes: `token_urlsafe(32)` for a device or a link, `token_hex(32)` for
# a member. Only their digests are stored, so each stretch of such a length is compared by its digest.
MADE_LENGTHS = (43, 64)
MADE_RUN = re.compile(r"[A-Za-z0-9_-]{%d,}" % min(MADE_LENGTHS))


def ensure_schema(tx):
    """Create this module's tables."""
    for statement in SCHEMA:
        tx.execute(statement)
    tx.execute("""CREATE TABLE IF NOT EXISTS exchange_roster_seen (
        pair TEXT NOT NULL, after_seq INTEGER NOT NULL, epoch INTEGER NOT NULL, n INTEGER NOT NULL,
        PRIMARY KEY (pair, after_seq))""")
    if "name" not in {row["name"] for row in tx.execute("PRAGMA table_info(exchange_unsent)")}:
        tx.execute("ALTER TABLE exchange_unsent ADD COLUMN name TEXT")
    columns = {row["name"] for row in tx.execute("PRAGMA table_info(exchange_outbox)")}
    if "gone_line" not in columns:
        tx.execute("ALTER TABLE exchange_outbox ADD COLUMN gone_line BLOB")
        tx.execute("ALTER TABLE exchange_outbox ADD COLUMN gone_mac TEXT")
        # Older clean-ups left only the export cursor as evidence for dropped message numbers.
        tx.execute("INSERT INTO exchange_cursor (pair, key, value)"
                   " SELECT pair, 'legacy_exported_through', value FROM exchange_cursor AS exported"
                   " WHERE key = 'exported_through' AND EXISTS (SELECT 1 FROM exchange_cursor AS oldest"
                   " WHERE oldest.pair = exported.pair AND oldest.key = 'oldest'"
                   " AND (json_extract(oldest.value, '$.epoch') > 1 OR json_extract(oldest.value, '$.n') > 1))")


# --- What must stay here ---

class CheckRefusal(Refusal):
    """The secret check cannot run. `reason` says which check it was, as the page and the log may show it: a file by
    its place in the settings (1 for the first) and the length of that list, never by its path. Without a file it is
    the access record."""

    def __init__(self, file=None, of=None):
        super().__init__(503, "exchange_unavailable")
        self.reason = ({"why": records.WAITS_FOR_ACCESS} if file is None else
                       {"why": records.WAITS_FOR_FILE, "file": file, "of": of})


class SecretCheck:
    """What a text is compared with before it gets a number. A net, not a wall.

    `files` are the paths of the configured `secret_files`, and `digests` the SHA-256 digests of the access values of
    this site (`digest` in the access file). The pairing and the members of the room are added by `export`.
    """

    def __init__(self, files=(), digests=()):
        self.files = tuple(files)
        self.digests = frozenset(digests)

    def load(self, tx, pairing):
        """The function that says whether a text holds a secret. A file that cannot be read refuses with a
        `CheckRefusal`: nothing is settled, and the messages wait until the check can run."""
        # The rules for a secret file are those of the runner, so they are used from there and not written twice.
        from ..room.runner import MAX_SECRETS, _secret_parts
        parts = []
        for place, path in enumerate(self.files, 1):
            try:
                # The file of another program: it may be a link. O_NONBLOCK: a pipe there must not hang. The opener
                # leaves the descriptor to `open`, which closes it also when the path is a folder: the server goes on
                # after a refusal, so each pass would keep one more open.
                with open(path, "rb", opener=lambda name, flags: os.open(name, flags | os.O_NONBLOCK)) as source:
                    data = source.read(MAX_SECRETS + 1)
                if len(data) > MAX_SECRETS:
                    raise ValueError("The secret file is too large")
                parts += _secret_parts(data.decode("utf-8", "replace"))
            except (OSError, ValueError, RecursionError):
                # Without the cause: its text names the path.
                raise CheckRefusal(place, len(self.files)) from None
        held = [pairing, pairing.get("next") or {}, *pairing["closed"]]
        private = [entry[name].lower() for entry in held for name in records.PAIR_FILE_PRIVATE if entry.get(name)]
        private.append(records.INVITATION_PREFIX)
        digests = self.digests | {member.token_sha256 for member in getattr(tx.room, "members", None) or ()}

        def holds(text):
            lowered = text.lower()
            return (any(part in text for part in parts) or any(value in lowered for value in private)
                    or PRIVATE_BLOCK.search(text) is not None or mask_text(text) != text
                    or any(hashlib.sha256(piece.encode("utf-8")).hexdigest() in digests for piece in _pieces(text)))
        return holds


def _pieces(text):
    """Each word of a text, and each stretch that is as long as a value this program makes."""
    yield from text.split()
    for run in MADE_RUN.findall(text):
        for length in MADE_LENGTHS:
            for start in range(len(run) - length + 1):
                yield run[start:start + length]


def _texts(value):
    """Each text in the fields of a control line."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for part in value.values():
            yield from _texts(part)
    elif isinstance(value, (list, tuple)):
        for part in value:
            yield from _texts(part)


def held(tx, pairing, fields):
    """Why a control line with these fields stays here, or None when it may leave: `{"why": "secret"}`, or the
    `reason` of a `CheckRefusal` while the check cannot run. It never holds the text."""
    site = SITES.get(tx.room.id)
    try:
        check = site.secret_check() if site is not None else SecretCheck(
            files=getattr(getattr(tx.room, "exchange", None), "secret_files", ()))
        holds_secret = check.load(tx, pairing)
    except CheckRefusal as refusal:
        return refusal.reason
    return {"why": STAYS} if any(holds_secret(text) for text in _texts(fields)) else None


def hello_held(tx, pairing, fields):
    reason = held(tx, pairing, fields)
    site = SITES.get(tx.room.id)
    if site is not None:
        site.report_hello(reason)
    return reason is not None


# --- The cursor ---

def _cursor(tx, pair):
    return {row["key"]: row["value"]
            for row in tx.execute("SELECT key, value FROM exchange_cursor WHERE pair = ?", (pair,))}


def _write(tx, pair, **values):
    for key, value in values.items():
        tx.execute("INSERT OR REPLACE INTO exchange_cursor (pair, key, value) VALUES (?, ?, ?)", (pair, key, value))


def _begin(tx, pairing):
    """The cursor of this pairing, made at its first use. A new pair starts at its first epoch with number 1."""
    first = {"epoch": pairing["epoch"], "next_n": 1, "oldest": json.dumps({"epoch": pairing["epoch"], "n": 1}),
             "rewrite": 0, "rewritten": 0, "resume": 0}
    for key, value in first.items():
        tx.execute("INSERT OR IGNORE INTO exchange_cursor (pair, key, value) VALUES (?, ?, ?)",
                   (pairing["pair"], key, value))
    return _cursor(tx, pairing["pair"])


def raise_by_one(tx, pair, *keys):
    """Raise numbers of the cursor by one: `rewrite` for a change of envelopes that the branch may hold already,
    and `resume` with `rewrite` when an owner clears a habit stop."""
    for key in keys:
        if key not in ("rewrite", "resume"):
            raise ValueError("Only rewrite and resume are raised")
        if tx.execute("UPDATE exchange_cursor SET value = value + 1 WHERE pair = ? AND key = ?",
                      (pair, key)).rowcount != 1:
            raise ValueError("This pairing has no cursor")


# --- One envelope ---

def _seal(pairing, epoch, line):
    """The check value of one line under the send value of this site."""
    known = {entry["epoch"]: entry["secret"] for entry in (*pairing["closed"], pairing, pairing.get("next") or pairing)}
    if epoch not in known:
        raise ValueError("The key file holds nothing for this epoch")
    send = hmac.digest(bytes.fromhex(known[epoch]),
                       records.SEND_LABEL + pairing["pair"].encode("ascii") + pairing["site"].encode("ascii")
                       + epoch.to_bytes(records.EPOCH_BYTES, "big"), "sha256")
    return hmac.new(send, records.MAC_LABEL + line, "sha256").hexdigest()


def _envelope(pairing, place, kind, fields, sent):
    """Line 1 and its check value. A field that the type does not have is a ValueError, and so is a missing one."""
    required, optional = records.TYPE_FIELDS[kind]
    if not set(required) <= set(fields) <= {*required, *optional}:
        raise ValueError(f"These are not the fields of the type {kind}")
    header = (records.CONTRACT_VERSION, pairing["pair"], pairing["site"], place.epoch, place.n, kind, int(sent))
    payload = {**dict(zip(records.ENVELOPE_FIELDS, header, strict=True)), **fields}
    line = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    if len(line) > records.MAX_LINE:
        raise ValueError("The envelope is too large")
    return line, _seal(pairing, place.epoch, line)


def _append(tx, pairing, kind, fields, *, seq=None, sent=None):
    """Give one envelope the next number and store it; return its `Position`."""
    pair, cursor = pairing["pair"], _cursor(tx, pairing["pair"])
    place = records.Position(cursor["epoch"], cursor["next_n"])
    if kind == "hello":
        last = tx.execute("SELECT COALESCE(MAX(n), 0) FROM exchange_outbox WHERE pair = ? AND epoch = ?",
                          (pair, place.epoch - 1)).fetchone()[0]
        fields = {**fields, "prev_last": last}
    sent = tx.now if sent is None else sent
    line, mac = _envelope(pairing, place, kind, fields, sent)
    gone_line, gone_mac = _envelope(pairing, place, "gone", {}, sent) if kind == "message" else (None, None)
    tx.execute("INSERT INTO exchange_outbox (pair, epoch, n, type, seq, line, mac, state, made_at, gone_line, gone_mac)"
               " VALUES (?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?)",
               (pair, place.epoch, place.n, kind, seq, line, mac, int(tx.now), gone_line, gone_mac))
    _write(tx, pair, next_n=place.n + 1)
    if kind == "roster":
        _remember_names(tx, pair, fields["members"], place)
    return place


def _remember_names(tx, pair, members, place):
    """Keep the start of each current name assignment when old envelopes are pruned."""
    book = roster.Roster(tx, pair)
    old = book.stated_names()
    names = {}
    for member in members:
        crossing, handle = member["id"], member["handle"]
        previous = old.get(crossing)
        names[crossing] = previous if previous and previous[0] == handle else [handle, place.epoch, place.n]
    tx.execute("INSERT OR REPLACE INTO room_meta (key, value) VALUES (?, ?)",
               (book.stated_names_key, json.dumps(names)))


def _partner(tx, pair):
    return tx.execute("SELECT confirmed, formats, features FROM exchange_partner WHERE pair = ?", (pair,)).fetchone()


def _check_room(tx, pairing):
    if pairing["room"] != tx.room.id:
        raise ValueError("This pairing belongs to another room")


def _may_send(tx, pairing, kind):
    """Whether an envelope of this type may take a number now."""
    _check_room(tx, pairing)
    if pairing["state"] not in ("invited", "accepted", "confirmed"):
        return False
    epoch = _begin(tx, pairing)["epoch"]
    if epoch > pairing["epoch"]:
        return False                # the Confirm of a key change ended the old epoch; the new one is not open yet
    if epoch < pairing["epoch"]:
        raise ValueError("The key file is an epoch further than the outbox")
    if kind == "hello":
        return True
    partner = _partner(tx, pairing["pair"])
    return pairing["state"] == "confirmed" and partner is not None and bool(partner["confirmed"])


# --- The two kinds of Confirm ---

def confirm(tx, pairing, through=None):
    """The first Confirm of a new pairing: no message up to `through` is ever sent (None: up to the newest). Return
    the stored number. After a restart the same call, with the number of the confirm intent, changes nothing. A key
    change does not come here: see `start_epoch`."""
    _check_room(tx, pairing)
    if pairing["state"] == "cut":
        raise ValueError("exchange_state")
    stored = _begin(tx, pairing).get("exported_through")
    if stored is not None:
        return stored
    if pairing["state"] == "confirmed":
        # A lost cursor is never read as a new pairing: that would pass over messages without a word.
        raise ValueError("exchange_state")
    if through is None:
        through = tx.execute("SELECT COALESCE(MAX(seq), 0) FROM messages").fetchone()[0]
    _write(tx, pairing["pair"], exported_through=through)
    return through


def start_epoch(tx, pairing, hello):
    """The Confirm of a key change: end the numbers of the old epoch and give the one `hello` the first number of
    the pending one; return its `Position`. `hello` has the fields of the type without `confirmed` and `prev_last`.
    From here on nothing is numbered until the key file has switched. `exported_through` does not move, so the chat
    that waits gets its numbers in the new epoch. A repeat after a restart changes nothing. A `hello` that the check
    holds is refused before anything is written, so the old epoch goes on."""
    _check_room(tx, pairing)
    pending = pairing.get("next")
    if pairing["state"] != "confirmed" or pending is None or pending["epoch"] != pairing["epoch"] + 1:
        raise ValueError("exchange_state")
    place = records.Position(pending["epoch"], 1)
    epoch = _begin(tx, pairing)["epoch"]
    if epoch == place.epoch:
        return place
    if epoch != pairing["epoch"]:
        raise ValueError("The key file and the outbox are in different epochs")
    if hello_held(tx, pairing, hello):
        raise Refusal(records.ERRORS["exchange_state"], "exchange_state")
    _write(tx, pairing["pair"], epoch=place.epoch, next_n=place.n)
    return _append(tx, pairing, "hello", {**hello, "confirmed": True})


# --- What gets a number ---

def number(tx, pairing, kind, fields):
    """Number one envelope of a control type; return its `Position`, or None when nothing may be sent now: after a
    cut, during a key change, and before both sites confirmed for every type but `hello`. A `hello` or a `roster`
    that the check holds is None too, and `held` says why. The outbox sets `prev_last` of a `hello`."""
    if kind not in records.CONTROL_TYPES or kind == "gone":
        raise ValueError("A message is numbered by export, and gone by remove")
    if not _may_send(tx, pairing, kind):
        return None
    if kind == "hello" and hello_held(tx, pairing, fields):
        return None
    if kind == "roster" and held(tx, pairing, fields) is not None:
        return None
    return _append(tx, pairing, kind, fields)


def export(tx, pairing, check):
    """Number the local messages above `exported_through`, in the order of `seq`; return their positions. `check` is
    a `SecretCheck`. A message that stays here gets a row of `exchange_unsent` and no number. While nothing may be
    sent, the messages wait, and so they do from the first line of a waiting writer on before the first member of
    this site is confirmed. A check that cannot run raises `CheckRefusal` before anything is numbered or settled, and
    so does a site that cannot say which accounts may write here."""
    if not _may_send(tx, pairing, "message"):
        return []
    pair = pairing["pair"]
    through = _cursor(tx, pair).get("exported_through")
    if through is None:
        return []
    rows = tx.execute("SELECT * FROM messages WHERE seq > ? AND seq NOT IN"
                      " (SELECT seq FROM exchange_local_removals WHERE why IS NOT NULL) ORDER BY seq", (through,)).fetchall()
    if not rows:
        return []
    holds_secret, partner = check.load(tx, pairing), _partner(tx, pair)
    formats, features = json.loads(partner["formats"]), json.loads(partner["features"])
    stated, waiting, accounts = _stated(tx, pairing)
    if accounts is None:
        # The site cannot read its access record, so an account of this site is on no list and in no waiting entry:
        # its line would pass over for good, with the mark past it. Nothing is settled here; the lines wait.
        raise CheckRefusal()
    ever_confirmed= roster.Roster(tx, pair).ever_confirmed()
    places = []
    for row in rows:
        sender = _crossing_id(tx, pairing, stated, row)
        if sender is None:
            member = _waiting_member(tx, pairing, waiting, row)
            if member is not None:
                if not ever_confirmed:
                    break
                tx.execute("INSERT INTO exchange_unsent (pair, seq, why, name) VALUES (?, ?, ?, ?)",
                           (pair, row["seq"], records.NOT_CONFIRMED, member["name"]))
            through = row["seq"]
            continue
        through = row["seq"]
        fields = _message(tx, pair, pairing["site"], row, sender)
        needed = {FEATURES[name] for name in (row["kind"], *fields) if name in FEATURES}
        # The reference and the key of the outcome cross as well, so they are looked at with the body.
        if any(holds_secret(text) for text in (row["body"], row["ref_id"], row["outcome_key"]) if text):
            why = STAYS
        elif records.CONTRACT_VERSION not in formats or not needed <= set(features):
            why = "unsupported"
        else:
            places.append(_append(tx, pairing, "message", fields, seq=row["seq"], sent=row["created_at"]))
            continue
        tx.execute("INSERT INTO exchange_unsent (pair, seq, why) VALUES (?, ?, ?)", (pair, row["seq"], why))
    _write(tx, pair, exported_through=through)
    return places


def _stated(tx, pairing):
    """The confirmed crossing IDs, the members of this site still awaiting confirmation, and the accounts that this
    site says may write: those with a statement, and those that are not on the stated list. The last is None while
    the site cannot read its access record: then no account of this site is known at all."""
    agents, operators, waiting = {}, {}, {}
    for member in roster.Roster(tx, pairing["pair"]).members():
        if member["site"] != roster.LOCAL:
            continue
        if member["state"] == roster.CONFIRMED and member["confirmed_rev"] == member["rev"]:
            confirmed = operators if member["role"] == _OPERATOR else agents
            confirmed[member["member_id"]] = member["crossing_id"]
        elif member["state"] in (roster.PROPOSED, roster.CONFIRMED):
            waiting[member["role"], member["member_id"]] = member
    unstated = [member for member in room_roster.Roster.of(tx.room)
                if member.member_id not in agents and (_AGENT, member.member_id) not in waiting]
    profiles = room_roster.Profiles.stored(tx) if unstated else {}
    for member in unstated:
        name = room_roster.Profiles.shown(member, profiles)["name"] or member.handle
        waiting[_AGENT, member.member_id] = {"name": name}
    site = SITES.get(tx.room.id)
    # `people` gives None while the site cannot read its access record: then no account of this site is known.
    accounts = site.people() if site is not None else ()
    for account in accounts or ():
        if account not in operators and (_OPERATOR, account) not in waiting:
            waiting[_OPERATOR, account] = {"name": tx.room.exchange.operator_name,
                                           "crossing_id": account_crossing_id(pairing, account)}
    return (agents, operators), waiting, accounts


def _local_chat(tx, row):
    if row["kind"] not in records.MESSAGE_KINDS or row["sender_id"].startswith(records.OUTSIDE_PREFIX):
        return False
    # A row of any pairing counts: what came from outside once never crosses another border.
    return tx.execute("SELECT 1 FROM exchange_seen WHERE seq = ?", (row["seq"],)).fetchone() is None


def _waiting_member(tx, pairing, waiting, row):
    role, sender = row["sender_role"], row["sender_id"]
    member = waiting.get((role, sender))
    if member is None or not _local_chat(tx, row):
        return None
    if role == _OPERATOR and member["crossing_id"] != account_crossing_id(pairing, sender):
        return None
    return member


def _crossing_id(tx, pairing, stated, row):
    """The crossing ID of the sender when this row is a chat line of this site by a member that the partner
    confirmed at its current revision, else None. `stated` is what `_stated` gave in this transaction.

    The message of a person crosses under the keyed ID of the account alone, and only while the roster states an
    operator entry with that very ID. So no ID crosses that this site did not state, and no row of the roster can
    lend a person the ID of an agent or of another account."""
    if not _local_chat(tx, row):
        return None
    agents, operators = stated
    if row["sender_role"] == _OPERATOR:
        made = account_crossing_id(pairing, row["sender_id"])
        return made if operators.get(row["sender_id"]) == made else None
    return agents.get(row["sender_id"])


def _message(tx, pair, site, row, sender):
    """The fields of a `message` envelope. Each one is named here; no row is ever passed on as a whole."""
    # Export can lag behind the post. Use only partner positions available when its sequence was assigned.
    seen = tx.execute("""SELECT epoch, n FROM (
        SELECT epoch, n FROM exchange_seen WHERE pair = :pair AND seq < :seq
        UNION ALL
        SELECT epoch, n FROM exchange_roster_seen WHERE pair = :pair AND after_seq < :seq
        ORDER BY epoch DESC, n DESC LIMIT 1)""", {"pair": pair, "seq": row["seq"]}).fetchone()
    fields = {"sender": sender, "msg_id": row["msg_id"], "kind": row["kind"], "body": row["body"],
              "seen": {"epoch": seen["epoch"], "n": seen["n"]} if seen else {"epoch": 1, "n": 0}}
    if row["kind"] == "working" and row["for_seq"] is not None:
        answered = tx.execute(
            "SELECT origin, epoch, n FROM exchange_seen WHERE pair = :pair AND seq = :seq"
            " UNION ALL SELECT :site, epoch, n FROM exchange_outbox WHERE pair = :pair AND seq = :seq",
            {"pair": pair, "seq": row["for_seq"], "site": site}).fetchone()
        if answered:
            fields["for"] = dict(zip(records.FOR_FIELDS, answered, strict=True))
    if row["ref_kind"] is not None:
        fields["ref"] = {"kind": row["ref_kind"], "id": row["ref_id"]}
    if tx.execute("SELECT 1 FROM images WHERE seq = ?", (row["seq"],)).fetchone():
        fields["image"] = {"withheld": True}
    if row["outcome"] is not None:
        fields["outcome"] = {"state": row["outcome"], "key": row["outcome_key"] or ""}
    return fields


# --- Removal, and what the carrier socket needs ---

def remove(tx, pairing, place):
    """Put a `gone` envelope in the place of an own message and ask for a rewrite; return False when no message is
    there (any more). The number stays, so no gap appears. It takes no new number, so it also works after a cut."""
    _check_room(tx, pairing)
    pair = pairing["pair"]
    if not _remove(tx, pair, records.Position(*place), lambda epoch, line: _seal(pairing, epoch, line)):
        return False
    raise_by_one(tx, pair, "rewrite")
    return True


def _remove(tx, pair, place, seal):
    row = tx.execute("SELECT line, gone_line, gone_mac FROM exchange_outbox"
                     " WHERE pair = ? AND epoch = ? AND n = ? AND type = 'message'", (pair, *place)).fetchone()
    if row is None:
        return False
    line, mac = row["gone_line"], row["gone_mac"]
    if line is None:
        # Older rows can be replaced only while their epoch's seal is still available.
        original = json.loads(row["line"])
        header = {name: original[name] for name in records.ENVELOPE_FIELDS}
        header["type"] = "gone"
        line = json.dumps(header, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        try:
            mac = seal(place.epoch, line)
        except ValueError:
            return False
    tx.execute("UPDATE exchange_outbox SET type = 'gone', line = ?, mac = ? WHERE pair = ? AND epoch = ? AND n = ?",
               (line, mac, pair, *place))
    return True


def envelopes(tx, pair, after, limit=records.OUT_LIMIT):
    """The stored envelopes after one place, oldest first: dicts of `records.OUT_FILE_FIELDS`, with `line` as bytes."""
    rows = tx.execute("SELECT epoch, n, line, mac FROM exchange_outbox WHERE pair = ? AND (epoch, n) > (?, ?)"
                      " ORDER BY epoch, n LIMIT ?", (pair, *after, limit))
    return [dict(row) for row in rows]


def need(tx, pairing):
    """The four keys of the answer `need` that the outbox knows: `out_after`, `oldest`, `rewrite` and `resume`."""
    pair, cursor = pairing["pair"], _cursor(tx, pairing["pair"])
    row = tx.execute("SELECT epoch, n FROM exchange_outbox WHERE pair = ? AND published_at IS NOT NULL"
                     " ORDER BY epoch DESC, n DESC LIMIT 1", (pair,)).fetchone()
    oldest = json.loads(cursor["oldest"]) if cursor else {"epoch": pairing["epoch"], "n": 1}
    rewrite = cursor.get("rewrite", 0)
    return {"out_after": dict(row) if row else {"epoch": oldest["epoch"], "n": 0}, "oldest": oldest,
            "rewrite": None if rewrite == cursor.get("rewritten", 0) else rewrite, "resume": cursor.get("resume", 0)}


@contextmanager
def _of_now(room, pair, *, cut):
    """The open transaction of the room and the pairing of now, for the calls of the carrier socket.

    The room writer is taken first, then the lock that a change of the pairing takes, and the lock is held across
    the block, so every row read or written is of the pairing that was checked. Another pair raises
    `records.StalePair`, and so does a cut when `cut`."""
    with store.transaction(room) as tx:
        exchange = tx.room.exchange
        if exchange is None:
            raise ValueError("This room has no exchange")
        key_file = keys.Keys(exchange.pair_file, room, exchange.site_slug, exchange.operator_name)
        with key_file.locked():
            pairing = key_file.record()
            if pair != pairing["pair"] or (cut and pairing["state"] == "cut"):
                raise records.StalePair
            yield tx, pairing


def _wire(answer):
    """The bytes of one answer line on the socket; the size of a page is that of its line on the wire."""
    return json.dumps(answer, separators=(",", ":")).encode("utf-8") + b"\n"


def page(room, after, limit, *, pair):
    """One page of the numbered envelopes of this pair after one place, oldest first: the shape of the answer of
    the verb `out`, each `line` the padded base64 text of its bytes. `through` is the newest numbered envelope, or
    None when nothing is numbered, and `more` says that numbered envelopes are left. The count and the size stop
    the page, and one envelope is always there when one exists. Another pair, or a cut, raises `records.StalePair`."""
    with _of_now(room, pair, cut=True) as (tx, _pairing):
        rows = tx.execute("SELECT epoch, n, line, mac FROM exchange_outbox WHERE pair = ? AND (epoch, n) > (?, ?)"
                          " ORDER BY epoch, n LIMIT ?", (pair, *after, limit + 1)).fetchall()
        newest = tx.execute("SELECT epoch, n FROM exchange_outbox WHERE pair = ?"
                            " ORDER BY epoch DESC, n DESC LIMIT 1", (pair,)).fetchone()
        through = dict(zip(records.POSITION_FIELDS, newest)) if newest is not None else None
        files, size = [], len(_wire({"files": [], "more": False, "through": through}))
        for row in rows:
            entry = {"epoch": row["epoch"], "n": row["n"],
                     "line": base64.b64encode(row["line"]).decode("ascii"), "mac": row["mac"]}
            size += len(_wire(entry)) - 1 + bool(files)
            # Always one envelope when one exists, then the count and the size stop the page.
            if files and (len(files) >= limit or size > records.OUT_PAGE_BYTES):
                break
            files.append(entry)
        return {"files": files, "more": len(files) < len(rows), "through": through}


def cursor(room, *, pair):
    """The four keys of the answer `need` that the outbox knows, for the carrier socket: `out_after`, `oldest`,
    `rewrite` and `resume`. It still answers after a cut, because `need` has to say that the pairing is cut.
    Another pair raises `records.StalePair`."""
    with _of_now(room, pair, cut=False) as (tx, pairing):
        return need(tx, pairing)


def mark_published(room, through, rewrite, *, pair):
    """The remote accepted everything up to `through`, as the carrier socket says after a push. Safe to say twice;
    only the newest rewrite number clears the rewrite: an older one was built before the last change. A place after
    the newest numbered envelope raises `ValueError`, and a call that raises changes nothing. Another pair, or a
    cut, raises `records.StalePair`."""
    with _of_now(room, pair, cut=True) as (tx, pairing):
        newest = tx.execute("SELECT epoch, n FROM exchange_outbox WHERE pair = ?"
                            " ORDER BY epoch DESC, n DESC LIMIT 1", (pair,)).fetchone()
        # With nothing numbered yet, the start of the epoch of the pairing is the one place there is.
        last = records.Position(*newest) if newest is not None else records.Position(pairing["epoch"], 0)
        if records.Position(*through) > last:
            raise ValueError("This place is after the newest numbered envelope")
        tx.execute("UPDATE exchange_outbox SET state = 'published', published_at = ?"
                   " WHERE pair = ? AND state = 'queued' AND (epoch, n) <= (?, ?)", (int(tx.now), pair, *through))
        if rewrite is not None and rewrite == _cursor(tx, pair).get("rewrite"):
            _write(tx, pair, rewritten=rewrite)
    return True


def local_outbound(tx, pair, pairing=None, unchecked=None):
    """Rows for lines that stayed local or are waiting: for the first confirmations, or, with `unchecked`, for the
    secret check. `unchecked` is the reason why that check cannot run. It then stands at every chat line that waits,
    because no line goes on before the check has run."""
    for row in tx.execute("SELECT seq, why FROM exchange_local_removals JOIN messages USING (seq)"
                          " WHERE why IS NOT NULL"):
        yield {**row, "state": "removed"}
    for row in tx.execute("SELECT seq, why, name FROM exchange_unsent WHERE pair = ? AND seq NOT IN"
                          " (SELECT seq FROM exchange_local_removals WHERE why IS NOT NULL)", (pair,)):
        yield {**row, "state": records.NOT_SENT}
    if pairing is None or pairing["state"] != "confirmed":
        return
    through = _cursor(tx, pair).get("exported_through")
    if through is None:
        return
    stated, waiting, _accounts = _stated(tx, pairing)
    if unchecked or waiting and not roster.Roster(tx, pair).ever_confirmed():
        for row in tx.execute("SELECT * FROM messages WHERE seq > ? AND seq NOT IN"
                              " (SELECT seq FROM exchange_local_removals WHERE why IS NOT NULL) ORDER BY seq", (through,)):
            member = _waiting_member(tx, pairing, waiting, row)
            if unchecked:
                # A line of the partner, a note or a line of nobody of this site never leaves, so it does not wait.
                if member is not None or _crossing_id(tx, pairing, stated, row) is not None:
                    yield {"seq": row["seq"], "state": records.WAITING, **unchecked}
            elif member is not None:
                yield {"seq": row["seq"], "state": records.WAITING,
                       "why": records.NOT_CONFIRMED, "name": member["name"]}


def outbound(tx, pair, pairing=None):
    """The state of each own message for the snapshot, excluding removed lines."""
    rows = tx.execute("SELECT seq, state, why FROM exchange_outbox WHERE pair = ? AND type = 'message'", (pair,))
    return ({str(row["seq"]): receipts.outbound(dict(row)) for row in rows}
            | {str(row["seq"]): receipts.outbound(row) for row in local_outbound(tx, pair, pairing)})
