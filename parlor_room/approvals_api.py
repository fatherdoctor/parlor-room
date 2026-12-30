"""The route of an approval decision to the session that asked."""

from .onboard.powers import under_tap
from .routes import Response, Route, on_session
from .snapshot import DecisionRefused

# The words of a session that offers no choices of its own. `allow`, `deny` and `answer` are the words of the cards
# for a question and a plan. The adapter of Codex takes no value, so the three reach it as `decide(id, decision)` and
# it refuses them itself, with the same 409.
WORDS = ("accept", "decline", "allow", "deny", "answer")


def decide(request):
    def act(session):
        request_id, decision = request.body.get("id"), request.body.get("decision")
        values = request.body.get("values")
        # Terminal requests offer their own choices. Codex uses its own words.
        offered = session.provider in ("claude", "gemini")
        if (not isinstance(request_id, str) or len(request_id) > 256 or not isinstance(decision, str)
                or not (0 < len(decision) <= 128 and decision.isprintable() if offered
                        else decision in WORDS)):
            raise ValueError("Invalid decision")
        # The values of a form answer a question, and nothing else takes them. A link has no text to answer.
        if values is not None and (decision != "answer" or not isinstance(values, dict)):
            raise ValueError("Values belong to an answer")
        if offered:
            # An answer acts in the agent's terminal as a message does, so the person's switch for writing counts.
            tap = under_tap(request.settings, session.id)
            if tap is not None and not tap.write:
                raise DecisionRefused("disabled")
        # The name of the person, for every provider: an adapter that has `names_answer` takes it, and the rest are
        # called without it. Nothing of a value or of a question text goes into the record of this request.
        accounts = request.settings.access.accounts()["accounts"]
        name = next((account["label"] for account in accounts if account["id"] == request.device.account_id), None)
        try:
            if session.provider == "gemini":
                # Gemini keeps its own call: the adapter takes the name and no values, and the reservation of the
                # author with the reply of the gate all happen under the lock that `on_session` holds.
                if not session.approvals_enabled:
                    raise ValueError("Answer in the terminal")
                session.adapter.decide(request_id, decision, by=name)
            else:
                session.decide(request_id, decision, values, by=name)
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
