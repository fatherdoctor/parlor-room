"""The member socket, the identity of a caller and the verb table.

A stub until step R1: no socket is opened, every caller is refused and nobody is active.
"""

from .pipeline import Refusal


BUILT = False
SECTION = None


def principal(connection):
    """Who the caller is, from the socket and never from the payload. The stub refuses everyone."""
    raise Refusal(403, "member_auth_refused")


def active(tx, member_id):
    """The member is on the roster now and not offline. The stub knows no member."""
    return False


def summary(tx):
    return None


def refusal_answer(request_id, refusal):
    """The socket answer of a refusal: one shape for every verb."""
    return {"id": request_id, "ok": False, "code": refusal.code, "error": refusal.error,
            "retry_after": refusal.retry_after}
