"""The helper's one question to the server: what did the person at the page answer to this agent?
(docs/designs/first-install.md, section 4, "How the tap reaches the gate").

    answer, write, wake = powers(agent_socket, console_uid, token)

It connects to the member socket of the site, proves with `SO_PEERCRED` that the other end runs as the console's
account, and only then writes the agent's own value with the verb `powers`. `answer` is the state of section 4.3;
`write` and `wake` are true only beside `allowed`.

Whatever is not exactly that answer means no, and is `(None, False, False)`: no socket, another account at the other
end, no answer inside `ASK_SECONDS`, a line that is no JSON object, an answer to another request, a refusal, one field
more, another type, an unknown state, and a true power beside a state that is not `allowed`.

Nothing is kept between two calls: no connection, no answer and no time. So a switch that the person turns off counts
at the next question.
"""

import json
import secrets
import socket
import time

from ..local_socket import peer_uid


# The whole question, the connection included.
ASK_SECONDS = 0.5
MAX_ANSWER = 1024
# The states of section 4.3 that a server can name (`powers.ANSWERS`; a test holds the two equal).
ANSWERS = ("asks", "not_now", "allowed", "taken_back")
NOTHING = (None, False, False)
# The fields of an answer, and no other: the ID of the request, `ok` and the three of the design.
FIELDS = frozenset({"id", "ok", "answer", "write", "wake"})
# The name of the field that holds the agent's own value.
PROOF_FIELD = "token"
MONOTONIC = time.monotonic


def powers(agent_socket, console_uid, token):
    """`(answer, write, wake)` of one question, or `(None, False, False)`. It never raises."""
    try:
        return _ask(agent_socket, console_uid, token)
    except Exception:  # Whatever failed: no answer means no.
        return NOTHING


def _left(deadline):
    remaining = deadline - MONOTONIC()
    if remaining <= 0:
        raise TimeoutError("The server did not answer in time")
    return remaining


def _ask(agent_socket, console_uid, value):
    if (not isinstance(agent_socket, str) or type(console_uid) is not int or console_uid <= 0
            or not isinstance(value, str) or not value.isascii() or not 32 <= len(value) <= 512
            or not value.isprintable() or " " in value):
        return NOTHING
    deadline = MONOTONIC() + ASK_SECONDS
    request_id = secrets.token_hex(16)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
        channel.settimeout(_left(deadline))
        channel.connect(agent_socket)
        # Before the first byte: another account at this path gets nothing of the agent.
        if peer_uid(channel) != console_uid:
            return NOTHING
        channel.settimeout(_left(deadline))
        channel.sendall(json.dumps({"id": request_id, "verb": "powers", PROOF_FIELD: value}).encode("ascii") + b"\n")
        received = b""
        while b"\n" not in received:
            if len(received) > MAX_ANSWER:
                return NOTHING
            channel.settimeout(_left(deadline))
            chunk = channel.recv(MAX_ANSWER + 1 - len(received))
            if not chunk:
                return NOTHING
            received += chunk
    line, _, rest = received.partition(b"\n")
    if rest:
        return NOTHING
    return _checked(json.loads(line), request_id)


def _checked(found, request_id):
    """The three values of an answer that is exactly an answer to this request, else `NOTHING`."""
    if not isinstance(found, dict) or set(found) != FIELDS:
        return NOTHING
    if found["id"] != request_id or found["ok"] is not True:
        return NOTHING
    answer, write, wake = found["answer"], found["write"], found["wake"]
    if not isinstance(answer, str) or answer not in ANSWERS or type(write) is not bool or type(wake) is not bool:
        return NOTHING
    if answer != "allowed" and (write or wake):
        return NOTHING
    return answer, write, wake
