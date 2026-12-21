"""One fake per gate module of the design, section 4.7, for the tests of a room module.

`FakeRoom()` holds one fake of each module under the module's name, so it is the `gates` a pipeline takes:

    room = FakeRoom()
    pipeline.member_post(room, ctx)
    room.calls          # the names of the calls, in order: ["store.begin", "store.find_duplicate", ...]

Each fake has one method for every function of its module, with the same parameter names. It keeps its state in
plain attributes that a test sets (`room.policy.paused = True`, `room.policy.handoffs = 2`). A change made
inside a transaction is undone when the transaction rolls back, as the real tables do. A fake that takes `tx`
fails the test when it is not the open transaction; a fake that must run outside a transaction (`wake.consider`,
`wake.ask`) fails the test when one is open. `fake.refuse["call"] = error` makes one call raise
(`room.turns.refuse["open"] = Refusal(409, "turn_running")`).

Where a stub of the package refuses, the fake does the plain thing and refuses only when a test asks. Where a
stub gives a neutral value, the fake gives the same value until a test sets its attribute.

All names and messages are invented. Nothing here opens a file, a socket or a database.
"""

from contextlib import contextmanager
from dataclasses import dataclass

from parlor_room.room import members
from parlor_room.room.pipeline import Decision, Delivery, Principal, Refusal, Stored, WakeAnswer
from parlor_room.site_config import RoomConfig


OPERATOR = Principal("operator", "operator")
AGENT_A = Principal("claude-a", "agent")
AGENT_B = Principal("gemini-b", "agent")

# An invented time: the clock of every fake transaction until a test sets `room.store.now`.
NOW = 1797724800.0


@dataclass(frozen=True)
class RoomRecord(RoomConfig):
    """A `RoomConfig` with the room kind of the design, section 2.3, which `operator_post` reads. It works before
    and after design task 35 gives `RoomConfig` that field."""

    kind: str = "local"


class FakeTransaction:
    """`room` is the `RoomConfig` of the room and `now` the clock, read once when the transaction opened."""

    def __init__(self, room=None, now=NOW):
        self.room = room
        self.now = now
        self.state = "open"
        self.undo = []


class Fake:
    name = ""

    def __init__(self, room):
        self.room = room
        self.refuse = {}

    def called(self, call, *args, tx=None, outside=False, anywhere=False):
        """Log one call. It needs the open transaction, or with `outside` no open transaction; `anywhere` is for
        a call that takes no `tx` and may run in either place."""
        if anywhere:
            pass
        elif tx is not None or not outside:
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
        self.rooms = {}  # room ID -> RoomConfig, as `configure` got them
        self.now = NOW
        self.messages = []  # (Stored, Message), committed or written in the open transaction

    def configure(self, rooms):
        self.called("configure", rooms, outside=True)
        self.rooms = {config.id: config for config in rooms}

    def config(self, room_id):
        """The record of a room; an invented one for a room that no test configured."""
        return self.rooms.get(room_id) or RoomRecord(room_id, "Room", "/nonexistent/room.sqlite3",
                                                     "/nonexistent/members.sock", ())

    # The default is for a test that needs a transaction and names no room. The pipelines always pass the room.
    @contextmanager
    def transaction(self, room_id="room"):
        assert self.open is None, "one transaction at a time"
        if "transaction" in self.refuse:
            raise self.refuse["transaction"]
        tx = self.open = FakeTransaction(self.config(room_id), self.now)
        self.room.log.append(("store.begin", (room_id,)))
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

    def get(self, tx, seq):
        self.called("get", seq, tx=tx)
        for stored, message in self.messages:
            if stored.seq == seq:
                return {"seq": stored.seq, "id": stored.msg_id, "sender_id": message.sender_id,
                        "kind": message.kind, "text": message.body}
        return None

    def page(self, tx, before_seq, limit):
        self.called("page", before_seq, limit, tx=tx)
        return [row for row in self.messages if row[0].seq < before_seq][-limit:]

    def latest(self, tx, limit):
        self.called("latest", limit, tx=tx)
        return self.messages[-limit:]

    def prune(self, tx):
        self.called("prune", tx=tx)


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
        self.records = ()  # the RoomMember records that `roster` gives
        self.owner_uids = {}  # member ID -> UID
        self.served = []  # room IDs

    def principal(self, connection):
        self.called("principal", connection, outside=True)
        if connection not in self.principals:
            raise Refusal(403, "member_auth_refused")
        return self.principals[connection]

    def active(self, tx, member_id):
        self.called("active", member_id, tx=tx)
        return member_id in self.active_ids

    def roster(self, tx):
        self.called("roster", tx=tx)
        return tuple(self.records)

    def owner_uid(self, tx, member_id):
        self.called("owner_uid", member_id, tx=tx)
        return self.owner_uids.get(member_id)

    def serve(self, room_id):
        # The fake listens on nothing; it notes the room.
        self.called("serve", room_id, outside=True)
        self.served.append(room_id)

    # The answer shape is fixed and has no state, so the fake gives the real one.
    refusal_answer = staticmethod(members.refusal_answer)


