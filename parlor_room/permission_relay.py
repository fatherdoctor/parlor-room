"""The permission requests of one attended session, between its provider and the page.

Two sides meet here, and neither has the verbs of the other.

**The provider side** is a private socket of the helper. Only the registered program and its descendants, of the same
account, may connect, one at a time, and the connection counts for one generation of the gate. A producer opens,
updates and closes requests, and it gets the answer to its own request. It has no verb that decides. Its place below
the program says where it runs, not that it is honest: a command that the agent runs stands there too. Such a caller
could show a request of its own, and could answer none.

    to the relay:    {"type": "register"}
                     {"type": "open" or "update", "request", "context": {name: text}, "lifetime": seconds,
                      "choices": [{"id", "label", "scope" (optional)}], "cut": true, "kind", "fields" (optional)}
                     {"type": "close", "request"}
                     {"type": "result", "request", "answer", "outcome": "applied" or "gone"}
    to the producer: registered, opened, rejected, closed, and {"type": "resolve", "request", "answer", "choice", "values" (optional)}

**A producer without a socket.** The gate of Antigravity CLI reads the question from the screen itself. Its producer
(`InnerProducer`) lives in the helper: `attach` takes it, `offer` opens a request and `withdraw` closes one. No process
can connect as one. The rules are those of a hook: one producer at a time, one generation, one answer for a request.

**The page side** is the two verbs `permission_list` and `permission_answer` of the send gate. They are for the account
of the server alone, and that account must be another one than the agent's: with one number for both, or with number 0,
there is no relay. An agent account with administrator rights is not separated from the page.

**One live request.** Each opening gets a fresh ID, and changed content retires it. An answer reserves its request
before the one `resolve` goes out. The reservation stays until the provider resolves the request or the connection
ends, also after an answer that stayed uncertain: until then no new ID comes for that request, whatever its context
becomes. A request that was answered once is never opened again on the same connection.

**Opt-in.** `wanted` says whether the owner has turned the relay on. While it says no, no producer registers, an
attached one is dropped and the list is unavailable.

**A cut context.** `"cut": true` says that the context is not all of what the tool will do. The list passes it on.

**How a request ended.** The list also has `closed`, the word for each of the last retired IDs: `applied` (the provider
confirmed the page's answer), `gone` (the provider closed it), `expired`, `uncertain` (an answer went out and no word
came) or `ended` (all else). It is there without a producer too, so that the page can still tell what became of a card.
Beside it `closed_at` has, for the same IDs, the second at which each was retired, in whole seconds of the Unix time.
The key is optional for the reader: an older helper does not give it.

The records of `audit` hold words alone: nothing of a context, a label or a choice.
"""

import json
import secrets
import socket
import socketserver
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass

from .audit import audit
from .local_socket import peer_identity
from .questions import _check_answer, entry_problem
from .transcript import MAX_PERMISSION_LIST


VERBS = ("permission_list", "permission_answer")

MAX_ENTRIES = 4
MAX_ENTRY = 48 * 1024
MAX_FORM = 16 * 1024  # Questions and plans keep their original bound.
MAX_CHOICES = 16
MAX_NAME = 128  # the ID of a request or a choice, and the name of a part of the context
MAX_LINE = 52 * 1024  # one line of a producer
MAX_LIFETIME = 600
MAX_ANSWERED = 4096  # the answered requests that one connection remembers
MAX_CLOSED = 64  # the retired IDs whose word is remembered
MAX_LISTED_CLOSED = 16  # the newest of them, which the list shows

ANSWER_SECONDS = 2  # the wait for the provider's word
REGISTER_SECONDS = 2
TICK = 0.5  # one wait for a line of the producer, and the longest one for a write to it

# The words of an answer.
APPLIED = "applied"  # the provider confirmed this choice
GONE = "gone"  # the provider closed the request
UNAVAILABLE = "unavailable"  # nothing was sent, and no live request has this ID
UNCERTAIN = "uncertain"  # the choice was sent and no word came; it is never sent again
REFUSED = "refused"  # a wrong caller, form or choice
INVALID = "invalid"  # the values do not fit the offered fields
STALE = "stale"  # another generation of the owner
OFF = "off"  # the switch of the messages is off

# The words of `closed` in the list, beside APPLIED, GONE and UNCERTAIN.
EXPIRED = "expired"
ENDED = "ended"


def separated(server_uid, agent_uid):
    """True when the server and the agent run as two accounts, and neither is 0."""
    return (type(server_uid) is int and type(agent_uid) is int and server_uid > 0 and agent_uid > 0
            and server_uid != agent_uid)


