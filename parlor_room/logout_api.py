"""The route that signs out the device that calls it."""

from .routes import Response, Route


LOGOUT = "/api/logout"


def logout(request):
    # Only the cookie names the session. The body and the query are not read, so no call can name another device.
    request.settings.access.sign_out(request.device.id)
    return Response(200, {"ok": True})


ROUTES = {
    ("POST", LOGOUT): Route(handler=logout, action="sign_out"),
}
