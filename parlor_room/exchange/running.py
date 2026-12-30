"""One registered exchange per room and the server's part of a carrier pass (design 8.1–8.2)."""

import json
from contextlib import ExitStack, contextmanager

from ..audit import audit
from ..room import members, store, triggers, wake
from ..room.pipeline import Refusal
from ..room.roster import Profiles
from ..version import version
from . import api, api_members, api_settings, envelope, inbox, keys, outbox, receipts, records, retention, roster


# `sync_local` refuses the whole list with one of these before it writes a row: the last stated list stays.
ROSTER_REFUSALS = ("handle_taken", "no_free_place", "exchange_state")
CHECK_WAITS = (records.WAITS_FOR_ACCESS, records.WAITS_FOR_FILE)
# The name under which the inbox keeps the note that another site used an invitation (`inbox._Session.remember`).
SECOND_ORIGIN = "exchange_second_origin:"

_sites = {}


def get(room_id):
    return _sites.get(room_id) if isinstance(room_id, str) else None


@contextmanager
def registered(room, settings):
    if room.id in _sites:
        raise ValueError("Exchange already running")
    site = Running(room, settings)
    # Before the start: the first lines that it numbers get the check too.
    outbox.SITES[room.id] = site
    try:
        try:
            site.start()
        except Refusal as refusal:
            # The start of the server knows an OSError and a ValueError, and ends with their text.
            raise ValueError(refusal.error) from refusal
        _sites[room.id] = site
        try:
            yield site
        finally:
            del _sites[room.id]
    finally:
        del outbox.SITES[room.id]


def _profiles(tx, access, people):
    """The agents of the room, and each account that may write or that is stated already. A withdrawn account ID never
    comes back, so a disabled account and one that became a viewer keep their entry: only a deleted one leaves."""
    stated = {row["member_id"] for row in people.members()
              if row["site"] == roster.LOCAL and row["role"] == roster.OPERATOR}
    stored = Profiles.stored(tx)
    for member in members.roster(tx):
        if member.site != "local":
            continue
        profile = Profiles.shown(member, stored)
        yield dict(member_id=member.member_id, role="agent", handle=member.handle,
                   name=profile["name"] or member.handle, look=profile["look"], kind=member.kind,
                   provider=member.provider, model=None)
    for account in access["accounts"]:
        if account["role"] in ("owner", "operator") or account["id"] in stated:
            yield dict(member_id=account["id"], role="operator", handle=None,
                       name=tx.room.exchange.operator_name, look=None, kind=None, provider=None, model=None)


def _meta(tx, name):
    row = tx.execute("SELECT value FROM room_meta WHERE key=?", (name,)).fetchone()
    return json.loads(row[0]) if row else None


def _save(tx, name, value):
    tx.execute("INSERT OR REPLACE INTO room_meta (key,value) VALUES (?,?)", (name, json.dumps(value)))


def _last(tx, pair, kind):
    """The newest numbered envelope of one type, or an empty object."""
    row = tx.execute("SELECT line FROM exchange_outbox WHERE pair=? AND type=?"
                     " ORDER BY epoch DESC,n DESC LIMIT 1", (pair, kind)).fetchone()
    return json.loads(row[0]) if row else {}


def _due(tx, name):
    """Whether a day has passed since the stored time, or none is stored."""
    checked = _meta(tx, name)
    return checked is None or tx.now - checked >= records.RECEIPT_DAILY_SECONDS


def _receipts(tx, row):
    pair = row["pair"]
    published = tx.execute("SELECT epoch,n,state,published_at FROM exchange_outbox"
                           " WHERE pair=? AND state='published'", (pair,))
    for moved in receipts.unconfirmed(map(dict, published), tx.now):
        tx.execute("UPDATE exchange_outbox SET state=? WHERE pair=? AND epoch=? AND n=?",
                   (moved["state"], pair, moved["epoch"], moved["n"]))

    name = "exchange_receipt:" + pair
    seen = tx.execute("SELECT * FROM exchange_seen WHERE pair=? AND origin=?", (pair, row["partner"])).fetchall()
    record = _meta(tx, name)
    written, daily = receipts.start_pass(seen, record, tx.now), "exchange_daily:" + pair
    is_daily = not written and _due(tx, daily)
    if is_daily:
        written = receipts.start_pass(seen, record, tx.now, daily=True)
    if written and outbox.number(tx, row, "receipt", written.fields):
        if is_daily:
            # Only now: a day on which nothing was due yet must not put the next receipt off by another day.
            _save(tx, daily, tx.now)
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


class HelloHeld(Exception):
    """The `hello` of an interrupted Confirm stays here. The room part rolls back, and the approval is kept."""


