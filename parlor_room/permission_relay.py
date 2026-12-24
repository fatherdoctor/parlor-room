"""Owner-side relay for a qualified native permission producer.

The private Unix stream accepts only the pinned CLI process. It speaks newline
delimited JSON: open(provider_request, context, choices), update(permission_id,
context, choices), close(permission_id), and receipt(permission_id, choice_id, state).
Each opening reply names its permission_id. A resolve event names both IDs and
the choice_id. The producer must compare the opening with its current native
request and arbitrate terminal and remote answers there before reporting
applied or gone. A producer must close an opening when its native lifetime ends.

An answer to a retired ID sends nothing. It gives gone only when the provider
closed, changed or resolved that opening, uncertain when an earlier answer to it
has no known result, and unavailable in every other case.

The existing send socket exposes permission_list and permission_answer to the
dedicated server account. Its caller_uid must be reserved for Parlor and must
be inaccessible to agents, including agents elsewhere on the host.
An agent account with administrator rights is not separated from the page.
"""

import contextlib
import json
import secrets
import socket
import socketserver
import threading
import time
from dataclasses import dataclass, field

from .audit import audit
from .local_socket import peer_identity

MAX_ENTRIES = 4
MAX_ENTRY = 2048
MAX_LIST_REPLY = 16 * 1024
MAX_FRAME = 4096
MAX_CHOICES = 16
MAX_RETIRED = 64
LIFETIME = 120
RECEIPT_TIMEOUT = 2


