"""Exchange membership in the caller's room transaction (design sections 3.4 and 3.7)."""

import hmac
import json
import secrets

from ..room import triggers
from ..room.pipeline import Refusal
from ..site_config import chat_name_key
from . import records


LOCAL, OUTSIDE = records.MEMBER_SITES
PROPOSED, CONFIRMED, REFUSED, WITHDRAWN = records.MEMBER_STATES
AGENT, OPERATOR = records.MEMBER_ROLES
PROFILE = records.ROSTER_MEMBER_FIELDS[2:]
LIMIT = records.BORDER["max_outside_members"]
_LOCAL_VALUE = records.PAIR_FILE_PRIVATE[1]
_CONFIRMED_PREFIX = "exchange_confirmed:"
_EVER_CONFIRMED_PREFIX = "exchange_ever_confirmed:"


def account_crossing_id(pairing, account_id):
    """The crossing ID of one account of this site in this pairing (section 3.2): the keyed SHA-256 digest of the
    account ID under the local value of the key file, cut to 12 hex digits.

    Two accounts get two IDs, and one account the same ID at every message, so the partner can tell two people
    apart and learns of neither who it is. The local value never leaves this site and is new with each pairing:
    without it the digest of a guessed account ID cannot be made, and an ID of an earlier pairing names nobody
    in the next one."""
    made = hmac.new(bytes.fromhex(pairing[_LOCAL_VALUE]), account_id.encode("utf-8"), "sha256")
    return made.hexdigest()[:12]


def ensure_schema(tx):
    tx.execute("""CREATE TABLE IF NOT EXISTS exchange_partner (
        pair TEXT PRIMARY KEY, confirmed INTEGER NOT NULL DEFAULT 0, release TEXT NOT NULL DEFAULT '',
        formats TEXT NOT NULL DEFAULT '[]', features TEXT NOT NULL DEFAULT '[]', takes TEXT)""")
    tx.execute("""CREATE TABLE IF NOT EXISTS exchange_members (
        pair TEXT NOT NULL, site TEXT NOT NULL, crossing_id TEXT NOT NULL, member_id TEXT NOT NULL,
        rev INTEGER NOT NULL, confirmed_rev INTEGER, role TEXT NOT NULL, handle TEXT, name TEXT NOT NULL,
        look TEXT, kind TEXT, provider TEXT, model TEXT, state TEXT NOT NULL, asks INTEGER NOT NULL,
        changed_at REAL NOT NULL, PRIMARY KEY (pair, site, crossing_id))""")
    tx.execute("INSERT OR IGNORE INTO schema_versions (module, version) VALUES ('exchange.roster', 1)")
    if tx.execute("UPDATE schema_versions SET version=2 WHERE module='exchange.roster' AND version=1").rowcount:
        _restore_confirmation_history(tx)


def _restore_confirmation_history(tx):
    # Save legacy confirmations before the next roster can replace them.
    pairs = {key[len(_CONFIRMED_PREFIX):]
             for key, value in tx.execute("SELECT key, value FROM room_meta WHERE key GLOB ?",
                                          (_CONFIRMED_PREFIX + "*",))
             if json.loads(value)}
    # A previous export required a confirmed writer, even for a line that stayed local.
    for table in ("exchange_outbox", "exchange_unsent"):
        if tx.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
            pairs.update(row[0] for row in tx.execute(f"SELECT DISTINCT pair FROM {table} WHERE seq IS NOT NULL"))
    for pair in pairs:
        tx.execute("INSERT OR IGNORE INTO room_meta (key, value) VALUES (?, '1')",
                   (_EVER_CONFIRMED_PREFIX + pair,))


def _refuse(error):
    raise Refusal(records.ERRORS[error], error)


def common(local, partner):
    """Release labels are for display. Only advertised capabilities count."""
    return {field: set(local[field]).intersection(partner[field]) for field in ("formats", "features")}


def address(site_slug, handle):
    """Use the slug from the pairing, never a field supplied by a member."""
    return f"@{site_slug}/{handle}"


def _names(member):
    """What a reader can take for this member: the room's own key of the chat name, and the handle."""
    return {chat_name_key(member["name"]).strip(), member["handle"]} - {None}


def _clash(member, others):
    handle = member["handle"]
    name = chat_name_key(member["name"]).strip()
    # An invisible character would make a second name that looks like the first.
    if not name or name in records.RESERVED_HANDLES or not member["name"].isprintable():
        return True
    if handle is None:
        if member["role"] != OPERATOR:
            return True
    elif not records.ROOM_HANDLE.fullmatch(handle) or handle in records.RESERVED_HANDLES:
        return True
    # The operators of one site may share one name.
    return any((handle and handle == other["handle"])
               or ((member["role"] != OPERATOR or other["role"] != OPERATOR) and _names(member) & _names(other))
               for other in others)


