"""The one fixed order of the room's gates (docs/architecture.md, section 4.3), and the refusal every gate raises.

This file is the only place that knows the order. A room module never calls another module's gate: it is called
from here, with the open transaction `tx` of `store.transaction(room_id)`. Each pipeline takes the modules as
`gates`, a namespace with one attribute per module, so a test runs the real order over a fake of every gate
(tests/room_fakes.py). `real_gates()` gives the modules of this package.

`external_post` is the one order that opens no transaction: it is a part of the inbox's transaction for one
envelope of the other site (docs/designs/v05-exchange-room.md, section 3.8). Its words come from the records of
the exchange, which hold names and numbers and no logic.

This file imports no other room module at load time, so every module can import `Refusal` and the shared records
from here. The records are those of the design, section 4.7: a new field has a default and stands last, so code
that builds a record by position still works.
"""

import time
from dataclasses import dataclass
from importlib import import_module
from types import SimpleNamespace

from ..exchange import records as exchange_records
from ..site_config import OPERATOR_ID


# The clock of this file. Tests replace it.
CLOCK = time.time

GATE_MODULES = ("store", "rate", "members", "mentions", "fanout", "triggers", "policy", "mutes", "wake",
                "wake_ledger", "images")

# Operator posts: 5 per 60 seconds per device owner. Automatic wakes: 6 plus the number of agent members, per 600
# seconds per room; a wake that the operator causes has no room cap. The wake numbers are not settings (design,
# section 7). The wake rules of one member are those of `wake_ledger.charge`.
HUMAN_POST_LIMIT, HUMAN_POST_WINDOW = 5, 60
ROOM_WAKE_LIMIT, ROOM_WAKE_WINDOW = 6, 600
# Notes of one member, and how long the same words to the same member are one note.
NOTE_LIMIT, NOTE_WINDOW = 30, 3600
# The `site` of a `Principal` of the other site of an exchange room; every other one is "local".
OUTSIDE_SITE = exchange_records.MEMBER_SITES[1]


class Refusal(Exception):
    """The one way a room call says no. `api.py` turns it into the HTTP answer and `members.py` into the socket
    answer; the audit result is the `error` word."""

    def __init__(self, code, error, retry_after=None):
        super().__init__(error)
        self.code = code
        self.error = error
        self.retry_after = retry_after


@dataclass(frozen=True)
class Principal:
    """Who a caller is, taken from the connection and never from the payload."""

    member_id: str
    role: str  # "operator" or "agent"
    site: str = "local"
    kind: str | None = None  # "live" or "runner"; None for the operator


@dataclass(frozen=True)
class Message:
    """One message as `store.append` takes it. The store gives `seq`, `msg_id` and the time."""

    sender_id: str
    sender_role: str
    client_msg_id: str
    body: str
    kind: str = "message"
    trigger_id: str | None = None
    standing: str | None = None
    outcome: str | None = None
    outcome_key: str | None = None
    for_seq: int | None = None
    ref_kind: str | None = None
    ref_id: str | None = None
    to: str | None = None  # of a note: the ID of the one member that it is for


@dataclass(frozen=True)
class Stored:
    seq: int
    msg_id: str


@dataclass(frozen=True)
class Decision:
    """The answer of a wake gate: allowed, or the reason and when to look next.

    `earliest` is a delay in seconds from now, never a clock time, in every room module. `wake.record` turns it
    into a time for its row.
    """

    allowed: bool
    reason: str | None = None
    earliest: float | None = None


@dataclass(frozen=True)
class Delivery:
    """One row that `fanout.stage` wrote for one member."""

    member_id: str
    state: str  # "staged" or "suppressed"
    offline: bool = False
    mentioned: bool = False


