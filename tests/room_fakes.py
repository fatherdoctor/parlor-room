"""One fake per interface of docs/architecture.md, section 4.2, for the tests of a room module.

`FakeRoom()` holds one fake of each module under the module's name, so it is the `gates` a pipeline takes:

    room = FakeRoom()
    pipeline.member_post(room, ctx)
    room.calls          # the names of the calls, in order: ["store.begin", "store.find_duplicate", ...]

Each fake keeps its state in plain attributes that a test sets (`room.policy.paused = True`). A change made
inside a transaction is undone when the transaction rolls back, as the real tables do. A fake that takes `tx`
fails the test when it is not the open transaction; a fake that must run outside a transaction (`wake.consider`,
`wake.ask`) fails the test when one is open. `fake.refuse["call"] = error` makes one call raise.

All names and messages are invented. Nothing here opens a file, a socket or a database.
"""

from contextlib import contextmanager

from parlor_room.room import members
from parlor_room.room.pipeline import Decision, Principal, Refusal, Stored, WakeAnswer


OPERATOR = Principal("operator", "operator")
AGENT_A = Principal("claude-a", "agent")
AGENT_B = Principal("gemini-b", "agent")


class FakeTransaction:
    def __init__(self):
        self.state = "open"
        self.undo = []


class Fake:
    name = ""

    def __init__(self, room):
        self.room = room
        self.refuse = {}

    def called(self, call, *args, tx=None, outside=False):
        if tx is not None or not outside:
            assert tx is not None and tx is self.room.store.open, f"{self.name}.{call} needs the open transaction"
        else:
            assert self.room.store.open is None, f"{self.name}.{call} must run outside a transaction"
        self.room.log.append((f"{self.name}.{call}", args))
        if call in self.refuse:
            raise self.refuse[call]

    def change(self, tx, undo):
        """Register how to take back a change if the transaction rolls back."""
        tx.undo.append(undo)

    def ensure_schema(self, tx):
        self.called("ensure_schema", tx=tx)

    def summary(self, tx):
        self.called("summary", tx=tx)
        return None


class FakeStore(Fake):
    name = "store"

    def __init__(self, room):
        super().__init__(room)
        self.open = None
        self.messages = []  # (Stored, Message), committed or written in the open transaction

    @contextmanager
    def transaction(self):
        assert self.open is None, "one transaction at a time"
        if "transaction" in self.refuse:
            raise self.refuse["transaction"]
        tx = self.open = FakeTransaction()
        self.room.log.append(("store.begin", ()))
        try:
            yield tx
        except BaseException:
            for undo in reversed(tx.undo):
                undo()
            tx.state = "rolled back"
            self.room.log.append(("store.rollback", ()))
            raise
        else:
            tx.state = "committed"
            self.room.log.append(("store.commit", ()))
        finally:
            self.open = None

    def find_duplicate(self, tx, sender_id, client_msg_id, body):
        self.called("find_duplicate", sender_id, client_msg_id, body, tx=tx)
        for stored, message in self.messages:
            if (message.sender_id, message.client_msg_id) == (sender_id, client_msg_id):
                if message.body != body:
                    raise Refusal(409, "trigger_consumed")
                return stored
        return None

    def append(self, tx, message):
        self.called("append", message, tx=tx)
        stored = Stored(len(self.messages) + 1, f"{len(self.messages) + 1:032x}")
        self.messages.append((stored, message))
        self.change(tx, self.messages.pop)
        return stored

    def page(self, tx, before_seq, limit):
        self.called("page", before_seq, limit, tx=tx)
        return [row for row in self.messages if row[0].seq < before_seq][-limit:]

    def latest(self, tx, limit):
        self.called("latest", limit, tx=tx)
        return self.messages[-limit:]