def _proposal(row):
    return {"id": row["crossing_id"], "rev": row["rev"]}


def _profile(row):
    return {field: row[field] for field in PROFILE}


def _revision(value):
    if type(value) is not int or not 1 <= value < 2**63:
        _refuse("exchange_state")
    return value


class Roster:
    """Bound to one pair and one transaction. The inbox supplies verified, shape-checked payloads."""

    def __init__(self, tx, pair, *, max_outside_members=None):
        self.tx = tx
        self.pair = pair
        self.limit = max_outside_members
        # The hello flag and the partner's decisions are independent. A statement must never
        # write a local member row, even when the partner confirms a real local proposal.
        self._decisions = _CONFIRMED_PREFIX + pair
        self._ever_confirmed = _EVER_CONFIRMED_PREFIX + pair
        self._label = "exchange_partner_label:" + pair

    def hello(self, payload):
        self.tx.execute("""INSERT INTO exchange_partner (pair, confirmed, release, formats, features)
            VALUES (?, ?, ?, ?, ?) ON CONFLICT(pair) DO UPDATE SET confirmed=excluded.confirmed,
            release=excluded.release, formats=excluded.formats, features=excluded.features""",
                        (self.pair, payload["confirmed"], payload["release"],
                         json.dumps(payload["formats"]), json.dumps(payload["features"])))

        if payload.get("label"):
            self.tx.execute("INSERT OR REPLACE INTO room_meta (key, value) VALUES (?, ?)",
                            (self._label, payload["label"]))

    def partner(self):
        row = self.tx.execute("SELECT * FROM exchange_partner WHERE pair=?", (self.pair,)).fetchone()
        if row is None:
            return None
        result = dict(row)
        for field in ("formats", "features", "takes"):
            if row[field] is not None:
                result[field] = json.loads(row[field])
        return result

    def _rows(self, site):
        return [dict(row) for row in self.tx.execute(
            "SELECT * FROM exchange_members WHERE pair=? AND site=? AND state!=? ORDER BY rowid",
            (self.pair, site, WITHDRAWN))]

    def members(self):
        """Project the latest partner decisions onto local proposals for the page and room gates."""
        saved = self.tx.execute("SELECT value FROM room_meta WHERE key=?", (self._decisions,)).fetchone()
        decisions = json.loads(saved[0]) if saved else {}
        local = self._rows(LOCAL)
        for row in local:
            if decisions.get(row["crossing_id"]) == row["rev"]:
                row.update(state=CONFIRMED, confirmed_rev=row["rev"])
        return local + self._rows(OUTSIDE)

    def active(self, member_id):
        return any(row["member_id"] == member_id and row["state"] == CONFIRMED
                   and row["confirmed_rev"] == row["rev"] for row in self.members())

    def resolve(self, mention, *, sender_site, site_slug, partner_slug):
        """Resolve a parsed mention using the sender stamp and the two trusted site slugs."""
        if sender_site not in (site_slug, partner_slug) or site_slug == partner_slug:
            return None
        for row in self.members():
            if row["state"] != CONFIRMED or row["confirmed_rev"] != row["rev"] or not row["handle"]:
                continue
            slug = site_slug if row["site"] == LOCAL else partner_slug
            if (mention == address(slug, row["handle"])
                    or (slug == sender_site and mention == "@" + row["handle"])):
                return row["member_id"]
        return None

    def confirmed(self, crossing_id):
        """Inbox sender gate, with the same interface as FakeRoster."""
        return self.tx.execute("""SELECT 1 FROM exchange_members WHERE pair=? AND site=?
            AND crossing_id=? AND state=? AND confirmed_rev=rev""",
                               (self.pair, OUTSIDE, crossing_id, CONFIRMED)).fetchone() is not None

    def _save(self, row):
        columns = records.TABLES["exchange_members"].columns
        row["changed_at"] = self.tx.now
        # An update keeps the row's place: the order of the rows is the order of statements and of admission.
        self.tx.execute(f"INSERT INTO exchange_members ({','.join(columns)}) "
                        f"VALUES ({','.join('?' for _ in columns)}) ON CONFLICT(pair, site, crossing_id) "
                        f"DO UPDATE SET {','.join(f'{k}=excluded.{k}' for k in columns)}",
                        tuple(row[k] for k in columns))
        return row

    def _withdraw(self, row):
        row.update(state=WITHDRAWN, confirmed_rev=None, asks=0)
        self._save(row)

    def _used_id(self, crossing):
        return self.tx.execute("SELECT 1 FROM exchange_members WHERE crossing_id=?", (crossing,)).fetchone()

    def _new_id(self, reserved):
        while True:
            value = secrets.token_hex(6)
            if value not in reserved and not self._used_id(value):
                return value

    def sync_local(self, members, *, pairing=None):
        """Replace local proposals from trusted room profiles and operator account IDs.

        An operator profile uses only the room's public name. Supplying operators requires the current pairing
        record so its local value can key their account IDs before the partner sees the proposal.
        """
        members = list(members)
        ids = {m["member_id"] for m in members}
        if len(ids) != len(members) or any(i.startswith(records.OUTSIDE_PREFIX) for i in ids):
            _refuse("invalid_setting")
        existing = self.members()
        agent_count = sum(m["role"] == AGENT for m in members)
        outside = sum(r["role"] == AGENT and r["state"] == CONFIRMED for r in existing if r["site"] == OUTSIDE)
        if (len(members) > records.ROSTER_PEOPLE or agent_count >= records.ROOM_MEMBERS
                or outside + agent_count > records.ROOM_MEMBERS):
            _refuse("no_free_place")
        current = {r["member_id"]: r for r in existing if r["site"] == LOCAL}
        operators = {}
        for index, member in enumerate(members):
            role = member["role"]
            if role not in records.MEMBER_ROLES:
                _refuse("invalid_setting")
            if role == OPERATOR:
                if pairing is None or pairing["pair"] != self.pair:
                    _refuse("exchange_state")
                member_id = member["member_id"]
                crossing = account_crossing_id(pairing, member_id)
                row = current.get(member_id)
                if (crossing in operators.values()
                        or ((row is None or row["role"] != OPERATOR or row["crossing_id"] != crossing)
                            and self._used_id(crossing))):
                    _refuse("exchange_state")
                operators[member_id] = crossing
                member = {**dict.fromkeys(PROFILE), "member_id": member_id, "role": OPERATOR,
                          "name": self.tx.room.exchange.operator_name}
                members[index] = member
            if _clash(member, members[:index]):
                _refuse("handle_taken")
        for member_id, row in current.items():
            if member_id not in ids:
                self._withdraw(row)
        for member in members:
            member_id = member["member_id"]
            row = current.get(member_id)
            crossing = operators.get(member_id)
            if row and (row["role"] != member["role"] or (crossing and row["crossing_id"] != crossing)):
                self._withdraw(row)
                row = None
            if row is None:
                row = dict(pair=self.pair, site=LOCAL, crossing_id=crossing or self._new_id(operators.values()),
                           member_id=member_id, rev=0, state=PROPOSED, confirmed_rev=None, asks=0)
            elif _profile(row) == _profile(member):
                continue
            row.update(_profile(member), rev=row["rev"] + 1, state=PROPOSED, confirmed_rev=None)
            self._save(row)

        if pairing and pairing["state"] == CONFIRMED:
            self._admit(label=pairing["partner_label"])

    def statement(self, takes=None):
        """Only crossing identities and the public profile leave this site."""
        return {"members": [{**_proposal(r), **_profile(r)} for r in self._rows(LOCAL)],
                "confirmed": [_proposal(r) for r in self._rows(OUTSIDE)
                              if r["state"] == CONFIRMED and r["confirmed_rev"] == r["rev"]],
                "takes": None if takes is None else {k: takes[k] for k in records.TAKES_FIELDS}}

    def receive(self, payload):
        """Apply a whole statement. Missing proposals retire their IDs permanently."""
        # The inbox also checks the local pairing under its lock before accepting a roster.
        if not (self.partner() or {}).get("confirmed"):
            return
        proposals = payload["members"]
        ids = {m["id"] for m in proposals}
        if (len(ids) != len(proposals) or len(ids) > records.ROSTER_PEOPLE
                or sum(m["role"] == AGENT for m in proposals) >= records.ROOM_MEMBERS
                or any(not records.CROSSING_ID.fullmatch(i) for i in ids)
                or any(m["role"] not in records.MEMBER_ROLES for m in proposals)):
            _refuse("exchange_state")
        current = {r["crossing_id"]: r for r in self._rows(OUTSIDE)}
        for crossing_id, row in current.items():
            if crossing_id not in ids:
                self._withdraw(row)
        revised = set()
        for member in proposals:
            crossing_id = member["id"]
            rev = _revision(member["rev"])
            row = current.get(crossing_id)
            if row:
                if rev == row["rev"] and _profile(row) == _profile(member):
                    continue
                # Rewriting a revision or switching identities must not preserve admission.
                if rev <= row["rev"] or member["role"] != row["role"]:
                    self._withdraw(row)
                    continue
                # A refusal from an earlier release survives changes to the profile.
                if row["state"] == REFUSED:
                    continue
                if row["state"] == CONFIRMED:
                    revised.add(crossing_id)
            elif self.tx.execute("""SELECT 1 FROM exchange_members
                    WHERE pair=? AND site=? AND crossing_id=?""", (self.pair, OUTSIDE, crossing_id)).fetchone():
                continue
            self._save(dict(pair=self.pair, site=OUTSIDE, crossing_id=crossing_id,
                            member_id=records.OUTSIDE_PREFIX + crossing_id, rev=rev, confirmed_rev=None,
                            state=PROPOSED, asks=0, **_profile(member)))

        self._admit(revised)

        # Discard speculative confirmations so a future revision cannot start out authorized.
        offered = {(m["id"], _revision(m["rev"])) for m in payload["confirmed"]}
        accepted = {r["crossing_id"]: r["rev"] for r in self._rows(LOCAL)
                    if (r["crossing_id"], r["rev"]) in offered}
        self.tx.execute("INSERT OR REPLACE INTO room_meta (key, value) VALUES (?, ?)",
                        (self._decisions, json.dumps(accepted)))
        if accepted:
            self.tx.execute("INSERT OR REPLACE INTO room_meta (key, value) VALUES (?, '1')", (self._ever_confirmed,))
        takes = payload["takes"]
        self.tx.execute("""INSERT INTO exchange_partner (pair, takes) VALUES (?, ?)
            ON CONFLICT(pair) DO UPDATE SET takes=excluded.takes""",
                        (self.pair, None if takes is None else json.dumps(takes)))

    def ever_confirmed(self):
        """Whether the partner ever confirmed a member of this site in this pairing; never taken back."""
        return self.tx.execute("SELECT 1 FROM room_meta WHERE key=?", (self._ever_confirmed,)).fetchone() is not None

    def _capacity(self):
        from . import api_settings

        limit = self.limit
        if limit is None:
            limit = api_settings.read(self.tx)[0]["max_outside_members"]
        local = sum(row["role"] == AGENT for row in self._rows(LOCAL))
        return min(limit, LIMIT.ceiling, records.ROOM_MEMBERS - local)

    @staticmethod
    def _blocked(row, admitted, capacity):
        if _clash(row, admitted):
            return "handle_taken"
        if row["role"] == AGENT and sum(member["role"] == AGENT for member in admitted) >= capacity:
            return "no_free_place"
        return None

    def outside_blocks(self, rows):
        pending = [row for row in rows if row["site"] == OUTSIDE and row["state"] == PROPOSED]
        if not pending or not (self.partner() or {}).get("confirmed"):
            return {}
        admitted = [row for row in rows if row["site"] == OUTSIDE and row["state"] == CONFIRMED]
        capacity = self._capacity()
        return {row["crossing_id"]: self._blocked(row, admitted, capacity) for row in pending}

    def _admit(self, revised=(), *, label=None):
        if not (self.partner() or {}).get("confirmed"):
            return
        outside = self._rows(OUTSIDE)
        pending = [row for row in outside if row["state"] == PROPOSED]
        if not pending:
            return
        try:
            capacity = self._capacity()
        except Refusal as error:
            if error.error != "exchange_unavailable":
                raise
            # Keep the proposals so a repaired setting can make them eligible.
            return
        admitted = [row for row in outside if row["state"] == CONFIRMED]
        if label is None:
            saved = self.tx.execute("SELECT value FROM room_meta WHERE key=?", (self._label,)).fetchone()
            label = saved[0] if saved else self._paired_label()
        # Keep existing members ahead of proposals competing for a place.
        for row in sorted(pending, key=lambda member: member["crossing_id"] not in revised):
            if self._blocked(row, admitted, capacity):
                continue
            row.update(state=CONFIRMED, confirmed_rev=row["rev"])
            self._save(row)
            admitted.append(row)
            crossing = row["crossing_id"]
            if crossing not in revised:
                triggers.Room.notify(self.tx, f"exchange_join:{self.pair}:{crossing}",
                                     f'{row["name"]} of {label} joined.')

    def _paired_label(self):
        from . import keys

        config = self.tx.room.exchange
        key_file = keys.Keys(config.pair_file, self.tx.room.id, config.site_slug, config.operator_name)
        return key_file.peek()["partner_label"]

    def asks(self, member_id, on):
        row = next((r for r in self._rows(LOCAL) if r["member_id"] == member_id), None)
        if not row or row["role"] != AGENT or type(on) is not bool:
            _refuse("invalid_setting")
        row["asks"] = int(on)
        self._save(row)
        return next(r for r in self.members() if r["member_id"] == member_id)
