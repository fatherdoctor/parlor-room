"""The routes of the one-to-one sessions: the chat list, the stream, earlier pages, send and stop."""

from .room.catalog import open_rooms
from .routes import Response, Route, Stream, on_session


def list_sessions(request):
    include_summary = request.query.get("summary") == ["1"]
    rows = []
    for item in request.settings.sessions.values():
        # `kind` tells the page which view an entry of the chat list opens.
        row = {**item.description(), "kind": "session"}
        if include_summary:
            row["summary"] = item.summary()
        rows.append(row)
    # `kind` is the kind of the entry here, so the kind of the room has a name of its own. The page reads the newest
    # message of a room from `/api/room/summary`.
    rows.extend({"id": room.id, "label": room.label, "kind": "room", "form": room.form, "room_kind": room.kind}
                for room in open_rooms(request.settings))
    return Response(200, {"sessions": rows, "site": request.settings.site.description()})


def named_session(request):
    return request.settings.sessions.get(request.query.get("session", [""])[0])


def snapshots(session):
    while True:
        yield session.snapshot()


def events(request):
    session = named_session(request)
    if not session:
        return Response(404, {"error": "Unknown session"})
    return Stream(snapshots(session))


def history(request):
    session = named_session(request)
    if not session:
        return Response(404, {"error": "Unknown session"})
    try:
        with session.lock:
            page = session.adapter.earlier_page(request.query.get("generation", [""])[0],
                                                request.query.get("before", [""])[0])
    except (ValueError, OSError, RuntimeError):
        return Response(409, {"error": "Refresh the conversation"})
    return Response(200, page)


def send(request):
    queued = False

    def act(session):
        nonlocal queued
        message, generation = request.body.get("text"), request.body.get("generation")
        if not isinstance(generation, str) or len(generation) != 32:
            raise ValueError("The draft needs a current session")
        queued = session.send(message, generation) == "queue"

    answer = on_session(request, act)
    # `on_session` drops what the action returns. `queued` is true only after a send that was taken.
    return Response(200, {"ok": True, "queued": True}) if queued else answer


def control(request):
    def act(session):
        action, token, generation = (request.body.get(key) for key in ("action", "token", "generation"))
        if (action != "stop" or
                any(not isinstance(field, str) or len(field) != 32 for field in (token, generation))):
            raise ValueError("Invalid turn control")
        session.control(action, token, generation)

    return on_session(request, act)


ROUTES = {
    ("GET", "/api/sessions"): Route(handler=list_sessions),
    ("GET", "/api/events"): Route(handler=events),
    ("GET", "/api/history"): Route(handler=history),
    ("POST", "/api/send"): Route(handler=send, action="send"),
    ("POST", "/api/control"): Route(handler=control, action="turn_control"),
}