@dataclass(frozen=True)
class PostContext:
    """One post on its way through a pipeline. `device_owner` is set for an operator post, `trigger_id` for a
    member post. `body` is the text of a reply or of an acknowledgement; for a decline it is "" and `reason`
    holds the word. `to` is the handle that a note names."""

    room_id: str
    sender: Principal
    client_msg_id: str
    body: str
    trigger_id: str | None = None
    device_owner: str | None = None
    image: str | None = None
    outcome: str | None = None
    outcome_key: str | None = None
    ref_kind: str | None = None
    ref_id: str | None = None
    reason: str | None = None
    to: str | None = None


@dataclass(frozen=True)
class ExternalContext:
    """One message of the other site on its way into an exchange room, after the inbox allowed its envelope.

    `sender` is the confirmed outside member: its ID is `out.<crossing ID>` and its site is "outside", both from
    the pairing and the roster of this site, never from the envelope. `msg_id`, `kind`, `body` and the reference
    are those of the envelope, and `sent` is the sender's clock, which only the freshness of an ask reads. There is
    no field for a standing, a trigger, an image, an outcome or a mention list: such a message has none.
    """

    room_id: str
    sender: Principal
    msg_id: str
    body: str
    kind: str = "message"
    sent: int | None = None
    ref_kind: str | None = None
    ref_id: str | None = None


@dataclass(frozen=True)
class WakeContext:
    """One wake attempt: one member and all of its open triggers. `messages` are the messages that opened them.
    `cause` is "operator" or "auto", and `kind` is the member's kind."""

    room_id: str
    member_id: str
    attempt_id: str
    messages: tuple = ()
    cause: str = "auto"
    kind: str = "live"


@dataclass(frozen=True)
class WakeAnswer:
    """What came back from the wake endpoint. `refused` is a clean "no": nothing was typed. Any other word that
    is not `accepted` is read as `uncertain`."""

    result: str  # "accepted", "refused" or "uncertain"
    reason: str | None = None
    retry_after: float | None = None


def real_gates():
    """The modules of this package, as the pipelines take them."""
    return SimpleNamespace(**{name: import_module(f"{__package__}.{name}") for name in GATE_MODULES})


def signal_wake(gates, room_id, seq):
    """Tell the wake controller to look. Only after a commit and outside any transaction, so no caller waits on a
    wake and no wake can go out for a change that rolls back."""
    try:
        gates.wake.consider(room_id, seq)
    except Exception:
        # The change is stored. The wake controller's timer finds its triggers on the next pass.
        pass


def operator_post(gates, ctx):
    """`POST /api/room/send`: store one operator message; return its `Stored`. One transaction: a refusal of the
    image takes the message and its charge back too."""
    # fanout.stage opens triggers for this caller, so nobody but an operator may enter here.
    if ctx.sender.role != "operator":
        raise Refusal(403, "member_auth_refused")
    with gates.store.transaction(ctx.room_id) as tx:
        # 1. A repeat returns the stored message and stops: no charge, no second row, no wake.
        duplicate = gates.store.find_duplicate(tx, ctx.sender.member_id, ctx.client_msg_id, ctx.body)
        if duplicate is not None:
            return duplicate
        # 2.
        bucket = f"human_post:{ctx.device_owner}"
        if gates.rate.charge(tx, bucket, ctx.client_msg_id, HUMAN_POST_LIMIT, HUMAN_POST_WINDOW) is not True:
            raise Refusal(429, "rate_limited",
                          gates.rate.retry_after(tx, bucket, HUMAN_POST_LIMIT, HUMAN_POST_WINDOW))
        # 3. The standing is the kind of the room in this transaction, never a field of the request.
        stored = gates.store.append(tx, Message(ctx.sender.member_id, ctx.sender.role, ctx.client_msg_id, ctx.body,
                                                standing=tx.room.kind))
        if ctx.image is not None:
            gates.images.attach(tx, ctx.image, stored, ctx.sender)
        # 4. This opens the trigger of each member that the message names, and of every member for
        # `@everyone`, or without a name where `fanout.Audience` says so.
        gates.fanout.stage(tx, stored, ctx.sender)
    # 5.
    signal_wake(gates, ctx.room_id, stored.seq)
    return stored