def permission_reply(gate, request, uid):
    """The answer of a send gate to one of `VERBS`."""
    relay = gate.permissions
    if relay is None:
        return {"accepted": False, "reason": UNAVAILABLE}
    return relay.list(uid) if request["type"] == "permission_list" else relay.answer(request, uid)


def is_name(value):
    return isinstance(value, str) and 0 < len(value) <= MAX_NAME and value.isprintable() and not value.isspace()


def is_line(value):
    return isinstance(value, str) and value.isprintable() and bool(value.strip())


def read_content(message):
    """The context and the choices of a request, exactly as the producer gave them, or None: an entry that is not
    complete, that has a field nobody knows, or that is too large is refused as a whole."""
    context, choices, lifetime = (message.get(key) for key in ("context", "choices", "lifetime"))
    if (set(message) - {"cut", "kind", "fields"} != {"type", "request", "context", "choices", "lifetime"}
            or message.get("cut", True) is not True
            or type(lifetime) not in (int, float) or not 0 < lifetime <= MAX_LIFETIME
            or not isinstance(context, dict) or not all(is_name(key) for key in context)
            or not all(isinstance(value, str) for value in context.values())
            or not any(value.strip() for value in context.values())
            or not isinstance(choices, list) or not 0 < len(choices) <= MAX_CHOICES):
        return None
    for choice in choices:
        if (not isinstance(choice, dict) or set(choice) not in ({"id", "label"}, {"id", "label", "scope"})
                or not is_name(choice["id"]) or not is_line(choice["label"])
                or not is_line(choice.get("scope", "none"))):
            return None
    if len({choice["id"] for choice in choices}) != len(choices):
        return None
    content = {"context": context, "choices": choices}
    if "cut" in message:
        content["cut"] = True
    if "kind" in message or "fields" in message:
        if (next(iter(context), None) != "Tool" or not is_line(context["Tool"])
                or not any(value.strip() for name, value in context.items() if name != "Tool")
                or (message.get("kind"), "fields" in message) not in (("question", True), ("plan", False))):
            return None
        form = {key: message[key] for key in ("kind", "fields") if key in message}
        if entry_problem({"id": message["request"], "summary": context["Tool"], "choices": choices,
                          **({"cut": True} if "cut" in content else {}), **form}) is not None:
            return None
        content.update(form)
    limit = MAX_FORM if "kind" in content else MAX_ENTRY
    return content if len(json.dumps({"id": "0" * 32, **content})) <= limit else None


class Attempt:
    """The one answer of a request. The first word counts."""

    def __init__(self):
        self.value = secrets.token_hex(16)
        self.done = threading.Event()
        self.word = UNCERTAIN

    def settle(self, word):
        if not self.done.is_set():
            self.word = word
            self.done.set()


@dataclass
class Entry:
    request: str
    content: dict
    expires: float
    id: str
    attempt: Attempt | None = None  # the reservation


class Connection:
    """One producer. `generation` is None until it is registered."""

    def __init__(self, channel):
        self.channel = channel
        self.generation = None

    def send(self, message):
        """False when the line may not be whole at the other end. The connection then ends."""
        try:
            self.channel.sendall(json.dumps(message).encode() + b"\n")
            return True
        except OSError:
            self.end()
            return False

    def end(self):
        try:
            self.channel.shutdown(socket.SHUT_RDWR)  # It wakes the reader.
        except OSError:
            pass

    def carry(self, relay, resolve):
        """The provider at the other end of the socket carries the answer out."""

    def lines(self, relay):
        """The lines of the producer until it, its registration or the relay ends. A line that is too long ends it
        too: nobody can say which request it changed."""
        held = b""
        until = time.monotonic() + REGISTER_SECONDS
        while not relay.ended:
            if b"\n" in held:
                line, _, held = held.partition(b"\n")
                yield line
                continue
            if len(held) >= MAX_LINE or (self.generation is None and time.monotonic() >= until):
                return
            try:
                chunk = self.channel.recv(MAX_LINE - len(held))
            except TimeoutError:
                if self.generation is not None and not relay.refresh():
                    return
                continue
            if not chunk:
                return
            held += chunk