class FakeRate(Fake):
    name = "rate"

    def __init__(self, room):
        super().__init__(room)
        self.healthy_value = True
        self.charges = {}  # bucket -> action IDs
        self.wait = 7

    def healthy(self, tx):
        self.called("healthy", tx=tx)
        return self.healthy_value

    def charge(self, tx, bucket, action_id, limit, window_s):
        self.called("charge", bucket, action_id, limit, window_s, tx=tx)
        charged = self.charges.setdefault(bucket, [])
        if action_id in charged:
            return True
        if len(charged) >= limit:
            return False
        charged.append(action_id)
        self.change(tx, lambda: charged.remove(action_id))
        return True

    def release(self, tx, bucket, action_id):
        self.called("release", bucket, action_id, tx=tx)
        charged = self.charges.get(bucket, [])
        if action_id in charged:
            charged.remove(action_id)
            self.change(tx, lambda: charged.append(action_id))

    def retry_after(self, tx, bucket, limit, window_s):
        self.called("retry_after", bucket, limit, window_s, tx=tx)
        return self.wait


class FakeMembers(Fake):
    name = "members"
    SECTION = None

    def __init__(self, room):
        super().__init__(room)
        self.principals = {}  # connection -> Principal
        self.active_ids = {AGENT_A.member_id, AGENT_B.member_id}

    def principal(self, connection):
        self.called("principal", connection, outside=True)
        if connection not in self.principals:
            raise Refusal(403, "member_auth_refused")
        return self.principals[connection]

    def active(self, tx, member_id):
        self.called("active", member_id, tx=tx)
        return member_id in self.active_ids

    # The answer shape is fixed and has no state, so the fake gives the real one.
    refusal_answer = staticmethod(members.refusal_answer)


class FakeMentions(Fake):
    name = "mentions"

    def __init__(self, room):
        super().__init__(room)
        self.named = []

    def parse(self, body, roster):
        self.room.log.append(("mentions.parse", (body, roster)))
        return list(self.named)


class FakeFanout(Fake):
    name = "fanout"

    def __init__(self, room):
        super().__init__(room)
        self.mentioned = []  # the members the next operator message names
        self.staged = []  # (seq, sender member ID)
        self.acked = {}

    def stage(self, tx, stored, sender):
        self.called("stage", stored, sender, tx=tx)
        self.staged.append((stored.seq, sender.member_id))
        self.change(tx, self.staged.pop)
        # As the real module: only an operator's message opens a trigger.
        if sender.role == "operator":
            for member_id in self.mentioned:
                self.room.triggers.open(tx, member_id, stored.seq, sender.member_id)
        return [(stored.seq, member_id) for member_id in sorted(self.room.members.active_ids)
                if member_id != sender.member_id]

    def feed(self, tx, member_id, after_seq, limit):
        self.called("feed", member_id, after_seq, limit, tx=tx)
        return []

    def ack(self, tx, member_id, through_seq):
        self.called("ack", member_id, through_seq, tx=tx)
        self.acked[member_id] = through_seq

    def receipts(self, tx, since_seq):
        self.called("receipts", since_seq, tx=tx)
        return {}


class FakeTriggers(Fake):
    name = "triggers"

    def __init__(self, room):
        super().__init__(room)
        self.healthy_value = True
        self.states = {}  # trigger ID -> "open", "consumed" or "cancelled"
        self.owners = {}  # trigger ID -> member ID

    def healthy(self, tx):
        self.called("healthy", tx=tx)
        return self.healthy_value

    def add(self, member_id):
        """An open trigger, as if an operator mention had opened it before the test."""
        trigger_id = f"{len(self.states) + 1:032x}"
        self.states[trigger_id], self.owners[trigger_id] = "open", member_id
        return trigger_id

    def open(self, tx, member_id, trigger_seq, source_sender_id):
        self.called("open", member_id, trigger_seq, source_sender_id, tx=tx)
        trigger_id = self.add(member_id)
        self.change(tx, lambda: (self.states.pop(trigger_id), self.owners.pop(trigger_id)))
        return trigger_id

    def consume(self, tx, trigger_id, member_id, client_msg_id):
        self.called("consume", trigger_id, member_id, client_msg_id, tx=tx)
        state = self.states.get(trigger_id) if self.owners.get(trigger_id) == member_id else None
        if state != "open":
            raise Refusal(409, "trigger_cancelled" if state == "cancelled" else "trigger_consumed")
        self.states[trigger_id] = "consumed"
        self.change(tx, lambda: self.states.__setitem__(trigger_id, "open"))

    def cancel(self, tx, where, reason):
        self.called("cancel", where, reason, tx=tx)
        for trigger_id, state in self.states.items():
            if state == "open":
                self.states[trigger_id] = "cancelled"


