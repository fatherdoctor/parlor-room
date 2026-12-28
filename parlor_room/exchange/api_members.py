"""The routes of the people of an exchange room: the confirmation of the pairing, both rosters, the decision about a
proposed member, and the asks switch of a local member (docs/designs/v05-exchange-room.md, section 3.12).

A placeholder: each route has its role and its audit word, and answers `503 exchange_unavailable`. `server.py`
checks the origin, the cookie, the role and the touch before a handler. The task that fills this file removes
`BUILT`.
"""

from ..routes import Response, Route
from .records import ERRORS


# `exchange.start_check` reads this: a site with an exchange room does not start while it is here.
BUILT = False
UNAVAILABLE = "exchange_unavailable"


def unavailable(request):
    return Response(ERRORS[UNAVAILABLE], {"error": UNAVAILABLE})


def turns_on(request):
    """Whether the change of `asks` needs a touch: every one that does not plainly turn the switch off."""
    return request.body.get("on") is not False


ROUTES = {
    ("POST", "/api/exchange/confirm"): Route(handler=unavailable, action="exchange_confirm"),
    ("GET", "/api/exchange/members"): Route(handler=unavailable),
    ("POST", "/api/exchange/handle"): Route(handler=unavailable, action="exchange_handle"),
    ("POST", "/api/exchange/asks"): Route(handler=unavailable, action="exchange_asks", touch=turns_on),
}
