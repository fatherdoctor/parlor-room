"""The routes of the mail room: `GET /api/mail`, `/api/mail/list` and `/api/mail/item` (design card-172.md,
section 7.3). Mail is only read, so there is no route here with another method.

None is built yet. Each answers `503 not_built` and nothing else: it opens no folder and its answer holds no data.
"""

from .routes import Response, Route


def not_built(request):
    return Response(503, {"error": "not_built"})


ROUTES = {
    ("GET", "/api/mail"): Route(handler=not_built),
    ("GET", "/api/mail/list"): Route(handler=not_built),
    ("GET", "/api/mail/item"): Route(handler=not_built),
}