def need_healthy(tx, *modules):
    """A check that cannot run refuses. An error while asking counts as "cannot run"."""
    for module in modules:
        try:
            healthy = module.healthy(tx)
        except Refusal:
            raise
        except Exception:
            healthy = False
        if healthy is not True:
            raise Refusal(503, "policy_unavailable")


def member_post(gates, ctx):
    """Socket verb `post`: store one agent reply to one trigger; return its `Stored`. One transaction.

    Any refusal rolls the whole transaction back, so a reply the budget gate refuses leaves its trigger unused.
    `@everyone` from an agent is text. A reply can open a trigger in one way only: a handoff that the room's setting
    allows.
    """
    if ctx.sender.role != "agent":
        raise Refusal(403, "member_auth_refused")
    member_id = ctx.sender.member_id
    with gates.store.transaction(ctx.room_id) as tx:
        # 1.
        duplicate = gates.store.find_duplicate(tx, member_id, ctx.client_msg_id, ctx.body)
        if duplicate is not None:
            return duplicate
        # 2.
        need_healthy(tx, gates.policy, gates.mutes, gates.triggers, gates.rate)
        # 3.
        if gates.members.active(tx, member_id) is not True:
            raise Refusal(403, "member_not_active")
        # 4 to 6.
        gates.policy.gate_pause(tx, ctx)
        if gates.mutes.blocks_post(tx, ctx):
            raise Refusal(403, "muted")
        gates.policy.gate_window(tx, ctx)
        # 7. The trigger is used first; a budget refusal then rolls that use back.
        #    It names the ask that the reply answers; no field of a request does.
        for_seq = gates.triggers.consume(tx, ctx.trigger_id, member_id, ctx.client_msg_id)
        gates.policy.gate_budget(tx, ctx)
        # 8. fanout.stage opens a trigger only when the sender is an operator, and this sender is an agent.
        stored = gates.store.append(tx, Message(member_id, ctx.sender.role, ctx.client_msg_id, ctx.body,
                                                trigger_id=ctx.trigger_id, outcome=ctx.outcome,
                                                outcome_key=ctx.outcome_key, for_seq=for_seq,
                                                ref_kind=ctx.ref_kind, ref_id=ctx.ref_id))
        deliveries = gates.fanout.stage(tx, stored, ctx.sender)
        # An answer that is not a number above 0 hands nothing off.
        rounds = gates.policy.allows_handoff(tx, ctx)
        if type(rounds) is int and rounds > 0:
            gates.triggers.handoff(tx, ctx.trigger_id, stored, deliveries)
    # 9. Step 8 can have opened a trigger.
    signal_wake(gates, ctx.room_id, stored.seq)
    return stored


def member_working(gates, ctx):
    """Socket verb `working`: store the one acknowledgement of an open trigger; return its `Stored`. One
    transaction.

    It consumes nothing and opens nothing, so no budget gate, no handoff and no wake follow. The message holds no
    `trigger_id`, because that names the trigger a message used; `for_seq` names the message it answers.
    """
    if ctx.sender.role != "agent":
        raise Refusal(403, "member_auth_refused")
    member_id = ctx.sender.member_id
    with gates.store.transaction(ctx.room_id) as tx:
        duplicate = gates.store.find_duplicate(tx, member_id, ctx.client_msg_id, ctx.body)
        if duplicate is not None:
            return duplicate
        if gates.members.active(tx, member_id) is not True:
            raise Refusal(403, "member_not_active")
        gates.policy.gate_pause(tx, ctx)
        gates.policy.gate_window(tx, ctx)
        for_seq = gates.triggers.working(tx, ctx.trigger_id, member_id)
        stored = gates.store.append(tx, Message(member_id, ctx.sender.role, ctx.client_msg_id, ctx.body,
                                                kind="working", for_seq=for_seq, ref_kind=ctx.ref_kind,
                                                ref_id=ctx.ref_id))
        gates.fanout.stage(tx, stored, ctx.sender)
    return stored


