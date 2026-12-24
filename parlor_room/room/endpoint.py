"""One request to an owner's endpoint (`wake` or `stop`): connect, check the peer, wait at most 4 seconds.

The request is built here from fixed keys, so no caller can add a field or a text to it. Each call opens one
connection and writes one line at most; nothing here tries again. The caller reads the `Answer` so:

- `accepted`: the endpoint took the request.
- `refused` with a `reason`: a clean "no", and nothing was typed or started. The one exception is the reason
  `unconfirmed`: there the endpoint itself does not know, and the room records `uncertain`.
- `refused`, `unavailable` and `written` false: the endpoint was not reached, or it belongs to another user. No
  byte of the request left.
- `no_answer`: the request was written, and no valid answer came. The outcome is unknown. Never ask again.

`look` asks a wake endpoint the question `status` in the same way. It types nothing and has its own answer.
"""

import json
import os
import re
import socket
import time
from dataclasses import dataclass

from ..local_socket import peer_uid


MONOTONIC = time.monotonic

CONNECT_SECONDS = 1.0
# The whole request, the connection included. The endpoint works to a deadline of 2.7 seconds.
WAIT_SECONDS = 4.0
MAX_ANSWER = 1024
# The longest rule of an owner's stamp file looks back one hour, so no honest wait is longer.
MAX_RETRY_AFTER = 3600

ID = re.compile(r"[a-f0-9]{32}")
CAUSES = ("operator", "auto")
WAKE_REASONS = ("off", "busy", "unknown", "unavailable", "floor", "unconfirmed")
# `idle` is the runner's answer to a stop of a wake that it does not run.
REASONS = {"wake": WAKE_REASONS, "stop": (*WAKE_REASONS, "idle")}


@dataclass(frozen=True)
class Answer:
    result: str  # "accepted", "refused" or "no_answer"
    reason: str | None = None
    retry_after: float | None = None
    written: bool = False


@dataclass(frozen=True)
class Offered(Answer):
    """The answer `refused`, `busy` of a plain wake whose endpoint said `"turn": true`: nothing was typed, and the
    endpoint can put the line into the running turn when it is asked a second time with `turn`. It has the
    fields of an `Answer` and no other. An endpoint from before never gives it."""


NOT_REACHED = Answer("refused", "unavailable")
NO_ANSWER = Answer("no_answer", written=True)

# The two words of `look`, beside a `Status`.
DOWN = "down"  # nothing was reached, or what was reached gave no valid answer
OLD = "old"  # an endpoint from before the question: something listens, and no more is known
# The form of a reason in a `Status`. The words are those of the endpoint, which can be newer than this file.
REASON = re.compile(r"[a-z_]{1,32}")


@dataclass(frozen=True)
class Status:
    """The answer of a wake endpoint to `status`. `reason` is None exactly when `available` is true."""
    up: bool
    available: bool
    reason: str | None = None


def ask(socket_path, owner_uid, word, request_id, cause=None, wake_id=None, turn=False):
    """Send one request (`word` is "wake" or "stop") and return its `Answer`.

    A request that is not one of the exact forms raises `ValueError` before a socket is opened. `turn` adds the
    key `"turn": true` to a wake of the operator: the line may go into a running turn. Only an endpoint whose
    answer to the plain wake was an `Offered` understands the key, so the caller sends it to no other.
    """
    written, line = _exchange(socket_path, owner_uid, _request(word, request_id, cause, wake_id, turn))
    if line is None:
        return NO_ANSWER if written else NOT_REACHED
    return _read_answer(line, word, request_id, offers=not turn)


def look(socket_path, owner_uid, request_id):
    """Ask a wake endpoint once how it is: its `Status`, or one of the words `DOWN` and `OLD`. Nothing is typed.

    An ID of another form raises `ValueError` before a socket is opened.
    """
    if not _is_id(request_id):
        raise ValueError("A request needs an ID of 32 hex digits")
    data = json.dumps({"type": "status", "id": request_id}).encode() + b"\n"
    _, line = _exchange(socket_path, owner_uid, data)
    return DOWN if line is None else _read_status(line, request_id)


