"""The two routes of the border numbers of an exchange room (docs/designs/v05-exchange-room.md, section 3.12).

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
    ("GET", "/api/exchange/settings"): Route(handler=unavailable),
    ("POST", "/api/exchange/settings"): Route(handler=unavailable, action="exchange_settings"),
}
