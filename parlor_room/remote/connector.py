"""An outbound loop for an enrolled connector. Its wire API has no action channel."""

import http.client
import json
import random
import secrets
import socket
import threading
import time

from ..codex_read_bridge import check_endpoint
from ..version import version
from . import pins, protocol
from .connector_file import Store
from .local_chats import LocalChats

SPAN = {"low": min(protocol.SUPPORTED_PROTOCOLS), "high": max(protocol.SUPPORTED_PROTOCOLS)}
HELLO_SECONDS = 20
REPLY_LIMIT = 16 * 1024


class RemoteError(RuntimeError):
    def __init__(self, word, delay=None):
        super().__init__(word)
        self.word = word
        self.delay = delay


# The action a reported failure reason asks of the user. A reason without a row here is reported by its word
# alone. A report never carries a connection detail.
REASON_ACTIONS = {"unreachable": "check that the console is reachable",
                  "upgrade_required": "update the incompatible installation"}


def retry_notice(word, delay):
    """The one line the run loop shows when a failure reason changes: the reason, the action it asks of the
    user, and the seconds until the next attempt."""
    action = REASON_ACTIONS.get(word)
    action = f"; {action}" if action else ""
    return f"parlor-room connector: {word}{action}; next attempt in {delay:g} seconds."


