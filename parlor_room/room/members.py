"""The member socket, the identity of a caller and the verb table.

A stub until step R1: no socket is opened, every caller is refused, nobody is active and the roster is empty.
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


def roster(tx):
    """The `RoomMember` records of the room of `tx`, as a tuple. The stub knows no member."""
    return ()


def owner_uid(tx, member_id):
    """The UID of the member's owner, or None. The stub knows no member."""
    return None


def serve(room_id):
    """Listen on the room's member socket. The stub opens nothing."""
    raise RuntimeError("not built")


def summary(tx):
    return None


def refusal_answer(request_id, refusal):
    """The socket answer of a refusal: one shape for every verb."""
    return {"id": request_id, "ok": False, "code": refusal.code, "error": refusal.error,
            "retry_after": refusal.retry_after}