def member_note(gates, ctx):
    """Socket verb `note`: store one line of a member that asks nobody; return its `Stored`. One transaction.

    It never calls `fanout.stage`, `signal_wake` or anything of `triggers`: a note is no delivery, opens and ends no
    ask, and wakes nobody. That is the whole promise of a note.
    """
    if ctx.sender.role != "agent":
        raise Refusal(403, "member_auth_refused")
    member_id = ctx.sender.member_id
    with gates.store.transaction(ctx.room_id) as tx:
        if getattr(tx.room, "notes", True) is not True:
            raise Refusal(403, "notes_off")
        duplicate = gates.store.find_duplicate(tx, member_id, ctx.client_msg_id, ctx.body)
        if duplicate is not None:
            return duplicate
        need_healthy(tx, gates.policy, gates.mutes, gates.rate)
        if gates.members.active(tx, member_id) is not True:
            raise Refusal(403, "member_not_active")
        gates.policy.gate_pause(tx, ctx)
        if gates.mutes.blocks_post(tx, ctx):
            raise Refusal(403, "muted")
        gates.policy.gate_window(tx, ctx)
        to = None
        if ctx.to == OPERATOR_ID:
            # The person has no seat that could be woken. The page shows the note as one to the person.
            to = OPERATOR_ID
        elif ctx.to is not None:
            # A present handle comes before a former one, as in a mention.
            roster = gates.members.roster(tx)
            to = next((member.member_id for member in roster if member.handle == ctx.to), None)
            to = to or next((member.member_id for member in roster if ctx.to in member.former), None)
            if to is None or to == member_id:
                raise Refusal(404, "unknown_member")
        # The same words again are a yes: a hook in a loop fills nothing and pays nothing.
        same = gates.store.Notes.repeat(tx, member_id, to, ctx.body, NOTE_WINDOW)
        if same is not None:
            return same
        bucket = f"member_note:{member_id}"
        if gates.rate.charge(tx, bucket, ctx.client_msg_id, NOTE_LIMIT, NOTE_WINDOW) is not True:
            raise Refusal(429, "rate_limited", gates.rate.retry_after(tx, bucket, NOTE_LIMIT, NOTE_WINDOW))
        stored = gates.store.append(tx, Message(member_id, ctx.sender.role, ctx.client_msg_id, ctx.body,
                                                kind="note", to=to))
        gates.store.Notes.trim(tx)
        gates.store.Notes.count(tx, notes=1)
    return stored


def outside_id(room, member_id):
    """Only exchange rooms reserve the crossing ID form. Local session IDs may share its prefix."""
    prefix = exchange_records.OUTSIDE_PREFIX
    return (getattr(room, "exchange", None) is not None and isinstance(member_id, str)
            and member_id.startswith(prefix) and exchange_records.CROSSING_ID.fullmatch(member_id[len(prefix):]) is not None)