class FakeMentions(Fake):
    name = "mentions"

    def __init__(self, room):
        super().__init__(room)
        self.named = []
        self.whole = False  # the next message asks for a whole-room turn

    def parse(self, body, roster):
        self.called("parse", body, roster, anywhere=True)
        return list(self.named)

    def whole_room(self, body):
        self.called("whole_room", body, anywhere=True)
        return self.whole


class FakeFanout(Fake):
    name = "fanout"

    def __init__(self, room):
        super().__init__(room)
        self.mentioned = []  # the members the next operator message names
        self.staged = []  # (seq, sender member ID)
        self.acked = {}
        self.pruned = []

    def stage(self, tx, stored, sender):
        self.called("stage", stored, sender, tx=tx)
        self.staged.append((stored.seq, sender.member_id))
        self.change(tx, self.staged.pop)
        # As the real module: only an operator's message opens a trigger.
        if sender.role == "operator":
            for member_id in self.mentioned:
                self.room.triggers.open(tx, member_id, stored.seq, sender.member_id)
        return [Delivery(member_id, "staged", mentioned=member_id in self.mentioned)
                for member_id in sorted(self.room.members.active_ids) if member_id != sender.member_id]

    def feed(self, tx, member_id, after_seq, limit):
        self.called("feed", member_id, after_seq, limit, tx=tx)
        return []

    def ack(self, tx, member_id, through_seq):
        self.called("ack", member_id, through_seq, tx=tx)
        self.acked[member_id] = through_seq

    def receipts(self, tx, since_seq):
        self.called("receipts", since_seq, tx=tx)
        return {}

    def prune(self, tx, below_seq):
        self.called("prune", below_seq, tx=tx)
        self.pruned.append(below_seq)


