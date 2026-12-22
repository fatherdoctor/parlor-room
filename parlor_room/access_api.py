"""The routes of the people and their devices: `GET /api/me`, `POST /api/devices/revoke`, `GET` and
`POST /api/accounts` and `POST /api/accounts/update` (design card-172.md, sections 4 to 6).

None is built yet. Each answers `503 not_built` and nothing else: it reads no file and its answer holds no data. The
names, the action words and the rows of `routes.PERMISSIONS` are fixed here, so that later changes are built against
them.
"""

from .routes import Response, Route


def not_built(request):
    return Response(503, {"error": "not_built"})


ROUTES = {
    ("GET", "/api/me"): Route(handler=not_built),
    ("POST", "/api/devices/revoke"): Route(handler=not_built, action="device_revoke"),
    ("GET", "/api/accounts"): Route(handler=not_built),
    # This one keeps the refusal until every other check exists: the roles on every route, the projections by role,
    # the versioned access file. An account made before that would be a second person whom no route can tell from
    # the owner.
    ("POST", "/api/accounts"): Route(handler=not_built, action="account_create"),
    ("POST", "/api/accounts/update"): Route(handler=not_built, action="account_change"),
}