class InnerProducer:
    """A producer in the helper itself. `answer(request, choice)` carries one answer out and gives APPLIED, GONE or
    UNCERTAIN. The relay calls it without its lock, once for a request."""

    def __init__(self, answer):
        self.answer = answer
        self.generation = None

    def send(self, message):
        return True  # `carry` takes the one line that matters.

    def end(self):
        pass

    def carry(self, relay, resolve):
        try:
            args = (resolve["values"],) if "values" in resolve else ()
            word = self.answer(resolve["request"], resolve["choice"], *args)
        except Exception:  # Whatever failed: nobody knows how far it came.
            word = UNCERTAIN
        with relay.lock:
            entry = relay.entries.get(resolve["request"])
            if entry is not None and entry.attempt is not None and entry.attempt.value == resolve["answer"]:
                relay.settle(entry, {"answer": resolve["answer"], "outcome": word})


class PermissionRelay:
    """The live requests of one gate. Everything that changes them holds `lock`; the switch is asked without it,
    because its answer can take a moment."""

    def __init__(self, gate, wanted=None):
        if not separated(gate.caller_uid, gate.uid):
            raise ValueError("The permission relay needs two accounts, one for the server and one for the agent")
        self.gate = gate
        self.wanted = wanted  # True while the owner has this on; None: always
        self.lock = threading.RLock()
        self.ended = False
        self.producer = None
        self.entries = {}  # the provider's ID of a request -> Entry
        self.answered = set()  # the requests of this connection whose `resolve` went out
        # A retired ID -> (the word for an answer that still comes, the word that the list shows, the second of the end)
        self.closed = OrderedDict()

    def is_wanted(self):
        """A switch that cannot be read is off."""
        try:
            return self.wanted is None or bool(self.wanted())
        except Exception:
            return False

    def late_word(self, identifier):
        return self.closed.get(identifier, (UNAVAILABLE,))[0]

    # What ends an entry.

    def retire(self, entry, reason, word, *, tell=True):
        """Take the entry away. The caller holds the lock."""
        del self.entries[entry.request]
        if reason == APPLIED:
            shown = APPLIED
        elif reason in (GONE, "provider"):
            shown = GONE
        elif word == UNCERTAIN:
            shown = UNCERTAIN
        else:
            shown = EXPIRED if reason == EXPIRED else ENDED
        late = GONE if word == APPLIED else word
        if entry.attempt is not None and isinstance(self.producer, InnerProducer):
            late = UNCERTAIN
        self.closed[entry.id] = (late, shown, int(time.time()))
        while len(self.closed) > MAX_CLOSED:
            self.closed.popitem(last=False)
        if entry.attempt is not None:
            entry.attempt.settle(word)
        audit("permission_entry", "closed", code=reason)
        if tell and self.producer is not None:
            self.producer.send({"type": "closed", "request": entry.request, "reason": reason})

    def retire_open(self, reason, when=lambda entry: True):
        """The entries without an answer on its way. A reserved one waits for the provider or for the end of the
        connection."""
        with self.lock:
            for entry in [entry for entry in self.entries.values() if entry.attempt is None and when(entry)]:
                self.retire(entry, reason, UNAVAILABLE)

    def expire(self):
        now = time.monotonic()
        self.retire_open(EXPIRED, lambda entry: entry.expires <= now)

    def drop(self, connection, reason):
        """The end of a producer, and of all its entries. The next one starts with fresh IDs."""
        with self.lock:
            if connection is None or self.producer is not connection:
                return
            self.producer = None
            for entry in list(self.entries.values()):
                self.retire(entry, reason, UNAVAILABLE if entry.attempt is None else UNCERTAIN)
            self.answered.clear()
            connection.end()
            audit("permission_producer", "ended", code=reason)

    def close(self):
        """The end of the helper."""
        with self.lock:
            self.ended = True
            self.drop(self.producer, "shutdown")

    def refresh(self):
        """True while a wanted producer of the gate's present owner and generation is attached. It does not ask the
        switch of the messages."""
        with self.lock:
            connection = self.producer
        if connection is None:
            return False
        if connection.generation != self.gate.generation:
            self.drop(connection, "generation")
        elif not self.is_wanted():
            self.drop(connection, "not_wanted")
        elif not self.gate.owner_current():
            self.drop(connection, "owner")
        self.expire()
        with self.lock:
            return self.producer is connection

    def look(self):
        """The look of the helper by its clock."""
        if self.refresh() and self.entries and not self.gate.status_switch():
            self.retire_open("off")

    # The provider side.

    def register(self, connection, message, pid, uid):
        from .room.members import Identity

        gate = self.gate
        generation = gate.generation
        process = {"pid": gate.owner_pid, "start_ticks": gate.owner_ticks}
        if (message != {"type": "register"} or uid != gate.uid or not gate.owner_current()
                or not Identity.descends(pid, uid, process) or not self.is_wanted()):
            return False
        return self.take(connection, generation) and connection.send({"type": "registered"})

    def take(self, connection, generation):
        """Make this the one producer, for this generation of the gate."""
        with self.lock:
            if self.ended or self.producer is not None or generation != self.gate.generation:
                return False
            connection.generation = generation
            self.producer = connection
        audit("permission_producer", "registered")
        return True

    # The producer in the helper.

    def attach(self, producer):
        """True while this `InnerProducer` is the producer. It has no process to look at, all else is as in `register`."""
        generation = self.gate.generation
        if self.refresh():
            return self.producer is producer
        return self.is_wanted() and self.gate.owner_current() and self.take(producer, generation)

    def holds(self, producer, request):
        with self.lock:
            return self.producer is producer and request in self.entries

    def offer(self, producer, request, content):
        """Open a request. True when it is open."""
        message = {"type": "open", "request": request, "lifetime": MAX_LIFETIME, **content}
        if not self.put(producer, message, request):
            self.drop(producer, "renewed")
        with self.lock:
            entry = self.entries.get(request)
            return self.producer is producer and entry is not None and entry.attempt is None

    def withdraw(self, producer, request, *, answered):
        """Close a request. `answered`: the provider's terminal had the last word, and the page says so. Else it goes
        without a word, and one whose answer is unsure stays unsure."""
        with self.lock:
            entry = self.entries.get(request)
            if entry is None or self.producer is not producer:
                return
            if answered:
                self.retire(entry, "provider", GONE)
            else:
                self.retire(entry, "withdrawn", UNAVAILABLE if entry.attempt is None else UNCERTAIN)

    def receive(self, connection, line, pid, uid):
        """One line of a producer. False ends the connection."""
        try:
            message = json.loads(line)
        except (ValueError, RecursionError):
            return False
        if not isinstance(message, dict):
            return False
        if connection.generation is None:
            return self.register(connection, message, pid, uid)
        kind, request = message.get("type"), message.get("request")
        if not is_name(request) or not self.refresh():
            return False
        if kind in ("open", "update"):
            return self.put(connection, message, request)
        with self.lock:
            if self.producer is not connection:
                return False
            entry = self.entries.get(request)
            if kind == "close":
                if entry is None:
                    return connection.send({"type": "closed", "request": request, "reason": "unknown"})
                self.retire(entry, "provider", GONE)
                return True
            if kind == "result":
                if entry is not None and entry.attempt is not None:
                    self.settle(entry, message)
                return True
        return False

    def settle(self, entry, message):
        """The provider's word on the answer that it got. Any other word proves nothing, and the reservation stays."""
        word = message.get("outcome")
        if message.get("answer") == entry.attempt.value and word in (APPLIED, GONE):
            self.retire(entry, word, word, tell=False)
        else:
            entry.attempt.settle(UNCERTAIN)

    def put(self, connection, message, request):
        """Open a request, or give an open one its new content."""
        content = read_content(message)
        if (content is not None and "kind" in content and isinstance(connection, InnerProducer)
                and (content["kind"] != "question" or content["context"]["Tool"] != "agy Question")):
            content = None
        on = self.gate.status_switch()
        with self.lock:
            if self.producer is not connection or connection.generation != self.gate.generation:
                return False
            if len(self.answered) >= MAX_ANSWERED:
                return False  # A new connection starts with an empty memory.
            held = self.entries.get(request)
            reason = None
            if not on:
                self.retire_open("off")
                reason = "off"
            elif request in self.answered:
                # Also while the answer is on its way: a new ID now would be a second answer to one request.
                reason = "answered"
            elif held is None and message["type"] == "update":
                reason = "unknown"
            elif held is None or held.content != content:
                if held is not None:
                    self.retire(held, "changed", GONE)
                if content is None:
                    reason = "incomplete"
                elif len(self.entries) >= MAX_ENTRIES or not self.fits(self.list_reply(content), reserve=True):
                    reason = "full"
                else:
                    self.entries[request] = Entry(request, content, time.monotonic() + message["lifetime"],
                                                  secrets.token_hex(16))
            audit("permission_entry", "opened" if reason is None else "rejected", code=reason or message["type"])
            if reason is not None:
                return connection.send({"type": "rejected", "request": request, "reason": reason})
            return connection.send({"type": "opened", "request": request})

    # The page side.

    def offered(self, reason):
        """The capability in `status`, whose look at the terminal gave `reason`: the switch was asked there."""
        if reason == OFF:
            self.retire_open("off")
            return False
        return self.refresh()

    def server_peer(self, uid):
        return uid == self.gate.caller_uid and separated(uid, self.gate.uid)

    def list_reply(self, addition=None):
        """Under the lock, count even answers in flight when admitting a new request."""
        entries = [{"id": entry.id, **entry.content} for entry in self.entries.values()
                   if addition is not None or entry.attempt is None]
        if addition is not None:
            entries.append({"id": "0" * 32, **addition})
        ends = list(self.closed.items())[-MAX_LISTED_CLOSED:]
        return {"accepted": True, "owner_generation": self.gate.generation, "permissions": entries,
                "closed": {identifier: shown for identifier, (_, shown, _) in ends},
                "closed_at": {identifier: second for identifier, (_, _, second) in ends}}

    @staticmethod
    def fits(reply, reserve=False):
        # The handler adds the ID of the request and the line end.
        if reserve:
            # Closed records can grow after admission while other entries remain open.
            reply = {**reply, "closed": {f"{n:032x}": UNCERTAIN for n in range(MAX_LISTED_CLOSED)},
                     "closed_at": {f"{n:032x}": 99999999999999999999 for n in range(MAX_LISTED_CLOSED)}}
        return len(json.dumps({"id": "0" * 32, **reply})) + 1 <= MAX_PERMISSION_LIST

    def list(self, uid):
        if not self.server_peer(uid):
            return {"accepted": False, "reason": REFUSED}
        self.refresh()
        if not self.is_wanted():
            return {"accepted": False, "reason": UNAVAILABLE}
        if not self.gate.status_switch():
            self.retire_open("off")
            return {"accepted": False, "reason": OFF}
        with self.lock:
            generation = self.gate.generation
            if self.producer is not None and self.producer.generation != generation:
                return {"accepted": False, "reason": UNAVAILABLE}
            reply = self.list_reply()
        if not self.fits(reply):
            audit("permission_list", "too_large")
            return {"accepted": False, "reason": "too_large"}
        return reply

    def answer(self, request, uid):
        word = self.decide(request, uid)
        audit("permission_answer", word)
        return {"accepted": word == APPLIED, "result": word}

    def decide(self, request, uid):
        """One choice for one live ID: at most one `resolve` goes out, and only the provider's word is a yes."""
        generation, identifier, choice = (request.get(key) for key in ("owner_generation", "permission", "choice"))
        if (not self.server_peer(uid)
                or not all(isinstance(value, str) for value in (generation, identifier, choice))):
            return REFUSED
        there = self.refresh()
        if generation != self.gate.generation:
            return STALE
        if there and not self.gate.enabled():
            self.retire_open("off")
            return OFF
        with self.lock:
            connection = self.producer
            if connection is None:
                return self.late_word(identifier)
            if not generation == connection.generation == self.gate.generation:
                return STALE
            self.expire()
            entry = next((entry for entry in self.entries.values() if entry.id == identifier), None)
            if entry is None:
                return self.late_word(identifier)
            if entry.attempt is not None:
                return UNCERTAIN
            if choice not in [offered["id"] for offered in entry.content["choices"]]:
                return REFUSED
            values = request.get("values")
            if entry.content.get("kind") == "question" and choice == "answer":
                form = {key: value for key, value in entry.content.items() if key != "context"}
                try:
                    _check_answer({"id": identifier, "summary": entry.content["context"]["Tool"], **form}, values)
                except (ValueError, RecursionError):
                    return INVALID
            elif values is not None:
                return INVALID
            attempt = entry.attempt = Attempt()
            self.answered.add(entry.request)
            # Under the lock, so that no closure or change comes between the check and the line.
            resolve = {"type": "resolve", "request": entry.request, "answer": attempt.value, "choice": choice}
            if values is not None:
                resolve["values"] = values
            if not connection.send(resolve):
                self.drop(connection, "send_failed")
        connection.carry(self, resolve)
        attempt.done.wait(ANSWER_SECONDS)
        return attempt.word


class ProducerHandler(socketserver.BaseRequestHandler):
    """The private endpoint of the producer. `server.relay` is the relay."""

    concurrent = True

    def handle(self):
        relay = self.server.relay
        self.request.settimeout(TICK)
        connection = Connection(self.request)
        try:
            pid, uid = peer_identity(self.request)
            for line in connection.lines(relay):
                if not relay.receive(connection, line, pid, uid):
                    break
        except OSError:
            pass
        finally:
            if connection.generation is None:
                audit("permission_producer", "refused")
            relay.drop(connection, "disconnected")
