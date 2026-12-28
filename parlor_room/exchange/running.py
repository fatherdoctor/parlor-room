"""One registered exchange per room and the server's part of a carrier pass (design 8.1–8.2)."""

import json
from contextlib import ExitStack, contextmanager

from ..room import members, store, triggers, wake
from ..room.roster import Profiles
from ..version import version
from . import api, api_members, api_settings, envelope, inbox, keys, outbox, receipts, records, retention, roster


_sites = {}


def get(room_id):
    return _sites.get(room_id) if isinstance(room_id, str) else None


@contextmanager
def registered(room, settings):
    if room.id in _sites:
        raise ValueError("Exchange already running")
    site = Running(room, settings)
    site.start()
    _sites[room.id] = site
    try:
        yield site
    finally:
        del _sites[room.id]


def _profiles(tx, access):
    stored = Profiles.stored(tx)
    for member in members.roster(tx):
        if member.site != "local":
            continue
        profile = Profiles.shown(member, stored)
        yield dict(member_id=member.member_id, role="agent", handle=member.handle,
                   name=profile["name"] or member.handle, look=profile["look"], kind=member.kind,
                   provider=member.provider, model=None)
    for account in access.get("accounts", ()):
        if account["enabled"] and account["role"] in ("owner", "operator"):
            yield dict(member_id=account["id"], role="operator", handle=None,
                       name=tx.room.exchange.operator_name, look=None, kind=None, provider=None, model=None)


def _meta(tx, name):
    row = tx.execute("SELECT value FROM room_meta WHERE key=?", (name,)).fetchone()
    return json.loads(row[0]) if row else None


def _save(tx, name, value):
    tx.execute("INSERT OR REPLACE INTO room_meta (key,value) VALUES (?,?)", (name, json.dumps(value)))


def _receipts(tx, row, daily):
    pair = row["pair"]
    published = tx.execute("SELECT epoch,n,state,published_at FROM exchange_outbox"
                           " WHERE pair=? AND state='published'", (pair,))
    for moved in receipts.unconfirmed(map(dict, published), tx.now):
        tx.execute("UPDATE exchange_outbox SET state=? WHERE pair=? AND epoch=? AND n=?",
                   (moved["state"], pair, moved["epoch"], moved["n"]))

    name = "exchange_receipt:" + pair
    seen = tx.execute("SELECT * FROM exchange_seen WHERE pair=? AND origin=?", (pair, row["partner"])).fetchall()
    record = _meta(tx, name)
    written = receipts.start_pass(seen, record, tx.now)
    if daily and not written:
        written = receipts.start_pass(seen, record, tx.now, daily=True)
    if written and outbox.number(tx, row, "receipt", written.fields):
        # Positions are named tuples. Store objects so the next read has the same shape as the wire.
        saved = written.record.copy()
        for field in ("through", "listed_from"):
            saved[field] = saved[field]._asdict()
        _save(tx, name, saved)


def seal(row):
    def sign(epoch, line):
        if epoch != row["epoch"]:
            raise ValueError("Unexpected epoch")
        send = keys.send_key(bytes.fromhex(row["secret"]), row["pair"], row["site"], epoch)
        return envelope.check_value(send, line)
    return sign