class FakePolicy(Fake):
    name = "policy"
    SECTION = None

    def __init__(self, room):
        super().__init__(room)
        self.healthy_value = True
        self.paused = False
        self.in_window = True
        self.budget_wait = None  # seconds until the next allowed reply, or None when the budget has room
        self.wake = Decision(True)

    def healthy(self, tx):
        self.called("healthy", tx=tx)
        return self.healthy_value

    def gate_pause(self, tx, ctx):
        self.called("gate_pause", ctx, tx=tx)
        if self.paused:
            raise Refusal(409, "room_paused")

    def gate_window(self, tx, ctx):
        self.called("gate_window", ctx, tx=tx)
        if not self.in_window:
            raise Refusal(409, "outside_active_window")

    def gate_budget(self, tx, ctx):
        self.called("gate_budget", ctx, tx=tx)
        if self.budget_wait is not None:
            raise Refusal(429, "reply_rate_limited", self.budget_wait)

    def allows_wake(self, tx, ctx):
        self.called("allows_wake", ctx, tx=tx)
        return self.wake


class FakeMutes(Fake):
    name = "mutes"
    SECTION = None

    def __init__(self, room):
        super().__init__(room)
        self.healthy_value = True
        self.hidden_from = set()  # member IDs that get no message
        self.muted_senders = set()

    def healthy(self, tx):
        self.called("healthy", tx=tx)
        return self.healthy_value

    def hides(self, tx, member_id, message):
        self.called("hides", member_id, message, tx=tx)
        return member_id in self.hidden_from

    def blocks_post(self, tx, ctx):
        self.called("blocks_post", ctx, tx=tx)
        if ctx.sender.member_id in self.muted_senders:
            raise Refusal(403, "muted")


class FakeWake(Fake):
    name = "wake"

    def __init__(self, room):
        super().__init__(room)
        self.considered = []
        self.rows = {}  # attempt ID -> the wake state word
        self.answer = WakeAnswer("accepted")
        self.asked = []

    def consider(self, msg_seq):
        self.called("consider", msg_seq, outside=True)
        self.considered.append(msg_seq)

    def record(self, tx, ctx, decision):
        self.called("record", ctx, decision, tx=tx)
        self.rows[ctx.attempt_id] = "sending" if decision.allowed else "deferred"
        self.change(tx, lambda: self.rows.pop(ctx.attempt_id))

    def ask(self, ctx):
        self.called("ask", ctx, outside=True)
        # The record step is committed before anything is asked.
        assert self.rows.get(ctx.attempt_id) == "sending", "wake.ask needs a committed sending row"
        self.asked.append(ctx.attempt_id)
        return self.answer

    def settle(self, tx, ctx, answer):
        self.called("settle", ctx, answer, tx=tx)
        self.rows[ctx.attempt_id] = {"accepted": "sent", "refused": "deferred"}.get(answer.result, "uncertain")


class FakeWakeLedger(Fake):
    name = "wake_ledger"

    def __init__(self, room):
        super().__init__(room)
        self.floors = {}  # member ID -> the action ID that holds its floor

    def charge(self, member_id, action_id, floor_s):
        self.room.log.append(("wake_ledger.charge", (member_id, action_id, floor_s)))
        if "charge" in self.refuse:
            raise self.refuse["charge"]
        if member_id in self.floors:
            return Decision(False, "floor", float(floor_s))
        self.floors[member_id] = action_id
        return Decision(True)

    def void(self, action_id):
        self.room.log.append(("wake_ledger.void", (action_id,)))
        for member_id, holder in list(self.floors.items()):
            if holder == action_id:
                del self.floors[member_id]


FAKES = (FakeStore, FakeRate, FakeMembers, FakeMentions, FakeFanout, FakeTriggers, FakePolicy, FakeMutes,
         FakeWake, FakeWakeLedger)


class FakeRoom:
    """One fake of every module, sharing one call log."""

    def __init__(self):
        self.log = []  # (call name, arguments without tx), in order
        for fake in FAKES:
            setattr(self, fake.name, fake(self))

    @property
    def calls(self):
        return [name for name, _ in self.log]

    def clear(self):
        self.log.clear()