def _exchange(socket_path, owner_uid, data):
    """Send one line over one connection: `(written, line)`. `written` says whether a byte of it left, and `line` is
    None when the peer is another account or the connection failed."""
    path = os.fspath(socket_path)
    deadline = MONOTONIC() + WAIT_SECONDS
    written = False
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
            channel.settimeout(CONNECT_SECONDS)
            channel.connect(path)
            if peer_uid(channel) != owner_uid:
                return False, None
            # Not `sendall`: after an error it does not say whether a part of the line left.
            while data:
                channel.settimeout(_left(deadline))
                sent = channel.send(data)
                written = True
                data = data[sent:]
            return written, _read_line(channel, deadline)
    except OSError:
        return written, None


def _is_id(value):
    return isinstance(value, str) and ID.fullmatch(value) is not None


def _request(word, request_id, cause, wake_id, turn=False):
    """The one line of a request, or `ValueError`."""
    if not _is_id(request_id):
        raise ValueError("A request needs an ID of 32 hex digits")
    if type(turn) is not bool or (turn and (word != "wake" or cause != "operator")):
        raise ValueError("Only a wake of the operator can ask for the running turn")
    if word == "wake":
        if cause not in CAUSES or wake_id is not None:
            raise ValueError("A wake needs a cause (operator or auto) and names no other wake")
        request = {"type": "wake", "id": request_id, "cause": cause}
        if turn:
            request["turn"] = True
    elif word == "stop":
        if not _is_id(wake_id) or cause is not None:
            raise ValueError("A stop needs the ID of the wake it stops and has no cause")
        request = {"type": "stop", "id": request_id, "wake": wake_id}
    else:
        raise ValueError("The request is not known")
    return json.dumps(request).encode() + b"\n"


def _left(deadline):
    remaining = deadline - MONOTONIC()
    if remaining <= 0:
        raise TimeoutError("The endpoint did not answer in time")
    return remaining


def _read_line(channel, deadline):
    """The first line of the answer with its newline. Without a newline it was cut off or is too long."""
    data = b""
    while b"\n" not in data and len(data) < MAX_ANSWER:
        channel.settimeout(_left(deadline))
        chunk = channel.recv(MAX_ANSWER - len(data))
        if not chunk:
            break
        data += chunk
    line, newline, _ = data.partition(b"\n")
    return line + newline


def _read_answer(line, word, request_id, offers=False):
    """The `Answer` of a request that was written. Whatever is not clearly an answer to it is `no_answer`. With
    `offers`, a `busy` of a wake can hold the key `turn`; only the value true counts, and makes it an `Offered`."""
    if not line.endswith(b"\n"):
        return NO_ANSWER
    try:
        answer = json.loads(line)
    except (ValueError, RecursionError):
        return NO_ANSWER
    if not isinstance(answer, dict) or answer.get("id") != request_id:
        return NO_ANSWER
    if answer.get("accepted") is True:
        return Answer("accepted", written=True)
    reason = answer.get("reason")
    if answer.get("accepted") is not False or reason not in REASONS[word]:
        return NO_ANSWER
    if offers and word == "wake" and reason == "busy" and answer.get("turn") is True:
        return Offered("refused", "busy", None, True)
    return Answer("refused", reason, _retry_after(answer) if reason == "floor" else None, True)


def _read_status(line, request_id):
    """The `Status` of a question that was written, `OLD`, or `DOWN` for whatever is no clear answer to it."""
    if not line.endswith(b"\n"):
        return DOWN
    try:
        answer = json.loads(line)
    except (ValueError, RecursionError):
        return DOWN
    if not isinstance(answer, dict):
        return DOWN
    if set(answer) == {"id", "accepted"} and answer["id"] is None and answer["accepted"] is False:
        return OLD
    available, reason = answer.get("available"), answer.get("reason")
    if answer.get("id") != request_id or answer.get("up") is not True or "reason" not in answer:
        return DOWN
    if available is True and reason is None:
        return Status(True, True)
    if available is False and isinstance(reason, str) and REASON.fullmatch(reason):
        return Status(True, False, reason)
    return DOWN


def _retry_after(answer):
    """The wait of a `floor` in seconds, or None when the endpoint gave no usable number."""
    value = answer.get("retry_after")
    # The comparison is false for NaN and for both infinities.
    if type(value) in (int, float) and 0 <= value <= MAX_RETRY_AFTER:
        return value
    return None
