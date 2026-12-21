"""One request to an owner's endpoint (`wake` or `stop`): connect, check the peer, wait at most 4 seconds.

A stub until step R3: it connects to nothing and sends nothing.
"""

from dataclasses import dataclass


BUILT = False


@dataclass(frozen=True)
class Answer:
    result: str  # "accepted", "refused" or "no_answer"
    reason: str | None = None
    retry_after: float | None = None
    written: bool = False


def ask(socket_path, owner_uid, word, request_id, cause=None, wake_id=None):
    """Send one request (`word` is "wake" or "stop") and return its `Answer`. The stub sends nothing."""
    raise RuntimeError("not built")
