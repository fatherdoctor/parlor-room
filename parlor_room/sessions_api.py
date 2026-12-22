"""The routes of the one-to-one sessions: the chat list, the stream, earlier pages, send and stop."""

import re

from .person import read_person
from .room.catalog import open_rooms
from .routes import Response, Route, Stream, on_session
from .settings_api import described


def list_sessions(request):
    include_summary = request.query.get("summary") == ["1"]
    color, given, members = described(request.settings)
    rows = []
    for item in request.settings.sessions.values():
        # `kind` tells the page which view an entry of the chat list opens.
        row = {**item.description(), "kind": "session"}
        # What the person chose for the list. The label stays the one of the configuration.
        if item.id in given:
            row["given"] = given[item.id]
        if include_summary:
            row["summary"] = item.summary()
        rows.append(row)
    # `kind` is the kind of the entry here, so the kind of the room has a name of its own. The page reads the newest
    # message of a room from `/api/room/summary`.
    # `members` has their colors and faces, so that the list draws each agent as its room does.
    rows.extend({"id": room.id, "label": room.label, "kind": "room", "form": room.form, "room_kind": room.kind,
                 **({"given": given[room.id]} if room.id in given else {}),
                 **({"members": members[room.id]} if room.id in members else {})}
                for room in open_rooms(request.settings))
    site = request.settings.site.description()
    # Only a choice that was made: a site without one answers as it always did.
    if color:
        site["color"] = color
    if any((person := read_person(request.settings.access)).values()):
        site["person"] = person
    return Response(200, {"sessions": rows, "site": site})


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
    def act(session):
        message, generation = request.body.get("text"), request.body.get("generation")
        if not isinstance(generation, str) or len(generation) != 32:
            raise ValueError("The draft needs a current session")
        message_id = request.body.get("id")
        if not isinstance(message_id, str) or not re.fullmatch(r"[a-f0-9]{32}", message_id):
            message_id = None
        # "confirmed" when the agent has the message, "pending" while its record does not show it yet. Codex keeps a message
        # from its answer on, also one that waits in its queue for the next turn.
        word = session.send(message, generation, message_id)
        delivery = "confirmed" if word in ("turn", "queue") else word
        return {**({"delivery": delivery} if delivery else {}), **({"queued": True} if word == "queue" else {})}

    return on_session(request, act)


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
