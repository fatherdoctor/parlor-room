"""The rooms of the site: `GET` and `POST /api/rooms`, `POST /api/rooms/rename` and `POST /api/rooms/delete` (design
rooms-from-the-page.md, section 7).

Only a signed-in device reaches these routes: `server.py` checks the origin and the cookie of each request, and a change asks
the device again under the access lock. No verb of the member socket leads here. Each change leaves one audit record with
the ID of the room and never its label.

A refusal has the word `error`, and beside it `agent` for the agent that it is about, `limit` and `most` for a limit, or
`line`, one sentence for the page. A deleted room is `404 unknown_room` here: for a second device that deletes it too it is
gone. The routes of a room answer `410 room_deleted`.

A deletion answers `204`. It answers `200` with `files_pending` true and a `line` when the room is deleted but its files are
still in their place.
"""

from contextlib import contextmanager
from dataclasses import replace

from ..routes import Response, Route
from . import catalog, store
from .api import refusal_response, refusing
from .pipeline import Refusal


def described(owner, row):
    return {"id": row.id, "label": row.label, "revision": row.revision, "agents": owner.present(row)}


def catalog_of(request):
    owner = catalog.of(request.settings)
    if owner is None:
        # The host runs no rooms, as one of an older version.
        raise Refusal(404, "no_rooms")
    owner.need()
    return owner


def list_rooms(request):
    """The open rooms, and every session with the word and the line of `agents.state`. `takes_agents` says that the member
    socket of the site is open: an agent can read in a room that is made on the page."""
    from .. import settings_api
    from . import agents, members
    owner = catalog_of(request)
    linked = agents.linked()
    chosen = settings_api.chosen_icons(request.settings)
    return Response(200, {
        "takes_agents": members.Listener.SITE in members.Listener.serving,
        "rooms": [described(owner, row) for row in owner.rows.values() if row.state == "open"],
        "sessions": [{"id": session.id, "label": session.label, "provider": session.provider,
                      "handle": linked[session.id].handle if session.id in linked else None, **agents.state(session),
                      **({"profile": {"name": None, **chosen[session.id]}} if session.id in chosen else {})}
                     for session in request.settings.sessions.values()]})


@contextmanager
def allowed(request):
    """Hold the access lock for one change: the device can be revoked while the request waits, and nothing changes then."""
    with request.settings.access.locked():
        if not request.device.allowed():
            raise Refusal(401, "Open a one-time Parlor Room link")
        yield


def change(act):
    """The route of one change. `act(owner, request, audit)` gives the answer and writes the room into `audit`."""
    def handler(request):
        audit = {}
        try:
            return replace(act(catalog_of(request), request, audit), audit=audit)
        except Refusal as refusal:
            response = refusal_response(refusal)
        except store.DATABASE_ERRORS:
            response = refusal_response(catalog.No(503, "rooms_off", line="The rooms of this site cannot be written now."))
        return replace(response, audit={**audit, **response.audit})
    return handler


def named(owner, request, audit):
    """The room of the body. Only one that the site knows goes into the audit record."""
    room_id = request.body.get("room")
    owner.open_row(room_id)
    audit["room_id"] = room_id
    if type(request.body.get("revision")) is not int:
        raise Refusal(422, "invalid_revision")
    return room_id, request.body["revision"]


def create(owner, request, audit):
    from . import service
    with allowed(request):
        row = owner.create(request.body.get("label"), request.body.get("agents"))
        audit["room_id"] = row.id
        service.opened(row.id)
    return Response(201, described(owner, row))


def rename(owner, request, audit):
    with allowed(request):
        room_id, revision = named(owner, request, audit)
        row = owner.rename(room_id, revision, request.body.get("label"))
    return Response(200, described(owner, row))


def delete(owner, request, audit):
    from . import service
    erase = request.body.get("remove_messages", False)
    if type(erase) is not bool:
        raise Refusal(422, "invalid_setting")
    with allowed(request):
        room_id, revision = named(owner, request, audit)
        owner.delete(room_id, revision, erase)
    # The room is deleted. Its files need no device, and they can take a while.
    line = service.closed(room_id)
    if line is not None:
        audit["code"] = "files_pending"
        return Response(200, {"files_pending": True, "line": line})
    if erase:
        audit["code"] = "messages_removed"
    return Response(204, {})


ROUTES = {
    ("GET", "/api/rooms"): Route(handler=refusing(list_rooms)),
    ("POST", "/api/rooms"): Route(handler=change(create), action="room_create"),
    ("POST", "/api/rooms/rename"): Route(handler=change(rename), action="room_rename"),
    ("POST", "/api/rooms/delete"): Route(handler=change(delete), action="room_delete"),
}