class FakeTriggers(Fake):
    name = "triggers"

    def __init__(self, room):
        super().__init__(room)
        self.healthy_value = True
        self.states = {}  # trigger ID -> "open", "consumed" or "cancelled"
        self.owners = {}  # trigger ID -> member ID
        self.seqs = {}  # trigger ID -> the seq of the message that opened it
        self.sources = {}  # trigger ID -> "mention", "turn" or "handoff"
        self.reasons = {}  # trigger ID -> the reason of its cancel or decline
        self.acknowledged = []  # trigger IDs that `working` marked
        self.handed = []  # the trigger IDs that the next `handoff` gives
        self.pruned = []

    def healthy(self, tx):
        self.called("healthy", tx=tx)
        return self.healthy_value

    def add(self, member_id, trigger_seq=0, source="mention"):
        """An open trigger, as if an operator mention had opened it before the test."""
        trigger_id = f"{len(self.states) + 1:032x}"
        self.states[trigger_id], self.owners[trigger_id] = "open", member_id
        self.seqs[trigger_id], self.sources[trigger_id] = trigger_seq, source
        return trigger_id

    def forget(self, trigger_id):
        for table in (self.states, self.owners, self.seqs, self.sources):
            table.pop(trigger_id)

    def state_for(self, trigger_id, member_id):
        """The state of a trigger for a caller; None when it is not the caller's."""
        return self.states.get(trigger_id) if self.owners.get(trigger_id) == member_id else None

    def open(self, tx, member_id, trigger_seq, source_sender_id, source="mention"):
        self.called("open", member_id, trigger_seq, source_sender_id, source, tx=tx)
        trigger_id = self.add(member_id, trigger_seq, source)
        self.change(tx, lambda: self.forget(trigger_id))
        return trigger_id

    def handoff(self, tx, consumed_trigger_id, stored, deliveries):
        self.called("handoff", consumed_trigger_id, stored, deliveries, tx=tx)
        return list(self.handed)

    def consume(self, tx, trigger_id, member_id, client_msg_id):
        self.called("consume", trigger_id, member_id, client_msg_id, tx=tx)
        state = self.state_for(trigger_id, member_id)
        if state != "open":
            raise Refusal(409, "trigger_cancelled" if state == "cancelled" else "trigger_consumed")
        self.states[trigger_id] = "consumed"
        self.change(tx, lambda: self.states.__setitem__(trigger_id, "open"))

    def working(self, tx, trigger_id, member_id):
        self.called("working", trigger_id, member_id, tx=tx)
        if self.state_for(trigger_id, member_id) != "open":
            raise Refusal(409, "trigger_consumed")
        self.acknowledged.append(trigger_id)
        self.change(tx, self.acknowledged.pop)
        return self.seqs[trigger_id]

    def decline(self, tx, trigger_id, member_id, reason, outcome=None, outcome_key=None):
        self.called("decline", trigger_id, member_id, reason, outcome, outcome_key, tx=tx)
        if self.state_for(trigger_id, member_id) != "open":
            raise Refusal(409, "trigger_consumed")
        self.close(tx, trigger_id, reason)
        return "cancelled"

    def close(self, tx, trigger_id, reason):
        self.states[trigger_id], self.reasons[trigger_id] = "cancelled", reason
        self.change(tx, lambda: (self.states.__setitem__(trigger_id, "open"), self.reasons.pop(trigger_id)))

    def cancel(self, tx, where, reason):
        self.called("cancel", where, reason, tx=tx)
        assert isinstance(where, dict) and len(where) == 1, "triggers.cancel takes a dict with exactly one key"
        (key, value), = where.items()
        assert key in ("trigger", "member", "root", "all"), f"triggers.cancel does not know the key {key!r}"
        cancelled = []
        for trigger_id, state in list(self.states.items()):
            # The fake keeps no root: the message that opened a trigger stands for it.
            chosen = {"trigger": trigger_id == value, "member": self.owners[trigger_id] == value,
                      "root": self.seqs[trigger_id] == value, "all": value is True}[key]
            if state == "open" and chosen:
                self.close(tx, trigger_id, reason)
                cancelled.append((trigger_id, self.owners[trigger_id]))
        return cancelled

    def pending(self, tx):
        self.called("pending", tx=tx)
        return [{"trigger_id": trigger_id, "member_id": self.owners[trigger_id],
                 "trigger_seq": self.seqs[trigger_id], "source": self.sources[trigger_id],
                 "root_seq": self.seqs[trigger_id]}
                for trigger_id, state in self.states.items() if state == "open"]

    def expire(self, tx):
        self.called("expire", tx=tx)

    def prune(self, tx, below_seq):
        self.called("prune", below_seq, tx=tx)
        self.pruned.append(below_seq)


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
        self.handoffs = 0  # the number `allows_handoff` gives
        self.reply = Decision(True)  # the answer of `reply_allowed`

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

    def allows_handoff(self, tx, ctx):
        self.called("allows_handoff", ctx, tx=tx)
        return self.handoffs

    def reply_allowed(self, tx, member_id, source):
        self.called("reply_allowed", member_id, source, tx=tx)
        return self.reply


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
        self.considered = []  # (room ID, seq)
        self.nudged = []  # (room ID, member ID)
        self.rows = {}  # attempt ID -> the wake state word
        self.answer = WakeAnswer("accepted")
        self.asked = []
        self.pruned = []

    def consider(self, room_id, seq):
        self.called("consider", room_id, seq, outside=True)
        self.considered.append((room_id, seq))

    def nudge(self, room_id, member_id):
        self.called("nudge", room_id, member_id, outside=True)
        self.nudged.append((room_id, member_id))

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

    def prune(self, tx, below_seq):
        self.called("prune", below_seq, tx=tx)
        self.pruned.append(below_seq)