def encoded(value):
    return json.dumps(value, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def label(value, limit):
    return (isinstance(value, str) and 0 < len(value) <= limit and bool(value.strip())
            and not any(0xD800 <= ord(char) <= 0xDFFF for char in value))


def public_entry(message, permission_id):
    context, choices = message.get("context"), message.get("choices")
    if not label(context, MAX_ENTRY) or not isinstance(choices, list) or not 0 < len(choices) <= MAX_CHOICES:
        return None
    ids = set()
    for choice in choices:
        if (not isinstance(choice, dict) or choice.keys() - {"id", "label", "scope"}
                or not label(choice.get("id"), 128) or not label(choice.get("label"), MAX_ENTRY)
                or ("scope" in choice and not label(choice["scope"], MAX_ENTRY))
                or choice["id"] in ids):
            return None
        ids.add(choice["id"])
    entry = {"id": permission_id, "context": context, "choices": choices}
    return entry if len(encoded(entry)) <= MAX_ENTRY else None


@dataclass
class Opening:
    provider_request: str
    public: dict
    expires: float
    choice: str | None = None
    outcome: str = "uncertain"
    finished: threading.Event = field(default_factory=threading.Event)


class PermissionRelay:
    def __init__(self, gate):
        self.gate = gate
        self.lock = threading.Lock()
        self.channel = None
        self.binding = None
        self.entries = {}
        self.retired = {}  # the last retired IDs, each with the state of a later answer to it
        self.closed = False

    def isolated(self):
        # A root-owned CLI can assume the server identity as well.
        return (self.gate.uid > 0 and self.gate.caller_uid > 0
                and self.gate.caller_uid != self.gate.uid)

    def owner(self):
        gate = self.gate
        return gate.owner_pid, gate.owner_ticks, gate.generation

    def attach(self, channel, pid, uid):
        with self.lock:
            binding = self.owner()
            if (self.closed or self.channel is not None or not self.isolated()
                    or (pid, uid) != (binding[0], self.gate.uid)
                    or not self.gate.owner_current() or binding != self.owner()):
                return False
            self.channel, self.binding = channel, binding
            return True

    def retire(self, permission_id, outcome="uncertain"):
        entry = self.entries.pop(permission_id)
        entry.outcome = outcome
        if outcome in ("applied", "gone"):
            later = "gone"
        else:
            later = "unavailable" if entry.choice is None else "uncertain"
        self.retired[permission_id] = later
        if len(self.retired) > MAX_RETIRED:
            del self.retired[next(iter(self.retired))]
        entry.finished.set()

    def disconnect(self):
        for permission_id in list(self.entries):
            self.retire(permission_id)
        if self.channel is not None:
            with contextlib.suppress(OSError):
                self.channel.shutdown(socket.SHUT_RDWR)
        self.channel = self.binding = None

    def detach(self, channel):
        with self.lock:
            if channel is self.channel:
                self.disconnect()

    def close(self):
        with self.lock:
            self.closed = True
            self.disconnect()

    def current(self):
        if self.channel is None:
            return False
        if not self.isolated() or not self.gate.owner_current() or self.binding != self.owner():
            self.disconnect()
            return False
        return True

    def writable(self):
        if not self.current():
            return False
        enabled = self.gate.enabled()
        if not self.current():
            return False
        now = time.monotonic()
        for permission_id, entry in list(self.entries.items()):
            # Hide dispatched answers until the provider resolves them or the stream ends.
            if entry.choice is None and (not enabled or entry.expires <= now):
                self.retire(permission_id)
        return enabled

    def refresh(self):
        with self.lock:
            self.writable()

    def status(self, reply, uid):
        if uid == self.gate.caller_uid:
            with self.lock:
                if self.writable() and reply.get("generation") == self.binding[2]:
                    return {**reply, "permission_relay": True}
        return reply

    def request(self, message, uid):
        kind = message["type"]
        if uid != self.gate.caller_uid or not self.isolated():
            reply = {"state": "unavailable"}
        elif kind == "permission_list":
            with self.lock:
                if self.writable():
                    reply = {"state": "live", "owner_generation": self.binding[2],
                             "entries": [entry.public for entry in self.entries.values() if entry.choice is None]}
                    # Include the handler's request ID and newline in the wire limit.
                    if len(json.dumps({"id": message.get("id"), **reply})) + 1 > MAX_LIST_REPLY:
                        reply = {"state": "unavailable", "reason": "permission_list_too_large"}
                else:
                    reply = {"state": "unavailable"}
        else:
            reply = {"state": self.answer(message)}
        audit("gate_permission", reply["state"])
        return reply

    def send(self, message):
        try:
            self.channel.sendall(encoded(message) + b"\n")
        except OSError:
            self.disconnect()
            return False
        return True

    def answer(self, message):
        permission_id, choice = message.get("permission_id"), message.get("choice_id")
        try:
            held = self.gate.lock()
        except OSError:
            return "unavailable"
        # Relinking takes the same input lock. Keep it only through dispatch:
        # the producer still has to arbitrate with the terminal.
        with held, self.lock:
            if not self.writable():
                return "unavailable"
            if message.get("owner_generation") != self.binding[2]:
                return "unavailable"
            if not isinstance(permission_id, str):
                return "unavailable"
            entry = self.entries.get(permission_id)
            if entry is None:
                return self.retired.get(permission_id, "unavailable")
            if entry.choice is not None:
                return "unavailable"
            if not any(option["id"] == choice for option in entry.public["choices"]):
                return "unavailable"
            entry.choice = choice
            if not self.send({"type": "resolve", "permission_id": permission_id,
                              "provider_request": entry.provider_request, "choice_id": choice}):
                return "uncertain"
        entry.finished.wait(RECEIPT_TIMEOUT)
        with self.lock:
            if self.entries.get(permission_id) is entry:
                self.disconnect()
            return entry.outcome

    def producer_message(self, channel, message):
        with self.lock:
            if channel is not self.channel or not self.current():
                return False
            kind = message.get("type")
            permission_id = message.get("permission_id")
            entry = self.entries.get(permission_id) if isinstance(permission_id, str) else None
            if kind == "receipt":
                # The switch was asked before the dispatch. A receipt only tells what the provider did since then.
                if entry is not None and entry.choice is not None:
                    state = message.get("state")
                    if message.get("choice_id") == entry.choice and state in ("applied", "gone"):
                        self.retire(permission_id, state)
                    else:
                        self.disconnect()
                return self.channel is channel
            if kind == "close":
                if entry is not None:
                    self.retire(permission_id, "gone")
                return True
            if kind not in ("open", "update"):
                return False
            result = self.publish(kind, message, permission_id, entry)
            return self.channel is channel and self.send(result)

    def publish(self, kind, message, permission_id, entry):
        unavailable = {"state": "unavailable"}
        if not self.writable():
            return unavailable
        fresh_id = secrets.token_hex(16)
        public = public_entry(message, fresh_id)
        if kind == "update":
            if entry is None or self.entries.get(permission_id) is not entry or entry.choice is not None:
                return unavailable
            if public is not None and all(public[key] == entry.public[key] for key in ("context", "choices")):
                return {"state": "live", "permission_id": permission_id}
            self.retire(permission_id, "gone")
            provider_request = entry.provider_request
        else:
            provider_request = message.get("provider_request")
            if not label(provider_request, 128):
                return unavailable
            if any(old.provider_request == provider_request for old in self.entries.values()):
                return unavailable
        if public is None or len(self.entries) >= MAX_ENTRIES:
            return unavailable
        self.entries[fresh_id] = Opening(provider_request, public, time.monotonic() + LIFETIME)
        return {"state": "live", "permission_id": fresh_id}


class ProducerHandler(socketserver.BaseRequestHandler):
    """One persistent producer stream. The send gate runs on its own socket."""

    def handle(self):
        channel, relay = self.request, self.server.relay
        channel.settimeout(0.5)
        if not relay.attach(channel, *peer_identity(channel)):
            return
        pending = b""
        started = None
        try:
            while True:
                try:
                    chunk = channel.recv(MAX_FRAME + 1 - len(pending))
                except TimeoutError:
                    if not pending:
                        continue
                    return
                if not chunk:
                    return
                pending += chunk
                while b"\n" in pending:
                    line, pending = pending.split(b"\n", 1)
                    message = json.loads(line)
                    if (len(line) >= MAX_FRAME or not isinstance(message, dict)
                            or not relay.producer_message(channel, message)):
                        return
                    started = None
                if len(pending) >= MAX_FRAME:
                    return
                if pending:
                    now = time.monotonic()
                    started = now if started is None else started
                    if now - started >= 0.5:
                        return
        except (OSError, ValueError, RecursionError):
            pass
        finally:
            relay.detach(channel)
