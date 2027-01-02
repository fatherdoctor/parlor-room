"""Receive one carrier offer in one room transaction (exchange design 3.3 to 3.9)."""

import hashlib
import json
from contextlib import ExitStack, contextmanager

from .. import exchange
from ..audit import audit
from ..room import in_order, members, mentions, mutes, pipeline, policy, rate, store, triggers
from ..site_config import RoomMember
from . import api_settings, envelope, keys, receipts, records, retention
from .roster import AGENT, LOCAL, OUTSIDE, Roster


MAX_INTEGER = (1 << 63) - 1
OPEN, HELD, CLOSED = records.STREAM_STATES
INVITED, ACCEPTED, CONFIRMED, CUT = records.PAIR_STATES
FAILURES = (*store.DATABASE_ERRORS, pipeline.Refusal, exchange.NotBuilt)


def ensure_schema(tx):
    for name in ("exchange_streams", "exchange_seen"):
        table = records.TABLES[name]
        columns = ", ".join(f"{field} NOT NULL" if field in table.primary else field for field in table.columns)
        tx.execute(f"CREATE TABLE IF NOT EXISTS {name} ({columns}, PRIMARY KEY ({', '.join(table.primary)}))")
    tx.execute("CREATE INDEX IF NOT EXISTS exchange_seen_seq ON exchange_seen(seq)")
    # Earlier databases have no stored position for the messages they already took.
    columns = {row["name"] for row in tx.execute("PRAGMA table_info(exchange_seen)")}
    for field in ("seen_epoch", "seen_n"):
        if field not in columns:
            tx.execute(f"ALTER TABLE exchange_seen ADD COLUMN {field} INTEGER")
    tx.execute("INSERT INTO schema_versions (module, version) VALUES ('exchange.inbox', 2)"
               " ON CONFLICT(module) DO UPDATE SET version=excluded.version WHERE version<excluded.version")


