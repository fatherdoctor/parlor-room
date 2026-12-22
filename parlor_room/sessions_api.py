"""The routes of the one-to-one sessions: the chat list, the stream, earlier pages, send and stop."""

import re

from .onboard.powers import under_tap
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
    # `given` of a group room has only a `face`, its picture in the list.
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


def snapshots(session, listed=None):
    """The snapshots of a session. With `listed`, which gives the sessions of now, the stream ends when the session is
    not among them any more: an agent that the person took back is in no stream."""
    while listed is None or listed().get(session.id) is session:
        yield session.snapshot()


def events(request):
    session = named_session(request)
    if not session:
        return Response(404, {"error": "Unknown session"})
    return Stream(snapshots(session, lambda: request.settings.sessions))


class WriteOff(Exception):
    """The person at the page turned "You can write to it" off for this agent, or its owner never gave that power."""


def writing(request, act):
    """`on_session` for a send or a stop. For an agent under the tap whose `write` is off the answer is `409 write_off`,
    and its gate is not asked. An agent that never asked has no switch, and nothing changes for it."""
    def checked(session):
        tap = under_tap(request.settings, session.id)
        if tap is not None and not tap.write:
            raise WriteOff
        return act(session)

    try:
        return on_session(request, checked)
    except WriteOff:
        return Response(409, {"error": "write_off"}, audit={"code": "write_off"})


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

    return writing(request, act)


def control(request):
    def act(session):
        action, token, generation = (request.body.get(key) for key in ("action", "token", "generation"))
        if (action != "stop" or
                any(not isinstance(field, str) or len(field) != 32 for field in (token, generation))):
            raise ValueError("Invalid turn control")
        session.control(action, token, generation)

    return writing(request, act)


ROUTES = {
    ("GET", "/api/sessions"): Route(handler=list_sessions),
    ("GET", "/api/events"): Route(handler=events),
    ("GET", "/api/history"): Route(handler=history),
    ("POST", "/api/send"): Route(handler=send, action="send"),
    ("POST", "/api/control"): Route(handler=control, action="turn_control"),
}
