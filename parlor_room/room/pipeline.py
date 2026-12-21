"""The one fixed order of the room's gates (docs/architecture.md, section 4.3), and the refusal every gate raises.

This file is the only place that knows the order. A room module never calls another module's gate: it is called
from here, with the open transaction `tx` of `store.transaction()`. Each pipeline takes the modules as `gates`, a
namespace with one attribute per module, so a test runs the real order over a fake of every gate
(tests/room_fakes.py). `real_gates()` gives the modules of this package.

This file imports no other room module at load time, so every module can import `Refusal` and the shared records
from here.
"""

from dataclasses import dataclass
from importlib import import_module
from types import SimpleNamespace


# Complete at A1 and frozen after it (architecture, section 4.1).
BUILT = True

GATE_MODULES = ("store", "rate", "members", "mentions", "fanout", "triggers", "policy", "mutes", "wake",
                "wake_ledger")

# Operator posts: 5 per 60 seconds per device owner. Wakes: 6 per 600 seconds per room, and one per 300 seconds
# per member. The wake numbers are not settings (design, section 7).
HUMAN_POST_LIMIT, HUMAN_POST_WINDOW = 5, 60
ROOM_WAKE_LIMIT, ROOM_WAKE_WINDOW = 6, 600
WAKE_FLOOR_SECONDS = 300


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


@dataclass(frozen=True)
class Message:
    """One message as `store.append` takes it. The store gives `seq`, `msg_id` and the time."""

    sender_id: str
    sender_role: str
    client_msg_id: str
    body: str
    kind: str = "message"
    trigger_id: str | None = None


@dataclass(frozen=True)
class Stored:
    seq: int
    msg_id: str


@dataclass(frozen=True)
class Decision:
    """The answer of a wake gate: allowed, or the reason and the earliest time of the next look."""

    allowed: bool
    reason: str | None = None
    earliest: float | None = None


@dataclass(frozen=True)
class PostContext:
    """One post on its way through a pipeline. `device_owner` is set for an operator post, `trigger_id` for a
    member post."""

    room_id: str
    sender: Principal
    client_msg_id: str
    body: str
    trigger_id: str | None = None
    device_owner: str | None = None


@dataclass(frozen=True)
class WakeContext:
    """One wake attempt: one member and all of its open triggers. `messages` are the messages that opened them."""

    room_id: str
    member_id: str
    attempt_id: str
    messages: tuple = ()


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


def operator_post(gates, ctx):
    """`POST /api/room/send`: store one operator message; return its `Stored`. One transaction."""
    # fanout.stage opens a trigger only for an operator, so no other caller may enter here.
    if ctx.sender.role != "operator":
        raise Refusal(403, "member_auth_refused")
    with gates.store.transaction() as tx:
        # 1. A repeat returns the stored message and stops: no charge, no second row, no wake.
        duplicate = gates.store.find_duplicate(tx, ctx.sender.member_id, ctx.client_msg_id, ctx.body)
        if duplicate is not None:
            return duplicate
        # 2.
        bucket = f"human_post:{ctx.device_owner}"
        if gates.rate.charge(tx, bucket, ctx.client_msg_id, HUMAN_POST_LIMIT, HUMAN_POST_WINDOW) is not True:
            raise Refusal(429, "rate_limited",
                          gates.rate.retry_after(tx, bucket, HUMAN_POST_LIMIT, HUMAN_POST_WINDOW))
        # 3 and 4.
        stored = gates.store.append(tx, Message(ctx.sender.member_id, ctx.sender.role, ctx.client_msg_id, ctx.body))
        gates.fanout.stage(tx, stored, ctx.sender)
    # 5. Only after the commit, and outside the transaction, so a post never waits on a wake.
    try:
        gates.wake.consider(stored.seq)
    except Exception:
        # The message is stored. The wake controller's timer finds its triggers on the next pass.
        pass
    return stored