def encoded(body):
    return json.dumps(body, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def state_body(chat, epoch, number, alive, snapshot):
    body = {"chat": chat, "epoch": epoch, "n": number, "owner_alive": alive,
            "snapshot": protocol.project_snapshot(snapshot)}
    events = body["snapshot"]["events"]
    while len(encoded(body)) > protocol.STATE_BYTES:
        del events[0]
    return body


def post(state, route, body, *, key=None, dial=pins.connect):
    if route not in protocol.ROUTES:
        raise ValueError("Unknown remote route")
    payload = encoded(body)
    if len(payload) > protocol.BODY_LIMITS[route]:
        raise ValueError("Remote request is too large")
    headers = {"Content-Type": "application/json", "Connection": "close"}
    if key is not None:
        headers["Authorization"] = f"Parlor-Remote {state['host']}:{key}"
    try:
        client = dial(state["url"], state["pins"], protocol.CONNECTOR_TIMEOUT_SECONDS)
    except pins.PinMismatch:
        raise
    except pins.PinsError:
        raise RemoteError("unreachable") from None
    secure = client.sock
    # Which certificate this connection has: read before the reply closes the socket, never from the reply.
    certificate = getattr(secure, "getpeercert", None)
    der = certificate(binary_form=True) if certificate else None
    served = pins.pin(der) if der else None
    timer = threading.Timer(protocol.CONNECTOR_TIMEOUT_SECONDS, _stop_read, (secure,))
    timer.daemon = True
    try:
        timer.start()
        # The same socket is the only one pins.connect authorized.
        client.request("POST", route, payload, headers)
        response = client.getresponse()
        if response.status == 401:
            raise RemoteError("remote_auth_refused")
        if response.status == 426:
            raise RemoteError("upgrade_required")
        headers = response.headers
        lengths = headers.get_all("Content-Length") or []
        if (len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdecimal()
                or len(lengths[0]) > 5 or int(lengths[0]) > REPLY_LIMIT
                or headers.get("Transfer-Encoding") or headers.get("Content-Encoding")):
            raise RemoteError("invalid_reply")
        raw = response.read(int(lengths[0]))
        if len(raw) != int(lengths[0]):
            raise RemoteError("invalid_reply")
        value = protocol.parse_body(raw, REPLY_LIMIT)
        if route == protocol.HELLO:
            value["served_pin"] = served
        if response.status != 200:
            delay = value.get("retry_after")
            word = value.get("error")
            if not isinstance(word, str) or word not in protocol.ERRORS:
                raise RemoteError("invalid_reply")
            raise RemoteError(word, delay if type(delay) is int and 1 <= delay <= 60 else None)
        return value
    except (http.client.HTTPException, OSError, protocol.Refused):
        raise RemoteError("invalid_reply") from None
    finally:
        timer.cancel()
        client.close()


def _stop_read(sock):
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


def enroll(store, url, certificate, host, code, local, identifier, *, request=post):
    row = local.registration(identifier)
    if row["provider"] == "codex":
        check_endpoint(row["read_socket"], local.uid)
    try:
        state = store.read()
    except FileNotFoundError:
        store.initialize(url, (certificate,))
        state = store.read()
    if (state["url"] != url or certificate not in state["pins"]
            or state["host"] not in (None, host) or state["rekey"] is not None):
        raise ValueError("The enrollment does not match this connector")
    if any(binding["local_id"] == identifier for binding in state["chats"].values()):
        raise ValueError("That registration already has a binding")
    body = {"code": code, "provider": row["provider"], "label": row["label"] or identifier,
            "release": version(), "protocol": SPAN}
    if state["host"] is None:
        if state["enrollment_key"] is None:
            state["enrollment_key"] = secrets.token_hex(32)
            store.write(state)
        body["key"] = state["enrollment_key"]
    answer = request(state, protocol.ENROLL, body, key=state["key"])
    revision, chat = answer.get("revision"), answer.get("chat")
    if (answer.get("host") != host or type(answer.get("protocol")) is not int
            or answer["protocol"] not in protocol.SUPPORTED_PROTOCOLS
            or type(revision) is not int or not 1 <= revision <= protocol.MAX_N
            or not isinstance(chat, str) or not protocol.LINK_ID.fullmatch(chat)
            # As at a hello: the owner can have edited the grant since the last one, so it may only go up.
            or chat in state["chats"] or revision < (state["revision"] or 1)):
        raise RemoteError("invalid_reply")
    state.update(host=host, revision=revision, key=state["key"] or state["enrollment_key"], enrollment_key=None)
    state["chats"][chat] = {"provider": row["provider"], "local_id": identifier}
    store.write(state)
    return chat


class Connector:
    def __init__(self, store, local, *, request=post, mono=time.monotonic, notice=None):
        self.store = store
        self.local = local
        self.request = request
        self.mono = mono
        self.notice = notice
        self.epoch = secrets.token_hex(16)
        self.hello_at = None
        self.number = {}
        self.sent = {}
        self.reason = None

    def _rotate(self, state):
        pending = state["rekey"]
        if pending is None:
            return
        if not pending["ack"]:
            if self.request(state, protocol.REKEY, {"new_key": pending["key"]}, key=state["key"]).get("ok") is not True:
                raise RemoteError("invalid_reply")
            pending["ack"] = True
            self.store.write(state)

    def step(self):
        state = self.store.read()
        if state["host"] is None:
            raise ValueError("Enroll this connector before running it")
        self._rotate(state)
        pending = state["rekey"]
        key = pending["key"] if pending else state["key"]
        if pending or self.hello_at is None or self.mono() - self.hello_at >= HELLO_SECONDS:
            answer = self.request(state, protocol.HELLO,
                                  {"protocol": SPAN, "release": version(), "epoch": self.epoch,
                                   "now": int(time.time()), "chats": []}, key=key)
            revision = answer.get("revision")
            if (type(answer.get("protocol")) is not int or answer["protocol"] not in protocol.SUPPORTED_PROTOCOLS
                    or type(revision) is not int or not state["revision"] <= revision <= protocol.MAX_N
                    or answer.get("chats") != [] or type(answer.get("rekey")) is not bool):
                raise RemoteError("invalid_reply")
            prior_revision = state["revision"]
            state["revision"] = revision
            # The first pin is the current certificate, a second one is staged. Once the staged one is
            # served, the old one retires; a staged one that the site no longer stages next and never
            # served is withdrawn with the staging.
            served, held = answer.get("served_pin"), list(state["pins"])
            if len(state["pins"]) == 2 and served == state["pins"][1]:
                del state["pins"][0]
            next_pin = answer.get("next_pin")
            if next_pin is not None:
                pins.pins_of([next_pin])
                if next_pin not in state["pins"]:
                    if len(state["pins"]) == 2:
                        # A staged pin that was never served gives way only over the current certificate.
                        if served != state["pins"][0]:
                            raise RemoteError("unexpected_pin")
                        del state["pins"][1]
                    state["pins"].append(next_pin)
            elif len(state["pins"]) == 2 and served == state["pins"][0]:
                # The site stages no next certificate and the first one is still served: the second one was
                # never served, and it is withdrawn with the staging.
                del state["pins"][1]
            if pending:
                state.update(key=key, rekey=None)
            if answer["rekey"] and not pending:
                state["rekey"] = {"key": secrets.token_hex(32), "ack": False}
            if pending or answer["rekey"] or state["pins"] != held or prior_revision != revision:
                self.store.write(state)
            self.hello_at = self.mono()
            self.sent.clear()
        for chat, binding in tuple(state["chats"].items()):
            alive, snapshot = self.local.read(binding)
            number = self.number.get(chat, 0) + 1
            body = state_body(chat, self.epoch, number, alive, snapshot)
            view = (alive, body["snapshot"])
            if self.sent.get(chat) == view:
                continue
            self.number[chat] = number
            try:
                answer = self.request(state, protocol.STATE, body, key=key)
            except RemoteError as error:
                if error.word != "chat_not_bound":
                    raise
                del state["chats"][chat]
                self.store.write(state)
                self.sent.pop(chat, None)
                self.number.pop(chat, None)
                continue
            if answer.get("ok") is not True or type(answer.get("n")) is not int or answer["n"] != number:
                raise RemoteError("invalid_reply")
            self.sent[chat] = view

    def run(self, stop=None):
        stop = stop if stop is not None else threading.Event()
        backoff = 1
        while not stop.is_set():
            try:
                self.step()
                delay = backoff = 1
                # Recovered: a later failure is a new reason even when its word repeats.
                self.reason = None
            except RemoteError as error:
                if error.word in ("remote_auth_refused", "unexpected_pin"):
                    raise
                self.hello_at = None
                delay = 3600 if error.word == "upgrade_required" else error.delay
                if delay is None:
                    delay = backoff + random.uniform(0, backoff * .2)
                    backoff = min(2 * backoff, 60)
                if error.word != self.reason:
                    # One report per change of reason: a repeat of the same word stays quiet.
                    self.reason = error.word
                    if self.notice is not None:
                        self.notice(retry_notice(error.word, delay))
            stop.wait(delay)


def run(folder, roots, stop=None, notice=None):
    with Store(folder) as store:
        Connector(store, LocalChats(folder, roots), notice=notice).run(stop)