class FakeWakeLedger(Fake):
    """The ledger is a file: its calls take no `tx`, and nothing here rolls back with a transaction."""

    name = "wake_ledger"

    def __init__(self, room):
        super().__init__(room)
        self.path = None
        self.floors = {}  # member ID -> the action ID that holds its floor
        self.wait = 300.0  # the delay a held floor answers with, in seconds from now
        self.next = 0  # the answer of `next_allowed`

    def configure(self, path):
        self.called("configure", path, anywhere=True)
        self.path = path

    def charge(self, member_id, action_id, cause, kind, source, now):
        self.called("charge", member_id, action_id, cause, kind, source, now, anywhere=True)
        if member_id in self.floors:
            return Decision(False, "floor", self.wait)
        self.floors[member_id] = action_id
        return Decision(True)

    def void(self, action_id):
        self.called("void", action_id, anywhere=True)
        for member_id, holder in list(self.floors.items()):
            if holder == action_id:
                del self.floors[member_id]

    def next_allowed(self, member_id, cause, kind, now):
        self.called("next_allowed", member_id, cause, kind, now, anywhere=True)
        return self.next


class FakeImages(Fake):
    name = "images"

    def __init__(self, room):
        super().__init__(room)
        self.healthy_value = True
        self.saved = {}  # the record that `save` gives
        self.attached = []  # (image ID, seq, sender member ID)
        self.described = {}  # the answer of `describe`
        self.files = {}  # (member ID, seq) -> (record, path)
        self.pruned = []

    def healthy(self, tx):
        self.called("healthy", tx=tx)
        return self.healthy_value

    def save(self, tx, uploader, client_msg_id, image, data):
        self.called("save", uploader, client_msg_id, image, data, tx=tx)
        return dict(self.saved)

    def attach(self, tx, image_id, stored, sender):
        self.called("attach", image_id, stored, sender, tx=tx)
        self.attached.append((image_id, stored.seq, sender.member_id))
        self.change(tx, self.attached.pop)

    def describe(self, tx, seqs):
        self.called("describe", seqs, tx=tx)
        return dict(self.described)

    def open_for_member(self, tx, member_id, seq):
        self.called("open_for_member", member_id, seq, tx=tx)
        if (member_id, seq) not in self.files:
            raise Refusal(404, "no_image")
        return self.files[(member_id, seq)]

    def sweep(self, tx):
        self.called("sweep", tx=tx)

    def prune(self, tx, below_seq):
        self.called("prune", below_seq, tx=tx)
        self.pruned.append(below_seq)


class FakeTurns(Fake):
    name = "turns"

    def __init__(self, room):
        super().__init__(room)
        self.healthy_value = True
        self.opened = []  # the seq of each message that opened a turn
        self.stopped = []  # the (trigger ID, member ID) pairs that `stop` gives
        self.pruned = []

    def healthy(self, tx):
        self.called("healthy", tx=tx)
        return self.healthy_value

    def open(self, tx, stored, deliveries):
        self.called("open", stored, deliveries, tx=tx)
        self.opened.append(stored.seq)
        self.change(tx, self.opened.pop)

    def advance(self, tx, trigger_id):
        self.called("advance", trigger_id, tx=tx)

    def extend(self, tx, trigger_id):
        self.called("extend", trigger_id, tx=tx)

    def tick(self, tx):
        self.called("tick", tx=tx)

    def skip(self, tx, turn_id):
        self.called("skip", turn_id, tx=tx)

    def stop(self, tx, turn_id):
        self.called("stop", turn_id, tx=tx)
        return list(self.stopped)

    def prune(self, tx, below_seq):
        self.called("prune", below_seq, tx=tx)
        self.pruned.append(below_seq)


# In the order of `pipeline.GATE_MODULES`.
FAKES = (FakeStore, FakeRate, FakeMembers, FakeMentions, FakeFanout, FakeTriggers, FakePolicy, FakeMutes,
         FakeWake, FakeWakeLedger, FakeImages, FakeTurns)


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
