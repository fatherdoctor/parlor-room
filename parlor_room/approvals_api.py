"""The route of an approval decision to the session that asked."""

from .routes import Route, on_session


def decide(request):
    def act(session):
        request_id, decision = request.body.get("id"), request.body.get("decision")
        if not isinstance(request_id, str) or len(request_id) > 256 or decision not in ("accept", "decline"):
            raise ValueError("Invalid decision")
        session.decide(request_id, decision)

    return on_session(request, act)


ROUTES = {
    ("POST", "/api/decision"): Route(handler=decide, action="decision"),
}