def external_asks(gates, tx, ctx, stored, deliveries):
    """Step 3 of `external_post`: open the triggers of the source `external` that this message may open; return
    their IDs. Everything that is not a clear yes opens nothing, and the message stays text.

    Only a final message of an outside operator can ask, and only while its `sent` is at most 15 minutes from this
    site's clock, in either direction. Who is asked is the answer of the exchange gate `gates.exchange_asks(tx,
    stored, sender, sent)`: the IDs of the local members whose owner allowed asks, that the body names as
    `@<this site>/<handle>` (or with `@everyone` where the room allows that from outside), and for which the
    external-ask numbers have room. That gate reads the grant in this transaction, and it is the only place that
    knows it. Gates without it open nothing. `triggers.open` then checks the stored message and the member again.
    """
    sender = ctx.sender
    if sender.role != "operator" or ctx.kind != "message":
        return []
    sent = ctx.sent
    fresh = exchange_records.ASK_FRESH_SECONDS
    # Only a comparison that holds is a yes: NaN fails it, and a number of any size is compared without arithmetic.
    if type(sent) not in (int, float) or not tx.now - fresh <= sent <= tx.now + fresh:
        return []
    asks = getattr(gates, "exchange_asks", None)
    if not callable(asks):
        return []
    asked = asks(tx, stored, sender, sent)
    if not isinstance(asked, (list, tuple)):
        return []
    # A grant cannot override a mute or an unclear delivery decision.
    visible = {row.member_id for row in deliveries if row.state == "staged" and not row.offline}
    opened = []
    for member_id in dict.fromkeys(value for value in asked if isinstance(value, str)):
        if member_id not in visible or outside_id(tx.room, member_id):
            continue
        trigger_id = gates.triggers.open(tx, member_id, stored.seq, sender.member_id,
                                         exchange_records.TRIGGER_SOURCE)
        if trigger_id is not None:
            opened.append(trigger_id)
    return opened


def external_post(gates, tx, ctx):
    """Store one message of the other site in an exchange room; return its `Stored` (exchange design, section 3.8).

    It runs inside the transaction `tx` of `inbox.take`, after the inbox checked the envelope, the sender and the
    border, so the message, its deliveries, its trigger and the inbox's own rows commit or roll back together.
    The order:

    1. `store.append`, with the sender `out.<crossing ID>`, its role, no standing, and the envelope's kind, body
       and reference. A repeat of the same sender and `msg_id` returns the stored message and stops before it;
       the same `msg_id` with another body refuses, as for every post.
    2. `fanout.stage`, with the sender whose site is "outside": one delivery row for each local member.
    3. `external_asks`: at most the triggers of the source `external`.
    4. The caller commits, and only then calls `external_wake`.

    What this order does not have is the point of it. No `rate.charge` of `human_post`: the border counted the
    message, and it is no post of a person of this site. No `images.attach`: no image crosses. No
    `triggers.consume`: the sender holds no trigger here and answers none. No `triggers.handoff`: a name in the
    text hands nothing on. No standing: the message is information and never the word of this site's operator.
    """
    sender = ctx.sender
    # Before anything is read or written: only a member of the other site enters here, and only in a room that
    # has an exchange. A local sender has its own order, with its own gates.
    if (not isinstance(sender, Principal) or sender.site != OUTSIDE_SITE
            or sender.role not in exchange_records.MEMBER_ROLES
            or not outside_id(tx.room, sender.member_id)
            or ctx.kind not in exchange_records.MESSAGE_KINDS
            or tx.room.id != ctx.room_id):
        raise Refusal(403, "member_auth_refused")
    duplicate = gates.store.find_duplicate(tx, sender.member_id, ctx.msg_id, ctx.body)
    if duplicate is not None:
        return duplicate
    # 1.
    stored = gates.store.append(tx, Message(sender.member_id, sender.role, ctx.msg_id, ctx.body, kind=ctx.kind,
                                            standing=None, ref_kind=ctx.ref_kind, ref_id=ctx.ref_id))
    # 2.
    deliveries = gates.fanout.stage(tx, stored, sender)
    # 3.
    external_asks(gates, tx, ctx, stored, deliveries)
    return stored


def external_wake(gates, ctx, stored):
    """Step 4 of `external_post`, after the commit of the inbox and outside any transaction."""
    signal_wake(gates, ctx.room_id, stored.seq)