class Running:
    def __init__(self, room, settings):
        self.room, self.exchange = room.id, room.exchange
        self.settings = settings
        self.refused = None     # the word that the log has about the roster now
        self.hello_refused = None   # and the one about the hello
        self.unchecked = None   # why the messages wait for the secret check, as the page has it now
        self.waiting_writers = ()   # who wrote the lines that wait for it, from the messages of the room
        self.told = None        # why the secret check cannot run, as the log has it now
        self.exporting = False  # whether an export runs now: `people` then refuses without the access record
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

    def _second_origin(self, tx, pair):
        """Whether another site used this invitation before the Confirm: the note the inbox kept in the room, and
        the one this process saw on the key file. The Confirm route refuses the same pairing (`prepare`)."""
        note = tx.execute("SELECT value FROM room_meta WHERE key=?", (SECOND_ORIGIN + pair,)).fetchone()
        return note is not None or self.keys.second_origin is not None

    def start(self):
        try:
            self.keys.file.path.lstat()
        except FileNotFoundError:
            return
        if api.start_pass(self) == "cut":
            return
        try:
            with self._writer() as (tx, row):
                intent = self.keys.intent_record()
                if intent and intent["revision"] == row["revision"]:
                    self._room_part(tx, row, intent)
                else:
                    self._renew_hello(tx, row)
                    self._maintain(tx, row)
                    return
        except HelloHeld:
            return      # the next Confirm, or the next start, finishes the approval
        # Only the intent whose room part committed may publish.
        with self._writer() as (tx, row):
            if row["revision"] != intent["revision"] or self.keys.intent_record() != intent:
                raise ValueError("exchange_state")
            # Read the second origin once more here, under the room writer and the pairing lock: two sites used
            # one invitation, so nothing is published and the approval stays as it is.
            if self._second_origin(tx, row["pair"]):
                raise ValueError("exchange_state")
            self.keys.recover(api_members.room_part(tx, self))
            row = self.keys.record()
            self._renew_hello(tx, row)
            self._maintain(tx, row)

    def _room_part(self, tx, row, intent):
        """The room's part of an interrupted Confirm. A `hello` that has to stay here does not stop the server."""
        try:
            api_members.room_part(tx, self)(row, intent)
        except Refusal:
            if outbox.hello_held(tx, row, self._hello(row, True)):
                raise HelloHeld from None
            raise

    def _hello(self, row, confirmed):
        return dict(label=self.keys.label, site_slug=row["site_slug"], release=version(), confirmed=confirmed,
                    formats=[records.CONTRACT_VERSION], features=sorted(set(outbox.FEATURES.values())))

    def _renew_hello(self, tx, row):
        """After an update of this site the partner reads once what the new release can do."""
        last, hello = _last(tx, row["pair"], "hello"), self._hello(row, row["state"] == "confirmed")
        if last and any(last[field] != hello[field] for field in ("release", "formats", "features")):
            outbox.number(tx, row, "hello", hello)

    def _access(self):
        """The access record, or None for a file that is missing, damaged, not private or not readable."""
        try:
            return self.settings.access.read() or None if self.settings.access.private() else None
        except OSError:
            return None

    def secret_check(self):
        """The check of every line that leaves: the access values of now, and the secret files of the room beside them.
        A runner of the room checks its own files too, before its reply enters the room."""
        access = self._access()
        if access is None:
            # Without the access digests a sign-in value could not be seen, so the lines wait.
            raise outbox.CheckRefusal()
        digests = (item["digest"] for kind in ("devices", "invitations") for item in access[kind])
        return outbox.SecretCheck(files=self.exchange.secret_files, digests=digests)

    def people(self):
        """The IDs of the accounts that may write here. An export refuses while the record cannot be read, because it
        would pass over the line of a writer that it does not know. The page settles nothing: it still gets its answer,
        with the writers of the lines that the last pass left waiting, and can say why they wait."""
        access = self._access()
        if access is None:
            if self.exporting:
                raise outbox.CheckRefusal()
            return self.waiting_writers
        return [account["id"] for account in access["accounts"] if account["role"] in ("owner", "operator")]

    def _tell(self, unchecked):
        """Say in the log why the check cannot run, once for each change. None: it ran."""
        if unchecked and unchecked != self.told:
            # `count` is the place of the file in the settings: the log has no path.
            place = {"count": unchecked["file"]} if "file" in unchecked else {}
            audit(records.AUDIT_CARRIER, unchecked["why"], room_id=self.room, **place)
        self.told = unchecked

    def _log_change(self, before, word):
        """Say in the log why the roster or the hello stays here, once for each change and without its text."""
        if word and word != before:
            audit(records.AUDIT_CARRIER, word, room_id=self.room)
        return word

    def report_hello(self, reason):
        stays = reason is not None and reason["why"] == outbox.STAYS
        self._tell(None if stays else reason)
        self.hello_refused = self._log_change(self.hello_refused, outbox.STAYS if stays else None)

    def _number_roster(self, tx, row, statement):
        held = outbox.held(tx, row, statement)
        if held:
            if held["why"] in CHECK_WAITS:
                self._tell(held)
            return held["why"]
        previous = _last(tx, row["pair"], "roster")
        if any(field not in previous or previous[field] != value for field, value in statement.items()):
            if outbox.number(tx, row, "roster", statement) is None:
                return "exchange_unavailable"
        return None

    def _sync(self, tx, row, people, access, takes):
        """State the people of this site, or keep the last stated list and return the word that says why. While the
        check cannot run, the list stays as well."""
        if access is None:
            # Nobody is withdrawn: an account ID that left the list could never come back.
            return records.WAITS_FOR_ACCESS
        # A list that may not leave is not stored either: its members would lose the partner's yes to the last one.
        tx.execute("SAVEPOINT stated")
        try:
            people.sync_local(_profiles(tx, access, people), pairing=row)
            reason = self._number_roster(tx, row, people.statement(takes))
        except Refusal as refusal:
            if refusal.error not in ROSTER_REFUSALS:
                raise
            reason = refusal.error
        if reason is not None:
            tx.execute("ROLLBACK TO stated")
        tx.execute("RELEASE stated")
        return reason

    def _export(self, tx, row):
        """Number the waiting lines, or keep them without a number while the secret check cannot run. The reason goes
        to the page, and to the log once for each change. Only the refusal of the check is caught."""
        unchecked, writers = None, ()
        # The page asks for `people` in a transaction of this room too, so it never runs while this is set.
        self.exporting = True
        try:
            outbox.export(tx, row, self.secret_check())
        except outbox.CheckRefusal as refusal:
            unchecked = refusal.reason
            # Only for the page while the access record cannot be read: no line is numbered or settled by this list.
            writers = [row["sender_id"] for row in tx.execute(
                "SELECT DISTINCT sender_id FROM messages WHERE sender_role = ? AND seq >"
                " (SELECT value FROM exchange_cursor WHERE pair = ? AND key = 'exported_through')",
                (roster.OPERATOR, row["pair"]))]
        finally:
            self.exporting = False
        # With no line to number the export runs no check, so it does not end the reason that the roster found.
        if unchecked or self.refused not in CHECK_WAITS:
            self._tell(unchecked)
        self.unchecked, self.waiting_writers = unchecked, writers

    def _maintain(self, tx, row):
        if row["state"] != "confirmed" or not outbox._may_send(tx, row, "roster"):
            # Nothing may be sent at all, so the lines do not wait for the check.
            self.unchecked, self.waiting_writers = None, ()
            return
        pair = row["pair"]
        people = roster.Roster(tx, pair)
        numbers = api_settings.read(tx)[0]
        takes = numbers if numbers["show_limits"] else None
        refused = self._sync(tx, row, people, self._access(), takes)
        statement = people.statement(takes)
        if refused in ROSTER_REFUSALS:
            refused = self._number_roster(tx, row, statement) or refused
        # A check that cannot run has one record for the whole room (`_tell`).
        if refused not in CHECK_WAITS:
            self._log_change(self.refused, refused)
        self.refused = refused

        self._export(tx, row)
        _receipts(tx, row)
        # The clean-up has its own time: it rewrites the branch, so it runs once a day also without a daily receipt.
        # The pruning of the partner's text keeps the same time (section 5.4): it runs once a day, whether or not
        # the clean-up dropped an envelope, and before the time of the day is saved.
        name = "exchange_clean_up:" + pair
        if _due(tx, name):
            hello = self._hello(row, True)
            # The clean-up drops lines that a new hello and a new roster replace. While one of the two has to stay
            # here, nothing is dropped, and the next day tries again.
            may_leave = (refused is None or refused in ROSTER_REFUSALS) and not outbox.hello_held(tx, row, hello)
            may_leave = may_leave and outbox.held(tx, row, statement) is None
            if may_leave and retention.clean_up(tx, pair, site=row["site"], epoch=row["epoch"], seal=seal(row)):
                if (not outbox.number(tx, row, "hello", hello)
                        or not outbox.number(tx, row, "roster", statement)):
                    raise ValueError("exchange_unavailable")
            retention.prune_external(tx, pair)
            _save(tx, name, tx.now)

    def need(self):
        with self._writer() as (tx, row):
            pair = row["pair"]
            if row["state"] in ("invited", "accepted"):
                first = tx.execute("SELECT type FROM exchange_outbox WHERE pair=? AND epoch=? AND n=1",
                                   (pair, row["epoch"])).fetchone()
                if first is None:
                    hello = self._hello(row, False)
                    place = outbox.number(tx, row, "hello", hello)
                    if place is not None and place != (row["epoch"], 1):
                        raise ValueError("exchange_unavailable")
                elif first[0] != "hello":
                    raise ValueError("exchange_unavailable")
                else:
                    self._renew_hello(tx, row)
            else:
                # Also in a pass: a hello that waited for the check at the start goes out when the check runs.
                self._renew_hello(tx, row)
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