class Running:
    def __init__(self, room, settings):
        self.room, self.exchange = room.id, room.exchange
        self.settings = settings
        self.keys = keys.Keys(self.exchange.pair_file, room.id, self.exchange.site_slug, self.exchange.operator_name)

    def __getattr__(self, name):
        if name in ("state", "pair", "partner", "revision", "site_slug", "partner_slug", "partner_label"):
            return self.keys.record()[name]
        raise AttributeError(name)

    @property
    def reports(self):
        from .carrier_socket import REPORTS
        report = REPORTS.get(self.room)
        return [report] if report and report["pair"] == self.pair else []

    @property
    def habit_broken(self):
        return any(report[action]["result"] == "habit_broken"
                   for report in self.reports for action in ("fetch", "push"))

    def cancel_external(self):
        with store.transaction(self.room) as tx:
            return triggers.cancel(tx, {"source": wake.EXTERNAL_SOURCE}, wake.CUT_REASON)

    @contextmanager
    def _writer(self):
        # Release the pairing lock only after the writer has committed or rolled back.
        with ExitStack() as locks, store.transaction(self.room) as tx:
            locks.enter_context(self.keys.locked())
            yield tx, self.keys.record()

    def start(self):
        try:
            self.keys.file.path.lstat()
        except FileNotFoundError:
            return
        if api.start_pass(self) == "cut":
            return
        with self._writer() as (tx, row):
            intent = self.keys.intent_record()
            if intent and intent["revision"] == row["revision"]:
                api_members.room_part(tx, self)(row, intent)
            else:
                self._maintain(tx, row)
                return
        # Only the intent whose room part committed may publish.
        with self._writer() as (tx, row):
            if row["revision"] != intent["revision"] or self.keys.intent_record() != intent:
                raise records.StalePair
            self.keys.recover(api_members.room_part(tx, self))
            self._maintain(tx, self.keys.record())

    def _hello(self, row, confirmed):
        return dict(label=self.keys.label, site_slug=row["site_slug"], release=version(), confirmed=confirmed,
                    formats=[records.CONTRACT_VERSION], features=sorted(set(outbox.FEATURES.values())))

    def _maintain(self, tx, row):
        if row["state"] != "confirmed" or not outbox._may_send(tx, row, "roster"):
            return
        pair = row["pair"]
        access = self.settings.access.read()
        if access is None:
            raise ValueError("exchange_unavailable")
        people = roster.Roster(tx, pair)
        people.sync_local(_profiles(tx, access))
        statement = people.statement(api_settings.read(tx)[0])
        last = tx.execute("SELECT line FROM exchange_outbox WHERE pair=? AND type='roster'"
                          " ORDER BY epoch DESC,n DESC LIMIT 1", (pair,)).fetchone()
        previous = json.loads(last[0]) if last else {}
        if any(previous.get(field) != value for field, value in statement.items()):
            outbox.number(tx, row, "roster", statement)

        digests = (item["digest"] for kind in ("devices", "invitations") for item in access.get(kind, ()))
        outbox.export(tx, row, outbox.SecretCheck(getattr(self.settings, "secret_files", ()), digests))
        name = "exchange_daily:" + pair
        checked = _meta(tx, name)
        daily = checked is None or tx.now - checked >= records.RECEIPT_DAILY_SECONDS
        _receipts(tx, row, daily)
        if daily:
            if retention.clean_up(tx, pair, site=row["site"], epoch=row["epoch"], seal=seal(row)):
                if (not outbox.number(tx, row, "hello", self._hello(row, True))
                        or not outbox.number(tx, row, "roster", statement)):
                    raise ValueError("exchange_unavailable")
            _save(tx, name, tx.now)

    def need(self):
        with self._writer() as (tx, row):
            pair = row["pair"]
            if row["state"] in ("invited", "accepted"):
                first = tx.execute("SELECT type FROM exchange_outbox WHERE pair=? AND epoch=? AND n=1",
                                   (pair, row["epoch"])).fetchone()
                if first is None:
                    if outbox.number(tx, row, "hello", self._hello(row, False)) != (row["epoch"], 1):
                        raise ValueError("exchange_unavailable")
                elif first[0] != "hello":
                    raise ValueError("exchange_unavailable")
            else:
                self._maintain(tx, row)

        streams = inbox.streams(self.room, pair=pair)
        cursor = outbox.cursor(self.room, pair=pair)
        current = self.keys.record()
        if current["pair"] != pair:
            raise records.StalePair
        return dict(api=records.API_VERSION, state=current["state"], pair=pair, site=current["site"],
                    partner=current["partner"], repository=self.exchange.repository, streams=streams,
                    out_after=cursor["out_after"], oldest=cursor["oldest"], rewrite=cursor["rewrite"],
                    resume=cursor["resume"])
