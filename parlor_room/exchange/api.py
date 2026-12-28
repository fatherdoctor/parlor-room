"""The routes of the link of an exchange room: its status, the cut, the removal of external messages, a held
stream, and the removal of an own message (docs/designs/v05-exchange-room.md, section 3.12).

A placeholder: each route has its role and its audit word, and answers `503 exchange_unavailable`. `server.py`
checks the origin, the cookie and the role before a handler. The task that fills this file removes `BUILT`.
"""

from ..routes import Response, Route
from .records import ERRORS


# `exchange.start_check` reads this: a site with an exchange room does not start while it is here.
BUILT = False
UNAVAILABLE = "exchange_unavailable"


def unavailable(request):
    return Response(ERRORS[UNAVAILABLE], {"error": UNAVAILABLE})


ROUTES = {
    ("GET", "/api/exchange/status"): Route(handler=unavailable),
    ("POST", "/api/exchange/cut"): Route(handler=unavailable, action="exchange_cut"),
    ("POST", "/api/exchange/purge-external"): Route(handler=unavailable, action="exchange_purge"),
    ("POST", "/api/exchange/hold"): Route(handler=unavailable, action="exchange_hold"),
    ("POST", "/api/exchange/delete"): Route(handler=unavailable, action="exchange_delete"),
}
