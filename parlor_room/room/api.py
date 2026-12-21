"""The operator's room routes: `/api/room/events`, `/history`, `/send` and `/summary`.

A stub until step R1: the table is empty, so each of these paths answers "Unknown route".
"""

from ..routes import Response


BUILT = False
ROUTES = {}


def refusal_response(refusal):
    """The HTTP answer of a refusal. The page reads `error` and `retry_after`; the audit record gets the word."""
    return Response(refusal.code, {"error": refusal.error, "retry_after": refusal.retry_after},
                    audit={"code": refusal.error})