def member_post(gates, ctx):
    """Socket verb `post`: store one agent reply to one trigger; return its `Stored`. One transaction.

    Any refusal rolls the whole transaction back, so a reply the budget gate refuses leaves its trigger unused.
    This pipeline never calls `wake.consider`: an agent's message wakes nobody.
    """
    if ctx.sender.role != "agent":
        raise Refusal(403, "member_auth_refused")
    member_id = ctx.sender.member_id
    with gates.store.transaction() as tx:
        # 1.
        duplicate = gates.store.find_duplicate(tx, member_id, ctx.client_msg_id, ctx.body)
        if duplicate is not None:
            return duplicate
        # 2. A check that cannot run refuses. An error while asking counts as "cannot run".
        for module in (gates.policy, gates.mutes, gates.triggers, gates.rate):
            try:
                healthy = module.healthy(tx)
            except Refusal:
                raise
            except Exception:
                healthy = False
            if healthy is not True:
                raise Refusal(503, "policy_unavailable")
        # 3.
        if gates.members.active(tx, member_id) is not True:
            raise Refusal(403, "member_not_active")
        # 4 to 6.
        gates.policy.gate_pause(tx, ctx)
        if gates.mutes.blocks_post(tx, ctx):
            raise Refusal(403, "muted")
        gates.policy.gate_window(tx, ctx)
        # 7. The trigger is used first; a budget refusal then rolls that use back.
        gates.triggers.consume(tx, ctx.trigger_id, member_id, ctx.client_msg_id)
        gates.policy.gate_budget(tx, ctx)
        # 8. fanout.stage opens a trigger only when the sender is an operator, and this sender is an agent.
        stored = gates.store.append(tx, Message(member_id, ctx.sender.role, ctx.client_msg_id, ctx.body,
                                                trigger_id=ctx.trigger_id))
        gates.fanout.stage(tx, stored, ctx.sender)
    # 9. Committed. No wake.
    return stored


def wake_decision(gates, tx, ctx):
    """The gates of a wake, in order; the first "no" stops the rest. Charges the floor and the room cap with
    `ctx.attempt_id` when every gate passes."""
    decision = gates.policy.allows_wake(tx, ctx)
    if not isinstance(decision, Decision) or decision.allowed is not True:
        return decision if isinstance(decision, Decision) else Decision(False, "policy_unavailable")
    if any(gates.mutes.hides(tx, ctx.member_id, message) is not False for message in ctx.messages):
        return Decision(False, "muted")
    floor = gates.wake_ledger.charge(ctx.member_id, ctx.attempt_id, WAKE_FLOOR_SECONDS)
    if not isinstance(floor, Decision) or floor.allowed is not True:
        return floor if isinstance(floor, Decision) else Decision(False, "floor")
    bucket = f"room_wake:{ctx.room_id}"
    if gates.rate.charge(tx, bucket, ctx.attempt_id, ROOM_WAKE_LIMIT, ROOM_WAKE_WINDOW) is not True:
        # The floor is a file and does not roll back with the transaction: give it back, or a full room cap
        # would cost this member its next 300 seconds too.
        gates.wake_ledger.void(ctx.attempt_id)
        return Decision(False, "room_cap", gates.rate.retry_after(tx, bucket, ROOM_WAKE_LIMIT, ROOM_WAKE_WINDOW))
    return Decision(True)


def wake_attempt(gates, ctx):
    """One wake attempt for one member, in three steps (design, section 6.3). `wake.py` calls this once per
    target and never more than one at a time for a member. Returns the `Decision` of step 1."""
    # Step 1. Decide and record, in one transaction. `sending` is committed before anything is asked, so a
    # room that stops after this point finds the row at its next start and never asks again.
    with gates.store.transaction() as tx:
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
    with gates.store.transaction() as tx:
        if answer.result == "refused":
            gates.rate.release(tx, f"room_wake:{ctx.room_id}", ctx.attempt_id)
            gates.wake_ledger.void(ctx.attempt_id)
        gates.wake.settle(tx, ctx, answer)
    return decision