def member_decline(gates, ctx):
    """Socket verb `decline`: end one trigger without a reply; return the state word of `triggers.decline`. One
    transaction. It stores no message of the member, so no budget gate runs; for a call that broke off,
    `triggers.decline` writes a notice of the room."""
    if ctx.sender.role != "agent":
        raise Refusal(403, "member_auth_refused")
    member_id = ctx.sender.member_id
    with gates.store.transaction(ctx.room_id) as tx:
        if gates.members.active(tx, member_id) is not True:
            raise Refusal(403, "member_not_active")
        state = gates.triggers.decline(tx, ctx.trigger_id, member_id, ctx.reason, ctx.outcome, ctx.outcome_key)
    # The wake work of this trigger is over. No message of the member was stored, so there is no `seq`.
    signal_wake(gates, ctx.room_id, None)
    return state


def wake_decision(gates, tx, ctx):
    """The gates of a wake, in order; the first "no" stops the rest. Charges the wake ledger, and for an automatic
    wake the room cap, with `ctx.attempt_id` when every gate passes. Any cause but "operator" is automatic, which
    is the stricter reading."""
    by_operator = ctx.cause == "operator"
    decision = gates.policy.allows_wake(tx, ctx)
    if not isinstance(decision, Decision) or decision.allowed is not True:
        return decision if isinstance(decision, Decision) else Decision(False, "policy_unavailable")
    # No wake for a reply that the budget gate would refuse.
    reply = gates.policy.reply_allowed(tx, ctx.member_id, "mention" if by_operator else "handoff")
    if not isinstance(reply, Decision) or reply.allowed is not True:
        return reply if isinstance(reply, Decision) else Decision(False, "policy_unavailable")
    if any(gates.mutes.hides(tx, ctx.member_id, message) is not False for message in ctx.messages):
        return Decision(False, "muted")
    floor = gates.wake_ledger.charge(ctx.member_id, ctx.attempt_id, ctx.cause, ctx.kind, "room:" + ctx.room_id,
                                     CLOCK())
    if not isinstance(floor, Decision) or floor.allowed is not True:
        return floor if isinstance(floor, Decision) else Decision(False, "floor")
    if by_operator:
        return Decision(True)
    bucket = f"room_wake:{ctx.room_id}"
    # The ledger is a file and does not roll back with the transaction: give the line back on every way out but
    # "yes", or a full room cap would cost this member its next wake too.
    try:
        limit = ROOM_WAKE_LIMIT + len(gates.members.roster(tx))
        if gates.rate.charge(tx, bucket, ctx.attempt_id, limit, ROOM_WAKE_WINDOW) is True:
            return Decision(True)
        wait = gates.rate.retry_after(tx, bucket, limit, ROOM_WAKE_WINDOW)
    except Exception:
        gates.wake_ledger.void(ctx.attempt_id)
        raise
    gates.wake_ledger.void(ctx.attempt_id)
    return Decision(False, "room_cap", wait)


def wake_attempt(gates, ctx):
    """One wake attempt for one member, in three steps (design, section 6.3). `wake.py` calls this once per
    target and never more than one at a time for a member. Returns the `Decision` of step 1."""
    # Step 1. Decide and record, in one transaction. `sending` is committed before anything is asked, so a
    # room that stops after this point finds the row at its next start and never asks again.
    with gates.store.transaction(ctx.room_id) as tx:
        decision = wake_decision(gates, tx, ctx)
        gates.wake.record(tx, ctx, decision)
    if decision.allowed is not True:
        return decision
    # Step 2. Ask, outside any transaction. Anything unclear is "uncertain", never a reason to ask again.
    try:
        answer = gates.wake.ask(ctx)
    except Exception:
        answer = None
    if not isinstance(answer, WakeAnswer) or answer.result not in ("accepted", "refused"):
        answer = WakeAnswer("uncertain")
    # Step 3. Record the outcome, in one transaction. Only a clean "no" gives the charges back.
    with gates.store.transaction(ctx.room_id) as tx:
        if answer.result == "refused":
            gates.rate.release(tx, f"room_wake:{ctx.room_id}", ctx.attempt_id)
            gates.wake_ledger.void(ctx.attempt_id)
        gates.wake.settle(tx, ctx, answer)
    return decision