def _count(tx, reason):
    day = int(tx.now // 86400)
    tx.execute("INSERT INTO exchange_counts (reason, day, count) VALUES (?, ?, 1) "
               "ON CONFLICT(reason, day) DO UPDATE SET count=count+1", (reason, day))
    tx.execute("DELETE FROM exchange_counts WHERE day <= ?", (day - records.COUNT_DAYS,))


def _fits(payload):
    # Unknown types can nest arbitrary arrays. Only the top-level extension is opaque.
    stack = [v for k, v in payload.items() if k != records.FREE_FIELD]
    while stack:
        value = stack.pop()
        if isinstance(value, dict):
            stack.extend(value.values())
        elif isinstance(value, list):
            stack.extend(value)
        elif type(value) is int and not -MAX_INTEGER - 1 <= value <= MAX_INTEGER:
            return False
    return True


def _read(value, row, offer):
    result = envelope.read(value, row["pair"], *offer, own_slug=row["site_slug"])
    if result.verdict in ("bad_mac", "too_large") or result.verdict == "shape" and result.sent is None:
        return result
    # read omits the payload of a refusal. Inspect only bytes it has authenticated.
    data = result.payload or json.loads(offer.line)
    if not _fits(data):
        return envelope.Reading("shape")
    if result.verdict == "newer_format":
        # The version check in read precedes even the position check.
        if (data.get("pair") != row["pair"] or data.get("origin") != offer.origin
                or type(data.get("epoch")) is not int or type(data.get("n")) is not int
                or (data["epoch"], data["n"]) != (offer.epoch, offer.n)):
            return envelope.Reading("shape")
    if result.payload and result.type == "tombstone":
        if records.Position(**data["target"]) >= records.Position(offer.epoch, offer.n):
            return result._replace(verdict="shape", payload=None)
    return result


@contextmanager
def _transaction(room_id, pair):
    # Acquire the writer first, but keep the pairing locked through commit and publication.
    with ExitStack() as locks:
        with store.transaction(room_id) as tx:
            config = tx.room.exchange
            file = keys.Keys(config.pair_file, room_id, config.site_slug, config.operator_name, clock=lambda: tx.now)
            locks.enter_context(file.locked())
            row = file.record()
            if row["pair"] != pair:
                raise records.StalePair
            session = _Session(tx, file, row)
            yield session
        session.publish()


class _Session:
    def __init__(self, tx, file, row):
        self.tx, self.file, self.row = tx, file, row
        self.pair, self.origin, self.epoch = row["pair"], row["partner"], row["epoch"]
        self.roster = Roster(tx, self.pair)
        self.intent = file.intent_record() if "next" in row else None
        self.pending = self.intent and self.intent["revision"] + 1 == row["revision"]
        self.distrust = self.intent and row["next"]["distrust"]
        self.bounds = {old["epoch"]: old["last"] for old in row["closed"]}
        self.switch = None
        self.drained = []
        self.wake = None

    def stream(self, epoch):
        found = self.tx.execute("SELECT * FROM exchange_streams WHERE pair=? AND origin=? AND epoch=?",
                                (self.pair, self.origin, epoch)).fetchone()
        if found:
            return dict(found)
        return dict(pair=self.pair, origin=self.origin, epoch=epoch, need=1, newest_verified=0,
                    state=OPEN, held_why=None, held_n=None, oldest_offered=1, newer=None)

    def save(self, stream):
        fields = records.TABLES["exchange_streams"].columns
        self.tx.execute(f"INSERT OR REPLACE INTO exchange_streams ({','.join(fields)}) "
                        f"VALUES ({','.join('?' for _ in fields)})", tuple(stream[k] for k in fields))

    def listed(self):
        if self.origin is None:
            return []
        epochs = {self.epoch, *self.bounds}
        epochs.update(row[0] for row in self.tx.execute(
            "SELECT epoch FROM exchange_streams WHERE pair=? AND origin=?", (self.pair, self.origin)))
        if self.pending:
            epochs.add(self.intent["epoch"])
        result = []
        for epoch in sorted(epochs):
            stream = self.stream(epoch)
            item = {k: stream[k] for k in records.NEED_STREAM_FIELDS}
            if self.distrust and epoch <= self.epoch:
                item["state"] = CLOSED
            if item["newer"] is not None:
                item["newer"] = records.Position(epoch, item["newer"])._asdict()
            result.append(item)
        return result

    def remember(self, name, value):
        self.tx.execute("INSERT OR REPLACE INTO room_meta (key,value) VALUES (?,?)",
                        (f"exchange_{name}:{self.pair}", str(value)))

    def recalled(self, name):
        row = self.tx.execute("SELECT value FROM room_meta WHERE key=?",
                              (f"exchange_{name}:{self.pair}",)).fetchone()
        return row[0] if row else None

    def pending_bound(self):
        """The last number of the current epoch, once the hello of the next one is committed, or None."""
        last = self.recalled(f"prev_last:{self.intent['epoch']}") if self.pending else None
        return None if last is None else int(last)

    def recover(self):
        """A committed first hello is the authority to finish a switch after a stop."""
        if self.row["state"] != CONFIRMED:
            return
        if self.pending:
            last = self.pending_bound()
            if last is None:
                return
            self.switch = (self.pair, self.intent["epoch"], last, self.stream(self.epoch)["need"] - 1)
        if not self.intent or self.switch and not self.distrust:
            for epoch, last in self.bounds.items():
                if self.stream(epoch)["need"] > last:
                    self.drained.append((self.pair, epoch, last))

    def publish(self):
        if self.switch:
            pair, epoch, last, settled = self.switch
            self.file.switch(pair, epoch, last, settled=settled)
        for args in self.drained:
            self.file.drained(*args)

    def stranger(self, offer):
        if (self.row["state"] != INVITED or offer.origin == self.row["site"]
                or not isinstance(offer.origin, str) or not records.SITE_ID.fullmatch(offer.origin)):
            return "origin"
        if self.tx.now >= self.row["invited"] + records.INVITATION_SECONDS:
            return "origin" if self.origin else "unpaired"
        if offer.epoch == self.epoch and offer.n == 1:
            value = keys.send_key(bytes.fromhex(self.row[records.PAIR_FILE_PRIVATE[0]]),
                                  self.pair, offer.origin, offer.epoch)
            reading = _read(value, self.row, offer)
            if reading.verdict:
                return "origin" if self.origin else reading.verdict
        refused = self.file.pin(*offer)
        if self.file.second_origin:
            self.remember("second_origin", self.file.second_origin)
        if refused is None:
            self.row = self.file.record()
            self.origin = self.row["partner"]
        return refused

    def check(self, offer, tip):
        if self.row["state"] == CUT:
            return CUT
        if offer.origin is None:
            return "origin"
        if offer.origin != self.origin:
            refused = "origin" if tip else self.stranger(offer)
            if refused:
                return refused
        epoch, n = offer.epoch, offer.n
        if (type(epoch) is not int or not 1 <= epoch <= records.MAX_EPOCH
                or type(n) is not int or not 1 <= n <= MAX_INTEGER):
            return "shape"
        if epoch == self.epoch and self.pending:
            # A stop between the hello commit and the file switch cannot extend the old epoch.
            last = self.pending_bound()
            if last is not None and n > last and not self.distrust:
                return "epoch_closed"
        if epoch > self.epoch:
            if epoch != self.row.get("next", {}).get("epoch"):
                return "epoch_closed"
            if not self.pending or n != 1:
                return "unpaired"
        elif self.distrust or epoch <= int(self.recalled("distrusted") or 0):
            return "distrusted"
        elif epoch < self.epoch and n > self.bounds.get(epoch, 0):
            return "epoch_closed"
        return None

    def hold(self, stream, n, why):
        if n <= stream["need"]:
            stream.update(state=HELD, held_why=why, held_n=n)
            self.save(stream)
            _count(self.tx, why)
        return why

    def receive(self, offer, *, tip=False):
        refused = self.check(offer, tip)
        if refused:
            return refused
        origin, epoch, n, line, mac = offer
        stream = self.stream(epoch)
        if not tip and stream["state"] == HELD:
            return "held"
        if len(line) > records.MAX_LINE:
            return "too_large" if tip else self.hold(stream, n, "too_large")
        pending = epoch > self.epoch
        seen = None
        if not tip:
            seen = self.tx.execute("SELECT digest,type,verdict FROM exchange_seen "
                                   "WHERE pair=? AND origin=? AND epoch=? AND n=?",
                                   (self.pair, origin, epoch, n)).fetchone()
            if not seen:
                if n < stream["need"]:
                    return "old"
                if n > stream["need"] or not pending and any(
                        old < epoch and self.stream(old)["need"] <= last for old, last in self.bounds.items()):
                    return "gap"
        value = self.file.receive_key(origin, epoch, n)
        reading = _read(value, self.row, offer)
        why = reading.verdict
        if why == "newer_format":
            stream["newer"] = max(stream["newer"] or 0, n)
            if tip:
                self.save(stream)
        if why in records.VERDICTS_HOLDING:
            return why if tip else self.hold(stream, n, why)
        if seen:
            if seen["digest"] == hashlib.sha256(line).hexdigest():
                return "duplicate"
            if why == "shape":
                return why
            if reading.type == "gone" or seen["type"] == "gone" and seen["verdict"] != "shape":
                return "duplicate"
            return self.hold(stream, n, "fork")
        if pending or self.row["state"] != CONFIRMED or not (self.roster.partner() or {}).get("confirmed"):
            # A settling word would tell the carrier to leave the first hello behind.
            if why or reading.type != "hello" or pending and not reading.payload["confirmed"]:
                return "unpaired"
        # A valid header suffices for a tip even when this release cannot read the body.
        if reading.sent is not None:
            stream["newest_verified"] = max(stream["newest_verified"], n)
        if tip:
            if reading.sent is None:
                return why
            self.save(stream)
            return stream["newest_verified"]
        seq = None
        if why is None:
            why, seq = self.apply(stream, reading.payload)
        return self.settle(stream, line, reading, why or "taken", seq)

    def settle(self, stream, line, reading, verdict, seq=None):
        epoch, n = stream["epoch"], stream["need"]
        seen = reading.payload["seen"] if seq is not None and reading.type == "message" else {}
        self.tx.execute("""INSERT INTO exchange_seen
            (pair,origin,epoch,n,digest,type,sender,sender_site,hop,verdict,seq,sent,taken_at,seen_epoch,seen_n)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (self.pair, self.origin, epoch, n, hashlib.sha256(line).hexdigest(), reading.type,
                         reading.sender, self.row["partner_slug"], records.HOP_INBOUND, verdict,
                         seq, reading.sent, int(self.tx.now), seen.get("epoch"), seen.get("n")))
        if verdict != "taken":
            _count(self.tx, verdict)
        if verdict == "skipped":
            triggers.Room.notify(self.tx, f"exchange_skip:{self.pair}:{epoch}:{n}",
                                 f"Skipped outside message {epoch}/{n}.")
        # The key file does not list the current epoch as closed until its switch is complete.
        bound = self.pending_bound() if epoch == self.epoch else self.bounds.get(epoch)
        stream.update(need=n + 1, held_why=None, held_n=None, state=CLOSED if bound == n else OPEN)
        self.save(stream)
        if n > records.VERDICTS_KEPT:
            self.tx.execute("""DELETE FROM exchange_seen WHERE pair=? AND origin=? AND epoch=? AND n<=?
                AND NOT EXISTS (SELECT 1 FROM messages WHERE messages.seq=exchange_seen.seq)""",
                            (self.pair, self.origin, epoch, n - records.VERDICTS_KEPT))
        return verdict

    def apply(self, stream, payload):
        # A permanent room refusal settles the number, but none of its partial effects.
        self.tx.execute("SAVEPOINT effect")
        try:
            if payload["type"] == "message":
                result = self.message(payload)
            else:
                self.control(stream, payload)
                result = None, None
        except pipeline.Refusal as error:
            if error.code not in (409, 422):
                raise
            self.tx.execute("ROLLBACK TO effect")
            result = "shape", None
        self.tx.execute("RELEASE effect")
        return result

    def control(self, stream, data):
        tx, kind = self.tx, data["type"]
        if kind == "hello":
            self.roster.hello(data)
            if data["epoch"] > self.epoch:
                last = data["prev_last"]
                self.remember(f"prev_last:{data['epoch']}", last)
                if self.distrust:
                    self.remember("distrusted", self.epoch)
                for epoch in (*self.bounds, self.epoch):
                    old = self.stream(epoch)
                    if self.distrust or old["need"] > self.bounds.get(epoch, last):
                        old.update(state=CLOSED, held_n=None, held_why=None)
                    self.save(old)
        elif kind == "roster":
            self.roster.receive(data, pairing=self.row)
            if (self.roster.partner() or {}).get("confirmed"):
                # Several rosters between two posts need only one boundary. Keep the last boundary
                # before the oldest retained message so delayed exports still know what was visible.
                tx.execute("""INSERT INTO exchange_roster_seen (pair, after_seq, epoch, n)
                    VALUES (?, COALESCE((SELECT seq FROM sqlite_sequence WHERE name='messages'), 0), ?, ?)
                    ON CONFLICT(pair, after_seq) DO UPDATE SET epoch=excluded.epoch, n=excluded.n
                    WHERE (excluded.epoch, excluded.n) > (exchange_roster_seen.epoch, exchange_roster_seen.n)""",
                           (self.pair, data["epoch"], data["n"]))
                tx.execute("""DELETE FROM exchange_roster_seen WHERE pair=? AND after_seq < (
                    SELECT MAX(after_seq) FROM exchange_roster_seen WHERE pair=?
                    AND after_seq < (SELECT MIN(seq) FROM messages))""", (self.pair, self.pair))
        elif kind == "receipt":
            rows = [dict(row) for row in tx.execute(
                "SELECT epoch,n,state,why FROM exchange_outbox WHERE pair=? AND epoch=?",
                (self.pair, data["through"]["epoch"]))]
            for row in receipts.apply(rows, data):
                tx.execute("UPDATE exchange_outbox SET state=?,why=? WHERE pair=? AND epoch=? AND n=?",
                           (row["state"], row["why"], self.pair, row["epoch"], row["n"]))
            # The partner settled every line up to `through`, also a line this receipt does not name; the state
            # of such a line stays, and `clean_up` reads it (`retention.remember_through`).
            retention.remember_through(tx, self.pair, records.Position(**data["through"]))
        elif kind == "tombstone":
            try:
                retention.tombstone(tx, self.pair, self.origin, records.Position(**data["target"]),
                                    label=self.row["partner_label"])
            except ValueError as error:
                raise pipeline.Refusal(422, "invalid_message") from error
        elif kind == "checkpoint":
            oldest = records.Position(**data["oldest"])
            retention.checkpoint(tx, self.pair, self.origin, oldest, label=self.row["partner_label"])
            if oldest.epoch == stream["epoch"]:
                stream["oldest_offered"] = max(stream["oldest_offered"], oldest.n)

    def message(self, data):
        crossing = data["sender"]
        if not self.roster.confirmed(crossing):
            return "unknown_member", None
        member = next(m for m in self.roster.members() if m["site"] == OUTSIDE and m["crossing_id"] == crossing)
        refused = exchange.module("border").allow(self.tx, data)
        if refused is not None:
            if refused not in records.NOT_TAKEN_REASONS:
                raise pipeline.Refusal(503, "exchange_unavailable")
            return refused, None
        sender = pipeline.Principal(member["member_id"], member["role"], OUTSIDE)
        ref = data.get("ref", {})
        ctx = pipeline.ExternalContext(self.tx.room.id, sender, data["msg_id"], data["body"], data["kind"],
                                       data["sent"], ref.get("kind"), ref.get("id"))
        gates = pipeline.real_gates()
        def asks(tx, stored, sender, sent):
            return self.exchange_asks(tx, stored, sender, sent, data["seen"])

        gates.exchange_asks = asks
        self.ordered = False
        stored = pipeline.external_post(gates, self.tx, ctx)
        if self.ordered:
            first = self.tx.execute("SELECT trigger_id FROM reply_triggers WHERE trigger_seq=? AND source=?",
                                    (stored.seq, records.TRIGGER_SOURCE)).fetchone()
            if first:
                triggers.Steps.begin(self.tx, first[0], 1)
        self.wake = (gates, ctx, stored)
        return None, stored.seq

    def exchange_asks(self, tx, stored, sender, sent, seen):
        """The pipeline checks operator, kind and freshness before calling this gate."""
        limits, _ = api_settings.read(tx)
        body = store.get(tx, stored.seq)["body"]
        # The exchange grant covers @everyone. The local parser also recognizes @all.
        everyone = limits["outside_everyone"] and any(
            handle.lower() == "everyone" for block in mentions.Block.split(body) for handle in block.handles())
        visible = {row[0] for row in tx.execute(
            "SELECT member_id FROM deliveries WHERE seq=? AND state='staged' AND offline=0", (stored.seq,))}
        rows = self.roster.members()
        active_rows = [m for m in rows if m["site"] == LOCAL and m["role"] == AGENT and m["asks"] and m["handle"]
                       and m["member_id"] in visible and m["state"] == CONFIRMED and m["confirmed_rev"] == m["rev"]]
        if everyone:
            local = [RoomMember(m["member_id"], m["handle"], "") for m in active_rows]
            order = policy.summary(tx).get("order") or ()
            targets = [m.member_id for m in in_order.Order.arranged(local, order)]
        else:
            stated = self.roster.stated_names()
            contested = {m["handle"].lower() for m in rows if m["site"] == OUTSIDE and m["handle"] and m["state"] != "refused"}
            current = {m.member_id: m.handle for m in members.roster(tx) if m.site == LOCAL}
            position = [seen["epoch"], seen["n"]]
            local = []
            for member in active_rows:
                handle, epoch, n = stated.get(member["crossing_id"], (None, 1, 0))
                member_id = member["member_id"]
                if (handle == member["handle"] == current.get(member_id)
                        and handle.lower() not in contested and position >= [epoch, n]):
                    local.append(RoomMember(member_id, handle, ""))
            targets = mentions.parse(body, local)
        eligible = [m for m in targets if policy.reply_allowed(tx, m, records.TRIGGER_SOURCE).allowed]
        busy = set()
        if everyone and triggers.Room.attaches(tx):
            # This message opens no trigger of its own for a member with an open ask, so the turn
            # cannot start there. A later member stays in the order: its ask can end before its turn.
            triggers.expire(tx)
            busy = {row[0] for row in tx.execute("SELECT member_id FROM reply_triggers WHERE state='open'")}
        asked = []
        for index, member_id in enumerate(eligible):
            if member_id in busy or not _charge(tx, limits, stored.seq, member_id, everyone):
                continue
            asked.append(member_id)
            if everyone:
                # Delivery row order is the room's durable turn order.
                self.ordered = True
                for target in eligible[index:]:
                    tx.execute("""INSERT OR REPLACE INTO deliveries (seq,member_id,state,offline,mentioned)
                        SELECT seq,member_id,state,offline,1 FROM deliveries WHERE seq=? AND member_id=?""",
                               (stored.seq, target))
                break
        return asked

    def advance(self):
        """Continue outside turns on the carrier pass. Local turns use a different trigger source."""
        tx = self.tx
        if self.row["state"] != CONFIRMED:
            return []
        steps = tx.execute("""SELECT t.*, s.sent, s.sender, MAX(t.round) FROM reply_triggers t
            JOIN exchange_seen s ON s.rowid=(SELECT MIN(rowid) FROM exchange_seen
                WHERE seq=t.trigger_seq AND pair=?)
            WHERE t.source=? AND t.round>0 AND EXISTS
            (SELECT 1 FROM deliveries d WHERE d.seq=t.trigger_seq AND d.mentioned=1
             AND NOT EXISTS (SELECT 1 FROM reply_triggers r WHERE r.trigger_seq=d.seq AND r.member_id=d.member_id))
            GROUP BY t.trigger_seq""", (self.pair, records.TRIGGER_SOURCE)).fetchall()
        opened = []
        for step in steps:
            seq = step["trigger_seq"]
            if step["state"] == "open":
                if not in_order.Turn.is_silent(step, policy.summary(tx), tx.now):
                    continue
                triggers.Steps.late(tx, step["trigger_id"])
            limits, _ = api_settings.read(tx)
            turn = in_order.Turn(tx, seq, step["source_sender_id"], step["round"])
            for row in turn.left():
                member = row["member_id"]
                # A missed turn is final, including a grant or clock check that no longer passes.
                if ((step["state"] != "cancelled" or step["closed_by"] == "member")
                        and row["state"] != "suppressed" and limits["outside_everyone"]
                        and abs(tx.now - step["sent"]) <= records.ASK_FRESH_SECONDS
                        and self.roster.confirmed(step["sender"])
                        and any(m["member_id"] == member and m["site"] == LOCAL and m["asks"]
                                for m in self.roster.members())
                        and self.roster.active(member) and members.active(tx, member)
                        and mutes.hides(tx, member, None) is False
                        and policy.reply_allowed(tx, member, records.TRIGGER_SOURCE).allowed
                        and _charge(tx, limits, seq, member, False)):
                    trigger = triggers.open(tx, member, seq, turn.sender_id, records.TRIGGER_SOURCE)
                    if trigger and tx.execute("SELECT 1 FROM reply_triggers WHERE trigger_id=? AND trigger_seq=?",
                                              (trigger, seq)).fetchone():
                        triggers.Steps.begin(tx, trigger, turn.round + 1)
                        opened.append(seq)
                        break
                tx.execute("UPDATE deliveries SET mentioned=0 WHERE seq=? AND member_id=?", (seq, member))
        return opened


def _charge(tx, limits, seq, member_id, everyone):
    # A rejected ask must leave room for the next eligible member.
    tx.execute("SAVEPOINT ask")
    action = f"{seq}:{member_id}"
    allowed = (rate.charge(tx, "external:member:" + member_id, action, limits["asks_per_member_hour"], 3600)
               and rate.charge(tx, "external:room", action, limits["asks_room_hour"], 3600)
               and (not everyone or rate.charge(tx, "external:everyone", action, 1,
                                                 records.OUTSIDE_EVERYONE_SECONDS)))
    if not allowed:
        tx.execute("ROLLBACK TO ask")
    tx.execute("RELEASE ask")
    return allowed


def second_origin(room_id, *, pair):
    """Owner diagnostic for an invitation used by two sites."""
    with _transaction(room_id, pair) as session:
        return session.recalled("second_origin")


def streams(room_id, *, pair):
    """Start a carrier pass, resume committed work and list streams oldest first, also after a cut."""
    with _transaction(room_id, pair) as session:
        session.recover()
        result = session.listed()
        opened = session.advance()
    for seq in opened:
        pipeline.signal_wake(pipeline.real_gates(), room_id, seq)
    return result


def tip(room_id, origin, epoch, n, line, mac, *, pair):
    try:
        with _transaction(room_id, pair) as session:
            result = session.receive(records.Offer(origin, epoch, n, line, mac), tip=True)
    except FAILURES:
        result = "full"
    if isinstance(result, int):
        return {"ok": True, "newest": result}
    return {"ok": False, "verdict": result}


def take(room_id, origin, epoch, n, line, mac, *, pair):
    try:
        with _transaction(room_id, pair) as session:
            verdict = session.receive(records.Offer(origin, epoch, n, line, mac))
            session.recover()
    except FAILURES:
        verdict = "full"
    audit(records.AUDIT_IN, verdict, room_id=room_id, code=verdict, count=1)
    if verdict == "taken" and session.wake:
        pipeline.external_wake(*session.wake)
    return verdict


def _release(room_id, origin, epoch, pair, held_n, skip):
    with _transaction(room_id, pair) as session:
        stream = session.stream(epoch)
        if (origin != session.origin or session.row["state"] == CUT or stream["state"] != HELD
                or session.distrust and epoch <= session.epoch or stream["held_n"] != held_n):
            raise ValueError("exchange_state")
        if skip:
            if (stream["held_why"] in records.UNSKIPPABLE or held_n != stream["need"]
                    or epoch > session.epoch or session.row["state"] != CONFIRMED):
                raise ValueError("exchange_state")
            session.settle(stream, b"", envelope.Reading(None), "skipped")
            session.recover()
            return "skipped"
        stream.update(state=OPEN, held_n=None, held_why=None)
        session.save(stream)


def skip(room_id, origin, epoch, *, pair, held_n):
    return _release(room_id, origin, epoch, pair, held_n, True)


def again(room_id, origin, epoch, *, pair, held_n):
    return _release(room_id, origin, epoch, pair, held_n, False)
