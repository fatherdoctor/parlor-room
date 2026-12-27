"""The route of an approval decision to the session that asked."""

from .onboard.powers import under_tap
from .routes import Response, Route, on_session
from .snapshot import DecisionRefused


def decide(request):
    def act(session):
        request_id, decision = request.body.get("id"), request.body.get("decision")
        # Claude Code offers its choices with each request, and its adapter knows them. All others have the two words
        # of Codex.
        offered = session.provider == "claude"
        if (not isinstance(request_id, str) or len(request_id) > 256 or not isinstance(decision, str)
                or not (0 < len(decision) <= 128 and decision.isprintable() if offered
                        else decision in ("accept", "decline"))):
            raise ValueError("Invalid decision")
        if offered:
            # An answer acts in the agent's terminal as a message does, so the person's switch for writing counts.
            tap = under_tap(request.settings, session.id)
            if tap is not None and not tap.write:
                raise DecisionRefused("disabled")
        try:
            session.decide(request_id, decision)
        finally:
            session.refreshed = 0  # Also after a refusal: the next snapshot shows what became of the request.

    try:
        return on_session(request, act)
    except DecisionRefused as refusal:
        return Response(503 if refusal.word == "unsure" else 409, {"error": refusal.word},
                        audit={"code": refusal.word})


ROUTES = {
    ("POST", "/api/decision"): Route(handler=decide, action="decision"),
}
